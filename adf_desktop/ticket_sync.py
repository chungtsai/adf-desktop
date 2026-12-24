"""議題單：自動回填進度（設計 13.21）。

本機 ADF 報告看到的 Work Item 對應與階段進度，用固定範本寫回 GitLab 的議題單（結構區塊 work_items、留言、
adf-status 標籤）。回填內容的判斷（plan）是純函式；寫入（write）只在呼叫端確認後才做。
不經 AI、不帶對話內容、檔案路徑或程式碼。
"""
from __future__ import annotations

import hashlib
import json
import re

from . import gitlab, tickets

HEAD = "〔ADF Desktop 自動回填〕"
MODES = ("preview", "auto", "off")
DEFAULT_MODE = "preview"
SYNC_STATUSES = ("confirmed", "in-progress", "waiting")  # 其他狀態一律不回填，只照 13.19 顯示
FINISHED = ("done", "passed", "not_applicable")
NOTE_LIMIT = 200  # 去重時最多讀幾則留言（由新到舊）
BLOCKER_MAX = 100
NO_PERMISSION = "沒有權限回填 #{iid}"
NOT_SYNCED_MSG = "本機尚未與 GitLab 同步，暫不回填進度"
_WI_NONE = ("", "CHANGE_ME")
_EVENT_ID = re.compile(r"[A-Za-z0-9._:>-]{1,300}")


def _one(text, limit: int = 80) -> str:
    t = " ".join(str(text or "").split()).replace("<!--", "").replace("-->", "")
    return t[:limit]


# ── 本機報告 → 每張單對應到的 Module ──────────────────

def entries_by_ticket(modules: list[dict], prefix: str = "") -> dict[int, list[dict]]:
    """本機 ADF 報告（project.summarize 的 modules）→ {單號: [這張單對應到的 Module 目前狀態]}。
    只收 Work Item 的 title 指向單號的 Module（沒有對應就不呼叫 GitLab）。"""
    out: dict[int, list[dict]] = {}
    for m in modules or []:
        mid = m.get("id")
        wi = str(m.get("work_item_id") or "").strip()
        if not isinstance(mid, str) or not mid or wi in _WI_NONE:
            continue
        iid = tickets.wi_ref(m.get("title"), prefix)
        if not iid:
            continue
        stages = [s for s in m.get("stages") or [] if isinstance(s, dict) and s.get("key")]
        keys = [s["key"] for s in stages]
        cur = m.get("current_key") or ""
        finished = bool(stages) and not cur
        pos = len(keys) if finished else (keys.index(cur) if cur in keys else None)
        if pos is None:
            continue
        out.setdefault(iid, []).append({
            "module": mid, "wi": _one(wi, 40), "keys": keys, "labels": {s["key"]: s.get("label") or s["key"] for s in stages},
            "states": {s["key"]: s.get("state") for s in stages}, "current": cur, "pos": pos, "finished": finished,
            "verdict": m.get("verdict"),
            "gates": [g for g in m.get("gates") or [] if isinstance(g, dict) and g.get("id")],
            "blockers": [b for b in m.get("blockers") or [] if isinstance(b, str) and b.strip()]})
    return out


# ── 單上已經寫過的事件 ─────────────────────────────

def parse_events(notes: list[dict]) -> dict[str, dict]:
    """留言最後一行的事件標記 → {事件 id: {id, stage, note_id, created_at, author}}（同 id 多則時留言編號最小的）。"""
    out: dict[str, dict] = {}
    for n in notes or []:
        body = (n.get("body") or "") if isinstance(n, dict) else ""
        m = tickets.EVENT_RE.search(body)
        if not m:
            continue
        try:
            d = json.loads(m.group(1))
        except (ValueError, RecursionError):
            continue
        eid = d.get("id") if isinstance(d, dict) else None
        if not isinstance(eid, str) or not _EVENT_ID.fullmatch(eid):
            continue
        nid = n.get("id") if isinstance(n.get("id"), int) else 0
        cur = out.get(eid)
        if cur is None or nid < cur["note_id"]:
            out[eid] = {"id": eid, "stage": d.get("stage") if isinstance(d.get("stage"), str) else "", "note_id": nid,
                        "created_at": n.get("created_at") or "", "author": tickets._person(n.get("author"))}
    return out


