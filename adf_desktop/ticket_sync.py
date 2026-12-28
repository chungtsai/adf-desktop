"""議題單：自動回填進度（設計 13.21）。

本機 ADF 報告看到的 Work Item 對應與階段進度，用固定範本寫回 GitLab 的議題單（結構區塊 work_items、留言、
adf-status 標籤）。回填內容的判斷（plan）是純函式；寫入（write）只在呼叫端確認後才做。
不經 AI、不帶對話內容、檔案路徑或程式碼。
"""
from __future__ import annotations

import hashlib
import json
import re

from . import gitlab, stats, tickets

HEAD = "〔ADF Desktop 自動回填〕"
MODES = ("preview", "auto", "off")
DEFAULT_MODE = "preview"
SYNC_STATUSES = ("confirmed", "in-progress", "waiting")  # 其他狀態一律不回填，只照 13.19 顯示
FINISHED = ("done", "passed", "not_applicable")
NOTE_LIMIT = 200  # 去重時最多讀幾則留言（由新到舊，不含系統留言）
NOTE_PAGES = 10  # 為了湊滿 NOTE_LIMIT 最多翻幾頁（每頁 100 則，含系統留言）
BLOCKER_MAX = 100
NO_PERMISSION = "沒有權限回填 #{iid}"
NOT_SYNCED_MSG = "本機尚未與 GitLab 同步，暫不回填進度"
TIED_MSG = "#{iid} 的狀態變更要和造成它的事件一起回填，這次沒有寫入，請重新整理後再試"
_WI_NONE = ("", "CHANGE_ME")
_EVENT_ID = re.compile(r"(?:map|stage|wait|block|done):.{1,20000}", re.S)  # Module、Work Item 編號可以有空白、中文
TIED = ("wait", "block", "done")  # 會讓單改成等待、待驗收的事件；和狀態變更一起寫


def _one(text, limit: int = 80) -> str:
    t = " ".join(str(text or "").split()).replace("<!--", "").replace("-->", "")
    return t[:limit]


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def _gid(module: str, wi: str) -> str:
    """事件 id 中代表一組 Module／Work Item 的部分；太長的 Module 名稱截短並加上雜湊。"""
    return f"{module if len(module) <= 200 else module[:180] + '~' + _sha(module)}:{wi}"


def _keys_of(eid: str) -> list[str]:
    """事件 id → 其中每一個原因的 id：「wait:m:wi:G-14+G-15」是 G-14、G-15 兩個。"""
    if not eid.startswith(("wait:", "block:")):
        return [eid]
    head, _sep, keys = eid.rpartition(":")
    return [f"{head}:{k}" for k in keys.split("+")]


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
    """留言最後一行的事件標記 → {事件 id: {id, stage, status, v, note_id, created_at, author, username}}
    （同 id 多則時留言編號最小的）。一則留言有多個原因時，每個原因的 id 也各有一筆。"""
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
        who = n.get("author") if isinstance(n.get("author"), dict) else {}
        for k in dict.fromkeys([eid, *_keys_of(eid)]):
            if k not in out or nid < out[k]["note_id"]:
                out[k] = {"id": k, "stage": d.get("stage") if isinstance(d.get("stage"), str) else "",
                          "status": d.get("status") if isinstance(d.get("status"), str) else "", "v": d.get("v"), "note_id": nid,
                          "created_at": n.get("created_at") or "", "author": tickets._person(who), "username": who.get("username") or ""}
    return out


def wait_causes(seen: dict[str, dict], label_events: list | None) -> list[dict]:
    """單目前的「等待」是 App 回填時改的 → 這段等待期間寫過的等待、阻擋（每個原因一筆）；是人改的、或讀不到標籤紀錄時為空。
    回填改成等待時，留言的事件標記帶 status=waiting；之後又有人改成等待，標籤的時間就會比那則留言晚。"""
    put = [t for e in label_events or [] if isinstance(e, dict) and e.get("action") == "add"
           and (e.get("label") or {}).get("name") == "adf-status::waiting" and (t := stats._dt(e.get("created_at")))]
    if not put:
        return []
    now = [v for k, v in seen.items() if k.startswith(("wait:", "block:")) and _keys_of(k) == [k]
           and (t := stats._dt(v["created_at"])) and t >= max(put)]
    return now if any(v["status"] == "waiting" for v in now) else []


