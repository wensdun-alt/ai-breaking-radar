"""Interactive GitHub login using the user's existing Windows local proxy.

Run this in your own PowerShell. Credentials and device codes are handled by
the official gh CLI. Only the child process environment is changed; no system
settings or .env files are modified.
"""
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit


def existing_windows_proxy():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                       r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
        if not winreg.QueryValueEx(key, "ProxyEnable")[0]:
            return None
        raw = winreg.QueryValueEx(key, "ProxyServer")[0]
    entries = {}
    for part in raw.split(";"):
        if "=" in part:
            name, value = part.split("=", 1)
            entries[name.lower()] = value
        else:
            entries["default"] = part
    proxy = entries.get("https") or entries.get("default") or entries.get("http")
    if not proxy:
        return None
    proxy = proxy if "://" in proxy else "http://" + proxy
    parsed = urlsplit(proxy)
    if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or not parsed.port):
        raise ValueError("Only the existing local proxy without credentials is supported")
    return proxy


def main():
    root = Path(__file__).resolve().parents[1]
    gh = root / ".tools" / "gh" / "bin" / "gh.exe"
    if not gh.is_file():
        print("Official GitHub CLI was not found in the project tools directory.")
        return 1
    env = os.environ.copy()
    if not env.get("HTTPS_PROXY") and not env.get("https_proxy"):
        try:
            proxy = existing_windows_proxy()
        except FileNotFoundError:
            proxy = None
        if proxy:
            env["HTTPS_PROXY"] = proxy
            env["HTTP_PROXY"] = proxy
            print("Using your existing Windows local proxy for this login process only.", flush=True)
    return subprocess.run([str(gh), "auth", "login", "--hostname", "github.com",
                           "--git-protocol", "https", "--web"], cwd=root, env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
