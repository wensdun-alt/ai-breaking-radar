import gzip
import json
from datetime import datetime, timezone

import httpx
import pytest

from ai_digest.analyze import analyze
from ai_digest.demo import demo_report
from ai_digest.models import window
from ai_digest.network import Fetcher


def test_compressed_response_is_decoded_once(monkeypatch):
    def handle(request):
        return httpx.Response(200, content=gzip.compress(b"<rss>decoded</rss>"),
                              headers={"content-encoding": "gzip"})
    fetch = Fetcher("TestAgent", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(fetch, "public", lambda _: None)
    assert fetch.raw("https://example.com/feed").text == "<rss>decoded</rss>"
    fetch.close()


def test_robots_denial_prevents_feed_request(monkeypatch):
    requested = []
    def handle(request):
        requested.append(request.url.path)
        return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
    fetch = Fetcher("TestAgent", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(fetch, "public", lambda _: None)
    with pytest.raises(ValueError):
        fetch.get("https://example.com/feed")
    assert requested == ["/robots.txt"]
    fetch.close()


def test_llm_repair_uses_at_most_three_requests(monkeypatch):
    from ai_digest import analyze as module
    report = demo_report(*window(datetime(2026, 10, 26, 1, tzinfo=timezone.utc)))
    calls = []
    result = dict(items=[report.items[0].model_dump()], observation=report.observation, business=report.business)
    def handle(request):
        calls.append(json.loads(request.content))
        content = "invalid json" if len(calls) < 3 else json.dumps(result, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}],
                                        "usage": {"prompt_tokens": 20, "completion_tokens": 10}})
    real_client = httpx.Client
    monkeypatch.setenv("LLM_API_KEY", "test-only-fake-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setattr(module.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    output = analyze(list(report.articles.values()), [])
    assert len(output.items) == 1 and len(calls) == 3
    assert calls[0]["max_tokens"] == 6500
    assert calls[0]["thinking"] == {"type": "disabled"}
    assert calls[0]["response_format"] == {"type": "json_object"}


def test_auth_failure_is_not_retried(monkeypatch):
    from ai_digest import analyze as module
    report = demo_report(*window(datetime(2026, 10, 26, 1, tzinfo=timezone.utc)))
    calls = []
    def handle(request):
        calls.append(1)
        return httpx.Response(401)
    real_client = httpx.Client
    monkeypatch.setenv("LLM_API_KEY", "test-only-fake-key")
    monkeypatch.setattr(module.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))
    with pytest.raises(PermissionError):
        analyze(list(report.articles.values()), [])
    assert len(calls) == 1