def cause_cleared(cause: dict, entries: list[dict]) -> bool:
    """這個等待、阻擋的原因在本機是不是真的解除了；本機沒有這個 Work Item、或看起來可能只是舊資料時 False。"""
    head, _sep, key = cause["id"].rpartition(":")
    kind, _sep, gid = head.partition(":")
    e = next((x for x in entries if _gid(x["module"], x["wi"]) == gid), None)
    if e is None:
        return False
    if kind == "block":
        return cause["id"] not in [k for k, _t in _blocks(e)]
    if key in e["keys"]:
        return e["states"].get(key) in FINISHED
    return e["finished"] and e["verdict"] in ("READY", "BLOCKED")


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

def _marker(eid: str, by: str, stage: str = "", status: str = "") -> str:
    d = {"id": eid, "by": by}
    if stage:
        d["stage"] = stage
    if status:  # 這次回填同時把單改成這個狀態
        d["status"] = status
    if eid.startswith("block:"):  # 2：id 有當時全部的 Blocker（之前的版本只有第一個）
        d["v"] = 2
    return "<!-- adf-desktop:event " + json.dumps(d, ensure_ascii=False, separators=(",", ":")).replace("-->", "--\\u003e") + " -->"


def note_text(text: str, eid: str, by: str, stage: str = "", status: str = "") -> str:
    """留言：固定的開頭、內容、最後一行事件標記（去重用）。"""
    return f"{HEAD}\n{text}\n\n{_marker(eid, by, stage, status)}"


def _stage_label(e: dict, key: str) -> str:
    return _one(e["labels"].get(key) or key, 40)


def _waits(e: dict) -> list[tuple[str, str]]:
    """等待 Human 的原因 [(id, 名稱)]：目前階段等簽核，或所有階段完成但結案預檢要 Human（每個 Gate 一項）。"""
    head = f"wait:{_gid(e['module'], e['wi'])}:"
    if not e["finished"] and e["states"].get(e["current"]) == "review":
        return [(head + e["current"], f"{_stage_label(e, e['current'])}審查核准")]
    if e["finished"] and e["verdict"] == "HUMAN_REQUIRED":
        gs = [g for g in e["gates"] if g.get("state") == "HUMAN"]
        return [(head + re.sub(r"[+:]", "-", _one(g["id"], 20)), f"{_one(g['id'], 20)} {_one(g.get('name'), 30)}".strip())
                for g in gs] or [(head + "close", "")]
    return []


def _blocks(e: dict) -> list[tuple[str, str]]:
    """阻擋的原因 [(id, 內容)]：只看 Module 明確記錄的 blockers。結案預檢 BLOCKED 不算——還沒做完的 Module 本來就不會通過。"""
    return [(f"block:{_gid(e['module'], e['wi'])}:blocker-{_sha(b)}", _one(b, BLOCKER_MAX)) for b in e["blockers"]]


def _cause_event(kind: str, e: dict, now: list[tuple[str, str]], known: set[str]) -> dict | None:
    """現在的原因中還沒寫過（也沒略過）的 → 一個事件；沒有新的就 None。"""
    new = {k: t for k, t in now if k not in known}  # 內容相同的 Blocker 只算一個
    if not new:
        return None
    names = list(new.values())
    if kind == "block":
        text = f"被阻擋：{names[0]}" + (f"（另有 {len(names) - 1} 項）" if len(names) > 1 else "")
    elif e["finished"]:
        text = "等待 Human：結案確認" + (f"（{'、'.join(names)}）" if any(names) else "")
    else:
        text = f"等待 Human：{names[0]}"
    ids = list(new)
    return {"id": ids[0] + "".join("+" + k.rpartition(":")[2] for k in ids[1:]), "text": f"{text}（{e['module']} / {e['wi']}）"}


def _target(status: str, kinds: set[str], waiting: bool, all_done: bool, resume: bool) -> str:
    """單該改成的狀態。改成等待、待驗收要有「這次才出現」的事件（kinds）：寫過的事件再看到一次，代表之後有人改過狀態
    （繼續處理、退回處理），以人的決定為準。"""
    if waiting:
        return "waiting" if kinds & {"wait", "block"} else status
    if all_done and "done" in kinds:
        return "done"
    if (status == "waiting" and resume) or (status == "confirmed" and not all_done):
        return "in-progress"
    return status


