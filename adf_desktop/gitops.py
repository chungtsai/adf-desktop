"""Git 工具：clone、狀態、最近提交、拉取更新。GitLab 專案在使用者確認後推送，見設計 13.10.4（只做一般推送）。"""
from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

URL_RE = re.compile(r"^(https://|ssh://|git@[\w.-]+:|file://|/|~)")
# Windows 以 pythonw 啟動時，子程序不要彈出主控台視窗
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
_ENV = {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GCM_INTERACTIVE": "never"}  # 不讓 git（含 Git Credential Manager）在背景卡在輸入帳密或跳出登入視窗


def _git(args: list[str], cwd: str | Path | None = None, timeout: int = 120,
         env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env={**os.environ, **_ENV, **(env or {})}, **NO_WINDOW)


def _git_bytes(args: list[str], cwd: str | Path | None = None, timeout: int = 120,
               env: dict | None = None) -> subprocess.CompletedProcess:
    """輸出為 bytes（讀檔內容時不做編碼轉換）。"""
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=timeout,
                          env={**os.environ, **_ENV, **(env or {})}, **NO_WINDOW)


def repo_info(path: str | Path) -> dict | None:
    """專案是否在 git 工作區內（可以是 repo 的子資料夾或 worktree）。

    prefix：專案相對於 repo 根目錄的路徑（git status 的路徑以 repo 根目錄為準）；
    boundaries：淺層 clone 的邊界提交（這些提交看起來「新增了所有檔案」，作者與時間不代表真正的異動）。
    """
    if not Path(path).is_dir():
        return None
    try:
        p = _git(["rev-parse", "--is-inside-work-tree", "--show-prefix", "--is-shallow-repository",
                  "--git-path", "shallow"], cwd=path, timeout=30)
    except OSError:  # 沒有安裝 git（App 仍要能啟動，由畫面提示安裝）或資料夾剛被移走
        return None
    lines = p.stdout.split("\n")
    if p.returncode != 0 or len(lines) < 4 or lines[0].strip() != "true":
        return None
    shallow = lines[2].strip() == "true"
    boundaries: set[str] = set()
    if shallow:
        f = Path(lines[3].strip())
        f = f if f.is_absolute() else Path(path) / f
        try:
            boundaries = set(f.read_text().split())
        except OSError:
            pass
    return {"prefix": lines[1].strip(), "shallow": shallow, "boundaries": boundaries}


def is_repo(path: str | Path) -> bool:
    return repo_info(path) is not None


