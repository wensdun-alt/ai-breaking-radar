import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from ai_digest.breaking import validate_breaking
from ai_digest.collect import collect
from ai_digest.config import Settings
from ai_digest.demo import demo_report
from ai_digest.models import BreakingAlert, window
from ai_digest.network import Fetcher
from ai_digest.notify import (
    FEISHU_CHANNEL_KEY,
    build_breaking_card,
    build_cards,
    deliver_breaking_feishu,
    deliver_feishu,
    sign_payload,
)
from ai_digest.render import render
from ai_digest.store import Store
from ai_digest.studio import AccountConfig, demo_drafts, validate_drafts
from ai_digest.style import StyleBank, ingest_samples, select_styles, split_samples


@pytest.fixture
def sample_report():
    start, end = window(datetime(2026, 10, 26, 1, tzinfo=timezone.utc))
    return demo_report(start, end)


def test_fakeip_flag_only_allows_rfc2544_and_blocks_private(monkeypatch):
    monkeypatch.delenv("ALLOW_PROXY_FAKEIP", raising=False)
    assert Fetcher._allowed_ip("198.18.0.157") is False
    monkeypatch.setenv("ALLOW_PROXY_FAKEIP", "true")
    assert Fetcher._allowed_ip("198.18.0.157") is True
    assert Fetcher._allowed_ip("127.0.0.1") is False
    assert Fetcher._allowed_ip("169.254.169.254") is False
    assert Fetcher._allowed_ip("192.168.1.1") is False


def test_default_configs_validate():
    settings = Settings.read(Path("config/sources.json"))
    assert len([s for s in settings.sources if s.enabled]) >= 15
    bank = StyleBank.read(Path("config/style_bank.json"))
    assert len(bank.patterns) >= 8
    accounts = AccountConfig.read(Path("config/accounts.json"))
    assert {a.platform for a in accounts.accounts} == {"x", "xiaohongshu", "douyin", "wechat", "jike"}
    assert {a.platform for a in accounts.active()} == {"x", "xiaohongshu"}


def test_collect_supports_hn_hf_papers_and_github(monkeypatch, sample_report):
    responses = {
        "hn": json.dumps({
            "hits": [
                {
                    "objectID": "101",
                    "title": "Open-weight reasoning model cuts inference cost by half",
                    "url": "https://example.com/hn-ai-model",
                    "points": 180,
                    "num_comments": 95,
                    "created_at": "2026-10-25T10:00:00Z",
                    "story_text": "Detailed benchmark and deployment notes for open weights release.",
                },
                {
                    "objectID": "102",
                    "title": "Low score post should be skipped",
                    "url": "https://example.com/low",
                    "points": 10,
                    "created_at": "2026-10-25T11:00:00Z",
                },
            ]
        }),
        "hf": json.dumps([
            {
                "publishedAt": "2026-10-25T12:00:00Z",
                "paper": {
                    "id": "2610.12345",
                    "title": "Efficient Long-Context Attention Without Quality Drop",
                    "summary": "We introduce a sparse memory attention architecture that preserves long-context retrieval across 1M tokens while cutting KV cache memory.",
                    "upvotes": 42,
                },
            }
        ]),
        "gh": json.dumps({
            "items": [
                {
                    "full_name": "acme/open-agent-studio",
                    "description": "Production multi-agent workflow orchestrator with strict fact verification and low-cost routing.",
                    "html_url": "https://github.com/acme/open-agent-studio",
                    "stargazers_count": 640,
                    "language": "Python",
                    "topics": ["ai", "llm", "agent"],
                    "created_at": "2026-10-20T08:00:00Z",
                    "pushed_at": "2026-10-25T15:00:00Z",
                }
            ]
        }),
    }

    def fake_get(self, url):
        if "hn.algolia.com" in url:
            return httpx.Response(200, text=responses["hn"])
        if "huggingface.co/api/daily_papers" in url:
            return httpx.Response(200, text=responses["hf"])
        if "api.github.com" in url:
            assert "__SINCE_7D__" not in url
            return httpx.Response(200, text=responses["gh"])
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(Fetcher, "get", fake_get)
    cfg = Settings(
        sources=[
            dict(name="HN AI", url="https://hn.algolia.com/api/v1/search_by_date?query=AI", kind="hn", tier=2, categories=["算法"], min_score=60),
            dict(name="HF Papers", url="https://huggingface.co/api/daily_papers", kind="hf_papers", tier=1, categories=["算法"], min_score=10),
            dict(name="GH AI", url="https://api.github.com/search/repositories?q=created:%3E=__SINCE_7D__", kind="github", tier=2, categories=["应用"], min_score=80),
        ],
        fetch_article_body=False,
    )
    articles, warnings, healthy = collect(cfg, sample_report.start, sample_report.end, [])
    assert healthy and not warnings
    assert len(articles) == 3
    by_kind = {a.evidence_kind: a for a in articles}
    assert by_kind["hn"].heat == 180
    assert by_kind["hf_papers"].heat == 42
    assert by_kind["github"].heat == 640


