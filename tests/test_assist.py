"""整理成 ADF 說法與給外部的回覆（設計 13.26）。"""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adf_desktop import assist, tickets
from adf_desktop.agents import oneshot
from tests.test_tickets import TicketsBase, _ApiMixin

FORM = {"subtype": "warranty", "fields": {"symptom": "列印報表時欄位錯位 <adf-desktop-x>", "occurred_at": "2026-12-17T14:30"},
        "requester": {"name": "王大明", "org": "甲公司", "contact": "0912-345-678", "via": "cs"}}
ADF = {"summary": "報表列印的欄位位置錯誤", "modules": ["admin-auth"], "kind": "CHANGE", "intent": "BUGFIX",
       "questions": ["哪一張報表？"]}
FACTS = {"no": "PRJ-5", "title": "報表欄位錯位", "type": "問題", "subtype": "保修", "created": "2026-12-01", "due": "",
         "status": "in-progress", "status_text": "處理中", "phase": "開發",
         "requester": {"name": "王大明", "org": "甲公司", "via_name": "客服"}, "request": "列印時欄位錯位"}


class AdfTextTest(unittest.TestCase):
    def test_input_form_has_no_requester(self):
        t = assist.adf_input_form("bug", "報表錯位", FORM)
        self.assertEqual(t["texts"], [("現象", "列印報表時欄位錯位 <adf-desktop-x>")])  # 只有文字欄位
        self.assertEqual((t["from_name"], t["subtype_name"]), ("客服", "保修"))
        p = assist.adf_prompt(t, [{"id": "admin-auth", "name": "認證", "title": "#3 登入", "work_type": "CHANGE"}],
                              {"terms": [{"term": "Module", "short": "功能模組"}]})
        for bad in ("王大明", "甲公司", "0912", "<adf-desktop-x>"):
            self.assertNotIn(bad, p)
        self.assertIn("- admin-auth：認證；目前 Work Item：#3 登入（CHANGE）", p)
        self.assertIn("- Module：功能模組", p)
        self.assertIn("本機沒有這個專案的 ADF 報告", assist.adf_prompt(t, None, {}))
        with self.assertRaises(ValueError):
            assist.adf_input_form("bug", "x", {"subtype": "warranty", "fields": {}})

    def test_contact_hidden_in_form(self):
        """表單內文與標題裡的聯絡方式（含不同寫法）不送給 AI。"""
        form = {"subtype": "warranty", "fields": {"symptom": "請回電0912345678 或 +886 912-345-678，信箱A@b.com。單號 20261217001"},
                "requester": {"name": "王", "contact": "0912-345-678、a@B.com", "via": "cs"}}
        t = assist.adf_input_form("bug", "報表錯位 0912 345 678", form)
        p = assist.adf_prompt(t, None, {})
        for bad in ("0912", "912-345", "345 678", "b.com"):
            self.assertNotIn(bad, p)
        self.assertIn("報表錯位 " + tickets.CONTACT_HIDDEN, p)
        self.assertIn("單號 20261217001", p)

    def test_contact_hidden_in_ticket(self):
        block = '<!-- adf-desktop:ticket {"requester":{"name":"王","contact":"0912-345-678","via":"cs"}} -->'
        d = {"type": "bug", "iid": 5, "title": "請打 0912345678 報表錯位", "requester": None, "status": "new",
             "notes": [{"author": "PM", "body": "已打 0912 345 678"}],
             "description": f"**提出人**：王（客服轉來）・聯絡方式：0912-345-678\n\n**現象**\n錯位\n\n{block}\n網頁上多寫的一行"}
        texts = {"chat": tickets.chat_block(d, "g/p"), "adf": assist.adf_prompt(assist.adf_input_ticket(d), None, {}),
                 "reply": json.dumps(assist.reply_facts(d, None), ensure_ascii=False)}
        for name, s in texts.items():
            self.assertNotRegex(s, r"0912|345.?678", name)
            self.assertNotIn("adf-desktop:ticket", s, name)
            self.assertIn("報表錯位", s, name)
        self.assertIn("網頁上多寫的一行", texts["chat"])
        self.assertEqual(assist.reply_facts(d, None)["title"], "請打 報表錯位")

    def test_input_ticket(self):
        d = {"type": "feature", "subtype_name": "一般", "title": "t", "requester": {"name": "王大明", "contact": "0912-345-678", "via_name": "客戶"},
             "description": "**提出人**：王大明（客戶）・聯絡方式：0912-345-678\n\n**需求內容**\n請打 0912-345-678\n\n"
                            + assist.section(assist.check_adf(ADF), "李") }
        t = assist.adf_input_ticket(d)
        self.assertNotIn("0912", t["description"])
        self.assertNotIn("王大明", t["description"])
        self.assertNotIn("ADF 說法", t["description"])  # 再整理一次時不帶舊的整理結果
        self.assertEqual(t["from_name"], "客戶")

    def test_parse(self):
        text = "好的：\n```json\n" + json.dumps({
            "title": "報表 <adf-desktop-y>欄位", "summary": "x" * 5000 + "<!-- z -->",
            "modules": [{"id": "admin-auth", "reason": "r"}, {"id": "nope", "reason": "r"}, {"id": "bad id!"}, "admin-auth"],
            "new_module": "admin-auth", "kind": "PATCH", "intent": "BUGFIX", "questions": ["q"] * 12}, ensure_ascii=False) + "\n```"
        r = assist.parse_adf(text, ["admin-auth"])
        self.assertEqual(r["title"], "報表 欄位")
        self.assertEqual(len(r["summary"]), assist.ADF_SUMMARY_MAX)
        self.assertEqual(r["modules"], [{"id": "admin-auth", "reason": "r"}])
        self.assertEqual(r["unknown_modules"], ["nope"])
        self.assertIsNone(r["new_module"])  # 本機已有的 ID 不算新 Module
        self.assertEqual((r["kind"], r["intent"]), (None, "BUGFIX"))
        self.assertEqual(len(r["questions"]), assist.ADF_QUESTIONS)
        self.assertNotIn("<!--", assist.parse_adf('{"summary": "a<!-- b -->"}', [])["summary"])
        self.assertEqual(assist.parse_adf("我不知道 <adf-desktop-q>", ["a"]), {"raw": "我不知道"})
        self.assertEqual(assist.parse_adf('{"modules": [], "new_module": {"id": "new-x"}}', None)["new_module"], "new-x")

    def test_check(self):
        self.assertEqual(assist.check_adf(dict(ADF, summary=" s \r\n t ")), {**ADF, "summary": "s \n t"})
        for bad in ("x", dict(ADF, summary=" "), dict(ADF, modules=["bad id"]), dict(ADF, kind="X"),
                    dict(ADF, questions=["q"] * 11), dict(ADF, questions=["q" * 201]), dict(ADF, modules="a")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                assist.check_adf(bad)
        self.assertNotIn("-->", assist.check_adf(dict(ADF, summary="a --> b"))["summary"])

    def test_section_put_and_replace(self):
        a = assist.check_adf(ADF)
        sec = assist.section(a, "王小明")
        self.assertTrue(sec.startswith(assist.ADF_BEGIN + "\n**ADF 說法**（含 AI 整理，王小明確認）"))
        self.assertIn("- 工作類型：CHANGE／BUGFIX", sec)
        self.assertIn("  - 哪一張報表？", sec)
        d1 = assist.put_section("原文\n\n附件\n\n![a](/u)", sec)
        self.assertTrue(d1.startswith("原文\n\n附件\n\n![a](/u)\n\n" + assist.ADF_BEGIN))
        d2 = assist.put_section(d1 + "\n\n人後來加的字", assist.section(dict(a, summary="新描述"), "李大華"))
        self.assertEqual(d2.count(assist.ADF_BEGIN), 1)
        self.assertIn("新描述", d2)
        self.assertNotIn("報表列印的欄位位置錯誤", d2)
        self.assertTrue(d2.endswith("人後來加的字"))  # 取代原位置，其他文字不動
        broken = d1.replace(assist.ADF_END, "")  # 有人在網頁上刪掉結束標記：當成沒有這段，加在最後
        self.assertEqual(assist.put_section(broken, sec).count(assist.ADF_BEGIN), 2)
        self.assertEqual(assist.remove_section(d1), "原文\n\n附件\n\n![a](/u)")
        self.assertEqual(assist.put_section("", sec), sec)
        meta = assist.adf_meta(a, "王小明", "2026-12-18T10:00:00+08:00")
        self.assertEqual(tickets.adf_hint({"adf": meta}), {"kind": "CHANGE", "intent": "BUGFIX", "modules": ["admin-auth"]})
        self.assertIsNone(tickets.adf_hint({"adf": {"kind": "X"}}))
        self.assertIsNone(tickets.adf_hint(None))


class ReplyTextTest(unittest.TestCase):
    def test_facts_only_listed_fields(self):
        d = {"iid": 5, "title": "報表欄位錯位", "type": "bug", "subtype_name": "保修", "status": "in-progress",
             "created_at": "2026-12-01T03:00:00Z", "due": "", "modules": ["admin-auth"], "assignee": {"username": "lee.dh"},
             "requester": {"name": "王大明", "org": "甲公司", "contact": "0912-345-678", "via": "cs", "via_name": "客服"},
             "notes": [{"body": "內部討論 src/a.py"}],
             "description": "**提出人**：王大明（甲公司，客服轉來）・聯絡方式：0912-345-678\n**子類**：保修\n\n**現象**\n列印時欄位錯位\n\n"
                            "**發生時間**：2026-12-17 14:30\n\n" + assist.section(assist.check_adf(ADF), "李")}
        mmap = {"admin-auth": {"iid": 5, "finished": False, "stage_key": "development.backend", "work_item": "WI-003"},
                "other": {"iid": 5, "finished": False, "stage_key": "verification.execution", "work_item": "WI-001"}}
        f = assist.reply_facts(d, mmap, "PRJ")
        self.assertEqual(f, {**FACTS, "created": "2026-12-01"})
        s = json.dumps(f, ensure_ascii=False)
        for bad in ("admin-auth", "WI-003", "lee.dh", "0912", "src/a.py", "ADF 說法"):
            self.assertNotIn(bad, s)
        self.assertEqual(assist.reply_facts(dict(d, status="new"), mmap)["phase"], "")  # 確認前不說階段
        self.assertEqual(assist.reply_facts(d, None)["no"], "#5")

    def test_phase(self):
        for key, want in (("analysis", 0), ("design", 1), ("development.frontend", 2), ("verification.execution", 3),
                          ("verification.acceptance", 4), ("verification.traceability", 4), ("odd", None), ("", None)):
            self.assertEqual(assist.phase_of(key), want, key)
        self.assertEqual(assist.ticket_phase({"m": {"iid": 3, "finished": False, "stage_key": "odd"}}, 3), "處理中")
        self.assertIsNone(assist.ticket_phase({"m": {"iid": 3, "finished": True, "stage_key": "design"}}, 3))
        self.assertIsNone(assist.ticket_phase(None, 3))

    def test_templates(self):
        self.assertEqual([assist.reply_default(s) for s in ("new", "need-info", "confirmed", "waiting", "done", "rejected", None)],
                         ["received", "need_info", "progress", "progress", "done", "closed", "progress"])
        t = assist.template(FACTS, "progress", "2026-12-31", "", "formal")
        self.assertTrue(t.startswith("甲公司 王大明 您好：\n\n關於您反映的「報表欄位錯位」（單號 PRJ-5），目前狀態：處理中，進行到「開發」階段。預計 2026 年 12 月 31 日完成。"))
        self.assertIn("完成時間確定後會再通知您", assist.template(FACTS, "progress", "", "", "brief"))
        self.assertTrue(assist.template(FACTS, "progress", "", "", "brief").startswith("關於您反映"))
        self.assertIn("需要請您補充以下資料：\n請提供截圖", assist.template(FACTS, "need_info", "", "請提供截圖", "formal"))
        self.assertIn("原因：重複的需求", assist.template(dict(FACTS, status="rejected"), "closed", "", "重複的需求", "formal"))
        self.assertIn("補充說明：週五前會更新", assist.template(FACTS, "done", "", "週五前會更新", "formal"))
        self.assertTrue(assist.template(dict(FACTS, requester=None), "received", "", "", "formal").startswith("您好：\n\n您反映的「報表欄位錯位」我們已收到，單號 PRJ-5。"))
        for args in (("nope", "", "", "formal"), ("done", "2026/12/31", "", "formal"), ("done", "2026-02-30", "", "formal"),
                     ("done", "", "x" * 1001, "formal"), ("done", "", "", "loud")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                assist.template(FACTS, *args)

    def test_prompt_and_clean_facts(self):
        f = assist.clean_facts({**FACTS, "modules": ["admin-auth"], "title": "a\nb", "request": "x <adf-desktop-z> y"})
        self.assertNotIn("modules", f)
        self.assertEqual((f["title"], f["request"]), ("a b", "x  y"))
        p = assist.reply_prompt(f, "progress", "", "", "formal", "範本內文")
        self.assertIn("預計日期：沒有（不要提日期）", p)
        self.assertIn("## 目前的範本\n範本內文", p)
        self.assertIn("提出人：甲公司 王大明（客服）", p)
        self.assertEqual(assist.parse_reply("```\n內文\n```"), "內文")
        self.assertEqual(assist.clean_facts("x")["requester"], None)

    def test_external_check(self):
        text = ("請看 src/app.py 與 https://gitlab.x.com/a?b=1，BR-001、WI-3。\n"
                "admin-auth 的 Module 在 C:\\proj\\a 與 ../x，提交 a1b2c3d，@lee.dh、x@y.com、10.0.0.1、`run()`、adf-develop、report.mjs\n"
                "    code line")
        got = [(m["reason"], m["text"], m["line"]) for m in assist.external_check(text, ["admin-auth", "gitlab.x.com"])]
        want = [("檔案路徑", "src/app.py", 1), ("網址", "https://gitlab.x.com/a?b=1", 1), ("內部 ID", "BR-001", 1), ("內部 ID", "WI-3", 1),
                ("內部名稱", "admin-auth", 2), ("內部用語", "Module", 2), ("檔案路徑", "C:\\proj\\a", 2), ("檔案路徑", "../x", 2),
                ("提交編號", "a1b2c3d", 2), ("帳號", "@lee.dh", 2), ("Email", "x@y.com", 2), ("IP 位址", "10.0.0.1", 2),
                ("程式碼", "`run()`", 2), ("內部名稱", "adf-develop", 2), ("檔名", "report.mjs", 2), ("程式碼", "    code line", 3)]
        self.assertEqual(got, want)
        ok = "單號 #12、PRJ-12，12/31 前完成，2026-12-31、14:30，A 公司/B 部門，金額 1,234.5 元，版本 v2 上線。謝謝！"
        self.assertEqual(assist.external_check(ok, ["admin-auth"]), [])
        self.assertEqual(assist.external_check("單號 REQ-20，另見 REQ-21、XREQ-20", [], ["REQ-20"]),
                         [{"start": 13, "end": 19, "line": 1, "text": "REQ-21", "reason": "內部 ID", "level": "warn"}])
        m = assist.external_check("看 www.abc.com。")[0]
        self.assertEqual((m["text"], m["level"]), ("www.abc.com", "warn"))
        self.assertEqual(assist.external_check("Stage", [])[0]["level"], "hint")

    def test_reply_log(self):
        self.assertEqual(assist.reply_log("第一行\n\n第二行", {"name": "王大明", "via_name": "客服"}),
                         "已回覆外部（客服・王大明）：\n\n> 第一行\n>\n> 第二行")
        self.assertEqual(assist.reply_log("x", None), "已回覆外部：\n\n> x")


class OneshotTest(unittest.TestCase):
    def test_mock_and_errors(self):
        job: dict = {}
        txt = oneshot.run({"kind": "mock"}, None, "s", "p", job, "adf", {"modules": ["a"], "title": "t", "type": "bug"})
        r = assist.parse_adf(txt, ["a"])
        self.assertEqual((r["modules"][0]["id"], r["kind"], r["intent"]), ("a", "CHANGE", "BUGFIX"))
        self.assertIsNone(job["cancel_fn"])
        with self.assertRaises(oneshot.OneshotError) as c:
            oneshot.run({"kind": "mock"}, None, "s", "p", {"cancel": True}, "adf", {})
        self.assertEqual(c.exception.kind, "cancelled")
        with mock.patch.object(oneshot, "TIMEOUT", 0.1), self.assertRaises(oneshot.OneshotError) as c:
            oneshot.run({"kind": "mock"}, None, "s", "p", {}, "reply", {"draft": "x"})
        self.assertEqual(c.exception.kind, "timeout")
        with mock.patch.object(oneshot, "mock_reply", return_value="  "), self.assertRaises(oneshot.OneshotError) as c:
            oneshot.run({"kind": "mock"}, None, "s", "p", {}, "reply", {})
        self.assertEqual(c.exception.kind, "empty")
        with self.assertRaises(oneshot.OneshotError):
            oneshot.run({"kind": "nope"}, None, "s", "p", {})

    def test_acp_denies_every_tool(self):
        import asyncio
        a = oneshot._OneshotAcp(".", ["x"], None, lambda s: "sys")
        for kind in ("read", "search", "edit", "execute", "other"):
            self.assertFalse(asyncio.run(a._decide({"kind": kind, "title": "t"})))


class AssistGitLabTest(_ApiMixin, TicketsBase):
    def setUp(self):
        super().setUp()
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.proj = str(Path(td.name) / "repo")
        subprocess.run(["git", "init", "-q", self.proj], check=True)
        subprocess.run(["git", "-C", self.proj, "remote", "add", "origin", f"{self.fake.url}/g/p1.git"], check=True)
        self.api = self.make_api()
        self.api._store.update_settings({"role": "pm", "agent": "mock"})
        self.add_labels([x["name"] for x in tickets.all_labels()])
        self.api._reports[self.proj] = {"modules": [
            {"id": "admin-auth", "name": "認證", "work_item_id": "WI-003", "title": "#5 處理", "done": 2, "total": 5,
             "current": "開發", "current_key": "development.backend"}]}
        self.api._glossary[self.proj] = {"terms": []}

    def wait(self, r):
        self.assertIn("job", r, r)
        for _ in range(100):
            p = self.api.ticket_assist_poll(r["job"])
            if p["done"]:
                return p
            time.sleep(0.1)
        self.fail("AI 呼叫沒有結束")

    def test_create_with_adf(self):
        r = self.api.ticket_create(self.proj, "bug", "報表錯位", "", [], FORM, ADF)
        self.assertTrue(r["ok"], r)
        it = self.fake.issues[0]
        self.assertIn("adf-module:admin-auth", it["labels"])
        self.assertIn("**ADF 說法**（含 AI 整理，王小明確認）", it["description"])
        self.assertTrue(it["description"].index("**現象**") < it["description"].index(assist.ADF_BEGIN))  # 原文在前、不改
        d = self.api.ticket_detail(self.proj, r["iid"])
        self.assertEqual(d["adf"], {"kind": "CHANGE", "intent": "BUGFIX", "modules": ["admin-auth"]})
        self.assertTrue(d["created_at"])
        block = tickets._block_of(it["description"])
        self.assertEqual((block["adf"]["by"], block["adf"]["ai"]), ("王小明", True))

    def test_create_adf_rules(self):
        self.assertEqual(self.api.ticket_create(self.proj, "other", "t", "", [], {"subtype": "inquiry", "fields": {"detail": "x"}}, ADF)["kind"], "invalid")
        self.assertEqual(self.api.ticket_create(self.proj, "bug", "t", "", [], FORM, dict(ADF, kind="X"))["kind"], "invalid")
        self.api._store.update_settings({"role": "dev"})
        self.assertEqual(self.api.ticket_create(self.proj, "feature", "t", "", [], {"subtype": "general", "fields": {"need": "x"}}, ADF)["kind"], "invalid")
        self.assertEqual(self.fake.issues, [])

    def test_apply_to_ticket(self):
        it = self.make_issue(3, ["adf::ticket", "adf-status::new", "adf-type::feature", "adf-from::pm"],
                             description='原文\n\n<!-- adf-desktop:ticket {"format":1,"type":"feature","from":"pm"} -->')
        r = self.api.ticket_adf_apply(self.proj, 3, it["updated_at"], ADF)
        self.assertEqual(r["modules_added"], ["admin-auth"])
        self.assertTrue(it["description"].startswith("原文\n\n" + assist.ADF_BEGIN))
        self.assertEqual(tickets._block_of(it["description"])["from"], "pm")
        self.assertEqual(len(self.fake.puts), 1)  # 說明與標籤同一次 PUT
        r = self.api.ticket_adf_apply(self.proj, 3, it["updated_at"], dict(ADF, summary="第二次"))
        self.assertEqual(r["modules_added"], [])
        self.assertEqual(it["description"].count(assist.ADF_BEGIN), 1)
        self.assertIn("第二次", it["description"])
        self.assertEqual(self.api.ticket_adf_apply(self.proj, 3, "old", ADF)["kind"], "conflict")
        it["labels"] = ["adf::ticket", "adf-status::confirmed", "adf-type::feature"]
        self.assertEqual(self.api.ticket_adf_apply(self.proj, 3, it["updated_at"], ADF)["kind"], "invalid_action")
        self.assertEqual(self.api.ticket_adf_apply(self.proj, 3, it["updated_at"], dict(ADF, summary=""))["kind"], "invalid")

    def test_apply_rebuilds_missing_block(self):
        it = self.make_issue(4, ["adf::ticket", "adf-status::need-info", "adf-type::bug", "adf-from::cs"], description="人改過的說明")
        self.assertTrue(self.api.ticket_adf_apply(self.proj, 4, it["updated_at"], ADF)["ok"])
        b = tickets._block_of(it["description"])
        self.assertEqual((b["from"], b["type"], b["adf"]["kind"]), ("cs", "bug", "CHANGE"))

    def test_assist_adf_form_and_ticket(self):
        p = self.wait(self.api.ticket_assist_adf(self.proj, {"mode": "form", "kind": "bug", "title": "報表錯位", "form": FORM}))
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["local_modules"], ["admin-auth"])
        self.assertEqual(p["result"]["modules"][0]["id"], "admin-auth")
        it = self.make_issue(6, ["adf::ticket", "adf-status::new", "adf-type::feature"], description="要匯出")
        p = self.wait(self.api.ticket_assist_adf(self.proj, {"mode": "ticket", "iid": 6}))
        self.assertEqual((p["ok"], p["result"]["intent"]), (True, "FEATURE"))
        it["labels"] = ["adf::ticket", "adf-status::confirmed", "adf-type::feature"]
        self.assertEqual(self.wait(self.api.ticket_assist_adf(self.proj, {"mode": "ticket", "iid": 6}))["kind"], "invalid_action")

    def test_assist_rules_and_cancel(self):
        bad = [("gitlab:1", {"mode": "ticket", "iid": 1}, "not_local"), (self.proj, {"mode": "x"}, "invalid"),
               (self.proj, {"mode": "form", "kind": "other", "title": "t", "form": {}}, "invalid"),
               (self.proj, {"mode": "form", "kind": "bug", "title": "t", "form": {"subtype": "general", "fields": {}}}, "invalid"),
               (self.proj, {"mode": "ticket", "iid": "x"}, "invalid")]
        for path, payload, kind in bad:
            with self.subTest(payload=payload):
                self.assertEqual(self.api.ticket_assist_adf(path, payload)["kind"], kind)
        r = self.api.ticket_assist_adf(self.proj, {"mode": "form", "kind": "bug", "title": "t", "form": FORM})
        self.api.ticket_assist_cancel(r["job"])
        self.assertEqual(self.wait(r), {"done": True, "cancelled": True})
        self.api._store.update_settings({"role": "dev"})
        self.assertEqual(self.api.ticket_assist_adf(self.proj, {"mode": "form"})["kind"], "invalid")
        self.api._store.update_settings({"role": "pm", "agent": "nope"})
        self.assertEqual(self.api.ticket_assist_adf(self.proj, {"mode": "form", "kind": "bug", "title": "t", "form": FORM})["kind"], "agent")

    def test_reply_flow(self):
        it = self.make_issue(5, ["adf::ticket", "adf-status::in-progress", "adf-type::bug", "adf-module:admin-auth"],
                             description="**現象**\n列印時錯位", assignees=[{"id": 7, "username": "lee.dh", "name": "李大華"}])
        f = self.api.ticket_reply_facts(self.proj, 5)
        self.assertTrue(f["ok"], f)
        self.assertEqual((f["default_kind"], f["facts"]["phase"], f["facts"]["request"]), ("progress", "開發", "列印時錯位"))
        self.assertNotIn("lee.dh", json.dumps(f["facts"], ensure_ascii=False))
        self.assertIn("admin-auth", f["check_words"])
        self.assertIn("127.0.0.1", f["check_words"])
        self.assertEqual(f["allow_words"], ["#5"])
        t = self.api.ticket_reply_template(f["facts"], "progress", "", "", "formal")
        self.assertIn("進行到「開發」階段", t["text"])
        self.assertEqual(self.api.ticket_reply_template(f["facts"], "x", "", "", "formal")["kind"], "invalid")
        p = self.wait(self.api.ticket_assist_reply(f["facts"], "progress", "", "", "formal", t["text"]))
        self.assertTrue(p["text"].startswith(t["text"]))
        marks = self.api.ticket_reply_check(p["text"], f["check_words"])["marks"]
        self.assertEqual([m["text"] for m in marks], ["src/report/app.py"])
        r = self.api.ticket_reply_log(self.proj, 5, "已處理", f["facts"]["requester"])
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.fake.notes[5][-1]["body"], "已回覆外部：\n\n> 已處理")
        self.assertEqual(self.api.ticket_reply_log(self.proj, 5, " ", None)["kind"], "invalid")
        self.api._store.update_settings({"role": "sa"})
        self.assertEqual(self.api.ticket_reply_facts(self.proj, 5)["kind"], "invalid")
        self.assertEqual(self.api.ticket_assist_reply(f["facts"], "progress", "", "", "formal", "x")["kind"], "invalid")


if __name__ == "__main__":
    unittest.main()