def work_items_of(meta: dict | None, labels: list[str]) -> list[dict]:
    """結構區塊的 work_items → [{module, id}]；舊的 "work_item" 字串轉換（Module 取單上唯一的標籤，有多個時捨棄）。"""
    meta = meta if isinstance(meta, dict) else {}
    out: list[dict] = []
    raw = meta.get("work_items")
    if isinstance(raw, list):
        for w in raw:
            if isinstance(w, dict) and isinstance(w.get("module"), str) and isinstance(w.get("id"), str):
                if {"module": w["module"], "id": w["id"]} not in out:
                    out.append({"module": w["module"], "id": w["id"]})
        return out
    old = meta.get("work_item")
    mods = tickets.modules_of(labels)
    if isinstance(old, str) and old.strip() and old.strip() not in _WI_NONE and len(mods) == 1:
        out.append({"module": mods[0], "id": old.strip()})
    return out


# ── 該寫的事件 ─────────────────────────────────────

def _marker(eid: str, by: str, stage: str = "") -> str:
    d = {"id": eid, "by": by}
    if stage:
        d["stage"] = stage
    return "<!-- adf-desktop:event " + json.dumps(d, ensure_ascii=False, separators=(",", ":")).replace("-->", "--\\u003e") + " -->"


def note_text(text: str, eid: str, by: str, stage: str = "") -> str:
    """留言：固定的開頭、內容、最後一行事件標記（去重用）。"""
    return f"{HEAD}\n{text}\n\n{_marker(eid, by, stage)}"


def _stage_label(e: dict, key: str) -> str:
    return _one(e["labels"].get(key) or key, 40)


def _wait_of(e: dict) -> dict | None:
    """等待 Human：目前階段等簽核，或所有階段完成但結案預檢要 Human；否則 None。"""
    m, wi = e["module"], e["wi"]
    if not e["finished"] and e["states"].get(e["current"]) == "review":
        return {"id": f"wait:{m}:{wi}:{e['current']}", "text": f"等待 Human：{_stage_label(e, e['current'])}審查核准"}
    if e["finished"] and e["verdict"] == "HUMAN_REQUIRED":
        gs = [g for g in e["gates"] if g.get("state") == "HUMAN"]
        key = "+".join(_one(g["id"], 20) for g in gs) or "close"
        names = "、".join(f"{_one(g['id'], 20)} {_one(g.get('name'), 30)}".strip() for g in gs)
        return {"id": f"wait:{m}:{wi}:{key}", "text": "等待 Human：結案確認" + (f"（{names}）" if names else "")}
    return None


def _block_of(e: dict) -> dict | None:
    m, wi = e["module"], e["wi"]
    gs = [g for g in e["gates"] if g.get("state") == "BLOCKED"]
    if e["verdict"] == "BLOCKED" or gs or e["blockers"]:
        if gs:
            key, what = _one(gs[0]["id"], 20), f"{_one(gs[0]['id'], 20)} {_one(gs[0].get('name'), 30)}".strip()
        elif e["blockers"]:
            key, what = "blocker-" + hashlib.sha1(e["blockers"][0].encode("utf-8")).hexdigest()[:8], _one(e["blockers"][0], BLOCKER_MAX)
        else:
            key, what = "verdict", "結案預檢被阻擋"
        return {"id": f"block:{m}:{wi}:{key}", "text": f"被阻擋：{what}"}
    return None


