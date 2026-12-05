import smtplib

import pytest

from scripts import smtp_smoke_test


def test_auth_failure_preserves_535_and_does_not_try_other_mechanisms(monkeypatch):
    events = []
    class SMTP:
        esmtp_features = {"auth": "LOGIN PLAIN XOAUTH2"}
        def ehlo(self):
            return 250, b"ok"
        def auth_plain(self, challenge=None):
            return "unused fake response"
        def auth(self, method, callback, **kwargs):
            events.append(method)
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication rejected")
        def close(self):
            events.append("closed")
    monkeypatch.setattr(smtp_smoke_test.smtplib, "SMTP_SSL", lambda *a, **k: SMTP())
    with pytest.raises(smtplib.SMTPAuthenticationError) as error:
        smtp_smoke_test.authenticate(("test@example.com", "fake-only", "test@example.com", "smtp.gmail.com", 465, "ssl"))
    assert error.value.smtp_code == 535
    assert events == ["PLAIN", "closed"]
