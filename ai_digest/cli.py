import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

from .analyze import analyze
from .breaking import detect_breaking
from .collect import collect
from .config import Settings
from .demo import demo_report
from .mail import connect, deliver, recipients, settings as mail_settings
from .models import Report, TZ, window
from .notify import deliver_breaking_feishu, deliver_feishu, feishu_settings, send_test_card
from .render import render, safe_markdown
from .state import push, restore
from .store import Store
from .studio import AccountConfig, demo_drafts, generate_drafts
from .style import StyleBank, ingest_samples

log = logging.getLogger("ai_digest")


def alert(kind):
    # GitHub's own workflow failure notification is the default independent channel.
    url = os.getenv("ALERT_WEBHOOK_URL", "")
    if not url:
        return
    if not url.startswith("https://"):
        log.error("alert status=invalid_url")
        return
    try:
        response = httpx.post(url, json={"text": f"AI日报运行失败：{kind}，请检查GitHub Actions日志。"}, timeout=15)
        response.raise_for_status()
        log.info("alert status=accepted")
    except Exception:
        log.error("alert status=failed")


def _load_studio_configs(args):
    if getattr(args, "no_studio", False):
        return None, None
    accounts_path = getattr(args, "accounts", Path("config/accounts.json"))
    styles_path = getattr(args, "styles", Path("config/style_bank.json"))
    if not (accounts_path.exists() and styles_path.exists()):
        return None, None
    return AccountConfig.read(accounts_path), StyleBank.read(styles_path)


