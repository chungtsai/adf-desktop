"""跨專案總覽（設計 13.5）：把加入 App 的所有專案彙總成 ~/.adf-desktop/portfolio/latest.json。

每個專案只執行唯讀的 report.mjs --json --no-git；彙總前先 git fetch，只更新遠端資訊，不動工作區。
「全部更新」只做 fast-forward，有未提交變更或分歧的專案略過並說明原因。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import gitops, project as proj, stats
from .config import app_dir, load_json, save_json

WORKERS = 3  # 同時處理的專案數（每個都會開 git 與 node）
STATE_TEXT = {"legacy": "舊版 ADF（需升級）", "not_installed": "尚未安裝 ADF", "partial": "ADF 安裝未完成", "missing": "找不到資料夾"}


def folder() -> Path:
    return app_dir() / "portfolio"


def latest_file() -> Path:
    return folder() / "latest.json"


def latest() -> dict | None:
    d = load_json(latest_file(), None)
    return d if isinstance(d, dict) and isinstance(d.get("projects"), list) and d.get("generated_at") else None


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def last_sync(path: str) -> str:
    """最後一次 git fetch 的時間（FETCH_HEAD；worktree 也適用）；沒有 fetch 過回空字串。"""
    p = gitops._git(["rev-parse", "--git-path", "FETCH_HEAD"], cwd=path, timeout=30)
    try:
        return _iso((Path(path) / p.stdout.strip()).stat().st_mtime) if p.returncode == 0 and p.stdout.strip() else ""
    except OSError:
        return ""


def git_part(path: str, fetch: Callable[[str], dict] | None) -> dict:
    """fetch 後的分支狀態。沒有遠端的專案不 fetch。"""
    if not gitops.is_repo(path):
        return {"git": False}
    out: dict = {"git": True}
    if fetch and gitops.remote_url(path):
        r = fetch(path)
        if not r.get("ok"):
            out["fetch_error"] = (r.get("error") or "無法取得遠端的最新狀態").strip()[:300]
    st = gitops.status(path)
    if st.get("error"):
        return {**out, "error": st["error"][:300]}
    last = gitops.last_commit(path)
    return {**out, **{k: st.get(k) for k in ("branch", "detached", "upstream", "ahead", "behind")},
            "changes": st.get("change_count", 0), "last_sync": last_sync(path),
            "last_commit": {k: last[k] for k in ("time", "author", "subject")} if last else None}


def adf_part(info: dict) -> dict:
    """唯讀報告的重點：Module 數、結案預檢、阻擋、等待人處理。"""
    if info.get("state") != "installed":
        return {"adf": False, "note": STATE_TEXT.get(info.get("state"), "專案狀態不明")}
    if not info.get("module_root"):
        return {"adf": True, "version": info.get("version"), "modules": [], "percent": None, "verdicts": {}, "note": "還沒有 Module"}
    s = proj.friendly(proj.summarize(proj.raw_report(info)), info)
    mods = [{"id": m["id"], "name": m.get("name"), "title": m.get("title"), "percent": m.get("percent"),
             "current": m.get("current"), "verdict": m.get("verdict"), "verdict_text": m.get("verdict_text"),
             "next": m.get("next_label"), "who": m.get("who"), "blockers": m["blockers"][:10],
             "human": [f"{g['id']} {g['name']}".strip() for g in m["gates"] if g["state"] == "HUMAN"][:10],
             "blocked": [f"{g['id']} {g['name']}".strip() for g in m["gates"] if g["state"] == "BLOCKED"][:10]}
            for m in s["modules"]]
    verdicts: dict[str, int] = {}
    for m in mods:
        verdicts[m["verdict"] or "UNKNOWN"] = verdicts.get(m["verdict"] or "UNKNOWN", 0) + 1
    return {"adf": True, "version": info.get("version"), "percent": s["totals"].get("percent"), "verdicts": verdicts, "modules": mods}


def one(entry: dict, fetch: Callable[[str], dict] | None) -> dict:
    """一個專案的彙總；任何錯誤只影響這個專案。"""
    path = entry["path"]
    out = {"path": path, "name": entry.get("name") or Path(path).name}
    try:
        info = proj.detect(path)
        if info["state"] == "missing":
            return {**out, "adf": False, "note": STATE_TEXT["missing"], "git": {"git": False}}
        try:
            out["git"] = git_part(path, fetch)
        except Exception as e:  # noqa: BLE001  git 逾時等：仍然讀本機的 ADF 資料
            out["git"] = {"git": True, "error": f"{e}"[:300]}
        return {**out, **adf_part(info)}
    except Exception as e:  # noqa: BLE001
        return {**out, "error": f"{e}"[:300] or type(e).__name__}


def ticket_counts(board: dict, now: datetime | None = None) -> dict[str, dict]:
    """跨專案看板（tickets.cross_board）→ {GitLab 專案路徑（小寫）: {open, late}}。"""
    now = now or datetime.now(timezone.utc)
    cfg = {p["path"].lower(): p.get("config") or {} for p in board.get("projects") or []}
    out = {k: {"open": 0, "late": 0} for k in cfg}
    for col in board.get("columns") or []:
        for c in col["cards"]:
            k = c["project_path"].lower()
            n = out.setdefault(k, {"open": 0, "late": 0})
            n["open"] += 1
            n["late"] += stats.late_days(c, col["key"], cfg.get(k, {}), now) > 0
    return out


def collect(projects: list[dict], fetch: Callable[[str], dict] | None, tickets: Callable[[], dict] | None = None,
            progress: Callable[[int, int], None] = lambda n, t: None, cancelled: Callable[[], bool] = lambda: False,
            redact: Callable = lambda x: x) -> dict | None:
    """彙總所有專案並存檔。tickets() 回 {by_path: {本機路徑: {open, late}}, note}。取消時回 None，不覆蓋上一份。"""
    done = [0]

    def run(e: dict) -> dict | None:
        if cancelled():
            return None
        r = one(e, fetch)
        done[0] += 1
        progress(done[0], len(projects))
        return r

    with ThreadPoolExecutor(WORKERS) as pool:
        got = pool.submit(tickets) if tickets else None
        rows = list(pool.map(run, projects))
        try:
            t = got.result() if got else {}
        except Exception as e:  # noqa: BLE001
            t = {"note": f"讀不到議題單：{e}"[:300]}
    if cancelled():
        return None
    for r in rows:
        r["tickets"] = (t.get("by_path") or {}).get(r["path"])
    data = redact({"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "totals": totals(rows),
                   "tickets_note": t.get("note") or "", "projects": rows})
    save_json(latest_file(), data)
    return data


def totals(rows: list[dict]) -> dict:
    mods = [m for r in rows for m in r.get("modules") or []]
    return {"projects": len(rows), "modules": len(mods),
            "blocked": sum(1 for m in mods if m["verdict"] in ("BLOCKED", "FATAL") or m["blockers"]),
            "human": sum(1 for m in mods if m["verdict"] == "HUMAN_REQUIRED" or m["human"]),
            "behind": sum(1 for r in rows if (r.get("git") or {}).get("behind")),
            "tickets": sum((r.get("tickets") or {}).get("open", 0) for r in rows),
            "late": sum((r.get("tickets") or {}).get("late", 0) for r in rows)}


def skip_reason(st: dict) -> str:
    """不能自動更新的原因；可以更新或已經最新時回空字串。"""
    if not st.get("git"):
        return "不是 Git 專案"
    if st.get("error"):
        return f"讀不到 Git 狀態：{st['error'][:200]}"
    if st.get("detached"):
        return "目前不在任何分支上"
    if not st.get("upstream"):
        return "這個分支沒有對應的遠端分支"
    if not st.get("behind"):
        return ""
    if st.get("change_count"):
        return f"有 {st['change_count']} 個未提交的變更"
    if st.get("ahead"):
        return f"和遠端分歧（本機多 {st['ahead']} 個、遠端多 {st['behind']} 個提交），請工程師合併"
    return ""


def update_one(entry: dict, fetch: Callable[[str], dict], pull: Callable[[str], dict], busy: Callable[[str], str]) -> dict:
    """fetch 後能 fast-forward 才更新。回傳 {path, name, result: updated|latest|skipped|failed, text}。"""
    path = entry["path"]
    out = lambda result, text: {"path": path, "name": entry.get("name") or Path(path).name, "result": result, "text": text}  # noqa: E731
    try:
        why = busy(path)
        if why:
            return out("skipped", why)
        if not gitops.is_repo(path):
            return out("skipped", "不是 Git 專案")
        if not gitops.remote_url(path):
            return out("skipped", "沒有設定遠端")
        r = fetch(path)
        if not r.get("ok"):
            return out("failed", (r.get("error") or "無法取得遠端的最新狀態")[:300])
        st = gitops.status(path)
        why = skip_reason(st) or busy(path)
        if why:
            return out("skipped", why)
        if not st["behind"]:
            return out("latest", "已經是最新")
        r = pull(path)
        return out("updated", f"已更新 {st['behind']} 個提交") if r.get("ok") else out("failed", (r.get("error") or "更新失敗")[:300])
    except Exception as e:  # noqa: BLE001
        return out("failed", f"{e}"[:300])


def update_all(projects: list[dict], fetch, pull, busy, progress: Callable[[int, int], None] = lambda n, t: None,
               cancelled: Callable[[], bool] = lambda: False) -> list[dict]:
    """依序更新（一次一個，取消時停在專案之間）。"""
    out = []
    for i, e in enumerate(projects):
        if cancelled():
            break
        out.append(update_one(e, fetch, pull, busy))
        progress(i + 1, len(projects))
    return out
