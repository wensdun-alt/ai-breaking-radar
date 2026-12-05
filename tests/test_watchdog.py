from datetime import datetime, timezone
import sqlite3
import base64

from scripts.check_daily_delivery import GitHub, check, report_day


class GitHubFake:
    repository = "test/private"
    def __init__(self, state=None, active=False, prior=None):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE deliveries(day TEXT,recipient TEXT,status TEXT)")
        if state:
            db.execute("INSERT INTO deliveries VALUES (?,?,?)", ("2026-10-27", "123@qq.com", state))
        db.commit()
        self.data = db.serialize()
        db.close()
        self.active, self.prior, self.dispatched, self.saved, self.closed = active, prior, [], [], []
    def snapshot(self):
        return self.data
    def active_runs(self):
        return [1] if self.active else []
    def issue(self, title):
        return self.prior
    def save_issue(self, title, body, prior):
        self.saved.append(body)
        self.prior = {"number": 1, "body": body, "state": "open"}
    def close_issue(self, issue):
        self.closed.append(issue)
    def dispatch(self, day):
        assert self.saved, "recovery intent must be durable before dispatch"
        self.dispatched.append(day)


def test_missing_delivery_dispatches_once_and_notifies():
    gh = GitHubFake()
    assert check(gh, "2026-10-27", "123@qq.com")["recovery_dispatched"]
    assert not check(gh, "2026-10-27", "123@qq.com")["recovery_dispatched"]
    assert gh.dispatched == ["2026-10-27"]


def test_sent_delivery_never_dispatches_and_closes_alert():
    gh = GitHubFake("sent", prior={"number": 1, "state": "open", "body": "old"})
    assert check(gh, "2026-10-27", "123@qq.com")["status"] == "healthy"
    assert not gh.dispatched and gh.closed


def test_uncertain_failed_and_in_progress_do_not_auto_resend():
    for state in ("sending", "uncertain", "failed"):
        gh = GitHubFake(state)
        check(gh, "2026-10-27", "123@qq.com")
        assert not gh.dispatched and gh.saved
    gh = GitHubFake(active=True)
    assert check(gh, "2026-10-27", "123@qq.com")["status"] == "primary_running"
    assert not gh.dispatched and not gh.saved


def test_dry_run_has_no_external_mutations():
    gh = GitHubFake()
    assert check(gh, "2026-10-27", "123@qq.com", dry_run=True)["would_dispatch"]
    assert not gh.dispatched and not gh.saved


def test_date_uses_completed_beijing_window():
    assert report_day(datetime(2026, 10, 27, 0, 55, tzinfo=timezone.utc)) == "2026-10-27"
    assert report_day(datetime(2026, 10, 26, 23, 59, tzinfo=timezone.utc)) == "2026-10-26"


def test_snapshot_uses_base64_json_instead_of_raw_binary(monkeypatch):
    gh = GitHub("test/private")
    binary = b"SQLite format 3\x00\xff\xfe\x80"
    calls = []
    def request(method, path, body=None):
        calls.append(path)
        if "/contents/" in path:
            return {"encoding": "none", "sha": "a" * 40}
        return {"encoding": "base64", "content": base64.b64encode(binary).decode("ascii")}
    monkeypatch.setattr(gh, "request", request)
    assert gh.snapshot() == binary
    assert len(calls) == 2 and "/git/blobs/" in calls[1]
