import re
from importlib.resources import files
from pathlib import Path

from jinja2 import Environment, select_autoescape

from .models import AccountDraft, Report, TZ
from .notify import PLATFORM_LABELS


def safe_markdown(text):
    # Prevent source-controlled titles or model prose from creating extra links/images.
    return re.sub(r"([\\`*_{}\[\]()<>#!|])", r"\\\1", " ".join(text.split()))


def _draft_markdown_lines(draft: AccountDraft, report: Report) -> list[str]:
    label = PLATFORM_LABELS.get(draft.platform, draft.platform)
    lines = [
        f"### [{label}] {safe_markdown(draft.account_name)}",
        "",
        "**备选标题：** " + " ｜ ".join(safe_markdown(t) for t in draft.titles),
        "",
        f"**开头钩子：** {safe_markdown(draft.hook)}",
        "",
    ]
    if draft.style_ids:
        lines += [f"套用话术：`{', '.join(draft.style_ids)}`", ""]
    for paragraph in draft.body.splitlines():
        lines.append(safe_markdown(paragraph) if paragraph.strip() else "")
    lines.append("")
    if draft.hashtags:
        lines += ["标签：" + " ".join(f"#{safe_markdown(t.lstrip('#'))}" for t in draft.hashtags), ""]
    if draft.cta:
        lines += [f"**互动结尾：** {safe_markdown(draft.cta)}", ""]
    sources = [report.articles[aid] for aid in draft.source_article_ids if aid in report.articles]
    if sources:
        links = " · ".join(f"[{safe_markdown(a.source)}](<{a.url}>)" for a in sources)
        lines += [f"事实核验原文：{links}", ""]
    return lines


def render(report: Report, target: Path) -> tuple[str, str]:
    environment = Environment(autoescape=select_autoescape(default=True))
    template = environment.from_string(files("ai_digest").joinpath("templates/digest.html").read_text("utf-8"))
    rows = [dict(item=item, article=report.articles[item.article_id]) for item in report.items]
    draft_cards = [
        dict(
            draft=draft,
            platform_label=PLATFORM_LABELS.get(draft.platform, draft.platform),
            sources=[report.articles[aid] for aid in draft.source_article_ids if aid in report.articles],
        )
        for draft in report.drafts
    ]
    context = dict(report=report, rows=rows, draft_cards=draft_cards, tz=TZ)
    html = template.render(**context)
    title = ("[演示样例] " if report.demo else "") + f"AI前沿日报 | {report.date}"
    lines = [f"# {title}", "", f"统计窗口：{report.start:%Y-%m-%d %H:%M} — {report.end:%Y-%m-%d %H:%M} 北京时间",
             "", "## 今日核心观察", "", safe_markdown(report.observation), ""]
    if report.demo:
        lines += ["> 虚构演示数据，仅用于检查排版与流程，不是真实新闻。", ""]
    for warning in report.warnings:
        lines += [f"> {safe_markdown(warning)}", ""]
    if not rows:
        empty = ("信息获取不完整，暂不能判断今日是否存在重要变化。" if any(w.startswith("信息获取不完整") for w in report.warnings)
                 else "本次监测范围内没有筛选出足够重要的新变化。")
        lines += [empty, ""]
    for row in rows:
        a, item = row["article"], row["item"]
        heat_note = f" · 热度：{a.heat}" if a.heat else ""
        lines += [f"## [{item.category}] {safe_markdown(a.title)}", "",
                  f"**事实：**{safe_markdown(item.fact)}", "",
                  f"**分析：**{safe_markdown(item.analysis)}", "",
                  f"来源：{safe_markdown(a.source)} · 发布时间：{a.published_at.astimezone(TZ):%Y-%m-%d %H:%M} 北京时间{heat_note}",
                  f"[阅读原文](<{a.url}>) · 证据：{a.evidence_kind}", ""]
    lines += ["## 今日商业启示（假设）", "", safe_markdown(report.business), ""]
    if report.drafts:
        lines += ["---", "", "## 多平台爆款成稿包", ""]
        for draft in report.drafts:
            lines += _draft_markdown_lines(draft, report)
    lines += ["自动采集与模型辅助分析；事实依据限于所列来源，分析、商业假设及爆款改写发稿前请核对原文。", ""]
    markdown = "\n".join(lines)
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{report.date}.html").write_text(html, encoding="utf-8")
    (target / f"{report.date}.md").write_text(markdown, encoding="utf-8")
    (target / f"{report.date}.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    if report.drafts:
        draft_dir = target / report.date
        draft_dir.mkdir(parents=True, exist_ok=True)
        for draft in report.drafts:
            single = [f"# {title}", ""] + _draft_markdown_lines(draft, report)
            (draft_dir / f"{draft.account_id}.md").write_text("\n".join(single), encoding="utf-8")
    return html, markdown
