import hashlib
import logging
import os
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, parseaddr

from .config import required_env

log = logging.getLogger(__name__)


def address(value):
    if any(c in value for c in "\r\n") or parseaddr(value)[1] != value or "@" not in value:
        raise ValueError("邮箱地址格式不正确")
    return value


def recipients():
    recipient = address(required_env("MAIL_TO_QQ"))
    if recipient.rsplit("@", 1)[1].lower() not in {"qq.com", "vip.qq.com", "foxmail.com"}:
        raise ValueError("MAIL_TO_QQ必须是QQ或Foxmail邮箱")
    return [recipient]


def settings():
    username = address(required_env("SMTP_USERNAME"))
    password = required_env("SMTP_PASSWORD")
    sender = address(os.getenv("MAIL_FROM", "").strip() or username)
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    port = int(os.getenv("SMTP_PORT", "465"))
    security = os.getenv("SMTP_SECURITY", "ssl")
    if security not in {"ssl", "starttls"}:
        raise ValueError("SMTP仅允许ssl或starttls")
    return username, password, sender, host, port, security


def connect(config):
    username, password, _, host, port, security = config
    context = ssl.create_default_context()
    if security == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=40, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=40)
        client.starttls(context=context)
    try:
        client.ehlo()
        # Gmail auth rejection must not be obscured by a second mechanism retry.
        if "PLAIN" in client.esmtp_features.get("auth", "").upper().split():
            client.user, client.password = username, password
            client.auth("PLAIN", client.auth_plain, initial_response_ok=True)
        else:
            client.login(username, password)
    except Exception:
        client.close()
        raise
    return client


def deliver(report, html, markdown, store, checkpoint, retry_uncertain=False):
    config = settings()
    failed = []
    for index, recipient in enumerate(recipients(), 1):
        previous = store.status(report.date, recipient)
        if previous == "sent":
            log.info("recipient=%d status=already_sent", index)
            continue
        if previous in {"sending", "uncertain"} and not retry_uncertain:
            failed.append(index)
            log.error("recipient=%d status=uncertain manual_check_required=true", index)
            continue
        message = EmailMessage()
        message["Subject"] = f"AI前沿日报 | {report.date}"
        message["From"] = config[2]
        message["To"] = recipient
        message["Date"] = formatdate(localtime=False)
        identity = hashlib.sha256((report.date + recipient).encode()).hexdigest()[:32]
        message["Message-ID"] = f"<{identity}@{config[2].split('@')[1]}>"
        message.set_content(markdown)
        message.add_alternative(html, subtype="html")
        for attempt in range(3):
            client = None
            try:
                client = connect(config)
            except (OSError, smtplib.SMTPException) as exc:
                log.warning("recipient=%d connect_attempt=%d error=%s", index, attempt + 1, type(exc).__name__)
                store.delivery(report.date, recipient, "failed")
                checkpoint()
                if isinstance(exc, smtplib.SMTPAuthenticationError) or attempt == 2:
                    failed.append(index)
                    break
                time.sleep(2 ** (attempt + 1))
                continue
            try:
                # Save BEFORE sending so a crash cannot cause a blind duplicate on rerun.
                store.delivery(report.date, recipient, "sending")
                checkpoint()
                try:
                    rejected = client.send_message(message, from_addr=config[2], to_addrs=[recipient])
                    if rejected:
                        raise smtplib.SMTPRecipientsRefused(rejected)
                except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused,
                        smtplib.SMTPDataError) as exc:
                    store.delivery(report.date, recipient, "failed")
                    checkpoint()
                    log.warning("recipient=%d send_attempt=%d error=%s", index, attempt + 1, type(exc).__name__)
                    if attempt == 2:
                        failed.append(index)
                    else:
                        time.sleep(2 ** (attempt + 1))
                    continue
                except (OSError, smtplib.SMTPException):
                    store.delivery(report.date, recipient, "uncertain")
                    checkpoint()
                    failed.append(index)
                    break
                store.delivery(report.date, recipient, "sent")
                checkpoint()
                log.info("recipient=%d status=accepted_by_smtp", index)
                break
            finally:
                client.close()
    if failed:
        raise RuntimeError(f"{len(failed)}个收件地址投递失败或状态不确定，请检查日志及收件箱")
