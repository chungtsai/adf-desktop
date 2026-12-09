"""Git 工具：clone、狀態、最近提交、拉取更新。不提供 push（多方協作的發佈由使用者自己決定）。"""
from __future__ import annotations

import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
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


# ---- 進度的最後異動（git）----
_FMT = "%H%x1f%aN%x1f%aE%x1f%aI%x1f%s"  # %aN／%aE 會套用 .mailmap
_KEYS = ("hash", "author", "email", "time", "subject")


def _commit(line: str) -> dict | None:
    parts = line.rstrip("\n").split("\x1f")
    if len(parts) != 5:
        return None
    c = dict(zip(_KEYS, parts))
    c["short"] = c["hash"][:7]
    return c


def last_commit(path: str, rel: str | None = None) -> dict | None:
    args = ["log", "-1", f"--format={_FMT}"] + (["--", rel] if rel else [])
    p = _git(args, cwd=path)
    return _commit(p.stdout) if p.returncode == 0 and p.stdout.strip() else None


def module_dir(module_root: str | None, module_id: str) -> str:
    """Module 資料夾相對於專案根目錄的 git 路徑（posix）。"""
    return (Path(module_root or ".") / "modules" / module_id).as_posix()


def _status_paths(path: str, rel: str) -> list[str]:
    p = _git(["-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", rel],
             cwd=path)
    if p.returncode != 0:
        return []
    out, items = [], p.stdout.split("\0")
    i = 0
    while i < len(items):
        it = items[i]
        if len(it) > 3:
            out.append(it[3:])
            if it[0] in "RC":  # rename／copy 後面接原路徑
                i += 1
        i += 1
    return out


def state_key(path: str) -> str | None:
    """工作區狀態摘要（HEAD＋git status），作為快取鍵；不是 git repo 時回傳 None。"""
    if not (Path(path) / ".git").exists():
        return None
    head = _git(["rev-parse", "HEAD"], cwd=path).stdout.strip()
    st = _git(["status", "--porcelain=v1", "--untracked-files=all"], cwd=path).stdout
    return f"{head}:{hash(st)}"


def module_activity(path: str, module_root: str | None, modules: list[str]) -> dict:
    """專案與每個 Module 的最後一次提交（時間、帳號）與本機未提交的檔案數。不修改專案。"""
    if not (Path(path) / ".git").exists():
        return {"git": False}
    rels = {m: module_dir(module_root, m) for m in modules}
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(modules)))) as pool:
        lasts = dict(zip(rels, pool.map(lambda r: last_commit(path, r), rels.values())))
    root = (Path(module_root or ".") / "modules").as_posix()
    changed = _status_paths(path, root)
    out = {}
    for m, rel in rels.items():
        prefix = rel + "/"
        out[m] = {"last": lasts[m], "local_changes": sum(1 for f in changed if f.startswith(prefix))}
    return {"git": True, "project": last_commit(path), "modules": out,
            "shallow": (Path(path) / ".git" / "shallow").exists()}


def file_history(path: str, rel: str, limit: int = 200) -> tuple[list[dict], list[str]]:
    """某個檔案的提交歷史（新到舊）與每個版本的內容。"""
    p = _git(["log", f"-n{limit}", f"--format={_FMT}", "--", rel], cwd=path)
    commits = [c for c in map(_commit, p.stdout.splitlines()) if c]
    if not commits:
        return [], []
    req = "".join(f"{c['hash']}:{rel}\n" for c in commits).encode()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    q = subprocess.run(["git", "cat-file", "--batch"], cwd=path, input=req, capture_output=True, timeout=120, env=env)
    data, texts, pos = q.stdout, [], 0
    for _ in commits:
        nl = data.index(b"\n", pos)
        line = data[pos:nl]
        if line.endswith(b" missing"):
            texts.append("")
            pos = nl + 1
            continue
        size = int(line.split()[2])
        texts.append(data[nl + 1:nl + 1 + size].decode("utf-8", "replace"))
        pos = nl + 1 + size + 1
    return commits, texts
