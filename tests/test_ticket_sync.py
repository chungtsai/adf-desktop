"""議題單自動回填進度（設計 13.21）。"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adf_desktop import gitlab, ticket_sync as ts, tickets
from tests.test_tickets import TicketsBase, _ApiMixin

KEYS = ["requirement", "design", "development", "test"]
LABELS = {"requirement": "需求", "design": "設計", "development": "開發", "test": "測試"}


def mod(mid="admin-auth", wi="WI-003", title="#7 登入", cur="design", states=None, verdict="PENDING", gates=None, blockers=None):
    """本機報告 summary 的一個 Module；cur 空字串＝所有階段完成。"""
    st = {k: "pending" for k in KEYS}
    idx = KEYS.index(cur) if cur else len(KEYS)
    for i, k in enumerate(KEYS):
        if i < idx:
            st[k] = "done"
    if cur:
        st[cur] = "in_progress"
    st.update(states or {})
    return {"id": mid, "work_item_id": wi, "title": title, "current_key": cur or None, "verdict": verdict,
            "stages": [{"key": k, "label": LABELS[k], "state": st[k]} for k in KEYS],
            "gates": gates or [], "blockers": blockers or []}


def entries(*mods, iid=7):
    return ts.entries_by_ticket(list(mods))[iid]


def ticket(status="confirmed", work_items=None, state="opened", iid=7, by_sync=False):
    return {"iid": iid, "status": status, "state": state, "updated_at": "t0", "work_items": work_items or [],
            "resume": ["wait:x:y:z"] if by_sync else []}  # by_sync：等待是 App 改的，而且原因都已解除


def note(ev, nid, at="2026-12-20T10:00:00Z"):
    """已寫在單上的事件留言。"""
    return {"id": nid, "body": ts.note_text("x", ev["id"], "0.1.0", ev.get("stage", "")), "created_at": at,
            "author": {"name": "王小明"}, "system": False}


def ids(p):
    return [e["id"] for e in p["events"]]


class EntriesTest(unittest.TestCase):
    def test_only_modules_pointing_to_a_ticket(self):
        out = ts.entries_by_ticket([mod("a", title="#7 x"), mod("b", wi="CHANGE_ME"), mod("c", title="無單號"),
                                    mod("d", wi="", title="#7"), mod("e", wi="WI-9", title="#8 y"), {"id": None}])
        self.assertEqual({k: [e["module"] for e in v] for k, v in out.items()}, {7: ["a"], 8: ["e"]})

    def test_finished_and_position(self):
        a, b = entries(mod(cur="development"))[0], entries(mod(cur=""))[0]
        self.assertEqual((a["pos"], a["finished"], b["pos"], b["finished"]), (2, False, 4, True))

    def test_prefix(self):
        self.assertEqual(list(ts.entries_by_ticket([mod(title="REQ-7 x")], "REQ")), [7])
        self.assertEqual(ts.entries_by_ticket([mod(title="REQ-7 x")], ""), {})


class PlanTest(unittest.TestCase):
    def test_first_detection_maps_and_pushes_confirmed_to_in_progress(self):
        p = ts.plan(ticket("confirmed"), [], entries(mod()))
        self.assertEqual(ids(p), ["map:admin-auth:WI-003"])
        e = p["events"][0]
        self.assertTrue(e["write_note"] and e["add_work_item"])
        self.assertIn("對應 Work Item：admin-auth / WI-003（目前：設計）", e["text"])
        self.assertTrue(e["body"].startswith(ts.HEAD))
        self.assertEqual((p["status"]["from"], p["status"]["to"]), ("confirmed", "in-progress"))

    def test_nothing_to_do_when_already_recorded(self):
        m = {"id": "map:admin-auth:WI-003", "stage": "design"}
        p = ts.plan(ticket("in-progress", [{"module": "admin-auth", "id": "WI-003"}]), [note(m, 1)], entries(mod()))
        self.assertEqual((p["events"], p["status"]), ([], None))

    def test_note_exists_but_block_missing_only_updates_block(self):
        m = {"id": "map:admin-auth:WI-003", "stage": "design"}
        p = ts.plan(ticket("in-progress"), [note(m, 1)], entries(mod()))
        self.assertEqual([(e["write_note"], e["add_work_item"]) for e in p["events"]], [(False, True)])

    def test_stage_advance_lists_finished_stages(self):
        m = {"id": "map:admin-auth:WI-003", "stage": "design"}
        wi = [{"module": "admin-auth", "id": "WI-003"}]
        p = ts.plan(ticket("in-progress", wi), [note(m, 1)], entries(mod(cur="test")))
        self.assertEqual(ids(p), ["stage:admin-auth:WI-003:design>test"])
        self.assertEqual(p["events"][0]["text"], "進度：admin-auth / WI-003　設計、開發 已完成 → 測試")
        # 寫過後以最新的階段為準，同一段不重複
        s = {"id": p["events"][0]["id"], "stage": "test"}
        p2 = ts.plan(ticket("in-progress", wi), [note(m, 1), note(s, 2)], entries(mod(cur="test")))
        self.assertEqual(p2["events"], [])

    def test_only_forward(self):
        m = {"id": "map:admin-auth:WI-003", "stage": "development"}
        wi = [{"module": "admin-auth", "id": "WI-003"}]
        p = ts.plan(ticket("in-progress", wi), [note(m, 1)], entries(mod(cur="design")))
        self.assertEqual((p["events"], p["status"]), ([], None))

    def test_wait_for_review_then_resume(self):
        wi = [{"module": "admin-auth", "id": "WI-003"}]
        m = {"id": "map:admin-auth:WI-003", "stage": "design"}
        p = ts.plan(ticket("in-progress", wi), [note(m, 1)], entries(mod(states={"design": "review"})))
        self.assertEqual(ids(p), ["wait:admin-auth:WI-003:design"])
        self.assertIn("等待 Human：設計審查核准", p["events"][0]["text"])
        self.assertEqual(p["status"]["to"], "waiting")
        # 已經等待、事件也寫過 → 沒有新事件，狀態維持
        w = {"id": "wait:admin-auth:WI-003:design"}
        p = ts.plan(ticket("waiting", wi), [note(m, 1), note(w, 2)], entries(mod(states={"design": "review"})))
        self.assertEqual((p["events"], p["status"]), ([], None))
        # 簽核後恢復：App 改成等待的單回到處理中；人自己按「等待中」的不動
        p = ts.plan(ticket("waiting", wi, by_sync=True), [note(m, 1), note(w, 2)], entries(mod(cur="development")))
        self.assertEqual((p["status"]["from"], p["status"]["to"]), ("waiting", "in-progress"))
        p = ts.plan(ticket("waiting", wi), [note(m, 1), note(w, 2)], entries(mod(cur="development")))
        self.assertEqual(([e["kind"] for e in p["events"]], p["status"]), (["stage"], None))

    def test_human_decision_is_kept(self):
        wi = [{"module": "admin-auth", "id": "WI-003"}]
        m = note({"id": "map:admin-auth:WI-003", "stage": "design"}, 1)
        # 等待審查時有人按「繼續處理」：同一件事不再改回等待，有新的阻擋才會
        w = note({"id": "wait:admin-auth:WI-003:design"}, 2)
        review = {"states": {"design": "review"}}
        self.assertIsNone(ts.plan(ticket("in-progress", wi), [m, w], entries(mod(**review)))["status"])
        p = ts.plan(ticket("in-progress", wi), [m, w], entries(mod(blockers=["缺 API"], **review)))
        self.assertEqual(p["status"]["to"], "waiting")
        # 待驗收被「退回處理」：同一個 Work Item 不再改回待驗收，換新的 Work Item 做完才會
        d = note({"id": "done:admin-auth:WI-003"}, 3)
        ready = {"cur": "", "verdict": "READY"}
        for st in ("in-progress", "waiting", "confirmed"):
            p = ts.plan(ticket(st, wi), [m, d], entries(mod(**ready)))
            self.assertEqual((p["events"], p["status"]), ([], None), st)
        p = ts.plan(ticket("in-progress", wi), [m, d], entries(mod(wi="WI-004", **ready)))
        self.assertEqual(p["status"]["to"], "done")
        p = ts.plan(ticket("in-progress", wi), [m, d], entries(mod(wi="WI-004")))
        self.assertIsNone(p["status"], "新的 Work Item 還在做：維持處理中")

    def test_wait_causes(self):
        seen = lambda at, status="waiting", eid="wait:a:b:c": ts.parse_events([{"id": 1, "created_at": at, "body": ts.note_text("x", eid, "0", "", status)}])  # noqa: E731
        ev = lambda at, name="adf-status::waiting", action="add": {"action": action, "label": {"name": name}, "created_at": at}  # noqa: E731
        got = lambda *a: [c["id"] for c in ts.wait_causes(*a)]  # noqa: E731
        t1, t2 = "2026-12-20T10:00:00.100Z", "2026-12-20T18:00:00.200+08:00"  # t2 比 t1 晚 0.1 秒（時區寫法不同）
        self.assertEqual(got(seen(t2), [ev(t1)]), ["wait:a:b:c"])
        self.assertEqual(got(seen(t1), [ev(t1), ev(t2)]), [], "回填之後又有人改成等待")
        self.assertEqual(got(seen(t1), [ev(t1), ev(t2, action="remove"), ev(t2, "adf-status::done")]), ["wait:a:b:c"])
        self.assertEqual(got(seen(t2, ""), [ev(t1)]), [], "只寫留言、沒有改狀態")
        for events in (None, [], [{"action": "add", "label": None}]):
            self.assertEqual(got(seen(t2), events), [])
        # 等待期間另一個 Work Item 也開始等待（留言沒有 status）：兩個都要解除
        both = {**seen(t2), **seen(t2, "", "block:m:w:blocker-1+blocker-2")}
        self.assertEqual(got(both, [ev(t1)]), ["wait:a:b:c", "block:m:w:blocker-1", "block:m:w:blocker-2"])

    def test_human_required_at_close(self):
        gates = [{"id": "G-14", "name": "結案確認", "state": "HUMAN"}]
        p = ts.plan(ticket("in-progress", [{"module": "admin-auth", "id": "WI-003"}]),
                    [note({"id": "map:admin-auth:WI-003", "stage": "test"}, 1)],
                    entries(mod(cur="", verdict="HUMAN_REQUIRED", gates=gates)))
        self.assertEqual(ids(p), ["wait:admin-auth:WI-003:G-14"])
        self.assertIn("等待 Human：結案確認（G-14 結案確認）", p["events"][0]["text"])
        self.assertEqual(p["status"]["to"], "waiting")

    def test_blocked_only_by_recorded_blocker(self):
        wi = [{"module": "admin-auth", "id": "WI-003"}]
        m = [note({"id": "map:admin-auth:WI-003", "stage": "design"}, 1)]
        gate = {"verdict": "BLOCKED", "gates": [{"id": "G-02", "name": "規格", "state": "BLOCKED"}]}
        for cur in ("design", ""):  # 結案預檢沒過不算：正常開發中本來就不會通過
            g = ts.plan(ticket("in-progress", wi), m, entries(mod(cur=cur, **gate)))
            self.assertEqual((g["events"], g["status"]), ([], None), cur)
        g = ts.plan(ticket("confirmed", wi), m, entries(mod(**gate)))
        self.assertEqual(g["status"]["to"], "in-progress")
        b = ts.plan(ticket("in-progress", wi), m, entries(mod(blockers=["缺少 API 規格\n請補" + "x" * 200])))
        self.assertTrue(ids(b)[0].startswith("block:admin-auth:WI-003:blocker-"))
        self.assertLessEqual(len(b["events"][0]["text"]), 140)
        self.assertNotIn("\n", b["events"][0]["text"].split("\n")[0][len("被阻擋："):])
        self.assertEqual(b["status"]["to"], "waiting")

    def test_done_moves_to_done_only_when_all_groups_finish(self):
        wi = [{"module": "admin-auth", "id": "WI-003"}]
        m = note({"id": "map:admin-auth:WI-003", "stage": "design"}, 1)
        p = ts.plan(ticket("in-progress", wi), [m], entries(mod(cur="", verdict="READY")))
        self.assertEqual(ids(p), ["done:admin-auth:WI-003"])
        self.assertEqual(p["status"]["to"], "done")
        # 單上還有另一組沒有完成事件：不改成待驗收
        wi2 = wi + [{"module": "user-mgmt", "id": "WI-001"}]
        p = ts.plan(ticket("in-progress", wi2), [m], entries(mod(cur="", verdict="READY")))
        self.assertEqual(ids(p), ["done:admin-auth:WI-003"])
        self.assertIsNone(p["status"])
        # 兩個 Module 都在本機：第一個完成、第二個還在做 → 不改；第二個也完成 → 改
        a, b = mod("a", "WI-1", cur="", verdict="READY"), mod("b", "WI-2", cur="design")
        p = ts.plan(ticket("in-progress"), [], entries(a, b))
        self.assertIsNone(p["status"])
        b = mod("b", "WI-2", cur="", verdict="READY")
        self.assertEqual(ts.plan(ticket("in-progress"), [], entries(a, b))["status"]["to"], "done")

    def test_multi_module_any_waiting_is_waiting(self):
        a, b = mod("a", "WI-1", states={"design": "review"}), mod("b", "WI-2", cur="development")
        self.assertEqual(ts.plan(ticket("in-progress"), [], entries(a, b))["status"]["to"], "waiting")

    def test_statuses_that_are_not_synced(self):
        for st in ("new", "need-info", "done", "closed", "rejected", None):
            with self.subTest(status=st):
                p = ts.plan(ticket(st), [], entries(mod()))
                self.assertEqual((p["events"], p["status"]), ([], None))
        p = ts.plan(ticket("in-progress", state="closed"), [], entries(mod()))
        self.assertEqual(p["events"], [])

    def test_legacy_work_item_string(self):
        self.assertEqual(ts.work_items_of({"work_item": "WI-3"}, ["adf-module:a"]), [{"module": "a", "id": "WI-3"}])
        self.assertEqual(ts.work_items_of({"work_item": "WI-3"}, ["adf-module:a", "adf-module:b"]), [])
        self.assertEqual(ts.work_items_of({"work_items": [{"module": "a", "id": "WI-3"}, {"x": 1}, "bad"]}, []),
                         [{"module": "a", "id": "WI-3"}])
        self.assertEqual(ts.work_items_of({"work_items": "壞掉"}, []), [])

    def test_text_has_no_path_or_code(self):
        p = ts.plan(ticket("confirmed"), [], entries(mod(blockers=["src/app.py 第 3 行錯誤 <!-- x -->"])))
        for e in p["events"]:
            self.assertNotIn("<!--", e["text"])
            self.assertNotIn("-->", e["text"])

    def test_wi_prefix_is_not_confused(self):
        # WI-1 的事件不影響 WI-10
        m = note({"id": "map:admin-auth:WI-1", "stage": "development"}, 1)
        p = ts.plan(ticket("in-progress", [{"module": "admin-auth", "id": "WI-10"}]), [m], entries(mod(wi="WI-10", cur="design")))
        # WI-1 的紀錄不算 WI-10 的：只補寫 WI-10 的對應留言，不誤判成「退回」、也沒有階段事件
        self.assertEqual([(e["id"], e["write_note"], e["add_work_item"]) for e in p["events"]], [("map:admin-auth:WI-10", True, False)])

    def test_skipped_and_ids(self):
        p = ts.plan(ticket("confirmed"), [], entries(mod()))
        self.assertEqual(len(ts.item_ids(p)), 2)
        q = ts.plan(ticket("confirmed"), [], entries(mod()), skipped=ids(p))
        self.assertEqual((q["events"], q["status"]), ([], p["status"]))
        q = ts.plan(ticket("confirmed"), [], entries(mod()), skipped=ts.item_ids(p))
        self.assertTrue(ts.empty(q))


class RulesTest(unittest.TestCase):
    """會讓狀態改錯、重複寫、推翻人的決定的情境（設計 13.21.1 第二次修正）。"""
    A, B = {"module": "a", "id": "1"}, {"module": "b", "id": "2"}

    def ma(self, **k):
        return mod("a", "1", **k)

    def mb(self, **k):
        return mod("b", "2", **k)

    def maps(self, a="design", b="development"):
        return [note({"id": "map:a:1", "stage": a}, 1), note({"id": "map:b:2", "stage": b}, 2)]

    def written(self, p, start=50):
        """把 plan 的事件當成已寫到單上。"""
        return [{"id": start + i, "body": e["body"], "created_at": "2026-12-20T10:00:00Z", "author": {}} for i, e in enumerate(p["events"])]

    GATES = [{"id": "G-14", "name": "結案", "state": "HUMAN"}, {"id": "G-15", "name": "驗收", "state": "HUMAN"}]

    def test_every_generated_id_can_be_read_back(self):
        stage = mod("a", "1", cur="development")
        for mid, wi in (("admin-auth", "WI-003"), ("會員 中心", "需求 3／甲"), ("m" * 400, "w" * 300), ("a+b", "1+2"), ("含\"引號-->", "x")):
            for kw in ({"blockers": ["甲", "乙"]}, {"cur": "", "verdict": "HUMAN_REQUIRED", "gates": self.GATES}, {"cur": "", "verdict": "READY"},
                       {"states": {"design": "review"}}):
                with self.subTest(module=mid[:10], **kw):
                    ents = entries(mod(mid, wi, **kw))
                    p = ts.plan(ticket("in-progress"), [], ents)
                    got = ts.parse_events(self.written(p))
                    self.assertTrue(set(ids(p)) <= set(got))
                    p = ts.plan(ticket("in-progress", [{"module": mid, "id": ents[0]["wi"]}]), self.written(p), ents)
                    self.assertEqual((p["events"], p["status"]), ([], None), "寫過就不再寫")
        p = ts.plan(ticket("in-progress", [self.A]), self.maps(), entries(stage))
        self.assertIn(ids(p)[0], ts.parse_events(self.written(p)))

    def test_two_human_gates_do_not_revert_resume(self):
        old = note({"id": "wait:a:1:G-14+G-15"}, 5)  # 之前的版本寫的留言也認得
        for gates in (self.GATES, self.GATES[1:], self.GATES[::-1]):  # 核准一個、換順序都不是新的原因
            p = ts.plan(ticket("in-progress", [self.A]), [*self.maps(), old], entries(self.ma(cur="", verdict="HUMAN_REQUIRED", gates=gates)))
            self.assertEqual((p["events"], p["status"]), ([], None))
        more = self.GATES + [{"id": "G-16", "name": "新的", "state": "HUMAN"}]
        p = ts.plan(ticket("in-progress", [self.A]), [*self.maps(), old], entries(self.ma(cur="", verdict="HUMAN_REQUIRED", gates=more)))
        self.assertEqual((ids(p), p["status"]["to"]), (["wait:a:1:G-16"], "waiting"))

    def test_remaining_blocker_is_not_new(self):
        first = ts.plan(ticket("in-progress", [self.A]), self.maps(), entries(self.ma(blockers=["X", "Y"])))
        self.assertIn("X（另有 1 項）", first["events"][0]["text"])
        notes = self.maps() + self.written(first)
        for left in (["Y"], ["Y", "X"], ["X"]):
            p = ts.plan(ticket("in-progress", [self.A]), notes, entries(self.ma(blockers=left)))
            self.assertEqual((p["events"], p["status"]), ([], None), left)
        p = ts.plan(ticket("in-progress", [self.A]), notes, entries(self.ma(blockers=["Y", "Z"])))
        self.assertEqual(p["status"]["to"], "waiting")
        self.assertIn("被阻擋：Z", p["events"][0]["text"])

    def test_old_single_blocker_marker(self):
        """之前的版本只記第一個 Blocker：其他的當時就在，升級後不算新的。"""
        x = ts._blocks(entries(self.ma(blockers=["X"]))[0])[0][0]
        old = {"id": 5, "body": f'{ts.HEAD}\nx\n\n<!-- adf-desktop:event {{"id":"{x}","by":"0.1"}} -->', "created_at": "2026-12-20T10:00:00Z"}
        p = ts.plan(ticket("in-progress", [self.A]), [*self.maps(), old], entries(self.ma(blockers=["X", "Y"])))
        self.assertEqual((p["events"], p["status"]), ([], None))

    def test_finished_work_item_redone_is_not_done(self):
        """a 完成過又退回開發：不寫進度，b 完成也不改待驗收；a 再完成時一起算。"""
        notes = [*self.maps(), note({"id": "done:a:1"}, 3)]
        p = ts.plan(ticket("in-progress", [self.A, self.B]), notes, entries(self.ma(cur="development"), self.mb(cur="", verdict="READY")))
        self.assertEqual((p["events"], p["status"]), ([], None))
        p = ts.plan(ticket("in-progress", [self.A, self.B]), notes, entries(self.ma(cur="", verdict="READY"), self.mb(cur="", verdict="READY")))
        self.assertEqual((ids(p), p["status"]["to"]), (["done:b:2"], "done"))

    def test_wait_is_held_while_another_module_is_behind(self):
        notes = self.maps(a="development")
        b = self.mb(states={"development": "review"}, cur="development")
        p = ts.plan(ticket("in-progress", [self.A, self.B]), notes, entries(self.ma(cur="design"), b))
        self.assertEqual((p["events"], p["status"]), ([], None))
        p = ts.plan(ticket("in-progress", [self.A, self.B]), notes, entries(self.ma(cur="development"), b))
        self.assertEqual((ids(p), p["status"]["to"]), (["wait:b:2:development"], "waiting"))

    def test_resume_after_rework_and_new_blocker(self):
        """退回處理後 App 因新的 Blocker 改成等待，解除後回到處理中（不是卡在等待，也不是待驗收）。"""
        notes = [*self.maps(), note({"id": "done:a:1"}, 3)]
        p = ts.plan(ticket("waiting", [self.A], by_sync=True), notes[:1] + notes[2:], entries(self.ma(cur="", verdict="READY")))
        self.assertEqual((p["events"], p["status"]["to"]), ([], "in-progress"))

    def test_work_item_only_in_notes_still_counts(self):
        p = ts.plan(ticket("in-progress", []), self.maps(), entries(self.ma(cur="", verdict="READY")))  # 結構區塊讀不到，b 不在本機
        self.assertEqual((ids(p), p["status"]), (["map:a:1", "done:a:1"], None))

    def test_not_applicable_stage_is_not_called_finished(self):
        p = ts.plan(ticket("in-progress", [self.A]), self.maps(), entries(self.ma(cur="test", states={"development": "not_applicable"})))
        self.assertEqual(p["events"][0]["text"], "進度：a / 1　設計 已完成 → 測試")
        p = ts.plan(ticket("in-progress", [self.A]), self.maps(), entries(self.ma(cur="development", states={"design": "not_applicable"})))
        self.assertEqual(p["events"][0]["text"], "進度：a / 1　進入開發")

    def test_skipped_event_never_changes_status(self):
        review = entries(self.ma(states={"design": "review"}))
        first = ts.plan(ticket("confirmed"), [], review)
        self.assertEqual(first["status"]["to"], "waiting")
        sk = ts.item_ids(first)
        for st in ("confirmed", "in-progress"):  # 人按開始處理、繼續處理之後
            self.assertTrue(ts.empty(ts.plan(ticket(st), [], review, skipped=sk)), st)
        # 不擋新的事件；舊版略過紀錄（狀態 id 沒有原因）也不擋
        new = entries(self.ma(states={"design": "review"}, blockers=["新的"]))
        for skipped in (sk, [*sk, "status:7:in-progress>waiting", "壞掉的 id", ""]):
            p = ts.plan(ticket("in-progress"), [], new, skipped=skipped)
            self.assertEqual(([e["kind"] for e in p["events"]], p["status"]["to"]), (["block"], "waiting"))
        # 略過兩個 Gate 之後只剩一個：不是新的
        g = lambda gates: entries(self.ma(cur="", verdict="HUMAN_REQUIRED", gates=gates))  # noqa: E731
        sk = ts.item_ids(ts.plan(ticket("in-progress"), [], g(self.GATES)))
        self.assertTrue(ts.empty(ts.plan(ticket("in-progress"), [], g(self.GATES[1:]), skipped=sk)))

    def test_cause_cleared(self):
        wait, gate, block = ({"id": x} for x in ("wait:a:1:design", "wait:a:1:G-14", ts._blocks(entries(self.ma(blockers=["X"]))[0])[0][0]))
        ok = lambda c, *m: ts.cause_cleared(c, entries(*m))  # noqa: E731
        self.assertTrue(ok(wait, self.ma(cur="development")))
        self.assertFalse(ok(wait, self.ma()), "同一階段還沒完成：可能是舊資料")
        self.assertFalse(ok(wait, self.mb()), "本機沒有這個 Work Item")
        self.assertTrue(ok(gate, self.ma(cur="", verdict="READY")))
        for m in (self.ma(cur="test"), self.ma(cur="", verdict="HUMAN_REQUIRED"), self.ma(cur="", verdict="FATAL")):
            self.assertFalse(ok(gate, m))
        self.assertTrue(ok(block, self.ma(blockers=["Y"])))
        self.assertFalse(ok(block, self.ma(blockers=["Y", "X"])))


class EventNoteTest(unittest.TestCase):
    def test_parse_ignores_forged_and_keeps_smallest(self):
        good = ts.note_text("a", "map:m:W", "0.1", "design")
        notes = [{"id": 9, "body": good}, {"id": 4, "body": good}, {"id": 5, "body": "<!-- adf-desktop:event {bad} -->"},
                 {"id": 6, "body": '<!-- adf-desktop:event {"id":"x y z"} -->'}, {"id": 8, "body": "一般留言"}]
        out = ts.parse_events(notes)
        self.assertEqual(list(out), ["map:m:W"])
        self.assertEqual(out["map:m:W"]["note_id"], 4)

    def test_marker_cannot_close_comment(self):
        t = ts.note_text("x", "stage:m:W:a>b", "v-->")
        self.assertEqual(t.count("-->"), 1)

    def test_last_sync(self):
        n = [note({"id": "map:a:b"}, 1, "2026-12-18T01:00:00Z"), note({"id": "map:c:d"}, 2, "2026-12-19T01:00:00Z")]
        self.assertEqual(ts.last_sync(n), {"at": "2026-12-19T01:00:00Z", "author": "王小明"})
        self.assertIsNone(ts.last_sync([{"id": 1, "body": "hi"}]))


class WriteTest(TicketsBase):
    def setUp(self):
        super().setUp()
        self.add_labels([x["name"] for x in tickets.all_labels()])
        self.meta = '<!-- adf-desktop:ticket {"format":1,"type":"feature","from":"pm","app":"0.1.0"} -->'
        self.issue = self.make_issue(7, ["adf::ticket", "adf-status::confirmed", "adf-type::feature", "adf-module:admin-auth"],
                                     description="需求內容\n\n" + self.meta, updated="2026-12-01T00:00:00Z")
        self.ents = entries(mod())

    def write(self, ents=None, ids_=None, seen=None):
        return ts.write(self.base, self.tok, self.pid, 7, ents or self.ents, ids_, seen, "0.1.0")

    def test_write_all(self):
        r = self.write(seen="2026-12-01T00:00:00Z")
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["status"], len(r["written"])), ("in-progress", 2))
        self.assertIn("adf-status::in-progress", self.issue["labels"])
        self.assertNotIn("adf-status::confirmed", self.issue["labels"])
        meta = tickets._block_of(self.issue["description"])
        self.assertEqual(meta["work_items"], [{"module": "admin-auth", "id": "WI-003"}])
        self.assertEqual((meta["type"], meta["from"]), ("feature", "pm"))  # 其他欄位不動
        self.assertTrue(self.issue["description"].startswith("需求內容\n\n"))
        notes = self.fake.notes[7]
        self.assertEqual(len(notes), 1)
        self.assertIn("對應 Work Item", notes[0]["body"])
        self.assertTrue(notes[0]["body"].rstrip().endswith("-->"))
        # 再算一次：什麼都不用寫，也不再 PUT／POST
        n_put, n_post = len(self.fake.puts), len(self.posts("/notes"))
        r = self.write()
        self.assertEqual((r["ok"], r["written"]), (True, []))
        self.assertEqual((len(self.fake.puts), len(self.posts("/notes"))), (n_put, n_post))

    def _status(self):
        return [x for x in self.issue["labels"] if x.startswith("adf-status::")]

    def _act(self, action, at):
        """人在 App 按動作；at 是標籤紀錄的時間。"""
        tickets.act(self.base, self.tok, self.pid, 7, action, self.issue["updated_at"], "原因")
        self.fake.label_events[7][-1]["created_at"] = at

    def test_wait_and_resume_round_trip(self):
        self.fake.now = "2026-12-13T00:00:00Z"  # 留言時間；假 GitLab 的標籤紀錄都在 12-12
        review = entries(mod(states={"design": "review"}))
        self.assertEqual(self.write(review)["status"], "waiting")
        self.assertIn('"status":"waiting"', self.fake.notes[7][-1]["body"])
        self.assertEqual(self.write(review)["written"], [])
        self.assertEqual(self.write(entries(mod(cur="development")))["status"], "in-progress", "簽核後自動恢復")

    def test_human_status_is_not_reverted(self):
        self.fake.now = "2026-12-13T00:00:00Z"
        review = entries(mod(states={"design": "review"}))
        self.write(review)
        self._act("resume", "2026-12-14T00:00:00Z")
        self.assertEqual(self.write(review)["written"], [], "人按了繼續處理")
        self._act("wait", "2026-12-15T00:00:00Z")
        r = self.write(entries(mod(cur="development")))
        self.assertEqual((r["status"], self._status()), (None, ["adf-status::waiting"]), "人按的等待中不自動恢復")
        self._act("resume", "2026-12-16T00:00:00Z")
        ready = entries(mod(cur="", verdict="READY"))
        self.assertEqual(self.write(ready)["status"], "done")
        self._act("rework", "2026-12-17T00:00:00Z")
        self.assertEqual((self.write(ready)["written"], self._status()), ([], ["adf-status::in-progress"]), "人退回處理")

    def _status_is(self, st, msg=""):
        self.assertEqual(self._status(), [f"adf-status::{st}"], msg)

    def _fail_notes(self, times, then=None):
        """接下來 times 次送留言失敗；then：第一次失敗時順便做的事（例如別人改了單）。"""
        real, left = gitlab.api, [times]

        def api(base, token, method, path, *a, **k):
            if method == "POST" and path.endswith("/notes") and left[0]:
                left[0] -= 1
                if then and left[0] == times - 1:
                    then()
                raise gitlab.GitLabError("http", "GitLab 回應錯誤（HTTP 500）。")
            return real(base, token, method, path, *a, **k)
        return mock.patch.object(gitlab, "api", api)

    def test_two_gates_written_once(self):
        gates = [{"id": "G-10", "name": "x", "state": "HUMAN"}, {"id": "G-11", "name": "y", "state": "HUMAN"}]
        e = entries(mod(cur="", verdict="HUMAN_REQUIRED", gates=gates))
        self.write(e)
        self._status_is("waiting")
        tickets.act(self.base, self.tok, self.pid, 7, "resume", self.issue["updated_at"])
        n = len(self.fake.notes[7])
        self.assertEqual(self.write(e)["written"], [])
        self.assertEqual(len(self.fake.notes[7]), n)
        self._status_is("in-progress")

    def test_stale_computer_does_not_resume(self):
        self.fake.now = "2026-12-13T00:00:00Z"
        self.write(entries(mod(states={"design": "review"})))
        self.write(entries(mod()))  # 另一台：同一階段、還沒看到送審
        self._status_is("waiting", "同階段的舊資料")
        self.write(entries(mod("other", "WI-9", cur="development")))
        self._status_is("waiting", "本機沒有等待中的 Work Item")
        self.write(entries(mod(cur="development")))
        self._status_is("in-progress", "審查的階段真的完成")

    def test_every_cause_must_be_cleared(self):
        self.fake.now = "2026-12-13T00:00:00Z"
        self.write(entries(mod(states={"design": "review"})))
        self.write(entries(mod(states={"design": "review"}), mod("b", "2", blockers=["缺 API"])))  # 已經是等待：這則沒有 status 標記
        self.assertNotIn('"status"', self.fake.notes[7][-1]["body"])
        self.write(entries(mod(cur="development")))
        self._status_is("waiting", "b 不在這台電腦")
        self.write(entries(mod(cur="development"), mod("b", "2")))
        self._status_is("in-progress")

    def test_blocker_resumes_only_for_the_writer(self):
        self.fake.now = "2026-12-13T00:00:00Z"
        user = lambda: [r for r in self.fake.requests if r.path == "/api/v4/user"]  # noqa: E731
        n = len(user())
        self.write(entries(mod(blockers=["缺 API"])))
        self.assertEqual(self.write(entries(mod(blockers=["缺 API"])))["written"], [])
        self.assertEqual(len(user()), n, "還沒解除時不查使用者")
        mine = self.fake.notes[7][-1]["author"]
        self.fake.notes[7][-1]["author"] = {"username": "lee.dh", "name": "李大華"}
        self.write(entries(mod()))
        self._status_is("waiting", "別人寫的阻擋")
        self.fake.notes[7][-1]["author"] = mine
        real = gitlab.api

        def no_user(base, token, method, path, *a, **k):
            if path == "/user":
                raise gitlab.GitLabError("network", "x")
            return real(base, token, method, path, *a, **k)
        with mock.patch.object(gitlab, "api", no_user):
            self.write(entries(mod()))
        self._status_is("waiting", "查不到使用者")
        self.write(entries(mod()))
        self._status_is("in-progress")

    def test_note_failure_puts_status_back(self):
        ready = entries(mod(cur="", verdict="READY"))
        with self._fail_notes(2):
            r = self.write(ready)
        self.assertEqual((r["ok"], r["written"], r["status"]), (False, [], None))
        self.assertIn("狀態已改回「已確認」", r["error"])
        self._status_is("confirmed")
        self.assertEqual(self.write(ready)["status"], "done", "下次整組重算")
        self.assertEqual(sum("done:admin-auth" in n["body"] for n in self.fake.notes[7]), 1)
        tickets.act(self.base, self.tok, self.pid, 7, "rework", self.issue["updated_at"], "還有錯")
        self.assertEqual(self.write(ready)["written"], [])
        self._status_is("in-progress", "人退回處理")

    def test_note_retried_once(self):
        with self._fail_notes(1):
            r = self.write(entries(mod(cur="", verdict="READY")))
        self.assertEqual((r["ok"], r["status"], len(r["written"])), (True, "done", 3))

    def test_note_failure_keeps_other_persons_status(self):
        def someone():
            self.issue["labels"] = ["adf::ticket", "adf-status::rejected"]
        with self._fail_notes(2, someone):
            r = self.write(entries(mod(cur="", verdict="READY")))
        self._status_is("rejected")
        self.assertEqual((r["ok"], r["written"], r["status"]), (False, [], None))
        self.assertIn("有人改過", r["error"])

    def test_note_failure_when_undo_fails_is_reported(self):
        with self._fail_notes(2, lambda: self.fake.forbid.add("update")):
            r = self.write(entries(mod(cur="", verdict="READY")))
        self._status_is("done")
        self.assertEqual((r["status"], len(r["written"])), ("done", 1))
        self.assertIn("沒辦法改回", r["error"])

    def test_note_arrived_although_the_reply_failed(self):
        """留言其實有送到（回應逾時）：不把狀態改回。"""
        ready = entries(mod(cur="", verdict="READY"))
        arrive = lambda: self.fake.notes.setdefault(7, []).append(  # noqa: E731
            {"id": 900, "body": ts.note_text("x", "done:admin-auth:WI-003", "0"), "system": False, "author": {}, "created_at": "t"})
        with self._fail_notes(2, arrive):
            r = self.write(ready)
        self.assertEqual((r["ok"], r["status"]), (False, "done"))
        self._status_is("done")

    def test_other_note_failure_keeps_status(self):
        with self._fail_notes(2):
            r = self.write()  # 對應的留言失敗：和狀態（已確認 → 處理中）無關
        self.assertEqual((r["ok"], r["written"], r["status"]), (False, ["status:7:confirmed>in-progress"], "in-progress"))
        self.assertEqual(self.write()["written"], ["map:admin-auth:WI-003"], "下次只補留言")

    def test_status_and_its_cause_go_together(self):
        ready = entries(mod(cur="", verdict="READY"))
        p = ts.collect(self.base, self.tok, self.pid, {7: ready}, "0.1.0")[0][0]
        for some in ([p["status"]["id"]], ["done:admin-auth:WI-003"], ["map:admin-auth:WI-003", "done:admin-auth:WI-003"]):
            r = self.write(ready, ids_=some)
            self.assertEqual((r["ok"], r["written"], self.fake.puts, self.fake.notes.get(7)), (False, [], [], None))
            self.assertIn("一起回填", r["error"])
        self.assertTrue(self.write(ready, ids_=["map:admin-auth:WI-003"])["ok"])
        self.assertEqual(self.write(ready, ids_=ts.item_ids(p))["status"], "done")

    def test_system_notes_do_not_hide_events(self):
        ready = entries(mod(cur="", verdict="READY"))
        self.write(ready)
        tickets.act(self.base, self.tok, self.pid, 7, "rework", self.issue["updated_at"], "還有錯")
        sysn = [{"id": 10000 + i, "body": "mentioned in commit", "system": True, "author": {}, "created_at": "t"} for i in range(1200)]
        self.fake.notes[7] += sysn[:250]
        self.assertEqual(self.write(ready)["written"], [])
        self._status_is("in-progress")
        self.fake.notes[7] += sysn[250:]
        n = len(self.fake.requests)
        ts._notes(self.base, self.tok, self.pid, 7)
        self.assertEqual(len(self.fake.requests) - n, ts.NOTE_PAGES, "有頁數上限")

    def test_waiting_without_label_events_is_kept(self):
        self.fake.now = "2026-12-13T00:00:00Z"
        self.write(entries(mod(states={"design": "review"})))
        self.fake.events_forbidden = True
        self.assertIsNone(self.write(entries(mod(cur="development")))["status"])

    def test_only_selected(self):
        r = self.write(ids_=["map:admin-auth:WI-003"])
        self.assertEqual((r["written"], r["status"]), (["map:admin-auth:WI-003"], None))
        self.assertIn("adf-status::confirmed", self.issue["labels"])
        r = self.write(ids_=[])
        self.assertEqual(r["written"], [])

    def test_conflict_writes_nothing(self):
        r = self.write(seen="old")
        self.assertEqual((r["ok"], r.get("conflict")), (False, True))
        self.assertEqual((self.fake.puts, self.fake.notes.get(7)), ([], None))

    def test_forbidden_is_reported_not_raised(self):
        self.fake.forbid.add("update")
        r = self.write()
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "沒有權限回填 #7")

    def test_unauthorized_raises(self):
        with self.assertRaises(gitlab.GitLabError) as c:
            ts.write(self.base, "bad", self.pid, 7, self.ents, None, None, "0.1.0")
        self.assertEqual(c.exception.kind, "unauthorized")

    def test_missing_block_is_rebuilt_from_labels(self):
        self.issue["description"] = "只有文字"
        self.write()
        meta = tickets._block_of(self.issue["description"])
        self.assertEqual((meta["type"], meta["from"], meta["work_items"]), ("feature", "other", [{"module": "admin-auth", "id": "WI-003"}]))

    def test_legacy_work_item_replaced(self):
        self.issue["description"] = '需求\n\n<!-- adf-desktop:ticket {"format":1,"work_item":"WI-003"} -->'
        self.write(entries(mod(wi="WI-004")))  # 換了一個 Work Item：寫入時舊字串轉成 work_items
        meta = tickets._block_of(self.issue["description"])
        self.assertNotIn("work_item", meta)
        self.assertEqual(meta["work_items"], [{"module": "admin-auth", "id": "WI-003"}, {"module": "admin-auth", "id": "WI-004"}])

    def test_other_ticket_status_not_touched(self):
        self.issue["labels"] = ["adf::ticket", "adf-status::new"]
        r = self.write()
        self.assertEqual((r["ok"], r["written"]), (True, []))
        self.assertEqual(self.fake.puts, [])

    def test_duplicate_events_keep_smallest(self):
        body = ts.note_text("x", "map:admin-auth:WI-003", "0.1.0", "design")
        self.fake.notes[7] = [{"id": 3, "body": body, "system": False, "author": {"name": "李大華"}, "created_at": "t"}]
        ts._dedupe(self.base, self.tok, self.pid, 7, {"map:admin-auth:WI-003": 3})
        self.assertEqual(len(self.fake.notes[7]), 1)
        self.fake.notes[7].append({"id": 9, "body": body, "system": False, "author": {"name": "王小明"}, "created_at": "t"})
        ts._dedupe(self.base, self.tok, self.pid, 7, {"map:admin-auth:WI-003": 9})
        self.assertEqual([n["id"] for n in self.fake.notes[7]], [3])
        # 自己寫的是最小的就留著；別人的不刪
        self.fake.notes[7].append({"id": 12, "body": body, "system": False, "author": {"name": "他人"}, "created_at": "t"})
        ts._dedupe(self.base, self.tok, self.pid, 7, {"map:admin-auth:WI-003": 3})
        self.assertEqual([n["id"] for n in self.fake.notes[7]], [3, 12])

    def test_collect_skips_unknown_and_reports_forbidden(self):
        plans, errors = ts.collect(self.base, self.tok, self.pid, {7: self.ents, 99: self.ents}, "0.1.0")
        self.assertEqual(([p["iid"] for p in plans], errors), ([7], []))
        self.assertEqual(plans[0]["title"], "t7")
        plans, _e = ts.collect(self.base, self.tok, self.pid, {7: self.ents}, "0.1.0", skipped=ts.item_ids(plans[0]))
        self.assertEqual(plans, [])

    def test_detail_hides_marker_and_shows_last_sync(self):
        self.write()
        d = tickets.detail(self.base, self.tok, self.pid, 7)
        self.assertNotIn("adf-desktop:event", d["notes"][0]["body"])
        self.assertTrue(d["notes"][0]["body"].startswith(ts.HEAD))
        self.assertEqual(d["last_sync"]["author"], "王小明")


class ApiSyncTest(_ApiMixin, TicketsBase):
    def setUp(self):
        super().setUp()
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.proj = str(Path(td.name) / "repo")
        subprocess.run(["git", "init", "-q", self.proj], check=True)
        subprocess.run(["git", "-C", self.proj, "remote", "add", "origin", f"{self.fake.url}/g/p1.git"], check=True)
        self.api = self.make_api()
        self.add_labels([x["name"] for x in tickets.all_labels()])
        self.api._reports[self.proj] = {"modules": [mod()]}
        self.api._sync_gate = lambda path: None  # 同步檢查另外測
        self.issue = self.make_issue(7, ["adf::ticket", "adf-status::confirmed", "adf-module:admin-auth"],
                                     description='x\n\n<!-- adf-desktop:ticket {"format":1} -->')

    def test_default_is_preview_and_writes_nothing(self):
        r = self.api.ticket_sync_check(self.proj)
        self.assertEqual((r["state"], r["mode"], len(r["items"])), ("preview", "preview", 1))
        it = r["items"][0]
        self.assertEqual((it["iid"], [e["kind"] for e in it["events"]], it["status"]["text"]),
                         (7, ["map"], "狀態：已確認 → 處理中"))
        self.assertEqual(self.fake.puts, [])

    def test_apply_selected_then_nothing_left(self):
        it = self.api.ticket_sync_check(self.proj)["items"][0]
        r = self.api.ticket_sync_apply(self.proj, [{"iid": 7, "ids": [e["id"] for e in it["events"]], "seen_updated_at": it["updated_at"]}])
        self.assertEqual(r["results"][0]["written"], ["map:admin-auth:WI-003"])
        self.assertEqual(self.api.ticket_sync_check(self.proj)["items"][0]["status"]["id"], it["status"]["id"])
        r = self.api.ticket_sync_apply(self.proj, [{"iid": 7, "ids": [it["status"]["id"]], "seen_updated_at": self.issue["updated_at"]}])
        self.assertEqual(r["results"][0]["status"], "in-progress")
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "none")

    def test_apply_conflict(self):
        it = self.api.ticket_sync_check(self.proj)["items"][0]
        r = self.api.ticket_sync_apply(self.proj, [{"iid": 7, "ids": ["map:admin-auth:WI-003"], "seen_updated_at": "old"}])
        self.assertTrue(r["results"][0]["conflict"])
        self.assertEqual(self.fake.puts, [])

    def test_skip_hides_until_new_event(self):
        it = self.api.ticket_sync_check(self.proj)["items"][0]
        self.assertTrue(self.api.ticket_sync_skip(self.proj, [e["id"] for e in it["events"]] + [it["status"]["id"]])["ok"])
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "none")
        self.api._reports[self.proj] = {"modules": [mod(states={"design": "review"})]}
        r = self.api.ticket_sync_check(self.proj)  # 新的事件（等待）又會出現
        self.assertEqual([e["kind"] for e in r["items"][0]["events"]], ["wait"])

    def test_auto_writes_everything(self):
        self.api._store.update_settings({"ticket_sync": "auto"})
        r = self.api.ticket_sync_check(self.proj)
        self.assertEqual((r["state"], len(r["items"]), r["errors"]), ("applied", 1, []))
        self.assertIn("adf-status::in-progress", self.issue["labels"])
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "none")

    def test_auto_keeps_skipped(self):
        it = self.api.ticket_sync_check(self.proj)["items"][0]
        self.api.ticket_sync_skip(self.proj, [it["status"]["id"]])
        self.api._store.update_settings({"ticket_sync": "auto"})
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "applied")
        self.assertIn("adf-status::confirmed", self.issue["labels"], "略過的狀態變更，改成自動回填後也不寫")
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "none")

    def _st(self):
        return [x for x in self.issue["labels"] if x.startswith("adf-status::")]

    def _skip_all(self):
        it = self.api.ticket_sync_check(self.proj)["items"][0]
        self.api.ticket_sync_skip(self.proj, [e["id"] for e in it["events"]] + ([it["status"]["id"]] if it["status"] else []))

    def test_skipped_wait_does_not_revert_people_in_auto_mode(self):
        self.api._reports[self.proj] = {"modules": [mod(states={"design": "review"})]}
        self._skip_all()
        self.api._store.update_settings({"ticket_sync": "auto"})
        tickets.act(self.base, self.tok, self.pid, 7, "start", self.issue["updated_at"])
        for _ in range(2):
            self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "none")
            self.assertEqual(self._st(), ["adf-status::in-progress"])
        self.api._reports[self.proj] = {"modules": [mod(states={"design": "review"}, blockers=["新的阻擋"])]}
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "applied")
        self.assertEqual(self._st(), ["adf-status::waiting"], "略過不會永久擋住新的事件")

    def test_view_lists_what_the_status_needs(self):
        self.api._reports[self.proj] = {"modules": [mod(states={"design": "review"})]}
        it = self.api.ticket_sync_check(self.proj)["items"][0]
        self.assertEqual(it["status"]["needs"], ["wait:admin-auth:WI-003:design"])
        r = self.api.ticket_sync_apply(self.proj, [{"iid": 7, "ids": [it["status"]["id"]], "seen_updated_at": it["updated_at"]}])
        self.assertFalse(r["results"][0]["ok"])
        self.assertEqual(self.fake.puts, [])

    def test_apply_checks_sync_first(self):
        it = self.api.ticket_sync_check(self.proj)["items"][0]
        self.api._sync_gate = lambda path: ts.NOT_SYNCED_MSG
        r = self.api.ticket_sync_apply(self.proj, [{"iid": 7, "ids": [e["id"] for e in it["events"]], "seen_updated_at": it["updated_at"]}])
        self.assertEqual((r["error"], self.fake.puts), (ts.NOT_SYNCED_MSG, []))

    def test_report_recomputed_only_when_project_changes(self):
        f = Path(self.proj) / "modules" / "admin-auth" / "manifest.yaml"
        f.parent.mkdir(parents=True)
        f.write_text("a: 1", "utf-8")
        info = {"path": self.proj, "state": "installed", "module_root": ".", "modules": ["admin-auth"], "git": True}
        self.api._project = lambda path: self.api._info.setdefault(path, info)
        self.api._reports.clear()
        with mock.patch("adf_desktop.app.proj.raw_report", return_value={"modules": []}) as run:
            for _ in range(3):
                self.api._local_modules(self.proj)
            self.assertEqual(run.call_count, 1, "沒有變動時沿用")
            f.write_text("a: 22", "utf-8")  # 還沒加入 git 的檔案再改一次：git status 不變
            os.utime(f, ns=(1, 1))
            self.api._local_modules(self.proj)
            self.assertEqual(run.call_count, 2, "manifest 有改")
            (Path(self.proj) / "new.txt").write_text("x", "utf-8")
            self.api._local_modules(self.proj)
            self.assertEqual(run.call_count, 3, "工作區有變動")
            self.api.project_status(self.proj)
            self.api._local_modules(self.proj)
            self.assertEqual(run.call_count, 4, "進度頁剛算過的直接沿用")
            with mock.patch("adf_desktop.app.gitops.state_key", return_value=None):  # 不是 git 專案：照舊沿用
                self.api._local_modules(self.proj)
            self.assertEqual(run.call_count, 4)

    def test_off_does_not_call_gitlab(self):
        self.api._store.update_settings({"ticket_sync": "off"})
        n = len(self.fake.requests)
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "off")
        self.assertEqual(len(self.fake.requests), n)

    def test_setting_validated(self):
        self.api.save_settings({"ticket_sync": "bogus"})
        self.assertEqual(self.api._store.settings["ticket_sync"], "preview")
        self.api.save_settings({"ticket_sync": "auto"})
        self.assertEqual(self.api._store.settings["ticket_sync"], "auto")

    def test_no_mapping_does_not_call_gitlab(self):
        self.api._reports[self.proj] = {"modules": [mod(title="無單號")]}
        n = len(self.fake.requests)
        self.assertEqual(self.api.ticket_sync_check(self.proj)["state"], "none")
        self.assertEqual(len(self.fake.requests), n)

    def test_not_synced_blocks(self):
        del self.api._sync_gate  # 用真的檢查：fetch 失敗（假 GitLab 沒有 git 服務）
        r = self.api.ticket_sync_check(self.proj)
        self.assertEqual((r["state"], r["reason"]), ("blocked", ts.NOT_SYNCED_MSG))
        self.assertEqual(self.fake.puts, [])

    def test_bad_args(self):
        for items in ("x", [{"iid": 7}], [{"iid": "a", "ids": [], "seen_updated_at": ""}]):
            self.assertEqual(self.api.ticket_sync_apply(self.proj, items)["kind"], "invalid")
        self.assertEqual(self.api.ticket_sync_skip(self.proj, [1])["kind"], "invalid")


if __name__ == "__main__":
    unittest.main()