def _write_breaking_archive(alerts, articles_by_id, target: Path, now: datetime) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    stamp = now.astimezone(TZ).strftime("%Y-%m-%d_%H%M")
    md_path = target / f"{stamp}.md"
    json_path = target / f"{stamp}.json"
    lines = [f"# 🚨 AI 实时炸裂情报雷达 | {now.astimezone(TZ):%Y-%m-%d %H:%M} 北京时间", ""]
    for idx, item in enumerate(alerts, 1):
        a = articles_by_id[item.article_id]
        level = "🚨 核弹级 (5/5)" if item.shock_score >= 5 else "🔥 重磅级 (4/5)"
        lines += [
            f"## {idx}. [{level}] {safe_markdown(item.headline)}",
            "",
            f"- 方向：{item.category} · 来源：{safe_markdown(a.source)} · 发布：{a.published_at.astimezone(TZ):%Y-%m-%d %H:%M} 北京时间",
            f"- **核验事实：** {safe_markdown(item.fact)}",
            f"- **为什么炸裂：** {safe_markdown(item.why_shocking)}",
            f"- **原文链接：** [{safe_markdown(a.title)}](<{a.url}>)",
            "",
            "### 📕 小红书整理参考",
            "- **封面备选：** " + " ｜ ".join(safe_markdown(t) for t in item.xhs_titles),
            f"- **切入钩子：** {safe_markdown(item.xhs_angle)}",
            "",
            "### 𝕏 推文切入参考",
            f"- **强钩子开头：** {safe_markdown(item.x_hook)}",
            "",
            "---",
            "",
        ]
    md_path.write_text("\n".join(lines), encoding="utf-8")
    json_path.write_text(
        json.dumps([a.model_dump() for a in alerts], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return md_path


def watch_once(args) -> int:
    """Poll all configured sources once; immediately push Feishu cards if breaking AI news appears."""
    now = datetime.now(timezone.utc)
    lookback = max(1, int(getattr(args, "lookback_hours", 24)))
    min_score = int(getattr(args, "min_score", 4))
    start = now - timedelta(hours=lookback)
    end = now + timedelta(minutes=5)
    if args.send:
        if feishu_settings() is None:
            raise ValueError("实时雷达发送模式必须配置 FEISHU_WEBHOOK_URL")
        state_path = args.state
    else:
        if args.persist_git:
            raise ValueError("预览模式不能持久化生产状态")
        state_path = args.output / "radar"
    state_path.mkdir(parents=True, exist_ok=True)
    store = Store(state_path / "history.sqlite")
    try:
        if not args.send and (args.state / "history.sqlite").exists():
            production = Store(args.state / "history.sqlite")
            try:
                seen_history = production.seen_history(now)
                history_events = production.recent_breaking_events(now) + production.history(now)
            finally:
                production.close()
        else:
            seen_history = store.seen_history(now)
            history_events = store.recent_breaking_events(now) + store.history(now)
        candidates, warnings, healthy = collect(Settings.read(args.sources), start, end, seen_history)
        if not candidates:
            log.info("watch new_candidates=0 healthy=%s status=quiet", healthy)
            return 0
        styles_path = getattr(args, "styles", Path("config/style_bank.json"))
        bank = StyleBank.read(styles_path) if styles_path.exists() else None
        alerts = detect_breaking(candidates, history_events, bank=bank, min_score=min_score)
        store.mark_seen(candidates, now)

        def checkpoint():
            if args.persist_git:
                push(state_path)

        articles_by_id = {a.id: a for a in candidates}
        if alerts:
            saved_md = _write_breaking_archive(alerts, articles_by_id, state_path / "archive" / "breaking", now)
            log.info("watch breaking_found=%d saved=%s", len(alerts), saved_md)
        else:
            log.info("watch new_candidates=%d breaking_found=0 status=filtered", len(candidates))

        checkpoint()
        if args.send and alerts:
            sent = deliver_breaking_feishu(
                alerts, articles_by_id, store, checkpoint,
                retry_uncertain=getattr(args, "retry_uncertain", False),
            )
            log.info("watch feishu_pushed=%d", sent)
            return sent
        return len(alerts)
    finally:
        store.close()


def watch(args):
    interval = int(getattr(args, "interval", 0))
    if interval <= 0:
        watch_once(args)
        return
    log.info("watch daemon_started interval_minutes=%d min_score=%d send=%s",
             interval, args.min_score, args.send)
    while True:
        try:
            watch_once(args)
        except Exception as exc:
            log.error("watch cycle_failed error=%s detail=%s", type(exc).__name__, str(exc)[:200])
        time.sleep(interval * 60)


def run(args):
    now = datetime.now(timezone.utc)
    start, end = window(now, args.date)
    if args.demo:
        if args.send or args.persist_git:
            raise ValueError("演示模式禁止发送或写入云端状态")
        report = demo_report(start, end)
        accounts_cfg, style_bank = _load_studio_configs(args)
        if accounts_cfg and style_bank:
            report.drafts = demo_drafts(report, accounts_cfg, style_bank)
        render(report, args.output / "archive")
        log.info("demo saved=%s drafts=%d", args.output / "archive", len(report.drafts))
        return
    if end > now:
        raise ValueError("不能生成未来时间窗口的正式日报")
    if args.retry_uncertain and not args.send:
        raise ValueError("retry-uncertain必须与send一起使用")
    if args.send:
        recipients()
        mail_settings()
        feishu_settings()
        state_path = args.state
    else:
        if args.persist_git:
            raise ValueError("预览模式不能持久化生产状态")
        state_path = args.output
    state_path.mkdir(parents=True, exist_ok=True)
    store = Store(state_path / "history.sqlite")
    try:
        # Previews read production history but never change it or mark articles as sent.
        if not args.send and (args.state / "history.sqlite").exists():
            production = Store(args.state / "history.sqlite")
            try:
                history = production.history(end)
            finally:
                production.close()
        else:
            history = store.history(end)
        report = store.report(end.date().isoformat()) if args.send else None
        degraded = False
        if report is None:
            candidates, warnings, healthy = collect(Settings.read(args.sources), start, end, history)
            degraded = not healthy
            if degraded:
                warnings.insert(0, "信息获取不完整：关键来源失败或来源成功率不足，不能据此判断全球是否没有重要变化。")
            if not candidates:
                report = Report(date=end.date().isoformat(), start=start, end=end, items=[], articles={},
                    observation=("本次采集信息不足，无法形成可靠的今日核心观察。" if degraded else
                                 "在本次配置的来源和统计窗口内，没有筛选到具有足够证据的重要新增动态。"),
                    business="证据不足，今日不提出新的商业假设。", warnings=warnings)
            else:
                analysis = analyze(candidates, history)
                report = Report(date=end.date().isoformat(), start=start, end=end,
                    observation=analysis.observation, business=analysis.business, items=analysis.items,
                    articles={a.id: a for a in candidates if a.id in {i.article_id for i in analysis.items}},
                    warnings=warnings)
                accounts_cfg, style_bank = _load_studio_configs(args)
                if accounts_cfg and style_bank and report.items:
                    try:
                        report.drafts = generate_drafts(report, accounts_cfg, style_bank)
                    except Exception as exc:
                        log.warning("studio degraded error=%s", type(exc).__name__)
                        report.warnings.append("多平台爆款成稿本次生成失败，已保留核验后的核心事实日报。")
            if args.send:
                store.save_report(report)
        else:
            degraded = any(w.startswith("信息获取不完整") for w in report.warnings)
            log.info("report status=reusing_saved date=%s", report.date)
        html, markdown = render(report, state_path / "archive")
        def checkpoint():
            if args.persist_git:
                push(state_path)
        checkpoint()
        if args.send:
            delivery_errors = []
            try:
                deliver(report, html, markdown, store, checkpoint, args.retry_uncertain)
            except Exception as exc:
                delivery_errors.append(f"QQ邮件：{exc}")
            try:
                deliver_feishu(report, store, checkpoint, args.retry_uncertain)
            except Exception as exc:
                delivery_errors.append(f"飞书机器人：{exc}")
            if delivery_errors:
                raise RuntimeError("；".join(delivery_errors))
        log.info("report date=%s items=%d drafts=%d mode=%s",
                 report.date, len(report.items), len(report.drafts), "send" if args.send else "preview")
        if degraded:
            raise RuntimeError("信息获取不完整：已保存并按配置发送提示，请检查来源")
    finally:
        store.close()


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    load_dotenv()
    parser = argparse.ArgumentParser(description="AI前沿炸裂情报雷达与多平台创作引擎")
    sub = parser.add_subparsers(dest="command", required=True)
    daily = sub.add_parser("run")
    daily.add_argument("--date", help="日报窗口结束日期 YYYY-MM-DD；默认最近已结束的08:00窗口")
    daily.add_argument("--sources", type=Path, default=Path("config/sources.json"))
    daily.add_argument("--accounts", type=Path, default=Path("config/accounts.json"))
    daily.add_argument("--styles", type=Path, default=Path("config/style_bank.json"))
    daily.add_argument("--no-studio", action="store_true", help="仅生成严肃事实早报，跳过多平台爆款改写")
    daily.add_argument("--state", type=Path, default=Path("state"))
    daily.add_argument("--output", type=Path, default=Path("preview"))
    daily.add_argument("--demo", action="store_true")
    daily.add_argument("--send", action="store_true")
    daily.add_argument("--persist-git", action="store_true", help="每个发送步骤提交data分支状态")
    daily.add_argument("--retry-uncertain", action="store_true", help="人工检查收件箱/飞书后允许补发状态不确定投递")

    radar = sub.add_parser("watch", help="实时炸裂AI情报雷达：发现重磅/核弹级消息立刻推送到飞书")
    radar.add_argument("--sources", type=Path, default=Path("config/sources.json"))
    radar.add_argument("--styles", type=Path, default=Path("config/style_bank.json"))
    radar.add_argument("--state", type=Path, default=Path("state"))
    radar.add_argument("--output", type=Path, default=Path("preview"))
    radar.add_argument("--lookback-hours", type=int, default=24, help="每次巡检回看小时数（默认24）")
    radar.add_argument("--min-score", type=int, default=4, choices=[4, 5], help="最低炸裂门槛：4=重磅+核弹，5=仅核弹级")
    radar.add_argument("--interval", type=int, default=0, help="持续巡检间隔分钟数；0表示仅巡检一次后退出")
    radar.add_argument("--send", action="store_true", help="发现炸裂信息时立刻推送到飞书群")
    radar.add_argument("--persist-git", action="store_true", help="每次巡检提交data分支持久化去重状态")
    radar.add_argument("--retry-uncertain", action="store_true", help="人工核对飞书后允许补发状态不确定快讯")

    state = sub.add_parser("state")
    state.add_argument("action", choices=["restore", "push"])
    state.add_argument("--path", type=Path, default=Path("state"))
    state.add_argument("--root", type=Path, default=Path.cwd())
    probe = sub.add_parser("check-sources", help="只诊断采集，不调用模型或发送邮件")
    probe.add_argument("--feed-only", action="store_true", help="跳过正文提取，加快来源连通性检查")
    sub.add_parser("smtp-check", help="仅验证SMTP连接和身份认证，不发送邮件")
    feishu = sub.add_parser("feishu-check", help="验证飞书自定义机器人配置，加--send-test发送测试卡片")
    feishu.add_argument("--send-test", action="store_true", help="向飞书群发送一条连通性测试卡片")
    ingest = sub.add_parser("style-ingest", help="从投喂箱自动拆解推特爆款话术并合入style_bank.json")
    ingest.add_argument("--inbox", type=Path, default=Path("inbox/viral_samples.md"))
    ingest.add_argument("--bank", type=Path, default=Path("config/style_bank.json"))
    args = parser.parse_args()
    Path("logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("logs/digest.log", encoding="utf-8")])
    # httpx's default INFO logs contain full request URLs; keep secret webhooks out of logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        if args.command == "run":
            run(args)
        elif args.command == "watch":
            watch(args)
        elif args.command == "state":
            restore(args.root, args.path) if args.action == "restore" else push(args.path)
        elif args.command == "smtp-check":
            recipients()
            client = connect(mail_settings())
            try:
                code, _ = client.noop()
                if code != 250:
                    raise RuntimeError("SMTP NOOP失败")
                log.info("smtp authenticated=true noop_status=%d email_sent=false", code)
            finally:
                client.close()
        elif args.command == "feishu-check":
            cfg = feishu_settings()
            if cfg is None:
                raise ValueError("未配置 FEISHU_WEBHOOK_URL")
            if args.send_test:
                send_test_card()
                log.info("feishu_check configured=true test_sent=true")
            else:
                log.info("feishu_check configured=true signed=%s test_sent=false", bool(cfg[1]))
        elif args.command == "style-ingest":
            added = ingest_samples(args.inbox, args.bank)
            log.info("style_ingest completed added=%d bank=%s", added, args.bank)
        else:
            start, end = window(datetime.now(timezone.utc))
            config = Settings.read(Path("config/sources.json"))
            if args.feed_only:
                config.fetch_article_body = False
            articles, warnings, healthy = collect(config, start, end, [])
            log.info("source_check healthy=%s candidates=%d warnings=%s", healthy, len(articles), warnings)
            if not healthy:
                return 1
    except Exception as exc:
        # Do not dump HTTP bodies, SMTP exception text, payloads, addresses or credentials.
        log.error("pipeline failed error=%s", type(exc).__name__)
        if isinstance(exc, (ValueError, RuntimeError, PermissionError, FileNotFoundError)):
            log.error("detail=%s", str(exc)[:250])
        alert(type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