def repo_name(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return name[:-4] if name.endswith(".git") else name


def clone_target(parent: str, name: str, url: str) -> dict:
    """決定 clone 的目標資料夾：可 clone → {ok, target}；已存在 → {exists: same|other, path}。"""
    name = (name or "").strip() or repo_name(url.strip())
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return {"ok": False, "error": "資料夾名稱不正確"}
    target = Path(parent).expanduser() / name
    if not target.exists():
        return {"ok": True, "target": str(target)}
    same = (target / ".git").exists() and normalize_remote(remote_url(str(target))) == normalize_remote(url)
    return {"exists": "same" if same else "other", "path": str(target)}


_CLONE_TIMEOUT = 900
_clone_jobs: dict[str, dict] = {}
_clone_procs: dict[str, subprocess.Popen] = {}
_clone_cancelled: set[str] = set()
_clone_lock = threading.Lock()


def _kill_tree(proc: subprocess.Popen) -> None:
    """結束 git 與它啟動的 git-remote-https 等子程序（Windows 用 taskkill /T，POSIX 用行程群組）。"""
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=30, **NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _force_writable(func, path, *_):
    """git 的 pack／idx 檔是唯讀的；Windows 刪除前要先改成可寫。"""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _rmtree_retry(path: Path) -> None:
    for i in range(3):
        try:
            if "onexc" in shutil.rmtree.__code__.co_varnames:
                shutil.rmtree(path, onexc=_force_writable)
            else:
                shutil.rmtree(path, onerror=_force_writable)
            return
        except FileNotFoundError:
            return
        except OSError:
            if i < 2:
                time.sleep(0.5)
    shutil.rmtree(path, ignore_errors=True)


def _drain(proc: subprocess.Popen) -> str:
    """結束程序後讀完輸出；子程序若還握著 pipe，最多等 10 秒就放棄。"""
    try:
        _, err = proc.communicate(timeout=10)
        return err or ""
    except subprocess.TimeoutExpired:
        for f in (proc.stdout, proc.stderr):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass
        return ""


def _run_clone(job_id: str, url: str, target: str, env: dict | None) -> None:
    tpath = Path(target)
    created = not tpath.exists()  # 只清除自己建立的資料夾
    result = {"done": True, "ok": False, "error": None, "path": str(tpath), "log": ""}
    proc = None
    try:
        tpath.parent.mkdir(parents=True, exist_ok=True)
        with _clone_lock:
            cancelled = job_id in _clone_cancelled
        if cancelled:
            result["error"] = "已取消"
        else:
            proc = subprocess.Popen(["git", "clone", "--", url, str(tpath)], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                    env={**os.environ, **_ENV, **(env or {})},
                                    **({"start_new_session": True} if os.name != "nt" else {}), **NO_WINDOW)
            with _clone_lock:
                _clone_procs[job_id] = proc
                cancelled = job_id in _clone_cancelled
            if cancelled:
                _kill_tree(proc)
            timed_out = False
            try:
                _, err = proc.communicate(timeout=_CLONE_TIMEOUT)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(proc)
                err = _drain(proc)
            err = (err or "").strip()
            with _clone_lock:
                cancelled = job_id in _clone_cancelled
            if timed_out:
                result["error"] = "clone 超過 15 分鐘，已停止"
            elif cancelled:
                result["error"] = "已取消"
            elif proc.returncode != 0:
                if "Authentication failed" in err or "could not read Username" in err or "Permission denied" in err:
                    err += "\n\n需要登入：請先在終端機執行一次 git clone 完成登入（或設定 SSH 金鑰），之後 App 會沿用。"
                result["error"] = err[-1500:]
            else:
                result.update(ok=True, path=str(tpath.resolve()), log=err[-800:])
    except Exception as e:  # noqa: BLE001  確保作業一定會結束
        result["error"] = str(e)
        if proc is not None and proc.poll() is None:
            _kill_tree(proc)
    if not result["ok"] and created:
        _rmtree_retry(tpath)
    with _clone_lock:
        _clone_procs.pop(job_id, None)
        _clone_jobs[job_id] = result


def clone_start(job_id: str, url: str, target: str, env: dict | None = None) -> None:
    """背景執行 git clone；進度以 clone_job(job_id) 查詢，clone_cancel(job_id) 取消。"""
    with _clone_lock:
        _clone_cancelled.discard(job_id)
        _clone_jobs[job_id] = {"done": False, "ok": False, "error": None, "path": target}
    threading.Thread(target=_run_clone, args=(job_id, url, target, env), daemon=True).start()


def clone_job(job_id: str) -> dict:
    with _clone_lock:
        return dict(_clone_jobs.get(job_id) or {"done": True, "ok": False, "error": "找不到這個作業", "path": ""})


def clone_cancel(job_id: str) -> None:
    with _clone_lock:
        _clone_cancelled.add(job_id)
        proc = _clone_procs.get(job_id)
    if proc is not None:
        _kill_tree(proc)


def clone(url: str, parent: str, name: str | None = None) -> dict:
    url = url.strip()
    if not URL_RE.match(url):
        return {"ok": False, "error": "請輸入 https://、ssh:// 或 git@ 開頭的 repository 網址"}
    t = clone_target(parent, name or "", url)
    if "exists" in t:
        return {"ok": False, "error": f"資料夾已存在：{t['path']}", "path": t["path"]}
    if not t["ok"]:
        return t
    job_id = f"sync-{uuid.uuid4().hex}"
    _run_clone(job_id, url, t["target"], None)
    with _clone_lock:
        job = _clone_jobs.pop(job_id)
        _clone_cancelled.discard(job_id)
    if not job["ok"]:
        return {"ok": False, "error": job["error"]}
    return {"ok": True, "path": job["path"], "log": job["log"]}


def status(path: str) -> dict:
    if not is_repo(path):
        return {"git": False, "git_missing": not shutil.which("git")}
    p = _git(["status", "--porcelain=v1", "-b"], cwd=path)
    if p.returncode != 0:
        return {"git": True, "error": p.stderr.strip()}
    lines = p.stdout.splitlines()
    head = lines[0][3:] if lines and lines[0].startswith("## ") else ""
    main_part, _, track = head.partition(" [")
    branch, _, upstream = main_part.partition("...")
    detached = branch.startswith("HEAD (no branch)")
    upstream = upstream or None
    ahead = int(re.search(r"ahead (\d+)", track).group(1)) if "ahead" in track else 0
    behind = int(re.search(r"behind (\d+)", track).group(1)) if "behind" in track else 0
    changes = [{"code": ln[:2].strip() or "?", "file": ln[3:]} for ln in lines[1:]]
    log = _git(["log", "-n", "15", "--date=format:%Y-%m-%d %H:%M", "--pretty=%h%x1f%an%x1f%ad%x1f%s"], cwd=path)
    commits = [dict(zip(("hash", "author", "date", "subject"), ln.split("\x1f")))
               for ln in log.stdout.splitlines() if ln.count("\x1f") == 3]
    remote = _git(["remote", "get-url", "origin"], cwd=path).stdout.strip()
    return {"git": True, "branch": branch, "detached": detached, "upstream": upstream, "ahead": ahead, "behind": behind,
            "changes": changes[:200], "change_count": len(changes), "commits": commits, "remote": remote}


def normalize_remote(url: str) -> str:
    """https、git@host:path、ssh:// 都轉成 host/path（小寫、無 .git、無帳密與連接埠）。"""
    u = (url or "").strip()
    m = re.match(r"^[\w.-]+@([\w.-]+):(?!//)(.*)$", u)
    if m:
        host, path = m.group(1), m.group(2)
    else:
        p = urlsplit(u)
        host, path = p.hostname or "", p.path
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{host}/{path.strip('/')}".lower()


def remote_url(path: str) -> str:
    try:
        p = _git(["remote", "get-url", "origin"], cwd=path, timeout=30)
    except OSError:  # 資料夾不見了或不能執行
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def fetch(path: str, env: dict | None = None) -> dict:
    p = _git(["fetch", "--prune"], cwd=path, timeout=300, env=env)
    return {"ok": p.returncode == 0, "error": p.stderr.strip()[-800:] if p.returncode else None}


def _without_auth(env: dict | None) -> dict | None:
    """去掉 git_env 裡的 token，其他設定（不跑 hooks 等）保留。"""
    return env and {k: "" if k.startswith("GIT_CONFIG_VALUE_")
                    and env.get(k.replace("_VALUE_", "_KEY_"), "").lower().endswith(".extraheader") else v for k, v in env.items()}


def pull(path: str, env: dict | None = None) -> dict:
    """只做 fast-forward：本機有未提交修改或與遠端分岔時，交給工程師處理，不自動合併。
    只有連遠端的 fetch 帶 token；更新工作區會執行專案設定的 filter，不能讓它拿到 token。"""
    p = _git(["fetch"], cwd=path, timeout=300, env=env)
    if p.returncode == 0:
        p = _git(["merge", "--ff-only", "@{u}"], cwd=path, timeout=300, env=_without_auth(env))
    if p.returncode != 0:
        msg = (p.stderr or p.stdout).strip()
        hint = "本機有修改或與遠端分岔，無法自動更新；請工程師協助合併。" if (
            "overwritten" in msg or "Not possible to fast-forward" in msg or "diverg" in msg) else ""
        return {"ok": False, "error": (msg[-1200:] + ("\n\n" + hint if hint else ""))}
    return {"ok": True, "log": p.stdout.strip()[-800:]}


# ---- 推送（設計 13.10.4）：只做一般推送，不強制、不推 tag、不刪遠端分支 ----
PUSH_LIST_MAX = 50
PROTECTED_MSG = "這個分支只有 Maintainer 能推送，請改用 Merge Request 或請工程師處理"
NO_PUSH_MSG = "你在這個 GitLab 專案沒有推送權限（需要 Developer 以上），請專案的 Maintainer 調整權限，或請工程師協助推送"
DIVERGED_MSG = "GitLab 上有別人的新提交，和你的提交需要合併，請工程師協助"
AUTH_MSG = "GitLab 登入失敗，請到設定重新連線（token 可能已過期或權限不足）"


_AUTH_KEYS = ("HTTP Basic: Access denied", "Authentication failed", "could not read Username",
              "HTTP 401", "error: 401", "401 Unauthorized")


def is_auth_error(text: str) -> bool:
    """git 輸出是否為認證失敗（token 無效、被撤銷或沒有帶）。"""
    return any(k in (text or "") for k in _AUTH_KEYS)


_CERT_KEYS = ("SSL certificate problem", "certificate verify", "SEC_E_", "schannel")


def is_cert_error(text: str) -> bool:
    """git 輸出是否為憑證驗證失敗（自簽或公司內部 CA）。"""
    t = (text or "").lower()
    return any(k.lower() in t for k in _CERT_KEYS)


def _push_error(stderr: str) -> dict:
    """把 git push 的錯誤分類成 protected／forbidden／auth／diverged／other，error 為白話說明，detail 為原始訊息。"""
    raw = (stderr or "").strip()
    if "pre-receive hook declined" in raw or "protected branch" in raw:
        reason, msg = "protected", PROTECTED_MSG
    elif "not allowed to push code to this project" in raw:  # Reporter 等沒有推送權限的成員；token 本身有效
        reason, msg = "forbidden", NO_PUSH_MSG
    elif is_auth_error(raw):
        reason, msg = "auth", AUTH_MSG
    elif ("non-fast-forward" in raw or "fetch first" in raw
          or ("[rejected]" in raw and "remote rejected" not in raw)):
        reason, msg = "diverged", DIVERGED_MSG
    else:
        reason, msg = "other", raw[-800:] or "推送失敗"
    return {"ok": False, "reason": reason, "error": msg, "detail": raw[-1200:]}


def _count(path: str, *spec: str) -> int:
    p = _git(["rev-list", "--count", *spec], cwd=path, timeout=60)
    return int(p.stdout.strip() or 0) if p.returncode == 0 else 0


def push_preview(path: str, env: dict | None = None) -> dict:
    """先 fetch，再列出目前分支要推送的提交；不能推送時 {ok: False, reason: detached|nothing|diverged|fetch|upstream_mismatch, error}。"""
    b = _git(["symbolic-ref", "-q", "--short", "HEAD"], cwd=path, timeout=30)
    branch = b.stdout.strip()
    if b.returncode != 0 or not branch:
        return {"ok": False, "reason": "detached", "error": "目前不在任何分支上（detached HEAD），無法推送"}
    f = fetch(path, env=env)
    if not f["ok"]:
        return {"ok": False, "reason": "fetch", "error": f["error"] or "無法連線到 GitLab"}
    u = _git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], cwd=path, timeout=30)
    upstream = u.stdout.strip() if u.returncode == 0 else None
    remote_name, target = "origin", branch
    if upstream:
        r = _git(["config", f"branch.{branch}.remote"], cwd=path, timeout=30).stdout.strip()
        m = _git(["config", f"branch.{branch}.merge"], cwd=path, timeout=30).stdout.strip()
        if r and r != "." and m.startswith("refs/heads/"):
            remote_name, target = r, m[len("refs/heads/"):]
        else:
            upstream = None  # 本機分支當 upstream 等特殊設定：視為沒有 upstream，推到 origin 同名分支
    if upstream and (remote_name != "origin" or target != branch):
        return {"ok": False, "reason": "upstream_mismatch",
                "error": f"這個分支追蹤的是〈{remote_name}/{target}〉，和目前分支不同，請工程師處理"}
    if upstream:
        spec, behind = ["@{u}..HEAD"], _count(path, "HEAD..@{u}")
    else:
        spec = ["HEAD", "--not", "--remotes=origin"]
        has_remote_branch = _git(["rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}"],
                                 cwd=path, timeout=30).returncode == 0
        behind = _count(path, f"HEAD..origin/{branch}") if has_remote_branch else 0
    total = _count(path, *spec)
    p = _git(["log", *spec, f"-n{PUSH_LIST_MAX}", "--pretty=%h%x1f%s%x1f%an%x1f%aI"], cwd=path, timeout=60)
    commits = [dict(zip(("hash", "subject", "author", "time"), ln.split("\x1f")))
               for ln in p.stdout.splitlines() if ln.count("\x1f") == 3] if p.returncode == 0 else []
    if total == 0:
        return {"ok": False, "reason": "nothing", "error": "沒有需要推送的提交"}
    if behind > 0:
        return {"ok": False, "reason": "diverged", "error": DIVERGED_MSG}
    dirty = bool(_git(["status", "--porcelain"], cwd=path, timeout=60).stdout.strip())
    return {"ok": True, "branch": branch, "upstream": upstream, "first_push": upstream is None,
            "commits": commits, "more": max(0, total - len(commits)), "remote": remote_url(path), "dirty": dirty,
            "total": total, "remote_name": remote_name, "target": target}


