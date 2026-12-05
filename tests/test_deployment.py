from datetime import datetime, timezone
from pathlib import Path
import smtplib

import pytest

from ai_digest import mail
from ai_digest.demo import demo_report
from ai_digest.models import window
from ai_digest.render import render
from ai_digest.store import Store
from scripts.import_test_history import prepare


def test_migrated_sent_report_cannot_be_sent_again(tmp_path, monkeypatch):
    report = demo_report(*window(datetime(2026, 10, 26, 1, tzinfo=timezone.utc)))
    report.demo = False
    recipient = "123@qq.com"
    origin = tmp_path / "local.sqlite"
    store = Store(origin)
    store.save_report(report)
    store.delivery(report.date, recipient, "sent")
    store.close()
    render(report, tmp_path / "archive")
    target = tmp_path / "seed"
    prepare(origin, tmp_path / "archive" / f"{report.date}.json", recipient, target)
    cloud = Store(target / "history.sqlite")
    monkeypatch.setenv("MAIL_TO_QQ", recipient)
    monkeypatch.setenv("SMTP_USERNAME", "fake@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "fake-test-only")
    monkeypatch.setattr(mail, "connect", lambda _: pytest.fail("must skip prior successful delivery before connecting"))
    mail.deliver(report, "html", "markdown", cloud, lambda: None)
    assert cloud.status(report.date, recipient) == "sent"
    assert len(cloud.history(report.end)) == len(report.items)
    cloud.close()
    assert {p.name for p in target.iterdir()} == {"history.sqlite", "archive"}


def test_import_refuses_failed_delivery_or_nonempty_target(tmp_path):
    report = demo_report(*window(datetime(2026, 10, 26, 1, tzinfo=timezone.utc)))
    report.demo = False
    origin = tmp_path / "local.sqlite"
    store = Store(origin)
    store.save_report(report)
    store.delivery(report.date, "123@qq.com", "failed")
    store.close()
    render(report, tmp_path / "archive")
    report_path = tmp_path / "archive" / f"{report.date}.json"
    with pytest.raises(ValueError):
        prepare(origin, report_path, "123@qq.com", tmp_path / "seed")
    store = Store(origin)
    store.delivery(report.date, "123@qq.com", "sent")
    store.close()
    target = tmp_path / "seed"
    target.mkdir()
    (target / "keep.txt").write_text("important")
    with pytest.raises(ValueError):
        prepare(origin, report_path, "123@qq.com", target)
    assert (target / "keep.txt").read_text() == "important"


def test_production_smtp_preserves_authentication_error(monkeypatch):
    events = []
    class SMTP:
        esmtp_features = {"auth": "LOGIN PLAIN"}
        def ehlo(self):
            return 250, b"ok"
        def auth_plain(self, challenge=None):
            return "fake-only"
        def auth(self, mechanism, callback, **kwargs):
            events.append(mechanism)
            raise smtplib.SMTPAuthenticationError(535, b"rejected")
        def login(self, *args, **kwargs):
            pytest.fail("must not fall back after a 535")
        def close(self):
            events.append("closed")
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", lambda *a, **kw: SMTP())
    with pytest.raises(smtplib.SMTPAuthenticationError):
        mail.connect(("fake@gmail.com", "fake-only", "fake@gmail.com", "smtp.gmail.com", 465, "ssl"))
    assert events == ["PLAIN", "closed"]
