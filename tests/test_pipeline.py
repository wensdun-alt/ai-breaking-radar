import json
import smtplib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import httpx
import pytest

from ai_digest import cli, mail
from ai_digest.analyze import validate_analysis
from ai_digest.collect import balanced, collect, deduplicate, publication
from ai_digest.config import Settings
from ai_digest.demo import demo_report
from ai_digest.models import TZ, window
from ai_digest.network import Fetcher, canonical, fingerprint
from ai_digest.render import render
from ai_digest.state import git, push, restore
from ai_digest.store import Store


@pytest.fixture
def report():
    start, end = window(datetime(2026, 10, 26, 1, tzinfo=timezone.utc))
    return demo_report(start, end)


def test_beijing_window_is_fixed_and_handles_before_eight():
    start, end = window(datetime(2026, 10, 26, 0, 37, tzinfo=timezone.utc))
    assert end == datetime(2026, 10, 26, 8, tzinfo=TZ)
    assert end - start == timedelta(hours=24)
    _, before = window(datetime(2026, 10, 25, 23, 59, tzinfo=timezone.utc))
    assert before.date().isoformat() == "2026-10-25"


def test_missing_or_naive_publication_not_invented():
    assert publication({"updated": "2026-10-26T02:00:00Z"}) is None
    assert publication({"published": "2026-10-26 02:00:00"}) is None
    assert publication({"published": "2026-10-26T02:00:00Z"}).tzinfo is not None


def test_url_safety_and_tracking_removal():
    assert canonical("https://EXAMPLE.com/a?utm_source=x&b=2#part") == "https://example.com/a?b=2"
    with pytest.raises(ValueError):
        canonical("javascript:alert(1)")
    with pytest.raises(ValueError):
        canonical("https://user:pass@example.com/")
    with pytest.raises(ValueError):
        Fetcher.public("http://127.0.0.1/test")


def test_store_history_duplicate_and_report_recovery(tmp_path, report):
    store = Store(tmp_path / "state.sqlite")
    store.save_report(report)
    history = store.history(report.end)
    assert len(history) == 5
    assert deduplicate(list(report.articles.values()), history) == []
    store.delivery(report.date, "one@example.com", "sent")
    store.close()
    restored = Store(tmp_path / "state.sqlite")
    assert restored.report(report.date) == report
    assert restored.status(report.date, "one@example.com") == "sent"
    assert restored.history(report.start - timedelta(days=1)) == []
    restored.close()


def test_balanced_candidates_prevent_source_monopoly(report):
    a = list(report.articles.values())
    for item in a[:4]:
        item.source = "prolific"
    a[4].source = "other"
    chosen = balanced(a, 2)
    assert {i.source for i in chosen} == {"prolific", "other"}


def test_history_compares_instants_across_timezone_offsets(tmp_path, report):
    # A later UTC timestamp can sort before the +08:00 end as plain text.
    article = next(iter(report.articles.values()))
    article.published_at = (report.end + timedelta(minutes=30)).astimezone(timezone.utc)
    store = Store(tmp_path / "db")
    store.save_report(report)
    assert len(store.history(report.end)) == 4
    store.close()


def test_analysis_requires_actual_quote_and_history_update(report):
    data = dict(items=[report.items[0].model_dump()], observation=report.observation, business=report.business)
    articles = list(report.articles.values())
    assert len(validate_analysis(data, articles, []).items) == 1
    data["items"][0]["evidence_quote"] = "a fabricated quote without supporting evidence"
    with pytest.raises(ValueError):
        validate_analysis(data, articles, [])
    data["items"][0] = report.items[0].model_dump()
    with pytest.raises(ValueError):
        validate_analysis(data, articles, [{"event_key": report.items[0].event_key}])
    data["items"][0]["fact"] = "太短"
    with pytest.raises(ValueError):
        validate_analysis(data, articles, [])