def push(path: str, env: dict | None = None) -> dict:
    """重新檢查後做一般推送：有 upstream 用 git push，否則 git push -u origin <分支>。"""
    pv = push_preview(path, env=env)
    if not pv["ok"]:
        return {**pv, "detail": pv["error"] if pv["reason"] == "fetch" else ""}
    # 明確指定遠端與分支，不受 push.default／remote.pushDefault／pushRemote／followTags 等設定影響
    args = ["-c", "push.followTags=false", "-c", "push.recurseSubmodules=no", "push", "--no-verify"]
    args += [pv["remote_name"], f"HEAD:refs/heads/{pv['target']}"] if pv["upstream"] else [
        "-u", "origin", f"HEAD:refs/heads/{pv['branch']}"]
    pushed = _pushed_commits(path, ["HEAD", "--not", "--remotes=origin"] if pv["first_push"] else ["@{u}..HEAD"])
    p = _git(args, cwd=path, timeout=300, env=env)
    if p.returncode != 0:
        return _push_error(p.stderr or p.stdout)
    return {"ok": True, "count": pv["total"], "branch": pv["branch"], "pushed": pushed}


def _pushed_commits(path: str, spec: list[str]) -> list[dict]:
    """推送前取這次要推送的提交（同 push_preview 的範圍，最多 PUSH_LIST_MAX）的完整訊息；失敗回空清單。"""
    p = _git(["log", *spec, f"-n{PUSH_LIST_MAX}", "--format=%H%x1f%B%x1e"], cwd=path, timeout=60)
    out: list[dict] = []
    if p.returncode != 0:
        return out
    for rec in p.stdout.split("\x1e"):
        h, sep, msg = rec.strip("\n").partition("\x1f")
        if sep and h.strip():
            out.append({"hash": h.strip(), "short": h.strip()[:7], "message": msg.rstrip()})
    return out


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