def plan(ticket: dict, notes: list[dict], entries: list[dict], by: str = "ADF Desktop", skipped=()) -> dict:
    """這張單該寫的事件（純函式）。ticket：{iid, status, state, work_items, updated_at,
    resume（App 改成等待、而且原因都已解除時，那些原因的 id）}；notes：非系統留言；
    entries：這張單對應到的 Module 目前狀態（entries_by_ticket）；skipped：本機略過過的事件 id，不提示、也不會因此改狀態。
    回 {iid, updated_at, events: [...], status: {id, from, to, text, needs} | None}；event：
    {id, kind(map|stage|wait|block|done), module, wi, text, stage, write_note, add_work_item}。
    needs：造成狀態變更的事件 id，要和狀態一起寫。"""
    out = {"iid": ticket.get("iid"), "updated_at": ticket.get("updated_at") or "", "events": [], "status": None}
    status = ticket.get("status")
    if ticket.get("state") == "closed" or status not in SYNC_STATUSES or not entries:
        return out
    seen = parse_events(notes)
    skipped = set(skipped or [])
    known = set(seen) | {k for x in skipped for k in _keys_of(x)}
    have = {(w["module"], w["id"]) for w in ticket.get("work_items") or []}
    events: list[dict] = []
    waiting = behind = False
    # 單上所有的 Work Item：結構區塊、留言寫過的對應（區塊被改壞時）、本機看到的
    groups = {_gid(*x) for x in have} | {k[len("map:"):] for k in seen if k.startswith("map:")}
    done_groups = {k[len("done:"):] for k in seen if k.startswith("done:")}
    for e in entries:
        m, wi = e["module"], e["wi"]
        gid = _gid(m, wi)
        groups.add(gid)

        def add(kind, eid, text, stage="", write_note=True, add_work_item=False):
            if eid not in skipped:
                events.append({"id": eid, "kind": kind, "module": m, "wi": wi, "stage": stage, "write_note": write_note,
                               "add_work_item": add_work_item, "text": text})

        recs = [e["keys"].index(v["stage"]) for k, v in seen.items()
                if (k == f"map:{gid}" or k.startswith(f"stage:{gid}:")) and v["stage"] in e["keys"]]
        rec = len(e["keys"]) if gid in done_groups else max(recs) if recs else None
        if rec is not None and e["pos"] < rec:  # 退回重做、舊分支：不寫，也不改狀態
            behind = True
            continue
        cur_label = "已完成全部階段" if e["finished"] else _stage_label(e, e["current"])
        mid = f"map:{gid}"
        new_note, new_item = mid not in seen, (m, wi) not in have
        if new_note or new_item:
            stage_key = e["current"] if not e["finished"] else (e["keys"][-1] if e["keys"] else "")
            add("map", mid, f"對應 Work Item：{m} / {wi}（目前：{cur_label}）", stage_key, new_note, new_item)
            if new_note:
                rec = e["pos"] if not e["finished"] else rec
        if rec is not None and not e["finished"] and e["pos"] > rec:
            done = [_stage_label(e, k) for k in e["keys"][rec:e["pos"]] if e["states"].get(k) != "not_applicable"]
            sid = f"stage:{gid}:{e['keys'][rec]}>{e['current']}"
            if sid not in seen:
                add("stage", sid, f"進度：{m} / {wi}　" + (f"{'、'.join(done)} 已完成 → " if done else "進入") + cur_label, e["current"])
        w, b = _waits(e), _blocks(e)
        waiting = waiting or bool(w or b)
        if b and seen.get(b[0][0], {}).get("v", 2) != 2:  # 之前的版本只記第一個 Blocker：其他的當時就在，不算新的
            b = []
        for kind, now in (("wait", w), ("block", b)):
            x = _cause_event(kind, e, now, known)
            if x:
                add(kind, x["id"], x["text"])
        if e["finished"] and e["verdict"] == "READY" and not e["blockers"]:
            if gid not in done_groups:
                add("done", f"done:{gid}", f"{m} / {wi} 已完成 ADF 結案，請提出人驗收")
            done_groups.add(gid)
    if behind:  # 現在不能改狀態：會改狀態的事件留到可以一起寫的時候，否則之後不算「這次才出現」
        events = [x for x in events if x["kind"] not in TIED]
    else:
        resume = ticket.get("resume") or []
        target = _target(status, {x["kind"] for x in events}, waiting, groups <= done_groups, bool(resume))
        if target != status:
            needs = [x["id"] for x in events if x["kind"] in {"waiting": ("wait", "block"), "done": ("done",)}.get(target, ())]
            # id 帶原因：略過這次的狀態變更，不會擋掉之後因為別的事件而來的
            why = needs or (resume if status == "waiting" else [])
            names = tickets._STATUS_NAMES
            sid = f"status:{ticket.get('iid')}:{status}>{target}" + (":" + _sha("\n".join(sorted(why))) if why else "")
            if needs or sid not in skipped:  # 有 needs 時，略過的是事件本身
                out["status"] = {"id": sid, "from": status, "to": target, "needs": needs,
                                 "text": f"狀態：{names.get(status, status)} → {names.get(target, target)}"}
    out["events"] = events
    for ev in events:
        ev["body"] = note_text(ev["text"], ev["id"], by, ev["stage"]) if ev["write_note"] else ""
    return out


