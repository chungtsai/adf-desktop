"""收件匣：議題單依分組彙整、未讀判斷（設計 13.7.3、13.18）。

分組：指派給我、提到我、我提出的（全站查詢）；待確認（PM、SA）、待分派、異常關閉（PM）只查加入 App 的專案。
App 不另存議題單的狀態；本機只記每張單「看過時的 updated_at」（inbox.json），比它新就是未讀。
"""
from __future__ import annotations

import urllib.parse
from datetime import datetime, timedelta, timezone

from . import gitlab, tickets

GROUPS = [("assigned", "指派給我"), ("mentioned", "提到我"), ("created", "我提出的"),
          ("pending", "待確認"), ("unassigned", "待分派"), ("anomaly", "異常關閉")]
ROLE_GROUPS = {"pm": ["assigned", "mentioned", "created", "pending", "unassigned", "anomaly"],
               "sa": ["assigned", "mentioned", "created", "pending"]}
BASE_GROUPS = ["assigned", "mentioned", "created"]
PROJECT_MAX = 30       # 逐專案查詢的專案上限（每輪）
PAGES = 5              # 每個查詢最多讀幾頁（每頁 100）
ANOMALY_DAYS = 90
SEEN_MAX = 3000        # inbox.json 每台 GitLab 最多記幾張
MENTION_ACTIONS = ("mentioned", "directly_addressed")  # 留言開頭就 @ 人時 GitLab 記為 directly_addressed
UNCONFIRMED = ("new", "need-info")


def groups_for(role: str) -> list[str]:
    return ROLE_GROUPS.get(role, BASE_GROUPS)


def _key(project_path: str, project_id, iid) -> str:
    return f"{project_path}#{iid}" if project_path else f"id:{project_id}#{iid}"


def _item(it: dict, project_path: str = "") -> dict | None:
    if not isinstance(it, dict) or it.get("iid") is None:
        return None
    labels = [x for x in (it.get("labels") or []) if isinstance(x, str)]
    if "adf::ticket" not in labels:
        return None
    status, _r = tickets._status_of(labels)
    path = project_path or tickets._project_path_of(it)
    assignees = it.get("assignees") or []
    return {"key": _key(path, it.get("project_id"), it["iid"]), "project_id": it.get("project_id"), "project_path": path,
            "iid": it["iid"], "title": it.get("title", ""), "status": status,
            "status_text": tickets._STATUS_NAMES.get(status, tickets.UNKNOWN_NAME),
            "state": "closed" if it.get("state") == "closed" else "opened",
            "assignee": tickets._person(assignees[0]) if assignees else "",
            "updated_at": it.get("updated_at", ""), "web_url": it.get("web_url", "")}


def _sorted(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda x: x["updated_at"], reverse=True)


def assigned(base: str, token: str) -> list[dict]:
    """指派給我；尚未確認（待確認、退回補充）的排在最後並標記，不能開始處理（設計 13.7.3）。"""
    items = [x for x in (_item(it) for it in tickets._paged(base, token, "/issues", {
        "scope": "assigned_to_me", "state": "opened", "labels": "adf::ticket", "per_page": 100}, PAGES)) if x]
    for x in items:
        x["unconfirmed"] = x["status"] in UNCONFIRMED
    return sorted(_sorted(items), key=lambda x: x["unconfirmed"])


def mentioned(base: str, token: str) -> list[dict]:
    """GitLab 待辦中「提到我」的未關閉議題單（GET /issues 沒有被提到的條件，設計 13.7.3）。"""
    out: dict[str, dict] = {}
    for t in tickets._paged(base, token, "/todos", {"type": "Issue", "state": "pending", "per_page": 100}, PAGES):
        if not isinstance(t, dict) or t.get("action_name") not in MENTION_ACTIONS or t.get("target_type") != "Issue":
            continue
        target = t.get("target") if isinstance(t.get("target"), dict) else {}
        proj = t.get("project") if isinstance(t.get("project"), dict) else {}
        x = _item({**target, "project_id": target.get("project_id", proj.get("id"))}, proj.get("path_with_namespace") or "")
        if x and x["state"] == "opened":
            out.setdefault(x["key"], x)
    return _sorted(list(out.values()))


