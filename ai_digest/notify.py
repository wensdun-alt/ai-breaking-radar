"""Feishu (Lark) custom bot interactive card delivery with idempotent state tracking."""
import base64
import hashlib
import hmac
import logging
import os
import time

from datetime import datetime, timezone

import httpx

from .models import AccountDraft, Article, BreakingAlert, Report, TZ

log = logging.getLogger(__name__)
FEISHU_CHANNEL_KEY = "feishu:webhook"
PLATFORM_LABELS = {
    "x": "X / Twitter",
    "xiaohongshu": "小红书",
    "douyin": "抖音 / 视频号",
    "wechat": "微信公众号",
    "jike": "即刻 / 微博 / 知乎",
}


def feishu_settings() -> tuple[str, str] | None:
    url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    if not url:
        return None
    if not url.startswith("https://"):
        raise ValueError("FEISHU_WEBHOOK_URL必须使用HTTPS")
    secret = os.getenv("FEISHU_WEBHOOK_SECRET", "").strip()
    return url, secret


def sign_payload(secret: str, timestamp: int) -> dict[str, str]:
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return {
        "timestamp": str(timestamp),
        "sign": base64.b64encode(digest).decode("utf-8"),
    }


def _draft_markdown(draft: AccountDraft, report: Report) -> str:
    platform_label = PLATFORM_LABELS.get(draft.platform, draft.platform)
    lines = [f"**【{platform_label}】{draft.account_name}**"]
    if draft.style_ids:
        lines.append(f"套用话术：`{', '.join(draft.style_ids)}`")
    lines.append("**备选标题：** " + " / ".join(draft.titles))
    lines.append(f"**开头钩子：** {draft.hook}")
    lines.append("")
    lines.append(draft.body)
    if draft.hashtags:
        lines.append("")
        lines.append(" ".join(f"#{tag.lstrip('#')}" for tag in draft.hashtags))
    if draft.cta:
        lines.append(f"**互动结尾：** {draft.cta}")
    links = []
    for aid in draft.source_article_ids:
        article = report.articles.get(aid)
        if article:
            links.append(f"[{article.source}]({article.url})")
    if links:
        lines.append("**事实核验来源：** " + " · ".join(links))
    return "\n".join(lines)


def build_cards(report: Report) -> list[dict]:
    """Build one or more Feishu interactive cards keeping each payload well under size limits."""
    degraded = any(w.startswith("信息获取不完整") for w in report.warnings)
    template_color = "orange" if degraded else "blue"
    prefix = "[演示样例] " if report.demo else ""
    overview_elements: list[dict] = [
        {"tag": "markdown", "content": (
            f"**统计窗口：** {report.start.astimezone(TZ):%Y-%m-%d %H:%M} — "
            f"{report.end.astimezone(TZ):%Y-%m-%d %H:%M} 北京时间"
        )},
        {"tag": "markdown", "content": f"**今日核心观察**\n{report.observation}"},
    ]
    if report.warnings:
        overview_elements.append({
            "tag": "markdown",
            "content": "**运行提示**\n" + "\n".join(f"- {w}" for w in report.warnings),
        })
    if report.items:
        bullet_lines = []
        for idx, item in enumerate(report.items, 1):
            a = report.articles[item.article_id]
            heat_tag = f" 🔥{a.heat}" if a.heat else ""
            bullet_lines.append(
                f"{idx}. **[{item.category}] [{a.title}]({a.url})**（{a.source}{heat_tag}）\n"
                f"   - 事实：{item.fact}\n"
                f"   - 分析：{item.analysis}"
            )
        overview_elements.append({"tag": "hr"})
        overview_elements.append({"tag": "markdown", "content": "**今日核验事实底座**\n" + "\n".join(bullet_lines)})
    overview_elements.append({"tag": "hr"})
    overview_elements.append({"tag": "markdown", "content": f"**今日商业启示（假设）**\n{report.business}"})

    cards = [{
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"{prefix}AI前沿情报日报 | {report.date}"},
            "template": template_color,
        },
        "elements": overview_elements,
    }]

    if report.drafts:
        chunk_elements: list[dict] = []
        chunk_len = 0
        part = 1
        for draft in report.drafts:
            block = _draft_markdown(draft, report)
            if chunk_elements and chunk_len + len(block) > 10000:
                cards.append({
                    "config": {"wide_screen_mode": True},
                    "header": {
                        "title": {"tag": "plain_text", "content": f"{prefix}多平台爆款成稿 ({part}) | {report.date}"},
                        "template": "turquoise",
                    },
                    "elements": chunk_elements,
                })
                chunk_elements = []
                chunk_len = 0
                part += 1
            if chunk_elements:
                chunk_elements.append({"tag": "hr"})
            chunk_elements.append({"tag": "markdown", "content": block})
            chunk_len += len(block)
        if chunk_elements:
            suffix = f" ({part})" if part > 1 else ""
            cards.append({
                "config": {"wide_screen_mode": True},
                "header": {
                    "title": {"tag": "plain_text", "content": f"{prefix}多平台爆款成稿{suffix} | {report.date}"},
                    "template": "turquoise",
                },
                "elements": chunk_elements,
            })
    return cards