def test_style_split_select_and_ingest(tmp_path, monkeypatch):
    raw = "# comment\n---\nEveryone is missing the biggest shift in open-source AI today.\n---\nshort\n---\nHere are 3 crazy AI tools released in the last 24 hours 🧵"
    samples = split_samples(raw)
    assert len(samples) == 2

    bank_path = tmp_path / "style_bank.json"
    bank = StyleBank.read(Path("config/style_bank.json"))
    bank.write(bank_path)
    inbox_path = tmp_path / "viral.md"
    inbox_path.write_text(raw, encoding="utf-8")

    picked = select_styles(bank, ["算法", "应用"], "xiaohongshu", day="2026-10-26", limit=3)
    assert len(picked) == 3

    monkeypatch.setenv("LLM_API_KEY", "test-key")
    llm_body = {
        "choices": [{
            "finish_reason": "stop",
            "message": {
                "content": json.dumps({
                    "patterns": [{
                        "id": "custom-thread-shock",
                        "name": "推特串推震撼拆解型",
                        "categories": ["算法", "应用"],
                        "platforms": ["x", "xiaohongshu"],
                        "hook_formula": "过去24小时刚放出的[N]个开源更新，90%的人还没注意到：",
                        "structure": ["强信息差钩子", "3条编号拆解", "一句落地结论"],
                        "tone_rules": ["每条不超过两行", "保留数据来源归因"],
                        "example": "过去24小时刚放出的3个AI更新，直接把本地推理门槛打低了一半。",
                    }]
                })
            },
        }]
    }
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=llm_body))
    with httpx.Client(transport=transport) as client:
        added = ingest_samples(inbox_path, bank_path, client=client)
        assert added == 1
        # Second run deduplicates by id/name
        added_again = ingest_samples(inbox_path, bank_path, client=client)
        assert added_again == 0
    updated = StyleBank.read(bank_path)
    assert any(p.id == "custom-thread-shock" and p.source_origin == "user_ingested" for p in updated.patterns)


def test_studio_validation_blocks_fabricated_urls_and_renders_split_files(tmp_path, sample_report):
    accounts = AccountConfig.read(Path("config/accounts.json"))
    bank = StyleBank.read(Path("config/style_bank.json"))
    drafts = demo_drafts(sample_report, accounts, bank)
    assert len(drafts) == len(accounts.active())

    # Valid batch passes
    validated = validate_drafts({"drafts": [d.model_dump() for d in drafts]}, sample_report, accounts.active(), bank)
    assert len(validated) == len(accounts.active())

    # Fabricated URL in body is rejected
    bad = [d.model_dump() for d in drafts]
    bad[0]["body"] += " 详情见 https://fabricated-phishing.example.org/fake"
    with pytest.raises(ValueError, match="未经授权的外部链接"):
        validate_drafts({"drafts": bad}, sample_report, accounts.active(), bank)

    # Render produces combined HTML/MD plus per-account MD files
    sample_report.drafts = validated
    html, md = render(sample_report, tmp_path)
    assert "多平台爆款成稿包" in html and "多平台爆款成稿包" in md
    for draft in validated:
        account_file = tmp_path / sample_report.date / f"{draft.account_id}.md"
        assert account_file.exists()


def test_feishu_signing_cards_and_idempotent_delivery(tmp_path, sample_report, monkeypatch):
    accounts = AccountConfig.read(Path("config/accounts.json"))
    bank = StyleBank.read(Path("config/style_bank.json"))
    sample_report.drafts = demo_drafts(sample_report, accounts, bank)

    sig = sign_payload("demo-secret", 1700000000)
    assert sig["timestamp"] == "1700000000" and len(sig["sign"]) > 20

    cards = build_cards(sample_report)
    assert len(cards) >= 2
    assert "AI前沿情报日报" in cards[0]["header"]["title"]["content"]
    assert "多平台爆款成稿" in cards[1]["header"]["title"]["content"]

    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://open.feishu.cn/open-apis/bot/v2/hook/test-only")
    monkeypatch.setenv("FEISHU_WEBHOOK_SECRET", "demo-secret")
    store = Store(tmp_path / "history.sqlite")
    sent_payloads = []

    def handler(req):
        sent_payloads.append(json.loads(req.content))
        return httpx.Response(200, json={"code": 0, "msg": "ok"})

    checkpoints = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert deliver_feishu(sample_report, store, lambda: checkpoints.append(1), client=client) is True
        assert store.status(sample_report.date, FEISHU_CHANNEL_KEY) == "sent"
        first_count = len(sent_payloads)
        assert first_count == len(cards)
        assert "sign" in sent_payloads[0]
        # Second call is skipped idempotently
        assert deliver_feishu(sample_report, store, lambda: checkpoints.append(1), client=client) is True
        assert len(sent_payloads) == first_count
    assert len(checkpoints) >= 2
    store.close()


