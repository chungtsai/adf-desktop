"""議題單：標籤、建立（含附件）、依 adf-status 分欄的看板、詳細內容、建立 GitLab 看板（設計 13.11.2–13.11.3）。

所有函式接收 (base, token, pid)，pid 為 GitLab 專案路徑（path_with_namespace）；GitLab 的錯誤以
gitlab.GitLabError 原樣往上拋（401／403／404 由呼叫端轉成畫面訊息）。
"""
from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

from . import gitlab

TYPES = {"feature": "需求", "bug": "問題", "other": "其他"}
STATUSES = [("new", "待確認"), ("need-info", "退回補充"), ("confirmed", "已確認"),
            ("in-progress", "處理中"), ("waiting", "等待"), ("done", "待驗收"),
            ("closed", "已結案"), ("rejected", "不處理")]
FROM_ROLES = ("pm", "sa", "qa", "dev")
MAX_FILES = 10
MAX_BYTES = 10 * 1024 * 1024
MAX_CARDS = 500
CLOSED_DAYS = 90
BOARD_NAME = "ADF 議題單"
LABEL_MSG = "這個專案還沒有議題單標籤，請專案的 Maintainer 在『議題單』分頁按『建立議題單標籤』"
BOARD_MSG = "GitLab 不允許在這個專案新增看板（版本限制或權限不足），App 不會改動既有看板"
UNKNOWN_NAME = "狀態不明"

_STATUS_KEYS = [k for k, _ in STATUSES]
_STATUS_NAMES = dict(STATUSES)
_STATUS_COLORS = {"new": "#6699cc", "need-info": "#f0ad4e", "confirmed": "#5cb85c", "in-progress": "#428bca",
                  "waiting": "#a8a8a8", "done": "#44ad8e", "closed": "#34495e", "rejected": "#d9534f"}
_TYPE_COLORS = {"feature": "#1f78d1", "bug": "#cc3333", "other": "#7f8c8d"}
_ROLE_COLORS = {"pm": "#8e44ad", "sa": "#16a085", "qa": "#e67e22", "dev": "#2c3e50"}
_BLOCK = re.compile(r"^<!-- adf-desktop:ticket \{.*\} -->$")


def _pid(pid: str) -> str:
    return urllib.parse.quote(pid, safe="")


# ── 標籤 ──────────────────────────────────────────────

def all_labels() -> list[dict]:
    out = [{"name": "adf::ticket", "color": "#0b5394", "description": "ADF 議題單"}]
    for k, n in TYPES.items():
        out.append({"name": f"adf-type::{k}", "color": _TYPE_COLORS[k], "description": f"議題單類型：{n}"})
    for k, n in STATUSES:
        out.append({"name": f"adf-status::{k}", "color": _STATUS_COLORS[k], "description": f"議題單狀態：{n}"})
    for r in FROM_ROLES:
        out.append({"name": f"adf-from::{r}", "color": _ROLE_COLORS[r], "description": f"提出人角色：{r}"})
    return out


def needed_labels(kind: str, role: str) -> list[str]:
    if kind not in TYPES:
        raise ValueError(f"不合法的類型：{kind}")
    if role not in FROM_ROLES and role != "other":
        raise ValueError(f"不合法的角色：{role}")
    names = ["adf::ticket", f"adf-type::{kind}", "adf-status::new"]
    if role in FROM_ROLES:
        names.append(f"adf-from::{role}")
    return names


def _paged(base: str, token: str, path: str, params: dict, max_pages: int = 20) -> list:
    out: list = []
    page = 1
    for _ in range(max_pages):
        data, h = gitlab.api(base, token, "GET", path, {**params, "page": page})
        out.extend(data if isinstance(data, list) else [])
        nxt = (h.get("x-next-page") or "").strip()
        if not nxt.isdigit():
            break
        page = int(nxt)
    return out


def _existing_labels(base: str, token: str, pid: str) -> set[str]:
    items = _paged(base, token, f"/projects/{_pid(pid)}/labels", {"per_page": 100})
    return {x.get("name") for x in items if isinstance(x, dict)}


def ensure_labels(base: str, token: str, pid: str, names: list[str]) -> list[dict]:
    have = _existing_labels(base, token, pid)
    spec = {x["name"]: x for x in all_labels()}
    out = []
    for n in names:
        if n in have:
            out.append({"name": n, "result": "exists"})
            continue
        s = spec.get(n, {"name": n, "color": "#7f8c8d", "description": ""})
        try:
            gitlab.api(base, token, "POST", f"/projects/{_pid(pid)}/labels", body=
                       {"name": n, "color": s["color"], "description": s["description"]})
            out.append({"name": n, "result": "created"})
        except gitlab.GitLabError as e:
            if e.kind == "forbidden":
                out.append({"name": n, "result": "forbidden"})
            elif e.kind == "http" and "409" in e.message:
                out.append({"name": n, "result": "exists"})
            else:
                raise
    return out