def empty(p: dict) -> bool:
    return not p["events"] and not p["status"]


def item_ids(p: dict) -> list[str]:
    return [e["id"] for e in p["events"]] + ([p["status"]["id"]] if p["status"] else [])


# ── 讀單、寫回 ─────────────────────────────────────

def _notes(base: str, token: str, pid: str, iid: int) -> list[dict]:
    """非系統留言，由新到舊、最多 NOTE_LIMIT 則；系統留言（例如提交的 Refs）很多時往後翻頁，最多 NOTE_PAGES 頁。"""
    out: list[dict] = []
    page = "1"
    for _ in range(NOTE_PAGES):
        raw, h = gitlab.api(base, token, "GET", f"/projects/{tickets._pid(pid)}/issues/{int(iid)}/notes",
                            {"sort": "desc", "per_page": 100, "page": page})
        out += [n for n in (raw if isinstance(raw, list) else []) if isinstance(n, dict) and not n.get("system")]
        page = (h.get("x-next-page") or "").strip()
        if len(out) >= NOTE_LIMIT or not page.isdigit():
            break
    return out[:NOTE_LIMIT]


def _resume(base: str, token: str, pid: str, iid: int, notes: list[dict], entries: list[dict]) -> list[str]:
    """單是等待：是 App 改的、而且每個原因在本機都已解除時，回那些原因的 id（可以改回處理中）；否則空的。
    阻擋是別人的電腦寫的時候，本機沒有那個 Blocker 可能只是舊資料，所以只認自己寫的。"""
    causes = wait_causes(parse_events(notes), tickets.label_events(base, token, pid, iid))
    if not causes or not all(cause_cleared(c, entries) for c in causes):
        return []
    authors = {c["username"] for c in causes if c["id"].startswith("block:")}
    if authors:
        try:
            me, _h = gitlab.api(base, token, "GET", "/user")
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                raise
            return []
        name = me.get("username") if isinstance(me, dict) else None
        if not name or authors != {name}:
            return []
    return [c["id"] for c in causes]


def load(base: str, token: str, pid: str, iid: int, entries: list[dict] = ()) -> tuple[dict, list[dict], dict]:
    """(issue, 非系統留言（由新到舊、最多 NOTE_LIMIT 則）, ticket)；單不存在或不是議題單時拋 GitLabError。"""
    issue = tickets._issue(base, token, pid, iid)
    notes = _notes(base, token, pid, iid)
    res = tickets._resolved(base, token, pid, issue)
    labels, status, _r, state, _a = tickets._view(issue, res)
    meta = tickets._block_of(issue.get("description") or "")
    ticket = {"iid": issue.get("iid"), "title": issue.get("title", ""), "status": status, "state": state,
              "updated_at": issue.get("updated_at") or "", "work_items": work_items_of(meta, labels),
              "labels": labels, "res": res}
    if status == "waiting" and state != "closed" and entries:
        ticket["resume"] = _resume(base, token, pid, iid, notes, entries)
    return issue, notes, ticket


def collect(base: str, token: str, pid: str, by_iid: dict[int, list[dict]], by: str, skipped=()) -> tuple[list[dict], list[dict]]:
    """每張有對應的單算出要回填的事件 → (有事件的 plan 清單, 錯誤清單)。找不到單、不是議題單的略過；403 記下。"""
    plans, errors = [], []
    for iid in sorted(by_iid):
        try:
            _issue, notes, t = load(base, token, pid, iid, by_iid[iid])
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                raise
            if e.kind == "forbidden":
                errors.append({"iid": iid, "error": NO_PERMISSION.format(iid=iid)})
            continue
        p = plan(t, notes, by_iid[iid], by, skipped)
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