def _mark(c: dict | None, boundaries: set[str]) -> dict | None:
    if c is not None:
        c["boundary"] = c["hash"] in boundaries
    return c


def last_commit(path: str, rel: str | None = None, boundaries: set[str] | None = None) -> dict | None:
    """最後一次提交。rel 相對於專案資料夾（git 的 pathspec 以目前資料夾為準）。"""
    args = ["log", "-1", f"--format={_FMT}"] + (["--", rel] if rel else [])
    p = _git(args, cwd=path)
    return _mark(_commit(p.stdout), boundaries or set()) if p.returncode == 0 and p.stdout.strip() else None


def module_dir(module_root: str | None, module_id: str) -> str:
    """Module 資料夾相對於專案根目錄的 git 路徑（posix）。"""
    return (Path(module_root or ".") / "modules" / module_id).as_posix()


def _status_paths(path: str, rel: str, prefix: str = "") -> list[str]:
    """rel 底下有變動的檔案（相對於專案資料夾）。porcelain 的路徑以 repo 根目錄為準，扣掉 prefix。"""
    p = _git(["-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", rel],
             cwd=path)
    if p.returncode != 0:
        return []
    out, items = [], p.stdout.split("\0")
    i = 0
    while i < len(items):
        it = items[i]
        if len(it) > 3:
            f = it[3:]
            if f.startswith(prefix):
                out.append(f[len(prefix):])
            if "R" in it[:2] or "C" in it[:2]:  # rename／copy（暫存區或工作區）後面接原路徑
                i += 1
        i += 1
    return out