def post_card(url: str, secret: str, card: dict, client: httpx.Client | None = None) -> None:
    payload: dict = {"msg_type": "interactive", "card": card}
    if secret:
        payload.update(sign_payload(secret, int(time.time())))
    owns_client = client is None
    http = client or httpx.Client(timeout=30)
    try:
        response = http.post(url, json=payload)
        response.raise_for_status()
        body = response.json()
        code = body.get("code", body.get("StatusCode", 0))
        if code != 0:
            raise ValueError(f"飞书机器人返回错误码 {code}")
    finally:
        if owns_client:
            http.close()


def send_test_card(client: httpx.Client | None = None) -> None:
    config = feishu_settings()
    if config is None:
        raise ValueError("未配置 FEISHU_WEBHOOK_URL")
    url, secret = config
    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "AI前沿情报智能体 · 飞书连通性测试"},
            "template": "green",
        },
        "elements": [{
            "tag": "markdown",
            "content": "飞书自定义机器人配置正常。正式发送时，系统将每天早上自动推送核验后的AI事实底座与五平台爆款成稿。",
        }],
    }
    post_card(url, secret, card, client=client)


def deliver_feishu(report: Report, store, checkpoint, retry_uncertain: bool = False,
                   client: httpx.Client | None = None) -> bool:
    """Deliver report and multi-account drafts to Feishu with the same idempotent state machine."""
    config = feishu_settings()
    if config is None:
        return False
    url, secret = config
    previous = store.status(report.date, FEISHU_CHANNEL_KEY)
    if previous == "sent":
        log.info("feishu status=already_sent")
        return True
    if previous in {"sending", "uncertain"} and not retry_uncertain:
        log.error("feishu status=uncertain manual_check_required=true")
        raise RuntimeError("飞书推送状态不确定，请检查飞书群消息后按需手动补发")

    cards = build_cards(report)
    for attempt in range(3):
        store.delivery(report.date, FEISHU_CHANNEL_KEY, "sending")
        checkpoint()
        try:
            for idx, card in enumerate(cards):
                post_card(url, secret, card, client=client)
                if idx < len(cards) - 1:
                    time.sleep(0.5)
        except (ValueError, httpx.HTTPStatusError) as exc:
            store.delivery(report.date, FEISHU_CHANNEL_KEY, "failed")
            checkpoint()
            log.warning("feishu attempt=%d error=%s", attempt + 1, type(exc).__name__)
            if attempt == 2:
                raise RuntimeError("飞书推送连续失败，请检查Webhook配置") from None
            time.sleep(2 ** (attempt + 1))
            continue
        except httpx.TransportError as exc:
            store.delivery(report.date, FEISHU_CHANNEL_KEY, "uncertain")
            checkpoint()
            log.warning("feishu attempt=%d uncertain error=%s", attempt + 1, type(exc).__name__)
            raise RuntimeError("飞书推送网络中断，状态不确定，请先核对飞书群") from None
        store.delivery(report.date, FEISHU_CHANNEL_KEY, "sent")
        checkpoint()
        log.info("feishu status=accepted cards=%d", len(cards))
        return True
    return False