def test_breaking_radar_validation_feishu_cards_and_workflow(tmp_path, sample_report, monkeypatch):
    import yaml

    articles = list(sample_report.articles.values())
    first = articles[0]
    bank = StyleBank.read(Path("config/style_bank.json"))
    alert_dict = {
        "article_id": first.id,
        "category": "算力",
        "shock_score": 5,
        "event_key": "demo-chip-bombshell",
        "headline": "示例芯片公司抛出推理加速卡核弹级测试公告",
        "fact": "据该公司公告，本次发布面向演示场景的推理加速卡，并披露了目标工作负载与测试环境说明。",
        "why_shocking": "如果真实落地，意味着边缘与数据中心推理门槛将同步下探，直接改写算力部署格局。",
        "evidence_quote": first.evidence[:35],
        "xhs_titles": ["刚醒！算力圈投下重磅炸弹", "推理成本要被打穿了？"],
        "xhs_angle": "用“算力成本决定AI普及速度”做钩子，3点拆清官方披露的关键变化，最后提醒以真实评测为准。",
        "x_hook": "所有人都在看模型跑分，但今天真正改写游戏规则的是底层推理加速卡的新动作。",
        "style_ids": ["x-hook-contrast-01"],
        "is_update": False,
        "new_development": "",
    }
    alerts = validate_breaking({"alerts": [alert_dict]}, articles, [], bank=bank, min_score=4)
    assert len(alerts) == 1 and alerts[0].shock_score == 5

    # Rejects fabricated quote, duplicate historical event, and fabricated URL
    bad_quote = dict(alert_dict, evidence_quote="fabricated non-existent quote from nowhere")
    with pytest.raises(ValueError, match="evidence_quote"):
        validate_breaking({"alerts": [bad_quote]}, articles, [], bank=bank)
    with pytest.raises(ValueError, match="历史已推送事件"):
        validate_breaking({"alerts": [alert_dict]}, articles, [{"event_key": "demo-chip-bombshell"}], bank=bank)
    bad_url = dict(alert_dict, x_hook=alert_dict["x_hook"] + " https://evil.example.org/phish")
    with pytest.raises(ValueError, match="未经授权的外部链接"):
        validate_breaking({"alerts": [bad_url]}, articles, [], bank=bank)

    # Nuclear alert produces red Feishu card & idempotent delivery
    card = build_breaking_card(alerts[0], first)
    assert card["header"]["template"] == "red"
    assert "核弹级" in card["header"]["title"]["content"]

    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://open.feishu.cn/open-apis/bot/v2/hook/test-only")
    monkeypatch.setenv("FEISHU_WEBHOOK_SECRET", "demo-secret")
    store = Store(tmp_path / "radar.sqlite")
    now = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    store.mark_seen([first], now)
    assert any(h["id"] == first.id for h in store.seen_history(now))
    pushed = []
    with httpx.Client(transport=httpx.MockTransport(lambda req: (pushed.append(1), httpx.Response(200, json={"code": 0}))[1])) as client:
        assert deliver_breaking_feishu(alerts, {first.id: first}, store, lambda: None, client=client) == 1
        assert store.breaking_status(first.id) == "sent"
        assert deliver_breaking_feishu(alerts, {first.id: first}, store, lambda: None, client=client) == 0
    assert len(pushed) == 1
    assert any(e["event_key"] == "demo-chip-bombshell" for e in store.recent_breaking_events(now))
    store.close()

    # Check breaking.yml safety defaults and shared concurrency lock
    wf = yaml.load(Path(".github/workflows/breaking.yml").read_text("utf-8"), Loader=yaml.BaseLoader)
    assert wf["concurrency"]["group"] == "ai-digest-production"
    assert "vars.BREAKING_RADAR_ENABLED == 'true'" in wf["jobs"]["radar"]["if"]
