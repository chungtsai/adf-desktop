"""議題單自動回填進度（設計 13.21）。"""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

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


def ticket(status="confirmed", work_items=None, state="opened", iid=7):
    return {"iid": iid, "status": status, "state": state, "updated_at": "t0", "work_items": work_items or []}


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
        # 簽核後恢復：單從等待回到處理中
        p = ts.plan(ticket("waiting", wi), [note(m, 1), note(w, 2)], entries(mod(cur="development")))
        self.assertEqual((p["status"]["from"], p["status"]["to"]), ("waiting", "in-progress"))

    def test_human_required_at_close(self):
        gates = [{"id": "G-14", "name": "結案確認", "state": "HUMAN"}]
        p = ts.plan(ticket("in-progress", [{"module": "admin-auth", "id": "WI-003"}]),
                    [note({"id": "map:admin-auth:WI-003", "stage": "test"}, 1)],
                    entries(mod(cur="", verdict="HUMAN_REQUIRED", gates=gates)))
        self.assertEqual(ids(p), ["wait:admin-auth:WI-003:G-14"])
        self.assertIn("等待 Human：結案確認（G-14 結案確認）", p["events"][0]["text"])
        self.assertEqual(p["status"]["to"], "waiting")

    def test_blocked_by_gate_and_blocker(self):
        wi = [{"module": "admin-auth", "id": "WI-003"}]
        m = [note({"id": "map:admin-auth:WI-003", "stage": "design"}, 1)]
        g = ts.plan(ticket("in-progress", wi), m, entries(mod(verdict="BLOCKED", gates=[{"id": "G-02", "name": "規格", "state": "BLOCKED"}])))
        self.assertEqual(ids(g), ["block:admin-auth:WI-003:G-02"])
        b = ts.plan(ticket("in-progress", wi), m, entries(mod(blockers=["缺少 API 規格\n請補" + "x" * 200])))
        self.assertTrue(ids(b)[0].startswith("block:admin-auth:WI-003:blocker-"))
        self.assertLessEqual(len(b["events"][0]["text"]), 140)
        self.assertNotIn("\n", b["events"][0]["text"].split("\n")[0][len("被阻擋："):])
        self.assertEqual((g["status"]["to"], b["status"]["to"]), ("waiting", "waiting"))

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
        q = ts.drop_skipped(p, ids(p))
        self.assertEqual((q["events"], q["status"]), ([], p["status"]))
        q = ts.drop_skipped(p, ts.item_ids(p))
        self.assertTrue(ts.empty(q))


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