def build_breaking_card(alert: BreakingAlert, article: Article) -> dict:
    """Build a high-impact Feishu interactive card for a single breaking AI alert."""
    is_nuclear = alert.shock_score >= 5
    level_badge = "🚨 核弹级 AI 快讯 (5/5)" if is_nuclear else "🔥 重磅 AI 快讯 (4/5)"
    header_color = "red" if is_nuclear else "orange"
    heat_note = f" · 🔥热度 {article.heat}" if article.heat else ""
    pub_str = article.published_at.astimezone(TZ).strftime("%m-%d %H:%M")
    update_note = f"\n**⚡ 实质新进展：** {alert.new_development}" if alert.is_update else ""
    style_note = f"\n参考爆款话术：`{', '.join(alert.style_ids)}`" if alert.style_ids else ""

    elements = [
        {"tag": "markdown", "content": (
            f"**{alert.headline}**\n"
            f"方向：`{alert.category}` · 来源：**{article.source}** · 发布：{pub_str} 北京时间{heat_note}"
        )},
        {"tag": "markdown", "content": (
            f"**核验事实**\n{alert.fact}{update_note}\n\n"
            f"**为什么炸裂**\n{alert.why_shocking}\n\n"
            f"[👉 点击直达原文核验（{article.title}）]({article.url})"
        )},
        {"tag": "hr"},
        {"tag": "markdown", "content": (
            f"**📕 小红书整理参考**\n"
            f"- **封面大字备选：** {' ｜ '.join(alert.xhs_titles)}\n"
            f"- **切入角度与钩子：** {alert.xhs_angle}\n\n"
            f"**𝕏 推文切入参考**\n"
            f"- **强钩子开头：** {alert.x_hook}{style_note}"
        )},
    ]
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"{level_badge} | {alert.category}"},
            "template": header_color,
        },
        "elements": elements,
    }


def deliver_breaking_feishu(
    alerts: list[BreakingAlert],
    articles_by_id: dict[str, Article],
    store,
    checkpoint,
    retry_uncertain: bool = False,
    client: httpx.Client | None = None,
) -> int:
    """Immediately push each breaking AI alert to Feishu with per-alert idempotency."""
    if not alerts:
        return 0
    config = feishu_settings()
    if config is None:
        raise ValueError("未配置 FEISHU_WEBHOOK_URL，无法推送实时快讯")
    url, secret = config
    sent_count = 0
    failed = 0
    for alert in alerts:
        previous = store.breaking_status(alert.article_id)
        if previous == "sent":
            log.info("breaking_feishu article_id=%s status=already_sent", alert.article_id[:12])
            continue
        if previous in {"sending", "uncertain"} and not retry_uncertain:
            log.error("breaking_feishu article_id=%s status=uncertain", alert.article_id[:12])
            failed += 1
            continue
        article = articles_by_id[alert.article_id]
        card = build_breaking_card(alert, article)
        for attempt in range(3):
            now = datetime.now(timezone.utc)
            store.save_breaking(alert, "sending", now)
            checkpoint()
            try:
                post_card(url, secret, card, client=client)
            except (ValueError, httpx.HTTPStatusError) as exc:
                store.save_breaking(alert, "failed", datetime.now(timezone.utc))
                checkpoint()
                log.warning("breaking_feishu attempt=%d error=%s", attempt + 1, type(exc).__name__)
                if attempt == 2:
                    failed += 1
                else:
                    time.sleep(2 ** (attempt + 1))
                continue
            except httpx.TransportError as exc:
                store.save_breaking(alert, "uncertain", datetime.now(timezone.utc))
                checkpoint()
                log.warning("breaking_feishu attempt=%d uncertain error=%s", attempt + 1, type(exc).__name__)
                failed += 1
                break
            store.save_breaking(alert, "sent", datetime.now(timezone.utc))
            checkpoint()
            sent_count += 1
            log.info("breaking_feishu article_id=%s shock=%d status=sent", alert.article_id[:12], alert.shock_score)
            time.sleep(0.4)
            break
    if failed:
        raise RuntimeError(f"{failed}条实时快讯飞书推送失败或状态不确定，请检查日志及飞书群")
    return sent_count