def test_render_escapes_html_and_does_not_call_failure_no_news(tmp_path, report):
    next(iter(report.articles.values())).title = '<script>alert("x")</script>'
    html, md = render(report, tmp_path)
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "虚构" in html and "事实" in md and "商业启示（假设）" in md
    report.items = []
    report.warnings = ["信息获取不完整：关键来源失败"]
    html, md = render(report, tmp_path)
    assert "暂不能判断" in html and "暂不能判断" in md
    assert "没有筛选出足够重要的新变化" not in html


@pytest.fixture
def mail_env(monkeypatch):
    for name, value in dict(SMTP_USERNAME="sender@example.com", SMTP_PASSWORD="test-only",
                            MAIL_TO_QQ="123@qq.com", MAIL_TO_GMAIL="gmail@example.com").items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mail.time, "sleep", lambda _: None)


def test_qq_delivery_retried_without_using_gmail_recipient(tmp_path, report, monkeypatch, mail_env):
    store = Store(tmp_path / "db")
    calls, checkpoints = [], []
    class SMTP:
        def send_message(self, message, **kwargs):
            recipient = kwargs["to_addrs"][0]
            calls.append(recipient)
            assert store.status(report.date, recipient) == "sending"
            if len(calls) <= 3:
                raise smtplib.SMTPDataError(451, b"temporary")
            return {}
        def close(self):
            pass
    monkeypatch.setattr(mail, "connect", lambda _: SMTP())
    with pytest.raises(RuntimeError):
        mail.deliver(report, "<p>test</p>", "test", store, lambda: checkpoints.append(1))
    assert calls.count("123@qq.com") == 3
    assert calls.count("gmail@example.com") == 0
    assert store.status(report.date, "123@qq.com") == "failed"
    class Working(SMTP):
        def send_message(self, message, **kwargs):
            calls.append(kwargs["to_addrs"][0])
            return {}
    monkeypatch.setattr(mail, "connect", lambda _: Working())
    mail.deliver(report, "html", "md", store, lambda: None)
    assert calls.count("123@qq.com") == 4
    assert calls.count("gmail@example.com") == 0
    assert store.status(report.date, "123@qq.com") == "sent"
    mail.deliver(report, "html", "md", store, lambda: None)
    assert calls.count("123@qq.com") == 4
    assert len(checkpoints) >= 4
    store.close()


def test_uncertain_send_needs_explicit_recovery(tmp_path, report, monkeypatch, mail_env):
    store = Store(tmp_path / "db")
    calls = []
    class SMTP:
        def send_message(self, *args, **kwargs):
            calls.append(1)
            raise smtplib.SMTPServerDisconnected("connection lost after DATA")
        def close(self):
            pass
    monkeypatch.setattr(mail, "connect", lambda _: SMTP())
    for _ in range(2):
        with pytest.raises(RuntimeError):
            mail.deliver(report, "html", "md", store, lambda: None)
    assert len(calls) == 1  # QQ only, no blind retry on second run
    assert store.status(report.date, "123@qq.com") == "uncertain"
    store.close()


def test_checkpoint_failure_prevents_network_send(tmp_path, report, monkeypatch, mail_env):
    store = Store(tmp_path / "db")
    class SMTP:
        def send_message(self, *a, **k):
            pytest.fail("must not send before persistence")
        def close(self):
            pass
    monkeypatch.setattr(mail, "connect", lambda _: SMTP())
    def broken():
        raise RuntimeError("cannot push")
    with pytest.raises(RuntimeError):
        mail.deliver(report, "html", "md", store, broken)
    store.close()


def test_real_git_state_round_trip(tmp_path, report):
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare")
    root = tmp_path / "code"
    root.mkdir()
    git(root, "init")
    git(root, "remote", "add", "origin", str(remote))
    first, second = tmp_path / "first", tmp_path / "second"
    restore(root, first)
    store = Store(first / "history.sqlite")
    store.save_report(report)
    store.close()
    render(report, first / "archive")
    push(first)
    restore(root, second)
    db = Store(second / "history.sqlite")
    assert db.report(report.date) == report
    db.close()
    assert (second / "archive" / f"{report.date}.md").exists()


