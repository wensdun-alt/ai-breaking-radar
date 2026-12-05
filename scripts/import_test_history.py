"""Prepare a private data-branch seed from the already delivered QQ test.

No credentials are copied. Only SQLite news/delivery records and report files
are migrated; .env and diagnostic logs never enter the seed directory.
"""
import json
from pathlib import Path
import sqlite3

from dotenv import dotenv_values

from ai_digest.models import Report
from ai_digest.store import Store


def prepare(source: Path, report_path: Path, recipient: str, target: Path):
    if not source.is_file():
        raise ValueError("缺少已成功投递的测试数据库，不能创建空历史")
    report = Report.model_validate_json(report_path.read_text(encoding="utf-8"))
    if report.demo:
        raise ValueError("不能导入演示日报")
    with sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True) as prior:
        status = prior.execute("SELECT status FROM deliveries WHERE day=? AND recipient=?",
                               (report.date, recipient)).fetchone()
        if not status or status[0] != "sent":
            raise ValueError("测试数据库没有该QQ邮箱的成功投递记录")
        row = prior.execute("SELECT payload FROM reports WHERE day=?", (report.date,)).fetchone()
        if not row or Report.model_validate_json(row[0]) != report:
            raise ValueError("投递的日报与本地档案不一致")
        if target.exists() and any(target.iterdir()):
            raise ValueError("目标目录必须为空，不能覆盖已有生产状态")
        target.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(target / "history.sqlite") as destination:
            prior.backup(destination)
    archive = target / "archive"
    archive.mkdir()
    for extension in (".html", ".md", ".json"):
        original = report_path.with_suffix(extension)
        (archive / original.name).write_bytes(original.read_bytes())
    check = Store(target / "history.sqlite")
    try:
        if check.status(report.date, recipient) != "sent":
            raise ValueError("迁移后投递记录校验失败")
        if len(check.history(report.end)) != len(report.items):
            raise ValueError("迁移后新闻去重历史校验失败")
    finally:
        check.close()
    return {"report_date": report.date, "items": len(report.items),
            "qq_delivery_status": "sent", "credentials_copied": False}


if __name__ == "__main__":
    cfg = dotenv_values(".env")
    result = prepare(Path("preview/smtp-test/history.sqlite"),
                     Path("preview/live-test/archive/2026-10-26.json"),
                     (cfg.get("MAIL_TO_QQ") or "").strip(), Path(".deployment/data"))
    print(json.dumps(result, ensure_ascii=False))