def plan(ticket: dict, notes: list[dict], entries: list[dict], by: str = "ADF Desktop") -> dict:
    """這張單該寫的事件（純函式）。ticket：{iid, status, state, work_items, updated_at}；notes：非系統留言；
    entries：這張單對應到的 Module 目前狀態（entries_by_ticket）。
    回 {iid, updated_at, events: [...], status: {id, from, to, text} | None}；event：
    {id, kind(map|stage|wait|block|done), module, wi, text, stage, write_note, add_work_item}。"""
    out = {"iid": ticket.get("iid"), "updated_at": ticket.get("updated_at") or "", "events": [], "status": None}
    status = ticket.get("status")
    if ticket.get("state") == "closed" or status not in SYNC_STATUSES or not entries:
        return out
    seen = parse_events(notes)
    have = {(w["module"], w["id"]) for w in ticket.get("work_items") or []}
    events: list[dict] = []
    waiting = behind = False
    groups = set(have)
    done_groups = {(e["module"], e["wi"]) for e in entries if f"done:{e['module']}:{e['wi']}" in seen}
    done_groups |= {(w["module"], w["id"]) for w in ticket.get("work_items") or [] if f"done:{w['module']}:{w['id']}" in seen}
    for e in entries:
        m, wi = e["module"], e["wi"]
        key = (m, wi)
        groups.add(key)
        recs = [e["keys"].index(v["stage"]) for k, v in seen.items()
                if (k == f"map:{m}:{wi}" or k.startswith(f"stage:{m}:{wi}:")) and v["stage"] in e["keys"]]
        rec = max(recs) if recs else None
        if rec is not None and e["pos"] < rec:  # 退回重做、舊分支：不寫，也不改狀態
            behind = True
            continue
        cur_label = "已完成全部階段" if e["finished"] else _stage_label(e, e["current"])
        mid = f"map:{m}:{wi}"
        new_note, new_item = mid not in seen, key not in have
        if new_note or new_item:
            stage_key = e["current"] if not e["finished"] else (e["keys"][-1] if e["keys"] else "")
            events.append({"id": mid, "kind": "map", "module": m, "wi": wi, "stage": stage_key, "write_note": new_note,
                           "add_work_item": new_item, "text": f"對應 Work Item：{m} / {wi}（目前：{cur_label}）"})
            if new_note:
                rec = e["pos"] if not e["finished"] else rec
        if rec is not None and not e["finished"] and e["pos"] > rec:
            done = [_stage_label(e, k) for k in e["keys"][rec:e["pos"]]]
            sid = f"stage:{m}:{wi}:{e['keys'][rec]}>{e['current']}"
            if sid not in seen:
                events.append({"id": sid, "kind": "stage", "module": m, "wi": wi, "stage": e["current"], "write_note": True,
                               "add_work_item": False,
                               "text": f"進度：{m} / {wi}　{'、'.join(done)} 已完成 → {cur_label}"})
        w = _wait_of(e)
        b = _block_of(e)
        if w or b:
            waiting = True
        for x, kind in ((w, "wait"), (b, "block")):
            if x and x["id"] not in seen:
                events.append({"id": x["id"], "kind": kind, "module": m, "wi": wi, "stage": "", "write_note": True,
                               "add_work_item": False, "text": f"{x['text']}（{m} / {wi}）"})
        if e["finished"] and e["verdict"] == "READY":
            did = f"done:{m}:{wi}"
            done_groups.add(key)
            if did not in seen:
                events.append({"id": did, "kind": "done", "module": m, "wi": wi, "stage": "", "write_note": True,
                               "add_work_item": False, "text": f"{m} / {wi} 已完成 ADF 結案，請提出人驗收"})
    out["events"] = events
    if not behind:
        target = "waiting" if waiting else ("done" if groups and groups <= done_groups else "in-progress")
        if target != status:
            names = tickets._STATUS_NAMES
            out["status"] = {"id": f"status:{ticket.get('iid')}:{status}>{target}", "from": status, "to": target,
                             "text": f"狀態：{names.get(status, status)} → {names.get(target, target)}"}
    for ev in events:
        ev["body"] = note_text(ev["text"], ev["id"], by, ev["stage"]) if ev["write_note"] else ""
    return out