# ── 建立 ──────────────────────────────────────────────

def body(description: str, uploads_md: list[str], kind: str, role: str, app_version: str) -> str:
    parts = []
    desc = (description or "").strip()
    if desc:
        parts.append(desc)
    if uploads_md:
        parts.append("附件\n\n" + "\n".join(uploads_md))
    block = json.dumps({"format": 1, "type": kind, "from": role, "app": app_version},
                       ensure_ascii=False, separators=(",", ":"))
    parts.append(f"<!-- adf-desktop:ticket {block} -->")
    return "\n\n".join(parts)


def create(base: str, token: str, pid: str, kind: str, title: str, description: str,
           files: list[tuple[str, bytes]], role: str, app_version: str) -> dict:
    names = needed_labels(kind, role)
    title = (title or "").strip()
    if not title:
        raise ValueError("請填寫標題")
    if len(files) > MAX_FILES:
        raise ValueError(f"附件最多 {MAX_FILES} 個")
    if any(len(d) > MAX_BYTES for _n, d in files):
        raise ValueError("附件每個不可超過 10 MB")
    res = ensure_labels(base, token, pid, names)
    if any(r["result"] == "forbidden" for r in res):
        raise gitlab.GitLabError("labels", LABEL_MSG)
    md = []
    for name, data in files:
        try:
            r = gitlab.upload(base, token, pid, name, data)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                raise
            raise gitlab.GitLabError(e.kind, f"附件「{name}」上傳失敗：{e.message}（議題單尚未建立）") from e
        md.append(str(r.get("markdown") or ""))
    issue, _h = gitlab.api(base, token, "POST", f"/projects/{_pid(pid)}/issues", body={
        "title": title, "description": body(description, md, kind, role, app_version),
        "labels": ",".join(names)})
    issue = issue if isinstance(issue, dict) else {}
    return {"iid": issue.get("iid"), "web_url": issue.get("web_url", "")}


# ── 看板 ──────────────────────────────────────────────

def _status_of(labels: list[str]) -> tuple[str | None, str | None]:
    """(狀態值, 原因)：恰好一個可辨識的 adf-status 時原因為 None。"""
    vals = [x[len("adf-status::"):] for x in labels if x.startswith("adf-status::")]
    if not vals:
        return None, "沒有 adf-status 狀態標籤"
    if len(vals) > 1:
        return None, "有多個 adf-status 狀態標籤"
    if vals[0] not in _STATUS_NAMES:
        return None, f"狀態標籤無法辨識（{vals[0]}）"
    return vals[0], None


def _person(p) -> str:
    return (p.get("name") or p.get("username") or "") if isinstance(p, dict) else ""


def columns(issues: list[dict]) -> list[dict]:
    cols = [{"key": "unknown", "name": UNKNOWN_NAME, "cards": []}]
    cols += [{"key": k, "name": n, "cards": []} for k, n in STATUSES]
    by = {c["key"]: c for c in cols}
    for it in issues:
        labels = [x for x in (it.get("labels") or []) if isinstance(x, str)]
        status, reason = _status_of(labels)
        anomaly = False
        if status is None:
            key = "unknown"
        elif it.get("state") == "closed" and status not in ("done", "closed", "rejected"):
            key, anomaly = "closed", True
            reason = f"異常關閉：議題已在 GitLab 關閉，但狀態是「{_STATUS_NAMES[status]}」"
        elif it.get("state") == "closed" and status == "done":
            key = "closed"
        else:
            key = status
        kinds = [x[len("adf-type::"):] for x in labels if x.startswith("adf-type::")]
        kind = kinds[0] if len(kinds) == 1 and kinds[0] in TYPES else ""
        assignees = it.get("assignees") or []
        by[key]["cards"].append({
            "iid": it.get("iid"), "title": it.get("title", ""), "type": kind,
            "type_name": TYPES.get(kind, "未標示"), "author": _person(it.get("author")),
            "assignee": _person(assignees[0]) if assignees else "未指派",
            "updated_at": it.get("updated_at", ""), "web_url": it.get("web_url", ""),
            "anomaly": anomaly, "reason": reason if (anomaly or key == "unknown") else None})
    for c in cols:
        c["cards"].sort(key=lambda x: x["updated_at"], reverse=True)
    return cols


