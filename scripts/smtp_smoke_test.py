"""Authenticate Gmail SMTP; --send-qq sends one saved real report to MAIL_TO_QQ only.

Reads credentials in memory from .env, never prints or writes them. No automatic
send retry. Results and an independent test ledger stay under ignored preview/.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import smtplib
import socket
import ssl
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from dotenv import dotenv_values

from ai_digest.mail import address, settings
from ai_digest.models import Report
from ai_digest.store import Store


def authenticate(config):
    """One TLS-protected AUTH attempt, preserving Gmail's original rejection.

    SMTP.login may try a second mechanism after a 535 and lose the original
    error if the server then closes the connection. Use advertised AUTH PLAIN
    once so the diagnostic and the no-retry policy are unambiguous.
    """
    username, password, _, host, port, security = config
    context = ssl.create_default_context()
    client = (smtplib.SMTP_SSL(host, port, timeout=40, context=context)
              if security == "ssl" else smtplib.SMTP(host, port, timeout=40))
    try:
        client.ehlo()
        if security == "starttls":
            client.starttls(context=context)
            client.ehlo()
        if "PLAIN" not in client.esmtp_features.get("auth", "").upper().split():
            raise smtplib.SMTPNotSupportedError("Gmail did not advertise AUTH PLAIN")
        client.user, client.password = username, password
        client.auth("PLAIN", client.auth_plain, initial_response_ok=True)
        return client
    except Exception:
        client.close()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send-qq", action="store_true", help="Explicitly send once to MAIL_TO_QQ only")
    parser.add_argument("--report", type=Path, default=Path("preview/live-test/archive/2026-10-26.json"))
    args = parser.parse_args()
    output = Path("preview/smtp-test")
    output.mkdir(parents=True, exist_ok=True)
    result_path = output / ("send-result.json" if args.send_qq else "auth-result.json")
    result = {
        "tested_at": datetime.now(timezone.utc).isoformat(),
        "mode": "single_qq_delivery" if args.send_qq else "authentication_only",
        "authenticated": False,
        "send_attempts": 0,
        "recipients": {
            "MAIL_TO_QQ": {"status": "not_attempted"},
            "MAIL_TO_GMAIL": {"status": "not_sent", "reason": "not_authorized"},
        },
    }
    client = store = None
    recipient = None
    stage = "configuration"
    env_path = Path(".env")
    original_env_digest = hashlib.sha256(env_path.read_bytes()).digest()

    def record():
        result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        cfg = dotenv_values(env_path)
        for name in ("SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "SMTP_USERNAME", "SMTP_PASSWORD", "MAIL_FROM"):
            if cfg.get(name) is not None:
                os.environ[name] = cfg[name]
        config = settings()
        if config[3] != "smtp.gmail.com" or (config[4], config[5]) not in {(465, "ssl"), (587, "starttls")}:
            raise ValueError("Expected official Gmail SMTP with TLS on 465 or 587")
        result["configuration"] = {"host": config[3], "port": config[4], "security": config[5],
                                   "username_present": True, "password_present": True}
        if args.send_qq:
            recipient = address((cfg.get("MAIL_TO_QQ") or "").strip())
            if recipient.rsplit("@", 1)[1].lower() not in {"qq.com", "vip.qq.com", "foxmail.com"}:
                raise ValueError("MAIL_TO_QQ must be a QQ or Foxmail address")
            report = Report.model_validate_json(args.report.read_text(encoding="utf-8"))
            if report.demo:
                raise ValueError("Refusing to send a demo report")
            html = args.report.with_suffix(".html").read_text(encoding="utf-8")
            markdown = args.report.with_suffix(".md").read_text(encoding="utf-8")
            result["report"] = {"date": report.date, "items": len(report.items), "demo": report.demo}
            store = Store(output / "history.sqlite")
            previous = store.status(report.date, recipient)
            if previous in {"sent", "sending", "uncertain"}:
                result["recipients"]["MAIL_TO_QQ"] = {"status": "skipped", "previous_status": previous}
                raise ValueError("Existing accepted or uncertain test delivery; refusing duplicate send")
            message = EmailMessage()
            message["Subject"] = f"[发送测试] AI前沿日报 | {report.date}"
            message["From"] = config[2]
            message["To"] = recipient
            message["Date"] = formatdate(localtime=False)
            message["Message-ID"] = make_msgid(domain=config[2].rsplit("@", 1)[1])
            result["message_id"] = str(message["Message-ID"])
            message.set_content(markdown)
            message.add_alternative(html, subtype="html")
        record()
        stage = "connection_and_authentication"
        client = authenticate(config)
        result["authenticated"] = True
        result["tls_version"] = client.sock.version()
        status, _ = client.noop()
        result["noop_status"] = status
        if status != 250:
            raise RuntimeError("SMTP NOOP failed")
        record()
        print(json.dumps({"phase": "authentication", "success": True, "tls_version": result["tls_version"]}), flush=True)
        if args.send_qq:
            if store.report(report.date) is None:
                store.save_report(report)
            stage = "pre_send_checkpoint"
            store.delivery(report.date, recipient, "sending")
            result["recipients"]["MAIL_TO_QQ"]["status"] = "sending"
            record()
            stage = "smtp_send"
            result["send_attempts"] = 1
            record()
            # Exactly one recipient, no Cc/Bcc, and exactly one send_message call.
            rejected = client.send_message(message, from_addr=config[2], to_addrs=[recipient])
            if rejected:
                raise smtplib.SMTPRecipientsRefused(rejected)
            stage = "post_send_checkpoint"
            result["recipients"]["MAIL_TO_QQ"] = {
                "status": "accepted_by_smtp", "inbox_delivery_confirmed": False,
            }
            record()
            store.delivery(report.date, recipient, "sent")
        result["success"] = True
    except Exception as exc:
        result.update(success=False, failed_stage=stage, error_type=type(exc).__name__)
        if isinstance(exc, smtplib.SMTPResponseException):
            result["smtp_error_code"] = exc.smtp_code
            # Only extract standardized numeric codes; never output raw SMTP text.
            raw = exc.smtp_error.decode("ascii", "ignore") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
            code = re.search(r"\b[245]\.\d{1,3}\.\d{1,3}\b", raw)
            if code:
                result["enhanced_status_code"] = code.group()
        if args.send_qq:
            if stage == "smtp_send":
                definite = isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError))
                state = "failed" if definite else "uncertain"
                result["recipients"]["MAIL_TO_QQ"]["status"] = state
                store.delivery(report.date, recipient, state)
                if isinstance(exc, smtplib.SMTPRecipientsRefused):
                    result["recipient_rejection_codes"] = [v[0] for v in exc.recipients.values()]
            elif stage != "post_send_checkpoint" and result["recipients"]["MAIL_TO_QQ"]["status"] != "skipped":
                result["recipients"]["MAIL_TO_QQ"]["status"] = "not_sent"
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            result["diagnosis"] = "authentication_rejected_check_app_password_and_account_policy"
        elif isinstance(exc, ssl.SSLError):
            result["diagnosis"] = "tls_handshake_or_certificate_failure"
        elif isinstance(exc, (socket.timeout, TimeoutError, ConnectionError, OSError)) and stage == "connection_and_authentication":
            result["diagnosis"] = "connection_closed_or_network_failure_check_protocol_diagnostics"
    finally:
        if client:
            client.close()
        if store:
            store.close()
        result["env_unchanged"] = hashlib.sha256(env_path.read_bytes()).digest() == original_env_digest
        record()
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