def created(base: str, token: str) -> list[dict]:
    return _sorted([x for x in (_item(it) for it in tickets._paged(base, token, "/issues", {
        "scope": "created_by_me", "state": "opened", "labels": "adf::ticket", "per_page": 100}, PAGES)) if x])


def _project_issues(base: str, token: str, pid: str, params: dict) -> list[dict]:
    items = tickets._paged(base, token, f"/projects/{urllib.parse.quote(pid, safe='')}/issues",
                           {**params, "per_page": 100}, PAGES)
    return [x for x in (_item(it, pid) for it in items) if x]


def project_groups(base: str, token: str, pid: str, want: list[str], now: datetime | None = None) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if "pending" in want:
        out["pending"] = [x for s in UNCONFIRMED for x in _project_issues(
            base, token, pid, {"state": "opened", "labels": f"adf::ticket,adf-status::{s}"})]
    if "unassigned" in want:
        out["unassigned"] = _project_issues(base, token, pid, {"state": "opened", "assignee_id": "None",
                                                               "labels": "adf::ticket,adf-status::confirmed"})
    if "anomaly" in want:
        now = now or datetime.now(timezone.utc)
        after = (now - timedelta(days=ANOMALY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        out["anomaly"] = [x for x in _project_issues(base, token, pid, {"state": "closed", "labels": "adf::ticket",
                                                                        "updated_after": after})
                          if x["status"] is not None and x["status"] not in tickets._FINAL]
    return out


def collect(base: str, token: str, role: str, pids: list[str]) -> dict:
    """彙整各分組。單一專案查詢失敗（權限、找不到）記在 errors，不影響其他分組；401 往上拋。"""
    want = groups_for(role)
    found: dict[str, list[dict]] = {k: [] for k in want}
    errors: list[str] = []
    for k, fn in (("assigned", assigned), ("mentioned", mentioned), ("created", created)):
        try:
            found[k] = fn(base, token)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                raise
            errors.append(f"{dict(GROUPS)[k]}：{e.message}")
    per = [k for k in want if k in ("pending", "unassigned", "anomaly")]
    if per:
        uniq = list(dict.fromkeys(p for p in pids if p))
        if len(uniq) > PROJECT_MAX:
            errors.append(f"加入 App 的 GitLab 專案超過 {PROJECT_MAX} 個，待確認等分組只查前 {PROJECT_MAX} 個")
        for pid in uniq[:PROJECT_MAX]:
            try:
                for k, items in project_groups(base, token, pid, per).items():
                    found[k] += items
            except gitlab.GitLabError as e:
                if e.kind == "unauthorized":
                    raise
                errors.append(f"{pid}：{e.message}")
        for k in per:
            found[k] = _sorted(found[k])
    return {"groups": [{"key": k, "name": dict(GROUPS)[k], "items": found[k]} for k in want], "errors": errors}


# ── 未讀（inbox.json：{gitlab 位址: {key: 看過時的 updated_at}}）──────

def mark_unread(result: dict, seen: dict | None) -> tuple[dict, dict]:
    """依 seen 標記 unread，回 (結果含 unread 數, 新的 seen)。seen 為 None（這台 GitLab 第一次查）時全部當已讀作為基準。"""
    first = seen is None
    seen = dict(seen or {})
    keys: dict[str, str] = {}
    for g in result["groups"]:
        for x in g["items"]:
            keys[x["key"]] = x["updated_at"]
            x["unread"] = (not first) and x["updated_at"] > seen.get(x["key"], "")
        g["unread"] = sum(1 for x in g["items"] if x["unread"])
    if first:
        seen = dict(keys)
    unread = {x["key"] for g in result["groups"] for x in g["items"] if x["unread"]}
    return {**result, "unread": len(unread), "count": len(keys)}, trim(seen)


def trim(seen: dict) -> dict:
    if len(seen) <= SEEN_MAX:
        return seen
    return dict(sorted(seen.items(), key=lambda kv: str(kv[1]), reverse=True)[:SEEN_MAX])


def mark_seen(seen: dict | None, key: str, updated_at: str) -> dict:
    seen = dict(seen or {})
    if isinstance(key, str) and key and isinstance(updated_at, str) and updated_at > seen.get(key, ""):
        seen[key] = updated_at
    return trim(seen)