def test_feed_window_excludes_old_and_future(monkeypatch, report):
    def entry(title, when):
        return f'<item><title>{title}</title><link>https://example.com/{title}</link><pubDate>{when}</pubDate><description>{"evidence " * 20}</description></item>'
    feed = ('<rss version="2.0"><channel><title>test</title>' +
            entry("inside", "Sun, 25 Oct 2026 12:00:00 GMT") +
            entry("old", "Sat, 24 Oct 2026 12:00:00 GMT") +
            entry("future", "Mon, 26 Oct 2026 01:00:00 GMT") + '</channel></rss>')
    monkeypatch.setattr(Fetcher, "get", lambda self, url: httpx.Response(200, text=feed))
    config = Settings(sources=[dict(name="test", url="https://example.com/rss", categories=["算法"])], fetch_article_body=False)
    articles, warnings, healthy = collect(config, report.start, report.end, [])
    assert healthy and [a.title for a in articles] == ["inside"]


def test_preview_does_not_write_production_state(tmp_path, monkeypatch):
    from argparse import Namespace
    monkeypatch.setattr(cli, "collect", lambda *a: ([], [], True))
    args = Namespace(date="2026-10-26", demo=False, send=False, persist_git=False,
                     retry_uncertain=False, state=tmp_path / "state", output=tmp_path / "preview",
                     sources=Path("config/sources.json"))
    cli.run(args)
    assert not args.state.exists()
    assert (args.output / "archive" / "2026-10-26.md").exists()


def test_degraded_sources_never_become_successful_no_news(tmp_path, monkeypatch):
    from argparse import Namespace
    monkeypatch.setattr(cli, "collect", lambda *a: ([], ["failed"], False))
    args = Namespace(date="2026-10-26", demo=False, send=False, persist_git=False,
                     retry_uncertain=False, state=tmp_path / "state", output=tmp_path / "preview",
                     sources=Path("config/sources.json"))
    with pytest.raises(RuntimeError):
        cli.run(args)
    text = (args.output / "archive" / "2026-10-26.md").read_text("utf-8")
    assert "信息获取不完整" in text and "暂不能判断" in text


def test_workflow_schedule_and_secret_free_defaults():
    import yaml
    # BaseLoader keeps YAML 1.1's 'on' from being coerced to a boolean.
    workflow = yaml.load(Path(".github/workflows/daily.yml").read_text("utf-8"), Loader=yaml.BaseLoader)
    assert workflow["on"]["schedule"][0]["cron"] == "0 0 * * *"
    assert workflow["on"]["workflow_dispatch"]["inputs"]["mode"]["default"] == "verify"
    assert workflow["concurrency"]["cancel-in-progress"] == "false"
    job = workflow["jobs"]["briefing"]
    assert "vars.DAILY_SEND_ENABLED == 'true'" in job["if"]
    assert "github.event_name != 'schedule'" in job["if"]
    env = next(s["env"] for s in job["steps"] if s.get("name") == "Build and optionally send")
    assert "MAIL_TO_GMAIL" not in env


def test_only_qq_is_required_and_gmail_is_never_selected(monkeypatch):
    monkeypatch.setenv("MAIL_TO_QQ", "qq@example.com")
    with pytest.raises(ValueError):
        mail.recipients()
    monkeypatch.setenv("MAIL_TO_QQ", "123@qq.com")
    monkeypatch.setenv("MAIL_TO_GMAIL", "unwanted@gmail.com")
    assert mail.recipients() == ["123@qq.com"]
    monkeypatch.delenv("MAIL_TO_GMAIL")
    assert mail.recipients() == ["123@qq.com"]
