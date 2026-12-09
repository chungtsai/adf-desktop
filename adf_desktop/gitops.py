"""Git 工具：clone、狀態、最近提交、拉取更新。不提供 push（多方協作的發佈由使用者自己決定）。"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

URL_RE = re.compile(r"^(https://|ssh://|git@[\w.-]+:|file://|/|~)")


def _git(args: list[str], cwd: str | Path | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}  # 不讓 git 在背景卡在輸入帳密
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=env)


def repo_name(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return name[:-4] if name.endswith(".git") else name


def clone(url: str, parent: str, name: str | None = None) -> dict:
    url = url.strip()
    if not URL_RE.match(url):
        return {"ok": False, "error": "請輸入 https://、ssh:// 或 git@ 開頭的 repository 網址"}
    name = (name or "").strip() or repo_name(url)
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return {"ok": False, "error": "資料夾名稱不正確"}
    parent_dir = Path(parent).expanduser()
    target = parent_dir / name
    if target.exists():
        return {"ok": False, "error": f"資料夾已存在：{target}", "path": str(target)}
    parent_dir.mkdir(parents=True, exist_ok=True)
    try:
        p = _git(["clone", "--", url, str(target)], timeout=900)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "clone 超過 15 分鐘，已停止"}
    if p.returncode != 0:
        err = p.stderr.strip()
        if "Authentication failed" in err or "could not read Username" in err or "Permission denied" in err:
            err += "\n\n需要登入：請先在終端機執行一次 git clone 完成登入（或設定 SSH 金鑰），之後 App 會沿用。"
        return {"ok": False, "error": err[-1500:]}
    return {"ok": True, "path": str(target.resolve()), "log": p.stderr.strip()[-800:]}


def status(path: str) -> dict:
    if not (Path(path) / ".git").exists():
        return {"git": False}
    p = _git(["status", "--porcelain=v1", "-b"], cwd=path)
    if p.returncode != 0:
        return {"git": True, "error": p.stderr.strip()}
    lines = p.stdout.splitlines()
    head = lines[0][3:] if lines and lines[0].startswith("## ") else ""
    main_part, _, track = head.partition(" [")
    branch, _, upstream = main_part.partition("...")
    upstream = upstream or None
    ahead = int(re.search(r"ahead (\d+)", track).group(1)) if "ahead" in track else 0
    behind = int(re.search(r"behind (\d+)", track).group(1)) if "behind" in track else 0
    changes = [{"code": ln[:2].strip() or "?", "file": ln[3:]} for ln in lines[1:]]
    log = _git(["log", "-n", "15", "--date=format:%Y-%m-%d %H:%M", "--pretty=%h%x1f%an%x1f%ad%x1f%s"], cwd=path)
    commits = [dict(zip(("hash", "author", "date", "subject"), ln.split("\x1f")))
               for ln in log.stdout.splitlines() if ln.count("\x1f") == 3]
    remote = _git(["remote", "get-url", "origin"], cwd=path).stdout.strip()
    return {"git": True, "branch": branch, "upstream": upstream, "ahead": ahead, "behind": behind,
            "changes": changes[:200], "change_count": len(changes), "commits": commits, "remote": remote}


def fetch(path: str) -> dict:
    p = _git(["fetch", "--prune"], cwd=path, timeout=300)
    return {"ok": p.returncode == 0, "error": p.stderr.strip()[-800:] if p.returncode else None}


def pull(path: str) -> dict:
    """只做 fast-forward：本機有未提交修改或與遠端分岔時，交給工程師處理，不自動合併。"""
    p = _git(["pull", "--ff-only"], cwd=path, timeout=300)
    if p.returncode != 0:
        msg = (p.stderr or p.stdout).strip()
        hint = "本機有修改或與遠端分岔，無法自動更新；請工程師協助合併。" if (
            "overwritten" in msg or "Not possible to fast-forward" in msg or "diverg" in msg) else ""
        return {"ok": False, "error": (msg[-1200:] + ("\n\n" + hint if hint else ""))}
    return {"ok": True, "log": p.stdout.strip()[-800:]}
