"""ADF 版本查詢（設計 12.1）：可取得的正式 tag、與專案目前版本比較、目標版本的相容性。

- tag 以 `git ls-remote --tags --refs <repo>` 取得（不需登入、不下載內容），只接受 update.* 的 --version
  格式：vX.Y.Z、vX.Y.Z-beta.N、vX.Y.Z-rc.N；依語意版本排序，同版號時正式版 > rc > beta。
- 結果快取在 ~/.adf-desktop/cache/versions.json（以來源位址分開），6 小時內不重查；連不上時沿用快取並註明時間。
- 相容性只讀目標 tag 的 resources.json，規則與官方 update.sh 相同：
  `(compatible_tool_versions || [version]).includes(.adf/project.yaml 的 tool_version)`。
  更新腳本執行時還會再檢查一次，這裡的判斷只決定畫面要不要顯示更新按鈕。
- 絕不建議降版：可取得的最新版比目前舊時只顯示說明。

來源固定是 GitHub（https://github.com/chungtsai/adf-framework），以 raw.githubusercontent.com 讀單一檔案，
失敗時改用 git 淺層 fetch 該 tag 後讀檔。環境變數 ADF_FRAMEWORK_REPO **只供測試**（指向 file:// 的假 repo），
不是使用者功能（設計 12.1：不提供鏡像設定）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import gitops
from .config import app_dir, load_json, save_json

DEFAULT_REPO = "https://github.com/chungtsai/adf-framework"
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-(beta|rc)\.([1-9]\d*))?$")
PRE_RANK = {"beta": 0, "rc": 1, None: 2}
TTL = 6 * 3600
RESOURCES = "skills/adf-project-install/references/resources.json"
GITHUB_RE = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")

_lock = threading.Lock()  # 同時有多個專案查詢時，只連線一次


def repo_url() -> str:
    return (os.environ.get("ADF_FRAMEWORK_REPO") or "").strip() or DEFAULT_REPO


def parse(tag: str | None) -> tuple | None:
    """可排序的版本鍵；格式不符回傳 None。"""
    m = TAG_RE.match(tag or "")
    if not m:
        return None
    return int(m[1]), int(m[2]), int(m[3]), PRE_RANK[m[4]], int(m[5] or 0)


def is_pre(tag: str) -> bool:
    return "-" in tag


def base(tag: str) -> str:
    """內容版號：v5.9.0-beta.6 → 5.9.0。"""
    return tag[1:].split("-", 1)[0]


def sort_tags(tags) -> list[str]:
    """過濾格式後由新到舊排序（去重）。"""
    return sorted({t for t in tags if parse(t)}, key=parse, reverse=True)


# ---- 遠端讀取 ----
def ls_remote(repo: str, timeout: int = 30) -> list[str]:
    p = gitops._git(["ls-remote", "--tags", "--refs", repo], timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[-400:] or f"git ls-remote 結束碼 {p.returncode}")
    tags = [ln.split("\t", 1)[1][len("refs/tags/"):] for ln in p.stdout.splitlines()
            if "\trefs/tags/" in ln]
    return sort_tags(tags)


def raw_url(repo: str, tag: str, rel: str) -> str | None:
    m = GITHUB_RE.match(repo)
    return f"https://raw.githubusercontent.com/{m[1]}/{m[2]}/{tag}/{rel}" if m else None


def file_url(repo: str, tag: str, rel: str) -> str | None:
    """給使用者看的網頁連結（只有 GitHub 有）。"""
    m = GITHUB_RE.match(repo)
    return f"https://github.com/{m[1]}/{m[2]}/{'tree' if rel.endswith('/') else 'blob'}/{tag}/{rel.rstrip('/')}" if m else None


def notes_rel(tag: str) -> str:
    """版本說明的路徑（與 update.sh 結尾印出的相同）：v5.9.0-beta.6 → docs/releases/5.9.md。"""
    return f"docs/releases/{base(tag).rsplit('.', 1)[0]}.md"


def fetch_files(repo: str, tag: str, rels: list[str], timeout: int = 60,
                optional: tuple[str, ...] = ()) -> dict[str, bytes]:
    """讀目標 tag 的檔案內容（不是 main）。tag 必須符合格式，避免被當成其他 ref 或路徑。

    optional 中的檔案不存在時不算錯誤，結果中沒有該項。
    """
    if not parse(tag):
        raise ValueError(f"版本格式不正確：{tag}")
    out: dict[str, bytes] = {}
    if raw_url(repo, tag, rels[0]):
        try:
            for rel in rels:
                try:
                    with urllib.request.urlopen(raw_url(repo, tag, rel), timeout=timeout) as r:  # noqa: S310 — 固定 https
                        out[rel] = r.read()
                except urllib.error.HTTPError as e:
                    if e.code == 404 and rel in optional:
                        continue
                    raise
            return out
        except OSError:
            # 例：python.org 的 macOS Python 沒有安裝根憑證（SSL 驗證失敗）、公司代理。改用 git（用系統的憑證設定）
            out = {}
    tmp = tempfile.mkdtemp(prefix="adf-desktop-src-")
    try:
        for args in (["init", "-q", "--bare", tmp],
                     ["-C", tmp, "fetch", "-q", "--depth", "1", repo, f"refs/tags/{tag}"]):
            p = gitops._git(args, timeout=timeout)
            if p.returncode != 0:
                raise RuntimeError((p.stderr or p.stdout).strip()[-400:] or "git fetch 失敗")
        for rel in rels:
            p = gitops._git_bytes(["-C", tmp, "show", f"FETCH_HEAD:{rel}"], timeout=timeout)
            if p.returncode != 0 and rel in optional:
                continue
            if p.returncode != 0:
                raise RuntimeError(f"{tag} 中找不到 {rel}")
            out[rel] = p.stdout
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- 快取 ----
def _cache_file() -> Path:
    return app_dir() / "cache" / "versions.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age(iso: str | None) -> float:
    try:
        return time.time() - datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return float("inf")


def remote_tags(refresh: bool = False, repo: str | None = None) -> dict:
    """{tags, checked_at, offline, error}。6 小時內用快取；連不上時沿用快取（offline=True）。"""
    repo = repo or repo_url()
    with _lock:
        cache = load_json(_cache_file(), {})
        entry = (cache.get("repos") or {}).get(repo)
        if entry and not refresh and _age(entry.get("checked_at")) < TTL:
            return {"tags": entry["tags"], "checked_at": entry["checked_at"], "offline": False, "error": None}
        try:
            tags = ls_remote(repo)
        except Exception as e:  # noqa: BLE001 — 網路、DNS、git 不存在都一樣處理
            if entry:
                return {"tags": entry["tags"], "checked_at": entry["checked_at"], "offline": True, "error": str(e)}
            return {"tags": [], "checked_at": None, "offline": True, "error": str(e)}
        cache.setdefault("repos", {})[repo] = {"tags": tags, "checked_at": _now()}
        save_json(_cache_file(), cache)
        return {"tags": tags, "checked_at": cache["repos"][repo]["checked_at"], "offline": False, "error": None}


def target_resources(tag: str, repo: str | None = None) -> dict | None:
    """目標 tag 的 resources.json 中與相容性有關的欄位，以及該版有沒有版本說明（notes）。

    tag 內容不變，快取不過期。讀不到回傳 None。
    """
    repo = repo or repo_url()
    key = f"{repo} {tag}"
    with _lock:
        cache = load_json(_cache_file(), {})
        hit = (cache.get("resources") or {}).get(key)
        if hit and "notes" in hit:
            return hit
    try:
        files = fetch_files(repo, tag, [RESOURCES, notes_rel(tag)], optional=(notes_rel(tag),))
        data = json.loads(files[RESOURCES].decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    rec = {"version": data.get("version"), "compatible_tool_versions": data.get("compatible_tool_versions"),
           "notes": notes_rel(tag) in files}
    with _lock:
        cache = load_json(_cache_file(), {})
        cache.setdefault("resources", {})[key] = rec
        save_json(_cache_file(), cache)
    return rec


def tool_version(project: str | Path) -> str:
    """與 update.sh 相同：.adf/project.yaml 以 JSON 解析取 tool_version，失敗為空字串。"""
    try:
        return str(json.loads((Path(project) / ".adf/project.yaml").read_text("utf-8")).get("tool_version") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def compatible(resources: dict, tool_ver: str) -> bool:
    accepted = resources.get("compatible_tool_versions") or [resources.get("version")]
    return tool_ver in accepted


# ---- 比較 ----
def choose(current: str | None, tags: list[str], show_pre: bool = False) -> dict:
    """決定比較對象與畫面狀態。

    比較對象：正式版；勾「顯示測試版」時加上所有測試版；目前是測試版時一律加上同版號較新的測試版。
    status：latest／newer／to_final／pre_ahead／ahead／unknown／no_tags。只有 newer 與 to_final 有 target。
    """
    cur = parse(current)
    finals = [t for t in tags if not is_pre(t)]
    cands = [t for t in tags if not is_pre(t) or show_pre or
             (cur and cur[3] < 2 and base(t) == base(current) and parse(t) > cur)]
    latest = cands[0] if cands else None
    out = {"current": current, "latest": latest, "latest_final": finals[0] if finals else None, "target": None}
    if not cur:
        out["status"] = "unknown"
    elif not latest:
        out["status"] = "pre_ahead" if cur[3] < 2 and tags else "no_tags"
    elif latest == current:
        out["status"] = "latest"
    elif parse(latest) > cur:
        out["status"] = "to_final" if cur[3] < 2 and not is_pre(latest) and base(latest) == base(current) else "newer"
        out["target"] = latest
    else:
        out["status"] = "pre_ahead" if cur[3] < 2 else "ahead"  # 絕不降版
    return out


def check(info: dict, refresh: bool = False, show_pre: bool = False) -> dict:
    """專案的版本資訊與畫面要顯示的按鈕。info 為 project.detect() 的結果。"""
    repo = repo_url()
    gh = bool(GITHUB_RE.match(repo))
    res: dict = {"repo": repo, "show_pre": show_pre, "installed": info.get("state") == "installed"}
    if not res["installed"]:
        res.update(status="not_installed", message="", button=None)
        if info.get("state") == "not_installed":  # 安裝目標：最新正式版（顯示測試版時為最新版）
            remote = remote_tags(refresh, repo)
            res.update({k: remote[k] for k in ("checked_at", "offline", "error")})
            tags = remote["tags"] if show_pre else [t for t in remote["tags"] if not is_pre(t)]
            res["install_target"] = tags[0] if tags else None
        return res
    current = info.get("ref") or (f"v{info['version']}" if info.get("version") else None)
    remote = remote_tags(refresh, repo)
    res.update({k: remote[k] for k in ("checked_at", "offline", "error")})
    res.update(choose(current, remote["tags"], show_pre))
    res["current_pre"] = bool(current and is_pre(current))
    res["button"] = None
    st, tgt = res["status"], res["target"]
    # 畫面上和目前版本並列的版本：可以更新時是目標版本；不能更新時是比較的對象（測試版比正式版新時為最新正式版）
    res["other"] = tgt or {"pre_ahead": res["latest_final"], "ahead": res["latest"]}.get(st)
    rs = target_resources(res["other"], repo) if res["other"] else None
    res["notes"] = bool(rs and rs.get("notes"))  # 該版有 docs/releases/<主.次>.md
    res["notes_url"] = file_url(repo, res["other"], notes_rel(res["other"])) if res["notes"] and gh else None
    if tgt:
        res["target_pre"] = is_pre(tgt)
        tv = tool_version(info["path"])
        res["tool_version"] = tv
        if rs is None:
            res["compat"] = None  # 讀不到（離線等）：仍給按鈕，更新腳本會再檢查
        else:
            res["compat"] = compatible(rs, tv)
        if res["compat"] is False:
            res["status"] = "needs_sop"
            res["sop_url"] = f"{repo}/tree/main/docs/upgrades" if gh else None
            res["message"] = (f"{tgt} 不接受目前專案設定（.adf/project.yaml 的 tool_version＝{tv or '未知'}），"
                              "這次升級需要依升級 SOP，請工程師處理。")
        else:
            res["button"] = f"改用正式版 {tgt}" if st == "to_final" else f"更新到 {tgt}"
            res["message"] = {"to_final": f"同版號的正式版 {tgt} 已發布。",
                              "newer": f"有較新的{'測試版' if is_pre(tgt) else '版本'} {tgt}。"}[st]
            if res["compat"] is None:
                res["message"] += "（暫時無法確認相容性，更新時官方腳本會再檢查）"
    else:
        res["message"] = {
            "latest": "已是最新",
            "pre_ahead": (f"目前是測試版，比最新正式版 {res['latest_final']} 新" if res["latest_final"]
                          else "目前是測試版，還沒有正式版"),
            "ahead": "目前版本比可取得的最新版本新",
            "unknown": "無法辨識目前安裝的版本（skills-lock.json 的 ref）",
            "no_tags": "無法取得可用的版本清單" if remote["error"] else "找不到可用的正式版本",
        }[st]
    return res