def _undo_status(base: str, token: str, pid: str, iid: int, st: dict) -> tuple[bool, str]:
    """造成狀態變更的留言沒有送出：把狀態改回，下次整組重算。改回前重新讀取，別人改過狀態就不動。
    回 (單上還是我們改的狀態, 給人看的說明)。"""
    name = {k: tickets._STATUS_NAMES[st[k]] for k in ("from", "to")}
    try:
        _issue, notes, t = load(base, token, pid, iid)
        if t["status"] != st["to"] or t["state"] == "closed":
            return False, "狀態已經有人改過，沒有再動"
        if set(st["needs"]) <= set(parse_events(notes)):  # 其實有送到（例如回應逾時），或另一台 App 寫了
            return True, f"狀態已改成「{name['to']}」"
        gitlab.api(base, token, "PUT", f"/projects/{tickets._pid(pid)}/issues/{int(iid)}",
                   body={"add_labels": f"adf-status::{st['from']}", "remove_labels": f"adf-status::{st['to']}"})
        return False, f"狀態已改回「{name['from']}」，下次檢查會再試"
    except gitlab.GitLabError as e:
        if e.kind == "unauthorized":
            raise
        return True, f"狀態已改成「{name['to']}」而且沒辦法改回，請到 GitLab 確認"


def _post(base: str, token: str, pid: str, iid: int, body: str) -> int:
    """送出一則留言，失敗時重試一次；回留言編號（讀不到時 0）。"""
    path = f"/projects/{tickets._pid(pid)}/issues/{int(iid)}/notes"
    try:
        r, _h = gitlab.api(base, token, "POST", path, body={"body": body})
    except gitlab.GitLabError as e:
        if e.kind == "unauthorized":
            raise
        r, _h = gitlab.api(base, token, "POST", path, body={"body": body})
    return r["id"] if isinstance(r, dict) and isinstance(r.get("id"), int) else 0


def write(base: str, token: str, pid: str, iid: int, entries: list[dict], ids, seen_updated_at: str | None,
          by: str, skipped=()) -> dict:
    """依目前的本機狀態重算這張單的事件，只寫 ids 內的（None＝全部）。seen_updated_at 與單目前的不同時回 conflict、不寫。
    狀態變更和造成它的事件（needs）要一起寫，只選其中一部分時不寫。
    回 {ok, written: [真的寫到單上的事件 id], status: 新狀態|None, error?, conflict?}；403 回 error「沒有權限回填」，不拋出。"""
    try:
        issue, notes, t = load(base, token, pid, iid, entries)
        if seen_updated_at is not None and t["updated_at"] != seen_updated_at:
            return {"ok": False, "conflict": True, "error": tickets.CONFLICT_MSG, "written": [], "status": None}
        p = plan(t, notes, entries, by, skipped)
        want = set(item_ids(p)) if ids is None else set(ids)
        evs = [e for e in p["events"] if e["id"] in want]
        st = p["status"] if p["status"] and p["status"]["id"] in want else None
        if p["status"] and p["status"]["needs"]:
            tied = {p["status"]["id"], *p["status"]["needs"]}
            if want & tied and not tied <= want:
                return {"ok": False, "error": TIED_MSG.format(iid=iid), "written": [], "status": None}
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
    except gitlab.GitLabError as e:
        if e.kind == "unauthorized":
            raise
        if e.kind == "forbidden":
            return {"ok": False, "error": NO_PERMISSION.format(iid=iid), "written": [], "status": None}
        return {"ok": False, "error": e.message, "written": [], "status": None}
    needs = st["needs"] if st else []
    written = [e["id"] for e in evs if not e["write_note"]] + ([st["id"]] if st else [])
    mine: dict[str, int] = {}
    error = None
    for e in [e for e in evs if e["write_note"]]:
        body = note_text(e["text"], e["id"], by, e["stage"], "waiting") if st and st["to"] == "waiting" and e["id"] in needs else e["body"]
        try:
            mine[e["id"]] = _post(base, token, pid, iid, body)
        except gitlab.GitLabError as err:
            if err.kind == "unauthorized":
                raise
            error = f"#{iid} 有留言沒有送出（{err.message}）"
            if set(needs) - set(mine):  # 造成狀態變更的留言還沒送完
                kept, text = _undo_status(base, token, pid, iid, st)
                error += f"；{text}"
                if not kept:
                    written.remove(st["id"])
                    st = None
            break
        written.append(e["id"])
    _dedupe(base, token, pid, iid, mine)
    r = {"ok": error is None, "written": written, "status": st["to"] if st else None}
    return {**r, "error": error} if error else r


def _dedupe(base: str, token: str, pid: str, iid: int, mine: dict[str, int]) -> None:
    """寫完再讀一次：同一事件 id 有多則時保留留言編號最小的，其他若是自己這次寫的就刪除。"""
    if not mine:
        return
    try:
        first = parse_events(_notes(base, token, pid, iid))
    except gitlab.GitLabError as e:
        if e.kind == "unauthorized":
            raise
        return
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