def _fetch(base: str, token: str, pid: str, params: dict, limit: int) -> tuple[list, bool]:
    """跟隨 x-next-page 讀 Issue，最多 limit 張；回 (項目, 是否還有沒讀到的)。"""
    out: list = []
    page = 1
    for _ in range(limit // 100 + 5):  # 頁數上限：避免異常的伺服器讓迴圈不會結束
        data, h = gitlab.api(base, token, "GET", f"/projects/{_pid(pid)}/issues",
                             {**params, "per_page": 100, "page": page})
        data = data if isinstance(data, list) else []
        room = limit - len(out)
        if len(data) > room:
            return out + data[:room], True
        out.extend(data)
        nxt = (h.get("x-next-page") or "").strip()
        if not nxt.isdigit():
            return out, False
        if len(out) >= limit:
            return out, True
        page = int(nxt)
    return out, True


def board(base: str, token: str, pid: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    common = {"labels": "adf::ticket", "order_by": "updated_at", "sort": "desc"}
    items, more = _fetch(base, token, pid, {**common, "state": "opened"}, MAX_CARDS)
    if len(items) < MAX_CARDS:
        after = (now - timedelta(days=CLOSED_DAYS)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        more_closed: bool
        closed, more_closed = _fetch(base, token, pid, {**common, "state": "closed", "updated_after": after},
                                     MAX_CARDS - len(items))
        items += closed
        more = more or more_closed
    return {"columns": columns(items), "truncated": more, "fetched_at": now.isoformat(timespec="seconds")}


# ── 詳細 ──────────────────────────────────────────────

def _strip_block(text: str) -> str:
    lines = (text or "").rstrip().split("\n")
    if lines and _BLOCK.match(lines[-1].strip()):
        lines.pop()
    return "\n".join(lines).rstrip()


def detail(base: str, token: str, pid: str, iid: int) -> dict:
    p = _pid(pid)
    issue, _h = gitlab.api(base, token, "GET", f"/projects/{p}/issues/{int(iid)}")
    issue = issue if isinstance(issue, dict) else {}
    notes = _paged(base, token, f"/projects/{p}/issues/{int(iid)}/notes", {"sort": "asc", "per_page": 100})
    labels = [x for x in (issue.get("labels") or []) if isinstance(x, str)]
    status, _r = _status_of(labels)
    return {"iid": issue.get("iid"), "title": issue.get("title", ""), "status": status, "labels": labels,
            "description": _strip_block(issue.get("description") or ""), "web_url": issue.get("web_url", ""),
            "notes": [{"author": _person(n.get("author")), "body": n.get("body", ""),
                       "created_at": n.get("created_at", "")}
                      for n in notes if isinstance(n, dict) and not n.get("system")]}


# ── 建立 GitLab 看板 ──────────────────────────────────

def create_board(base: str, token: str, pid: str) -> dict:
    p = _pid(pid)
    boards = _paged(base, token, f"/projects/{p}/boards", {"per_page": 100})
    b = next((x for x in boards if isinstance(x, dict) and x.get("name") == BOARD_NAME), None)
    if b is None:
        try:
            b, _h = gitlab.api(base, token, "POST", f"/projects/{p}/boards", body={"name": BOARD_NAME})
        except gitlab.GitLabError as e:
            # 免費版／舊版 GitLab 建立看板可能回 403、404 或 405（gitlab.py 將 405 表示為 kind=http、訊息含 HTTP 405）
            if e.kind in ("forbidden", "not_found") or (e.kind == "http" and "HTTP 405" in e.message):
                raise gitlab.GitLabError("board_unavailable", BOARD_MSG) from None
            raise
    b = b if isinstance(b, dict) else {}
    have = {(x.get("label") or {}).get("name") for x in (b.get("lists") or []) if isinstance(x, dict)}
    want = [f"adf-status::{k}" for k in _STATUS_KEYS]
    missing = [n for n in want if n not in have]
    if not missing:
        return {"board_id": b.get("id"), "added": []}
    if any(r["result"] == "forbidden" for r in ensure_labels(base, token, pid, missing)):
        raise gitlab.GitLabError("labels", LABEL_MSG)
    ids = {x["name"]: x["id"] for x in _paged(base, token, f"/projects/{p}/labels", {"per_page": 100})
           if isinstance(x, dict) and "id" in x}
    added = []
    for n in missing:
        try:
            gitlab.api(base, token, "POST", f"/projects/{p}/boards/{b.get('id')}/lists",
                       body={"label_id": ids[n]})
        except gitlab.GitLabError as e:
            if e.kind == "forbidden":
                raise gitlab.GitLabError("board_unavailable", BOARD_MSG) from None
            raise
        added.append(n)
    return {"board_id": b.get("id"), "added": added}