def drop_skipped(p: dict, skipped) -> dict:
    """略過過的事件（本機記下的 id）不再提示。"""
    skipped = set(skipped or [])
    st = p["status"] if p["status"] and p["status"]["id"] not in skipped else None
    return {**p, "events": [e for e in p["events"] if e["id"] not in skipped], "status": st}


def empty(p: dict) -> bool:
    return not p["events"] and not p["status"]


def item_ids(p: dict) -> list[str]:
    return [e["id"] for e in p["events"]] + ([p["status"]["id"]] if p["status"] else [])


# ── 讀單、寫回 ─────────────────────────────────────

def load(base: str, token: str, pid: str, iid: int) -> tuple[dict, list[dict], dict]:
    """(issue, 非系統留言（由新到舊、最多 NOTE_LIMIT 則）, ticket)；單不存在或不是議題單時拋 GitLabError。"""
    issue = tickets._issue(base, token, pid, iid)
    raw = tickets._paged(base, token, f"/projects/{tickets._pid(pid)}/issues/{int(iid)}/notes",
                         {"sort": "desc", "per_page": 100}, max_pages=2)
    notes = [n for n in raw if isinstance(n, dict) and not n.get("system")][:NOTE_LIMIT]
    res = tickets._resolved(base, token, pid, issue)
    labels, status, _r, state, _a = tickets._view(issue, res)
    meta = tickets._block_of(issue.get("description") or "")
    ticket = {"iid": issue.get("iid"), "title": issue.get("title", ""), "status": status, "state": state,
              "updated_at": issue.get("updated_at") or "", "work_items": work_items_of(meta, labels),
              "labels": labels, "res": res}
    return issue, notes, ticket


def collect(base: str, token: str, pid: str, by_iid: dict[int, list[dict]], by: str, skipped=()) -> tuple[list[dict], list[dict]]:
    """每張有對應的單算出要回填的事件 → (有事件的 plan 清單, 錯誤清單)。找不到單、不是議題單的略過；403 記下。"""
    plans, errors = [], []
    for iid in sorted(by_iid):
        try:
            _issue, notes, t = load(base, token, pid, iid)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                raise
            if e.kind == "forbidden":
                errors.append({"iid": iid, "error": NO_PERMISSION.format(iid=iid)})
            continue
        p = drop_skipped(plan(t, notes, by_iid[iid], by), skipped)
        if not empty(p):
            plans.append({**p, "title": t["title"]})
    return plans, errors


def _own_block(issue: dict, labels: list[str], by: str) -> dict:
    meta = tickets._block_of(issue.get("description") or "")
    if meta is not None:
        return dict(meta)
    froms = [x[len("adf-from::"):] for x in labels if x.startswith("adf-from::")]  # 讀不到結構區塊：依標籤重建（13.7.2）
    kinds = [x[len("adf-type::"):] for x in labels if x.startswith("adf-type::") and x[len("adf-type::"):] in tickets.TYPES]
    meta = {"format": 1, "from": froms[0] if len(froms) == 1 and froms[0] in tickets.ALL_FROM else "other", "app": by}
    if len(kinds) == 1:
        meta["type"] = kinds[0]
    return meta


