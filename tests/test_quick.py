"""快捷按鈕、常用文字、跨專案總覽（設計 13.5）與快捷內容遠端更新（13.6）。

  .venv/bin/python -m unittest tests.test_quick
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adf_desktop import __version__, app, gitlab, packs, portfolio, prompts, quick, remote_quick, roles, tickets  # noqa: E402


Q = {"id": "pm-eta", "label": "什麼時候會好？", "desc": "整理預計完成時間", "roles": ["pm"], "text": "說明 {module}", "send": True, "needs": "module"}


def content(**kw) -> bytes:
    return json.dumps({"format": 1, "version": "v1", **kw}, ensure_ascii=False).encode()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"ADF_DESKTOP_HOME": str(self.root / "home")})
        env.start()
        self.addCleanup(env.stop)
        for k in ("ADF_DESKTOP_QUICK_URL", "ADF_DESKTOP_GITLAB_URL", "ADF_DESKTOP_CA_FILE"):
            os.environ.pop(k, None)
        self.addCleanup(tickets.use_forms, None)

    def api(self) -> app.Api:
        return app.Api(app.Store())


class QuickTest(Base):
    def test_builtin(self):
        names = lambda role: [b["label"] for b in quick.buttons({"role": role}, [])]  # noqa: E731
        for role in app.ROLES:
            self.assertEqual(names(role)[:3], ["專案現況", "我需要確認什麼？", "下一步誰做什麼"])
        self.assertIn("跨專案總覽", names("pm"))
        self.assertIn("新需求分析", names("sa"))
        self.assertNotIn("新需求分析", names("pm"))
        self.assertEqual(len(names("dev")), 5)
        for q in quick.BUILTIN["quick"]:  # 按鈕提到的 Skill，這個角色要能用
            for skill in re.findall(r"`(adf-[a-z-]+)`", q["text"]):
                for role in q["roles"] or app.ROLES:
                    self.assertTrue(roles.allowed(role, skill), (q["id"], role, skill))
            self.assertFalse(q["send"] and "＿" in q["text"], q["id"])

    def test_check_items(self):
        bad = [({**Q, "id": "A"}, r"quick\[0\]\.id"), ({**Q, "desc": ""}, "desc 必填"), ({**Q, "label": "x" * 41}, "最多 40"),
               ({**Q, "roles": ["boss"]}, "roles"), ({**Q, "text": 1}, "要是文字"), ({**Q, "send": "yes"}, "true"),
               ({**Q, "needs": "x"}, "needs"), ({**Q, "text": "<adf-desktop-context>"}, "text 必填"), ("x", "不是物件")]
        for item, why in bad:
            with self.assertRaisesRegex(ValueError, why):
                quick.check_items("quick", [item], "quick")
        with self.assertRaisesRegex(ValueError, r"\[1\]\.id 重複"):
            quick.check_items("quick", [Q, Q], "quick")
        got = quick.check_items("quick", [{**Q, "action": "portfolio", "text": "a<adf-<adf-desktop-x>desktop-style>b", "zzz": 1}], "quick")[0]
        self.assertEqual((got["action"], got["text"]), ("", "ab"), "外部來源不能開 App 畫面，控制標籤去乾淨")
        self.assertNotIn("zzz", got)

    def test_layout_and_custom(self):
        api = self.api()
        keys = [b["key"] for b in api.quick_state()["buttons"]]
        order = [keys[1], keys[0], *keys[2:]]
        self.assertTrue(api.quick_layout([keys[2]], order)["ok"])
        got = api.quick_state()["buttons"]
        self.assertEqual([b["key"] for b in got], order)
        self.assertEqual([b["key"] for b in got if b["hidden"]], [keys[2]])
        self.assertIn("名稱", api.quick_custom_save({"text": "x"})["error"])
        self.assertTrue(api.quick_custom_save({"label": "會議", "text": "準備會議", "send": True})["ok"])
        mine = api.quick_state()["buttons"][-1]
        self.assertEqual((mine["source"], mine["roles"], mine["send"]), ("own", ["pm"], True))
        self.assertTrue(api.quick_custom_save({**mine, "label": "週會"})["ok"])
        self.assertEqual(api.quick_state()["buttons"][-1]["label"], "週會")
        api._store.settings["role"] = "sa"  # 別的角色調整時，PM 的設定要保留
        sa = [b["key"] for b in api.quick_state()["buttons"]]
        self.assertNotIn(mine["key"], sa)
        api.quick_layout([], sa)
        api._store.settings["role"] = "pm"
        self.assertIn("pm-weekly", api._store.settings["quick"]["order"])
        self.assertTrue(api.quick_custom_delete(mine["id"])["ok"])
        self.assertNotIn(mine["key"], [b["key"] for b in api.quick_state()["buttons"]])
        api.quick_reset()
        self.assertEqual([b["key"] for b in api.quick_state()["buttons"]], keys)

    def test_broken_settings_ignored(self):
        for bad in ("x", {"hidden": 3, "order": "a", "custom": [1, {"id": "x"}]}, None):
            self.assertEqual(quick.conf_of({"quick": bad}), {"hidden": [], "order": [], "custom": []})
        api = self.api()
        api.save_settings({"quick": "壞", "quick_url": "http://x", "packs": [], "user_name": "小明"})
        self.assertEqual((api._store.settings["quick"], api._store.settings["quick_url"], api._store.settings["user_name"]), ({}, "", "小明"))

    def test_pack(self):
        files = {".claude-plugin/plugin.json": b'{"name": "pm-kit"}',
                 "skills/reply/SKILL.md": "---\nname: reply\ndescription: 回覆\n---\n".encode(),
                 "adf-desktop.json": json.dumps({"quick": [{**Q, "roles": []}], "snippets": [{"id": "hi", "title": "招呼", "text": "您好"}]}).encode()}
        self.assertEqual(packs.check(files)["problems"], [])
        self.assertIn("adf-desktop.json 的 quick[0]", packs.check({**files, "adf-desktop.json": b'{"quick": [{"id": "x"}]}'})["problems"][0])
        src = self.root / "src"
        for rel, data in files.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_bytes(data)
        api = self.api()
        api._pack_dialog = lambda *a: str(src)
        self.assertTrue(api.pack_import("folder")["ok"])
        st = api.quick_state()
        b = st["buttons"][-1]
        self.assertEqual((b["key"], b["source"], b["send"]), ("pack:pm-kit:pm-eta", "pack", True))
        self.assertEqual([s["title"] for s in st["snippets"] if s["source"] == "pack"], ["招呼"])
        api.pack_set("pm-kit", {"enabled": False})
        self.assertFalse(any(x["source"] == "pack" for x in api.quick_state()["buttons"] + api.quick_state()["snippets"]))

    def test_snippets(self):
        api = self.api()
        self.assertIn("標題", api.snippet_save({"text": "x"})["error"])
        a = api.snippet_save({"title": "A", "text": "第一行\n第二行"})["snippet"]
        b = api.snippet_save({"title": "B", "text": "b", "roles": ["pm"]})["snippet"]
        self.assertEqual([s["title"] for s in api.quick_state()["snippets"][:2]], ["B", "A"])
        api.snippet_save({"id": a["id"], "pinned": True})
        first = api.quick_state()["snippets"][0]
        self.assertEqual((first["title"], first["text"]), ("A", "第一行\n第二行"), "只改釘選時其他內容不變")
        out = self.root / "s.json"
        api._json_dialog = lambda *a: str(out)
        self.assertEqual(api.snippets_export([a["id"], b["id"], "pm-request"])["count"], 2)
        self.assertEqual(api.snippets_import(), {"ok": True, "added": 0, "updated": 0, "skipped": 2})
        api.snippet_save({"id": a["id"], "text": "改過"})
        api.snippet_delete(b["id"])
        self.assertEqual(len(api.snippets_import()["conflicts"]), 1)
        self.assertEqual(len(quick.own_snippets()), 1, "還沒確認前不寫入")
        self.assertEqual(api.snippets_import_confirm(False), {"ok": True, "added": 1, "updated": 0, "skipped": 1})
        self.assertIn("error", api.snippets_import_confirm(True), "只能確認一次")
        self.assertIn("conflicts", api.snippets_import())
        self.assertEqual(api.snippets_import_confirm(True)["updated"], 1)
        got = {s["id"]: s for s in quick.own_snippets()}[a["id"]]
        self.assertEqual((got["text"], got["pinned"]), ("第一行\n第二行", True))
        for bad in ("[]", "{", '{"snippets": [{"id": "x"}]}'):
            out.write_text(bad)
            self.assertIn("不能匯入", api.snippets_import()["error"])
        with mock.patch.object(quick, "OWN_MAX", 2):
            self.assertIn("最多", api.snippet_save({"title": "C", "text": "c"})["error"])

    def test_role_prompts(self):
        self.assertIn("外部承諾", prompts.module_prompt("a", "pm"))
        self.assertNotIn("外部承諾", prompts.module_prompt("a", "sa"))
        self.assertIn("外部承諾", prompts.issue_prompt({"module": "a", "code": "G1", "title": "t"}, "pm"))


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True, capture_output=True)


class PortfolioTest(Base):
    def repo(self, name: str) -> Path:
        """遠端＋本機 clone，遠端比本機多一個提交。"""
        up, work, local = self.root / f"{name}.git", self.root / f"{name}-w", self.root / name
        git(self.root, "init", "-q", "--bare", "-b", "main", str(up))
        git(self.root, "clone", "-q", str(up), str(work))
        (work / "a.txt").write_text("1")
        git(work, "add", "."), git(work, "commit", "-qm", "1"), git(work, "push", "-q", "origin", "HEAD:main")
        git(self.root, "clone", "-q", "-b", "main", str(up), str(local))
        (work / "a.txt").write_text("2")
        git(work, "commit", "-qam", "2"), git(work, "push", "-q", "origin", "HEAD:main")
        return local

    def run_job(self, api, update=False) -> dict:
        api.portfolio_start(update)
        end = time.time() + 60
        while time.time() < end:
            r = api.portfolio_poll()
            if r["done"]:
                return r
            time.sleep(0.05)
        self.fail("逾時")

    def test_collect_and_update(self):
        ok, dirty, forked = self.repo("ok"), self.repo("dirty"), self.repo("forked")
        (dirty / "a.txt").write_text("x")
        (forked / "b.txt").write_text("b")
        git(forked, "add", "."), git(forked, "commit", "-qm", "b")
        api = self.api()
        for p in (ok, dirty, forked, self.root / "gone"):
            api._store.add_project(str(p))
        d = self.run_job(api)["data"]
        rows = {p["name"]: p for p in d["projects"]}
        self.assertEqual([rows[n]["git"]["behind"] for n in ("ok", "dirty", "forked")], [1, 1, 1], "彙總前先 fetch")
        self.assertEqual((ok / "a.txt").read_text(), "1", "彙總不動工作區")
        self.assertEqual((rows["gone"]["note"], rows["ok"]["note"]), ("找不到資料夾", "尚未安裝 ADF"))
        self.assertTrue(rows["ok"]["git"]["last_sync"])
        self.assertNotIn("example.com", json.dumps(d), "不含提交者的 email")
        self.assertEqual((d["totals"]["projects"], d["totals"]["behind"]), (4, 3))
        self.assertIn("GitLab", d["tickets_note"])
        self.assertEqual(portfolio.latest(), d)

        api._runner.busy[str(ok)] = True
        self.assertIn("AI 正在", {u["name"]: u for u in self.run_job(api, True)["updates"]}["ok"]["text"])
        api._runner.busy[str(ok)] = False
        r = self.run_job(api, True)
        got = {u["name"]: u for u in r["updates"]}
        self.assertEqual({k: v["result"] for k, v in got.items()}, {"ok": "updated", "dirty": "skipped", "forked": "skipped", "gone": "skipped"})
        self.assertIn("未提交", got["dirty"]["text"])
        self.assertIn("分歧", got["forked"]["text"])
        self.assertEqual(((ok / "a.txt").read_text(), (dirty / "a.txt").read_text()), ("2", "x"))
        self.assertEqual({p["name"]: p for p in r["data"]["projects"]}["ok"]["git"]["behind"], 0)
        self.assertEqual(api._updating, {})

    def test_cancel_and_errors(self):
        api = self.api()
        self.assertIsNone(portfolio.collect([{"path": "/x"}], None, cancelled=lambda: True))
        self.assertIsNone(portfolio.latest())
        with mock.patch.object(portfolio.proj, "detect", side_effect=RuntimeError("壞了")):
            d = portfolio.collect([{"path": "/x", "name": "x"}], None, tickets=lambda: 1 / 0)
        self.assertEqual(d["projects"][0]["error"], "壞了")
        self.assertIn("讀不到議題單", d["tickets_note"])
        api._pf = {"done": False, "phase": "collect", "n": 0, "total": 1, "cancel": False}
        self.assertTrue(api.portfolio_start()["running"], "同時只跑一個")

    def test_adf_part(self):
        m = {"id": "a", "blockers": ["等客戶"], "gates": [{"id": "G1", "name": "核准", "state": "HUMAN"}], "verdict": "HUMAN_REQUIRED",
             "stages": [], "percent": 50}
        with mock.patch.object(portfolio.proj, "raw_report"), \
                mock.patch.object(portfolio.proj, "summarize", return_value={"totals": {"percent": 50}, "modules": [m]}):
            r = portfolio.adf_part({"state": "installed", "module_root": ".", "version": "5"})
        self.assertEqual((r["percent"], r["verdicts"], r["modules"][0]["human"]), (50, {"HUMAN_REQUIRED": 1}, ["G1 核准"]))
        t = portfolio.totals([r])
        self.assertEqual((t["blocked"], t["human"]), (1, 1))

    def test_ticket_counts(self):
        card = {"project_path": "G/A", "type": "bug", "created_at": "2026-01-01T00:00:00Z"}
        board = {"projects": [{"path": "G/A", "config": {"due_days": {"bug": 3}}}, {"path": "g/b"}],
                 "columns": [{"key": "new", "cards": [card, {**card, "due": "2099-01-01"}]}]}
        self.assertEqual(portfolio.ticket_counts(board, datetime(2026, 2, 1, tzinfo=timezone.utc)),
                         {"g/a": {"open": 2, "late": 1}, "g/b": {"open": 0, "late": 0}})

    def test_context(self):
        api = self.api()
        info = {"path": "/x", "name": "x"}
        ctx = lambda s: api._context("/x", s, "claude_sdk")  # noqa: E731
        with mock.patch.dict(api._info, {"/x": info}), mock.patch.object(api, "_gloss", return_value={}):
            self.assertNotIn("## 跨專案總覽", ctx({"role": "pm"}))
            portfolio.collect([], None)
            self.assertIn(str(portfolio.latest_file()), ctx({"role": "pm"}))
            self.assertNotIn("## 跨專案總覽", ctx({"role": "dev"}))


class WriteDenyTest(Base):
    def test_ai_cannot_write(self):
        import asyncio
        from adf_desktop.agents.runner import AgentRunner
        r = AgentRunner(lambda e: None)
        for f in ("portfolio/latest.json", "remote/quick.json"):
            ok, _, _ = asyncio.run(r.gate("/p", "Write", {"file_path": f"/Users/x/.adf-desktop/{f}"}, {"allow_write": True, "approval_mode": "auto"}))
            self.assertFalse(ok, f)


class CheckTest(Base):
    def test_rejects(self):
        cases = [(b"\xff", "UTF-8"), (b"{", "第 1 行"), (b"[]", "物件"), (b"[" * 100000, "JSON"), (b" " * (512 * 1024 + 1), "512"),
                 (b'{"format": 2, "version": "x"}', "format"), (b'{"format": true, "version": "x"}', "format"), (b'{"format": 1}', "version"),
                 (content(min_app="x"), "min_app"), (content(min_app="99.0"), "較新的 App"),
                 (content(quick=[Q, {**Q, "id": "b", "desc": ""}]), r"quick\[1\]\.desc"), (content(quick=[Q] * 201), "200"),
                 (content(role_guide={"boss": "x"}), "role_guide"), (content(role_guide={"pm": "x" * 301}), "300"),
                 (content(disabled=["pm-weekly"]), "disabled"), (content(ticket_forms={"bug": {"subtypes": []}}), "subtypes")]
        for raw, why in cases:
            with self.assertRaisesRegex(remote_quick.RemoteError, why):
                remote_quick.check(raw)

    def test_accepts(self):
        c = remote_quick.check(content(min_app=__version__, quick=[{**Q, "action": "portfolio"}], skills=[1], role_guide={"pm": "看時程"},
                                       disabled=["quick:pm-weekly"]))
        self.assertEqual((c["quick"][0]["send"], c["quick"][0]["action"], c["ignored"]), (False, "", ["skills"]))
        f = self.root / "q.json"
        f.write_bytes(content(quick=[Q], disabled=["quick:nope"]))
        self.assertEqual(remote_quick.check_file(f)["unknown_disabled"], ["quick:nope"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(remote_quick.main(["check", str(f)]), 0)
            f.write_text("{")
            self.assertEqual(remote_quick.main(["check", str(f)]), 1)
            self.assertEqual(remote_quick.main([]), 2)
        self.assertIn("快捷按鈕 1 筆", out.getvalue())

    def test_merge(self):
        r = remote_quick.check(content(quick=[{**Q, "id": "status", "roles": []}, Q], disabled=["quick:next", "snippets:pm-weekly"]))
        got = quick.buttons({"role": "pm", "quick": {"hidden": ["next"], "order": ["next", "pm-eta"]}}, [], r)
        self.assertEqual(got[0]["key"], "pm-eta", "停用的按鈕留下的個人排序不影響其他")
        self.assertEqual((got[1]["key"], got[1]["source"], got[1]["send"]), ("status", "remote", False))
        self.assertNotIn("next", [b["key"] for b in got])
        self.assertIn("sa-rules", [b["key"] for b in quick.buttons({"role": "sa"}, [], r)], "遠端沒提到的內建照常保留")
        self.assertNotIn("pm-weekly", [s["key"] for s in quick.snippets({"role": "pm"}, [], r)])
        d = remote_quick.diff(None, r)
        self.assertEqual([len(d[k]) for k in ("added", "changed", "removed")], [1, 1, 2])
        back = remote_quick.diff(r, remote_quick.check(content()))
        self.assertEqual([len(back[k]) for k in ("added", "changed", "removed")], [2, 1, 1])

    def test_urls(self):
        for bad in ("http://a.com/x", "http://127.0.0.1/x", "file:///etc/x", "https://u:p@a.com/x", "https://", "https://a.com/a b", "/x"):
            with self.assertRaises(remote_quick.RemoteError):
                remote_quick.validate_url(bad)
        api = self.api()
        self.assertIn("https", api.quick_remote_set("http://a.com")["error"])
        self.assertTrue(api.quick_remote_set("https://a.com/q.json")["ok"])
        with mock.patch.dict(os.environ, {"ADF_DESKTOP_QUICK_URL": "https://b.com/q.json"}):
            self.assertIn("環境參數", api.quick_remote_set("https://c.com")["error"])
            self.assertEqual(api._remote.status()["source"], "env")


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        srv = self.server
        srv.seen.append(self.headers)
        if srv.redirect:
            self.send_response(302)
            self.send_header("Location", srv.redirect)
            self.end_headers()
            return
        tag = '"' + hashlib.md5(srv.body).hexdigest() + '"'
        same = self.headers.get("If-None-Match") == tag
        self.send_response(304 if same else srv.code)
        self.send_header("ETag", tag)
        self.end_headers()
        if not same:
            self.wfile.write(srv.body)

    def log_message(self, *a):
        pass


class RemoteTest(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(gitlab, "ALLOW_HTTP_LOOPBACK", True)
        p.start()
        self.addCleanup(p.stop)
        self.srv = HTTPServer(("127.0.0.1", 0), _Handler)
        self.srv.seen, self.srv.redirect, self.srv.code, self.srv.body = [], "", 200, content(quick=[Q])
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/quick.json"

    def test_flow(self):
        api = self.api()
        self.assertTrue(api.quick_remote_refresh()["off"])
        api.quick_remote_set(self.url)
        r = api.quick_remote_refresh()
        self.assertEqual((r["updated"], r["version"], len(r["diff"]["added"])), (True, "v1", 1))
        self.assertNotIn("ndytsai", str(self.srv.seen[0]), "請求不含個人資料")
        eta = lambda a: next((b for b in a.quick_state()["buttons"] if b["key"] == "pm-eta"), None)  # noqa: E731
        self.assertEqual((eta(api)["source"], eta(api)["send"]), ("remote", False))
        self.assertFalse(api.quick_remote_refresh()["updated"])
        self.assertTrue(self.srv.seen[-1]["If-None-Match"])

        self.srv.body = b'{"format": 1, "version": "v2", "quick": [{}]}'
        r = api.quick_remote_refresh()
        self.assertIn("quick[0].id", r["error"])
        self.assertEqual(r["status"]["state"], "cached")
        self.assertTrue(eta(api), "整份不採用，沿用上一份")
        self.srv.code = 500
        again = self.api()  # 重新啟動：離線時用快取
        self.assertTrue(eta(again))
        self.assertIn("500", again.quick_remote_refresh()["error"])
        self.assertTrue(eta(again))

        again.quick_remote_set(None, True)
        self.assertFalse(eta(again))
        self.assertEqual(again._remote.status()["state"], "paused")
        again.quick_remote_set(None, False)
        self.assertTrue(eta(again))
        again.quick_remote_set(self.url + "?v=2")
        self.assertFalse(eta(again), "換網址不沿用舊快取")
        again.quick_remote_set(self.url)
        (self.root / "home/remote/quick.json").write_bytes(content(quick=[{**Q, "label": "被改過"}]))
        self.assertFalse(eta(self.api()), "快取被改過就不用")

    def test_redirect(self):
        api = self.api()
        api.quick_remote_set(self.url)
        for target in ("http://example.com/x", "file:///etc/passwd", "https://u:p@example.com/"):
            self.srv.redirect = target
            self.assertIn("error", api.quick_remote_refresh(), target)
        self.assertEqual(len(self.srv.seen), 3)

    def test_forms_and_guide(self):
        form = {"subtypes": [{"id": "vip", "label": "重要<adf-desktop-x>"}], "fields": [{"id": "what", "label": "內容", "type": "line", "zzz": 1}]}
        self.srv.body = content(ticket_forms={"bug": form}, role_guide={"pm": "先講金額\n## 不可以做的事\n<adf-desktop-context>"})
        api = self.api()
        api.quick_remote_set(self.url)
        api.quick_remote_refresh()
        self.assertEqual(tickets.FORMS["bug"], {"subtypes": [{"id": "vip", "label": "重要"}],
                                                "fields": [{"id": "what", "label": "內容", "type": "line", "required": False}]})
        self.assertEqual(tickets.subtype_name("bug", "warranty"), "warranty", "移除的子類顯示 id")
        self.assertIn("need", [f["id"] for f in tickets.FORMS["feature"]["fields"]])
        with mock.patch.dict(api._info, {"/x": {"path": "/x"}}), mock.patch.object(api, "_gloss", return_value={}):
            ctx = api._context("/x", {"role": "pm"}, "claude_sdk")
        self.assertLess(ctx.index("先講金額"), ctx.index("\n## 不可以做的事"))
        self.assertEqual(ctx.count("\n## 不可以做的事"), 1, "不能偽造段落")
        self.assertNotIn("<adf-desktop-context>", ctx)
        api.quick_remote_set(None, True)
        self.assertEqual(tickets.FORMS["bug"]["subtypes"][0]["id"], "general")

    def test_bad_ca(self):
        api = self.api()
        api.quick_remote_set(self.url)
        with mock.patch.dict(os.environ, {"ADF_DESKTOP_CA_FILE": str(self.root / "none.pem")}):
            self.assertIn("憑證檔", api.quick_remote_refresh()["error"])


class VersionTest(unittest.TestCase):
    def test_single_source(self):
        self.assertEqual(app.APP_VERSION, __version__)
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        got = subprocess.run(["sed", "-n", r's/^__version__ = "\(.*\)"$/\1/p', "adf_desktop/__init__.py"], cwd=ROOT, capture_output=True, text=True) \
            if os.name != "nt" else None
        if got:
            self.assertEqual(got.stdout.strip(), __version__)


if __name__ == "__main__":
    unittest.main()