def state_key(path: str) -> str | None:
    """工作區狀態摘要（HEAD＋git status），作為快取鍵；不是 git repo 時回傳 None。"""
    if not is_repo(path):
        return None
    head = _git(["rev-parse", "HEAD"], cwd=path).stdout.strip()
    st = _git(["status", "--porcelain=v1", "--untracked-files=all"], cwd=path).stdout
    return f"{head}:{hash(st)}"


def module_activity(path: str, module_root: str | None, modules: list[str]) -> dict:
    """專案與每個 Module 的最後一次提交（時間、帳號）與本機未提交的檔案數。不修改專案。"""
    repo = repo_info(path)
    if repo is None:
        return {"git": False}
    b = repo["boundaries"]
    rels = {m: module_dir(module_root, m) for m in modules}
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(modules)))) as pool:
        lasts = dict(zip(rels, pool.map(lambda r: last_commit(path, r, b), rels.values())))
    root = (Path(module_root or ".") / "modules").as_posix()
    changed = _status_paths(path, root, repo["prefix"])
    out = {}
    for m, rel in rels.items():
        prefix = rel + "/"
        out[m] = {"last": lasts[m], "local_changes": sum(1 for f in changed if f.startswith(prefix))}
    return {"git": True, "project": last_commit(path, ".", b), "modules": out, "shallow": repo["shallow"]}