def write(base: str, token: str, pid: str, iid: int, entries: list[dict], ids, seen_updated_at: str | None,
          by: str) -> dict:
    """依目前的本機狀態重算這張單的事件，只寫 ids 內的（None＝全部）。seen_updated_at 與單目前的不同時回 conflict、不寫。
    回 {ok, written: [事件 id], status: 新狀態|None, error?, conflict?}；403 回 error「沒有權限回填」，不拋出。"""
    try:
        issue, notes, t = load(base, token, pid, iid)
        if seen_updated_at is not None and t["updated_at"] != seen_updated_at:
            return {"ok": False, "conflict": True, "error": tickets.CONFLICT_MSG, "written": [], "status": None}
        p = plan(t, notes, entries, by)
        want = None if ids is None else set(ids)
        evs = [e for e in p["events"] if want is None or e["id"] in want]
        st = p["status"] if p["status"] and (want is None or p["status"]["id"] in want) else None
        if not evs and not st:
            return {"ok": True, "written": [], "status": None}
        put: dict = {}
        adds = [e for e in evs if e["add_work_item"]]
        if adds:
            meta = _own_block(issue, t["labels"], by)
            items = work_items_of(meta, t["labels"])
            for e in adds:
                w = {"module": e["module"], "id": e["wi"]}
                if w not in items:
                    items.append(w)
            meta.pop("work_item", None)
            meta["work_items"] = items
            put["description"] = tickets._strip_block(issue.get("description") or "") + "\n\n" + tickets._block_line(meta)
        if st:
            new = f"adf-status::{st['to']}"
            if any(r["result"] == "forbidden" for r in tickets.ensure_labels(base, token, pid, [new])):
                raise gitlab.GitLabError("labels", tickets.LABEL_MSG)
            put["add_labels"] = new
            old = [x for x in t["labels"] if x.startswith("adf-status::") and x != new]
            if old:
                put["remove_labels"] = ",".join(old)
        tickets._add_extra(put, t["res"])
        if put:
            gitlab.api(base, token, "PUT", f"/projects/{tickets._pid(pid)}/issues/{int(iid)}", body=put)
        mine: dict[str, int] = {}
        for e in evs:
            if e["write_note"]:
                r, _h = gitlab.api(base, token, "POST", f"/projects/{tickets._pid(pid)}/issues/{int(iid)}/notes",
                                   body={"body": e["body"]})
                mine[e["id"]] = r.get("id") if isinstance(r, dict) and isinstance(r.get("id"), int) else 0
        _dedupe(base, token, pid, iid, mine)
        return {"ok": True, "written": [e["id"] for e in evs] + ([st["id"]] if st else []), "status": st["to"] if st else None}
    except gitlab.GitLabError as e:
        if e.kind == "unauthorized":
            raise
        if e.kind == "forbidden":
            return {"ok": False, "error": NO_PERMISSION.format(iid=iid), "written": [], "status": None}
        return {"ok": False, "error": e.message, "written": [], "status": None}


def _dedupe(base: str, token: str, pid: str, iid: int, mine: dict[str, int]) -> None:
    """寫完再讀一次：同一事件 id 有多則時保留留言編號最小的，其他若是自己這次寫的就刪除。"""
    if not mine:
        return
    try:
        raw = tickets._paged(base, token, f"/projects/{tickets._pid(pid)}/issues/{int(iid)}/notes",
                             {"sort": "desc", "per_page": 100}, max_pages=2)
    except gitlab.GitLabError as e:
        if e.kind == "unauthorized":
            raise
        return
    first = parse_events([n for n in raw if isinstance(n, dict) and not n.get("system")][:NOTE_LIMIT])
    for eid, nid in mine.items():
        keep = first.get(eid)
        if nid and keep and keep["note_id"] and keep["note_id"] < nid:
            try:
                gitlab.api(base, token, "DELETE", f"/projects/{tickets._pid(pid)}/issues/{int(iid)}/notes/{nid}")
            except gitlab.GitLabError as e:
                if e.kind == "unauthorized":
                    raise


def last_sync(notes: list[dict]) -> dict | None:
    """最近一則帶事件標記的留言 → {at, author}（詳細視窗「最後同步」）。"""
    best = None
    for v in parse_events(notes).values():
        if best is None or (v["created_at"], v["note_id"]) > (best["created_at"], best["note_id"]):
            best = v
    return {"at": best["created_at"], "author": best["author"]} if best else None
