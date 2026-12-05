"""Detect a missing daily delivery even when the primary workflow never starts.

No SMTP or model credentials are needed. The watchdog uses only the repository
token and configured QQ address. One automatic recovery per date is recorded
in a private Issue before dispatch, preventing repeated recovery requests.
"""
import argparse
import base64
from datetime import datetime, timedelta
import json
import os
import re
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo


def report_day(now):
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    return (local - timedelta(days=1) if local.hour < 8 else local).date().isoformat()


def delivery_state(database, day, recipient):
    if not database.startswith(b"SQLite format 3\x00"):
        raise ValueError("Invalid history snapshot")
    connection = sqlite3.connect(":memory:")
    try:
        connection.deserialize(database)
        row = connection.execute("SELECT status FROM deliveries WHERE day=? AND recipient=?", (day, recipient)).fetchone()
        return row[0] if row else "missing"
    finally:
        connection.close()


class GitHub:
    def __init__(self, repository):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid repository")
        self.repository = repository

    def request(self, method, path, body=None):
        args = ["gh", "api", path, "--method", method]
        if body is not None:
            args += ["--input", "-"]
        result = subprocess.run(args, input=json.dumps(body).encode() if body is not None else None,
                                capture_output=True, timeout=45)
        if result.returncode:
            raise RuntimeError("GitHub watchdog API request failed")
        return json.loads(result.stdout or b"null")

    def snapshot(self):
        # Keep gh's stdout JSON/text. Raw SQLite output can fail in gh's UTF-8
        # transformer; GitHub's base64 JSON preserves arbitrary binary bytes.
        data = self.request("GET", f"repos/{self.repository}/contents/history.sqlite?ref=data")
        if data.get("encoding") != "base64":
            sha = data.get("sha", "")
            if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
                raise ValueError("Invalid history blob identifier")
            data = self.request("GET", f"repos/{self.repository}/git/blobs/{sha}")
        if data.get("encoding") != "base64" or not data.get("content"):
            raise ValueError("History snapshot has no base64 content")
        return base64.b64decode(data["content"])

    def active_runs(self):
        path = f"repos/{self.repository}/actions/workflows/daily.yml/runs?per_page=30"
        return [r for r in self.request("GET", path)["workflow_runs"]
                if r["status"] in {"queued", "in_progress", "waiting", "pending", "requested"}]

    def issue(self, title):
        issues = self.request("GET", f"repos/{self.repository}/issues?state=all&per_page=100")
        return next((i for i in issues if i["title"] == title and "pull_request" not in i), None)

    def save_issue(self, title, body, prior):
        if prior:
            return self.request("PATCH", f"repos/{self.repository}/issues/{prior['number']}",
                                {"body": body, "state": "open"})
        return self.request("POST", f"repos/{self.repository}/issues", {"title": title, "body": body})

    def close_issue(self, issue):
        if issue and issue["state"] == "open":
            self.request("POST", f"repos/{self.repository}/issues/{issue['number']}/comments",
                         {"body": "已在持久化历史库中确认当日日报获SMTP接受，漏跑检查恢复正常。"})
            self.request("PATCH", f"repos/{self.repository}/issues/{issue['number']}", {"state": "closed"})

    def dispatch(self, day):
        self.request("POST", f"repos/{self.repository}/actions/workflows/daily.yml/dispatches",
                     {"ref": "main", "inputs": {"mode": "send", "date": day, "retry_uncertain": "false"}})


def check(github, day, recipient, dry_run=False):
    state = delivery_state(github.snapshot(), day, recipient)
    title = f"[AI日报漏跑] {day} 投递检查"
    result = {"date": day, "delivery_status": state, "dry_run": dry_run, "recovery_dispatched": False}
    if state == "sent":
        if not dry_run:
            github.close_issue(github.issue(title))
        return dict(result, status="healthy")
    if github.active_runs():
        return dict(result, status="primary_running")
    issue = github.issue(title)
    marker = f"<!-- recovery-requested:{day} -->"
    attempted = bool(issue and marker in (issue.get("body") or ""))
    can_recover = state == "missing" and not attempted
    if dry_run:
        return dict(result, status="missing_delivery", would_dispatch=can_recover)
    body = (f"截至本次检查，{day} QQ日报未确认提交成功，持久化状态为 `{state}`。\n\n"
            f"运行记录：https://github.com/{github.repository}/actions/workflows/daily.yml\n\n")
    if can_recover:
        # Persist the request before dispatch: a crash cannot cause repeated sends.
        body += f"{marker}\n已记录一次自动补跑请求；补跑仍使用原08:00窗口及防重复机制。\n"
    elif attempted:
        body += f"{marker}\n已经请求过一次补跑；请人工检查运行记录，不重复请求。\n"
    else:
        body += "投递失败或状态不确定，请人工核对凭据及收件箱；不自动重试不确定投递。\n"
    github.save_issue(title, body, issue)
    if can_recover:
        github.dispatch(day)
        result["recovery_dispatched"] = True
    return dict(result, status="missing_delivery")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    try:
        repository = os.environ["GITHUB_REPOSITORY"]
        recipient = os.environ["MAIL_TO_QQ"].strip()
        if not recipient or "@" not in recipient:
            raise ValueError("Missing QQ recipient")
        result = check(GitHub(repository), report_day(datetime.now(ZoneInfo("Asia/Shanghai"))), recipient, args.check_only)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        # Do not expose API response bodies, environment values or credentials.
        print(json.dumps({"watchdog_error": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