def file_history(path: str, rel: str, limit: int = 200,
                 boundaries: set[str] | None = None) -> tuple[list[dict], list[str]]:
    """某個檔案的提交歷史（新到舊）與每個版本的內容。rel 相對於專案資料夾。"""
    p = _git(["log", f"-n{limit}", f"--format={_FMT}", "--", rel], cwd=path)
    commits = [_mark(c, boundaries or set()) for c in map(_commit, p.stdout.splitlines()) if c]
    if not commits:
        return [], []
    req = "".join(f"{c['hash']}:./{rel}\n" for c in commits).encode()  # ./ ＝相對於 cwd（專案可能是 repo 子資料夾）
    q = subprocess.run(["git", "cat-file", "--batch"], cwd=path, input=req, capture_output=True, timeout=120,
                       env={**os.environ, **_ENV}, **NO_WINDOW)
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


# ---- 本次異動：變更清單與單一檔案的差異 ----
CHANGE_LABEL = {"?": "新增（未追蹤）", "A": "新增", "M": "修改", "D": "刪除", "R": "更名", "C": "複製",
                "U": "衝突", "T": "類型變更"}
MAX_DIFF = 400_000


def changed_files(path: str) -> list[dict] | None:
    """工作區與暫存區的變更（相對於專案資料夾）：[{rel, code, label, orig, staged}]；不是 git 專案回傳 None。"""
    repo = repo_info(path)
    if repo is None:
        return None
    p = _git(["-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "."], cwd=path)
    if p.returncode != 0:
        return []
    out, items, i, pre = [], p.stdout.split("\0"), 0, repo["prefix"]
    while i < len(items):
        it = items[i]
        i += 1
        if len(it) < 4:
            continue
        xy, f = it[:2], it[3:]
        orig = None
        if "R" in xy or "C" in xy:
            orig = items[i] if i < len(items) else None
            i += 1
        code = "U" if "U" in xy or xy in ("AA", "DD") else ("?" if xy == "??" else next(c for c in (xy[0] + xy[1]) if c != " "))
        rel = f[len(pre):] if f.startswith(pre) else f
        out.append({"rel": rel, "code": code, "label": CHANGE_LABEL.get(code, code), "staged": xy[0] not in " ?",
                    "orig": (orig[len(pre):] if orig and orig.startswith(pre) else orig)})
    return out


def _has_head(path: str) -> bool:
    return _git(["rev-parse", "--verify", "-q", "HEAD"], cwd=path).returncode == 0


def diff_file(path: str, rel: str) -> dict:
    """某個檔案目前內容與最後一次提交（HEAD）的差異；未追蹤的檔案視為全部新增。

    rel 必須是專案內的相對路徑（呼叫端先以 files._checked 或變更清單確認）。
    """
    if repo_info(path) is None:
        return {"error": "這個資料夾不是 Git repository"}
    st = _git(["-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", rel], cwd=path)
    xy = st.stdout[:2] if st.stdout else ""
    if not xy:
        return {"rel": rel, "changed": False, "diff": "", "label": "沒有變更"}
    if xy == "??":
        p = subprocess.run(["git", "diff", "--no-index", "--no-color", "--", os.devnull, rel], cwd=path,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                           env={**os.environ, **_ENV}, **NO_WINDOW)
    else:
        base = ["diff", "--no-color", "-M"] + (["HEAD"] if _has_head(path) else ["--cached"])
        p = _git(base + ["--", rel], cwd=path, timeout=60)
    diff = p.stdout
    code = "?" if xy == "??" else next((c for c in xy if c != " "), "M")
    out = {"rel": rel, "changed": True, "code": code, "label": CHANGE_LABEL.get(code, code),
           "binary": "Binary files" in diff[:2000] and "@@" not in diff, "truncated": len(diff) > MAX_DIFF}
    out["diff"] = diff[:MAX_DIFF]
    adds = sum(1 for ln in out["diff"].splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    dels = sum(1 for ln in out["diff"].splitlines() if ln.startswith("-") and not ln.startswith("---"))
    out.update(added=adds, removed=dels)
    return out


def project_files(path: str, limit: int = 50_000) -> list[str]:
    """專案內的檔案清單（相對於專案資料夾）：git 專案＝已追蹤＋未追蹤且未被忽略；否則走訪資料夾（略過常見的大型資料夾）。"""
    if repo_info(path) is not None:
        p = _git(["-c", "core.quotepath=off", "ls-files", "-co", "--exclude-standard", "-z"], cwd=path, timeout=60)
        if p.returncode == 0:
            return [f for f in p.stdout.split("\0") if f][:limit]
    skip = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target", ".idea", ".gradle"}
    out: list[str] = []
    for root, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if d not in skip]
        for n in names:
            out.append(os.path.relpath(os.path.join(root, n), path).replace(os.sep, "/"))
            if len(out) >= limit:
                return out
    return out


_git_ok: bool | None = None


def git_version_ok() -> bool:
    """git 是否 >= 2.31（GIT_CONFIG_COUNT 環境變數需要）；結果快取。"""
    global _git_ok
    if _git_ok is None:
        try:
            m = re.search(r"(\d+)\.(\d+)", _git(["--version"], timeout=15).stdout)
        except (OSError, subprocess.SubprocessError):
            return False  # 暫時性失敗不快取，下次再試
        _git_ok = bool(m) and (int(m.group(1)), int(m.group(2))) >= (2, 31)
    return _git_ok
