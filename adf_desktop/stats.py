"""議題統計（設計 13.25）：目前狀況、每週趨勢、各階段處理時間、各狀態停留時間與 CSV 匯出。只讀 GitLab，不寫入。"""
from __future__ import annotations

import csv
import io
import statistics
from datetime import datetime, timedelta, timezone, tzinfo

from . import gitlab, tickets

PERIODS = (30, 90, 180)
DEFAULT_PERIOD = 90
PROJECT_MAX = tickets.CROSS_PROJECT_MAX
CARDS_MAX = 500     # 每個專案最多讀幾張（未關閉 ＋ 期間內有更新的已關閉）
EVENTS_MAX = 300    # 處理時間：最多讀幾張單的 label event（依建立時間由新到舊）
DAY = 86400.0

STAGES = [("confirm", "確認時間"), ("start", "開工時間"), ("work", "處理時間"), ("accept", "驗收時間")]
DWELL_KEYS = ["new", "need-info", "confirmed", "in-progress", "waiting", "done"]
_STATUS_NAMES = dict(tickets.STATUSES)
_OPEN_KEYS = ("new", "need-info", "confirmed", "in-progress", "waiting")


class Cancelled(Exception):
    """使用者按了取消。"""


def _dt(s) -> datetime | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo


def late_days(card: dict, key: str, cfg: dict, now: datetime, tz: tzinfo | None = None) -> int:
    """未完成的單的逾期天數，否則 0；與畫面的 tkLate 相同（設計 13.23）：
    期望完成日（當天不算逾期，本地時間）→ 子類處理天數 → 類型處理天數（都是日曆天）。"""
    if card.get("anomaly") or key not in _OPEN_KEYS:
        return 0
    due = card.get("due") or ""
    if due:
        try:
            y, m, d = (int(x) for x in due.split("-"))
            end = datetime(y, m, d, tzinfo=tz or _local_tz()) + timedelta(days=1)
        except ValueError:
            return 0
        return 0 if now < end else int((now - end).total_seconds() // DAY) + 1
    cfg = cfg or {}
    days = ((card.get("subtype") and (cfg.get("due_days_subtype") or {}).get(card["subtype"]))
            or (cfg.get("due_days") or {}).get(card.get("type")))
    created = _dt(card.get("created_at"))
    if not days or created is None:
        return 0
    age = int((now - created).total_seconds() // DAY)
    return age - days if age > days else 0


def _status_events(events: list | None) -> list[tuple]:
    """adf-status 的 label event → [(時間, id, action, 狀態)]，依時間排序（GitLab 回的順序不一定可靠）。"""
    out = []
    for e in events or []:
        if not isinstance(e, dict) or e.get("action") not in ("add", "remove"):
            continue
        lab = e.get("label") if isinstance(e.get("label"), dict) else {}
        name = lab.get("name")
        t = _dt(e.get("created_at"))
        if not isinstance(name, str) or not name.startswith("adf-status::") or t is None:
            continue
        out.append((t, e.get("id") if isinstance(e.get("id"), int) else 0, e["action"], name[len("adf-status::"):]))
    out.sort(key=lambda x: (x[0], x[1]))
    return out


def timeline(issue: dict, events: list | None, status: str | None, now: datetime) -> dict:
    """一張單的各階段天數與各狀態停留天數（純函式，設計 13.7.5、13.25）。
    status 是目前（已決定的）狀態；不處理（rejected）的單不算，回空的結果。"""
    out: dict = {"stages": {}, "dwell": {}}
    if status == "rejected":
        return out
    evs = _status_events(events)
    created, closed = _dt(issue.get("created_at")), _dt(issue.get("closed_at"))
    is_closed = issue.get("state") == "closed"

    def first(v):
        return next((t for t, _i, a, s in evs if a == "add" and s == v), None)

    conf, prog = first("confirmed"), first("in-progress")
    done = next((t for t, _i, a, s in reversed(evs) if a == "add" and s == "done"), None)
    pairs = {"confirm": (created, conf), "start": (conf, prog), "work": (prog, done),
             "accept": (done, closed if is_closed and status == "closed" else None)}
    for k, (a, b) in pairs.items():
        if a is not None and b is not None and b >= a:
            out["stages"][k] = (b - a).total_seconds() / DAY
    end = (closed or _dt(issue.get("updated_at")) or now) if is_closed else now
    since: dict = {}
    total: dict = {}
    for t, _i, a, s in evs:
        if a == "add" and s not in since:
            since[s] = t
        elif a == "remove" and s in since:
            total[s] = total.get(s, 0.0) + max(0.0, (t - since.pop(s)).total_seconds())
    for s, t in since.items():
        total[s] = total.get(s, 0.0) + max(0.0, (end - t).total_seconds())
    out["dwell"] = {s: v / DAY for s, v in total.items() if s in DWELL_KEYS}
    return out


def week_start(t: datetime, tz: tzinfo) -> str:
    d = t.astimezone(tz).date()
    return (d - timedelta(days=d.weekday())).isoformat()


def _weeks(start: datetime, now: datetime, tz: tzinfo) -> list[str]:
    a = datetime.fromisoformat(week_start(start, tz)).date()
    b = datetime.fromisoformat(week_start(now, tz)).date()
    out = []
    while a <= b:
        out.append(a.isoformat())
        a += timedelta(days=7)
    return out


def _summary(vals: list[float]) -> dict:
    if not vals:
        return {"count": 0, "median": None, "mean": None}
    return {"count": len(vals), "median": round(statistics.median(vals), 1), "mean": round(statistics.fmean(vals), 1)}


def _count(rows: list[dict], key, name) -> list[dict]:
    agg: dict = {}
    for r in rows:
        k = key(r)
        a = agg.setdefault(k, {"key": k, "name": name(r), "count": 0, "late": 0})
        a["count"] += 1
        a["late"] += 1 if r["late"] else 0
    return sorted(agg.values(), key=lambda x: (-x["count"], x["name"]))


def _fetch_project(base: str, token: str, pid: str, after: str) -> tuple[list, bool, dict, str | None]:
    common = {"labels": "adf::ticket", "order_by": "updated_at", "sort": "desc"}
    items, more = tickets._fetch(base, token, pid, {**common, "state": "opened"}, CARDS_MAX)
    if len(items) < CARDS_MAX:
        closed, more_closed = tickets._fetch(base, token, pid, {**common, "state": "closed", "updated_after": after},
                                             CARDS_MAX - len(items))
        items += closed
        more = more or more_closed
    try:
        conf = tickets.read_config(base, token, pid)
        cfg, problem = conf["config"], conf.get("problem")
    except gitlab.GitLabError as e:
        if e.kind == "unauthorized":
            raise
        cfg, problem = tickets.default_config(), f"讀不到議題單設定（{e.message}），使用 App 內建預設"
    return items, more, cfg, problem


def collect(base: str, token: str, pids: list[str], days: int = DEFAULT_PERIOD, now: datetime | None = None,
            tz: tzinfo | None = None, cache: dict | None = None, progress=None, cancelled=None) -> dict:
    """統計加入 App 的 GitLab 專案（已去重，最多 PROJECT_MAX 個）的議題單。
    cache：{(專案, 單號, updated_at): label event 或 None}，App 開著時共用（只在記憶體）。
    progress(phase, n, total)：讀取進度；cancelled()：回 True 時停止並拋 Cancelled。
    單一專案的錯誤記在 errors，不影響其他專案；401 往上拋。"""
    now = now or datetime.now(timezone.utc)
    tz = tz or _local_tz()
    days = days if days in PERIODS else DEFAULT_PERIOD
    cache = cache if cache is not None else {}
    progress = progress or (lambda *_a: None)

    def check():
        if cancelled and cancelled():
            raise Cancelled()

    start = now - timedelta(days=days)
    after = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    seen: set = set()
    uniq = [p for p in pids if isinstance(p, str) and p and not (p.lower() in seen or seen.add(p.lower()))]
    notes, errors, projects = [], [], []
    if len(uniq) > PROJECT_MAX:
        notes.append(f"加入 App 的 GitLab 專案超過 {PROJECT_MAX} 個，只統計前 {PROJECT_MAX} 個")
    uniq = uniq[:PROJECT_MAX]
    fetched = []  # (pid, items, cfg)
    for n, pid in enumerate(uniq):
        check()
        progress("issues", n, len(uniq))
        try:
            items, more, cfg, problem = _fetch_project(base, token, pid, after)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                raise
            msg = {"forbidden": "沒有權限", "not_found": "找不到這個專案，或你不是成員"}.get(e.kind, e.message)
            errors.append(f"{pid}：{msg}")
            continue
        if more:
            notes.append(f"{pid}：只統計最近更新的 {CARDS_MAX} 張")
        if problem:
            notes.append(f"{pid}：{problem}")
        items = [x for x in items if isinstance(x, dict) and x.get("iid") is not None]
        fetched.append((pid, items, cfg))
    progress("issues", len(uniq), len(uniq))

    # 處理時間：期間內建立的單，依建立時間由新到舊，最多 EVENTS_MAX 張讀 label event
    cands = [(pid, it) for pid, items, _c in fetched for it in items
             if (_dt(it.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)) >= start]
    cands.sort(key=lambda x: x[1].get("created_at") or "", reverse=True)
    ev_info = {"limit": EVENTS_MAX, "candidates": len(cands), "read": 0, "cached": 0, "failed": 0}
    if len(cands) > EVENTS_MAX:
        notes.append(f"期間內建立的單有 {len(cands)} 張，處理時間只統計最近建立的 {EVENTS_MAX} 張")
    cands = cands[:EVENTS_MAX]
    events: dict = {}  # (pid, iid) → label event 或 None
    for n, (pid, it) in enumerate(cands):
        check()
        progress("events", n, len(cands))
        key = (pid.lower(), it["iid"], it.get("updated_at") or "")
        if key in cache:
            ev_info["cached"] += 1
        else:
            cache[key] = tickets.label_events(base, token, pid, it["iid"])
            ev_info["read"] += 1
        events[(pid, it["iid"])] = cache[key]
        if cache[key] is None:
            ev_info["failed"] += 1
    progress("events", len(cands), len(cands))
    timed = {(pid, it["iid"]) for pid, it in cands}

    budget = [tickets.RESOLVE_MAX]  # 不在處理時間範圍、但有重複狀態值的單：與看板相同的上限
    rows: list[dict] = []
    for pid, items, cfg in fetched:
        check()
        extra = [it for it in items if (pid, it["iid"]) not in events]
        dup, skipped = tickets._board_events(base, token, pid, extra, budget)
        evmap = {**dup, **{it["iid"]: events[(pid, it["iid"])] for it in items if (pid, it["iid"]) in events}}
        raw = {it["iid"]: it for it in items}
        name = pid.rsplit("/", 1)[-1]
        prefix = cfg.get("ticket_prefix") or ""
        for col in tickets.columns(items, evmap, skipped):
            for k in col["cards"]:
                it = raw[k["iid"]]
                status = None if col["key"] == "unknown" else (
                    tickets._status_of(tickets.resolve([x for x in it.get("labels") or [] if isinstance(x, str)],
                                                       evmap.get(k["iid"], []))["labels"])[0])
                tl = timeline(it, evmap.get(k["iid"]), status, now) if (pid, k["iid"]) in timed and evmap.get(k["iid"]) is not None else None
                rows.append({
                    "project": pid, "project_name": name, "iid": k["iid"], "no": f"{prefix}-{k['iid']}" if prefix else f"#{k['iid']}",
                    "title": k["title"], "type": k["type"], "type_name": k["type_name"],
                    "subtype": k["subtype"], "subtype_name": k["subtype_name"],
                    "from": k["from"], "from_name": k["from_name"], "col": col["key"], "status_name": col["name"],
                    "state": k["state"], "assignee": k["assignee"], "modules": k["modules"],
                    "created_at": k["created_at"], "closed_at": it.get("closed_at") or "",
                    "late": late_days(k, col["key"], cfg, now, tz) if k["state"] == "opened" else 0,
                    "timed": tl is not None, "stages": (tl or {}).get("stages", {}), "dwell": (tl or {}).get("dwell", {}),
                    "rejected": status == "rejected", "web_url": k["web_url"]})
        projects.append({"path": pid, "name": name, "count": len(items), "config": cfg})
    return {"days": days, "start": start.isoformat(timespec="seconds"), "fetched_at": now.isoformat(timespec="seconds"),
            "projects": projects, "notes": notes, "errors": errors, "events": ev_info, "rows": rows,
            **summarize(rows, start, now, tz)}


def summarize(rows: list[dict], start: datetime, now: datetime, tz: tzinfo) -> dict:
    """明細 → 目前狀況、每週趨勢、處理時間、停留時間。"""
    opened = [r for r in rows if r["state"] == "opened"]
    order = {k: i for i, (k, _n) in enumerate([("unknown", ""), *tickets.STATUSES])}
    by_status = sorted(_count(opened, lambda r: r["col"], lambda r: r["status_name"]), key=lambda x: order.get(x["key"], 99))
    current = {
        "total": len(opened), "late": sum(1 for r in opened if r["late"]),
        "by_status": by_status,
        "by_type": _count(opened, lambda r: f"{r['type']}/{r['subtype']}" if r["subtype"] else r["type"],
                          lambda r: r["type_name"] + (f"／{r['subtype_name']}" if r["subtype"] else "")),
        "by_from": _count(opened, lambda r: r["from"], lambda r: r["from_name"] or "未標示"),
        "by_assignee": _count(opened, lambda r: r["assignee"], lambda r: r["assignee"]),
        "by_module": _count([{**r, "m": m} for r in opened for m in (r["modules"] or [""])],
                            lambda r: r["m"], lambda r: r["m"] or "未指定"),
        "by_project": _count(opened, lambda r: r["project"], lambda r: r["project_name"]),
    }
    weeks = {w: {"week": w, "created": 0, "closed": 0} for w in _weeks(start, now, tz)}
    for r in rows:
        c = _dt(r["created_at"])
        if c and start <= c <= now and week_start(c, tz) in weeks:
            weeks[week_start(c, tz)]["created"] += 1
        d = _dt(r["closed_at"]) if r["state"] == "closed" else None
        if d and start <= d <= now and week_start(d, tz) in weeks:
            weeks[week_start(d, tz)]["closed"] += 1
    timed = [r for r in rows if r["timed"] and not r["rejected"]]
    phases = []
    for kind, kname in [("", "全部"), *tickets.TYPES.items()]:
        rs = [r for r in timed if not kind or r["type"] == kind]
        phases.append({"type": kind, "type_name": kname, "count": len(rs),
                       "stages": [{"key": k, "name": n, **_summary([r["stages"][k] for r in rs if k in r["stages"]])}
                                  for k, n in STAGES]})
    dwell = [{"key": k, "name": _STATUS_NAMES[k], **_summary([r["dwell"][k] for r in timed if k in r["dwell"]])}
             for k in DWELL_KEYS]
    return {"current": current, "trend": list(weeks.values()), "phases": phases, "dwell": dwell,
            "timed": len(timed), "rejected": sum(1 for r in rows if r["timed"] and r["rejected"])}


# ── CSV（UTF-8 BOM，Excel 直接開）────────────────────────

def _days(v) -> str:
    return "" if v is None else f"{v:.1f}"


def _local(s: str, tz: tzinfo) -> str:
    d = _dt(s)
    return d.astimezone(tz).strftime("%Y-%m-%d %H:%M") if d else ""


def _csv(rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for r in rows:
        # 開頭是 = + - @ 的文字在 Excel 會被當成公式：前面加 ' 當成文字
        w.writerow([("'" + c) if isinstance(c, str) and c[:1] in ("=", "+", "-", "@") else c for c in r])
    return "\ufeff" + buf.getvalue()


def detail_csv(result: dict, tz: tzinfo | None = None) -> str:
    tz = tz or _local_tz()
    head = ["專案", "單號", "標題", "類型", "子類", "來源", "狀態", "GitLab", "負責人", "Module", "建立", "結案",
            *[n + "（天）" for _k, n in STAGES], "逾期天數", "網址"]
    out = [head]
    for r in result.get("rows") or []:
        out.append([r["project"], r["no"], r["title"], r["type_name"], r["subtype_name"], r["from_name"], r["status_name"],
                    "已關閉" if r["state"] == "closed" else "開啟中", r["assignee"], "、".join(r["modules"] or []),
                    _local(r["created_at"], tz), _local(r["closed_at"], tz) if r["state"] == "closed" else "",
                    *[_days(r["stages"].get(k)) for k, _n in STAGES], r["late"] or "", r["web_url"]])
    return _csv(out)


def summary_csv(result: dict) -> str:
    cur = result.get("current") or {}
    out: list[list] = [["議題統計", f"最近 {result.get('days')} 天", f"讀取時間 {result.get('fetched_at', '')}"], [],
                       ["目前狀況（未關閉的單）", "張數", "逾期"], ["合計", cur.get("total", 0), cur.get("late", 0)]]
    for title, key in [("狀態", "by_status"), ("類型", "by_type"), ("來源", "by_from"), ("負責人", "by_assignee"),
                       ("Module", "by_module"), ("專案", "by_project")]:
        out += [[], [title, "張數", "逾期"]] + [[x["name"], x["count"], x["late"]] for x in cur.get(key) or []]
    out += [[], ["每週（週一起）", "新增", "結案"]] + [[w["week"], w["created"], w["closed"]] for w in result.get("trend") or []]
    out += [[], ["處理時間（天）", "類型", "張數", "中位數", "平均"]]
    for p in result.get("phases") or []:
        out += [[s["name"], p["type_name"], s["count"], _days(s["median"]), _days(s["mean"])] for s in p["stages"]]
    out += [[], ["各狀態停留（天）", "張數", "中位數", "平均"]]
    out += [[d["name"], d["count"], _days(d["median"]), _days(d["mean"])] for d in result.get("dwell") or []]
    for line in (result.get("errors") or []) + (result.get("notes") or []):
        out.append([line])
    return _csv(out)
