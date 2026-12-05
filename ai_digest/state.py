"""A separate git repository for durable SQLite snapshots; never stores secrets."""
import subprocess
from pathlib import Path


def git(cwd, *args, check=True):
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    if check and result.returncode:
        # git remote errors may contain credential-bearing URLs; don't print raw stderr.
        raise RuntimeError("历史状态Git操作失败，请检查仓库权限、网络或data分支保护设置")
    return result


def restore(root: Path, target: Path):
    if target.exists() and any(target.iterdir()):
        raise ValueError("恢复目录必须为空，以防覆盖本地历史")
    target.mkdir(parents=True, exist_ok=True)
    remote = git(root, "remote", "get-url", "origin").stdout.strip()
    git(target, "init", "-b", "data")
    git(target, "remote", "add", "origin", remote)
    # checkout's scoped HTTP credential is copied internally, never printed.
    headers = git(root, "config", "--get-all", "http.https://github.com/.extraheader", check=False)
    for header in headers.stdout.splitlines():
        git(target, "config", "--add", "http.https://github.com/.extraheader", header)
    found = git(target, "ls-remote", "--exit-code", "--heads", "origin", "refs/heads/data", check=False)
    if found.returncode == 0:
        git(target, "fetch", "--depth=1", "origin", "refs/heads/data")
        git(target, "checkout", "-B", "data", "FETCH_HEAD")
        if not (target / "history.sqlite").exists():
            raise RuntimeError("data分支缺少数据库，拒绝当成全新状态运行")
    elif found.returncode != 2:
        raise RuntimeError("历史状态读取失败，拒绝重置数据库")
    git(target, "config", "user.name", "ai-digest[bot]")
    git(target, "config", "user.email", "ai-digest[bot]@users.noreply.github.com")


def push(target: Path):
    if not (target / ".git").exists():
        raise ValueError("状态目录尚未恢复")
    git(target, "add", "--", "history.sqlite", "archive")
    changed = git(target, "diff", "--cached", "--quiet", check=False)
    if changed.returncode == 1:
        git(target, "commit", "-m", "Persist AI daily briefing state")
    elif changed.returncode != 0:
        raise RuntimeError("无法检查状态变更")
    git(target, "push", "origin", "HEAD:refs/heads/data")
