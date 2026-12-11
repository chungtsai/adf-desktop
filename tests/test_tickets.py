"""議題單：GitLab 專案路徑與附件上傳（設計 13.11.1–13.11.2）。"""
from __future__ import annotations

import unittest
import urllib.parse

from tests.test_gitlab import GitLabBase

import json
import re
from datetime import datetime, timezone

from adf_desktop import gitlab, tickets  # noqa: E402


class ProjectPathTest(unittest.TestCase):
    def test_project_path_variants(self):
        pp = gitlab.project_path
        b = "https://gl.example.com"
        self.assertEqual(pp(b, "https://gl.example.com/g/sub/p.git"), "g/sub/p")
        self.assertEqual(pp(b, "git@gl.example.com:g/p.git"), "g/p")
        self.assertEqual(pp(b, "ssh://git@gl.example.com:2222/g/p.git"), "g/p")
        self.assertEqual(pp(b, "https://GL.example.com/g/p/"), "g/p")
        self.assertEqual(pp(b, "https://gl.example.com/g/p"), "g/p")
        self.assertIsNone(pp(b, "https://other.example.com/g/p.git"))
        self.assertIsNone(pp(b, "git@other.example.com:g/p.git"))
        self.assertIsNone(pp(b, "http://gl.example.com/g/p.git"))
        self.assertIsNone(pp(b, "https://gl.example.com:8443/g/p.git"))
        self.assertIsNone(pp(b, "C:\\work\\p"))
        self.assertIsNone(pp(b, ""))
        b2 = "https://gl.example.com/gitlab"
        self.assertEqual(pp(b2, "https://gl.example.com/gitlab/g/p.git"), "g/p")
        self.assertIsNone(pp(b2, "https://gl.example.com/g/p.git"))
        self.assertEqual(pp(b2, "git@gl.example.com:g/p.git"), "g/p")

    def test_project_path_loopback(self):
        old = gitlab.ALLOW_HTTP_LOOPBACK
        gitlab.ALLOW_HTTP_LOOPBACK = True
        self.addCleanup(setattr, gitlab, "ALLOW_HTTP_LOOPBACK", old)
        b = "http://127.0.0.1:5555"
        self.assertEqual(gitlab.project_path(b, "http://127.0.0.1:5555/g/p1.git"), "g/p1")
        self.assertEqual(gitlab.project_path(b, "git@127.0.0.1:g/p1.git"), "g/p1")
        self.assertIsNone(gitlab.project_path(b, "http://127.0.0.1:6666/g/p1.git"))


class ConnectedTest(GitLabBase):
    def test_connected(self):
        self.assertEqual(gitlab.connected(self.settings), (self.fake.url, "glpat-good"))

    def test_not_connected(self):
        with self.assertRaises(gitlab.GitLabError) as c:
            gitlab.connected({})
        self.assertEqual(c.exception.kind, "config")
        self.assertIn("尚未連線 GitLab", c.exception.message)

    def test_invalid(self):
        gitlab.mark_invalid(self.fake.url)
        with self.assertRaises(gitlab.GitLabError) as c:
            gitlab.connected(self.settings)
        self.assertEqual(c.exception.kind, "unauthorized")
        self.assertEqual(c.exception.message, gitlab.INVALID_MSG)


class UploadTest(GitLabBase):
    def up(self, name="a.txt", data=b"hi", token="glpat-good"):
        return gitlab.upload(self.fake.url, token, "g/p1", name, data)

    def test_upload_unicode_filename(self):
        name = '需求 說明 "v2".png'
        r = self.up(name, b"\x89PNG\r\n\x00data")
        self.assertEqual(self.fake.uploads[0]["filename"], name)
        self.assertEqual(self.fake.uploads[0]["data"], b"\x89PNG\r\n\x00data")
        self.assertEqual(r["markdown"], self.fake.uploads[0]["markdown"])
        req = [x for x in self.fake.requests if x.method == "POST"][-1]
        self.assertEqual(req.private_token, "glpat-good")
        self.assertEqual(urllib.parse.unquote(req.path), "/api/v4/projects/g/p1/uploads")

    def test_upload_backslash_filename(self):
        self.up("a\\b.txt")
        self.assertEqual(self.fake.uploads[0]["filename"], "a\\b.txt")

    def test_upload_redirect_not_followed(self):
        self.fake.upload_fail["r.txt"] = 302
        with self.assertRaises(gitlab.GitLabError) as c:
            self.up("r.txt")
        self.assertEqual(c.exception.kind, "http")

    def test_upload_errors(self):
        for status, kind in ((413, "too_large"), (401, "unauthorized"), (403, "forbidden"), (404, "not_found")):
            self.fake.upload_fail["x.bin"] = status
            with self.assertRaises(gitlab.GitLabError) as c:
                self.up("x.bin")
            self.assertEqual(c.exception.kind, kind, status)
        with self.assertRaises(gitlab.GitLabError) as c:
            self.up(token="glpat-bad")
        self.assertEqual(c.exception.kind, "unauthorized")


class FakeEndpointsTest(GitLabBase):
    def call(self, method, path, params=None, body=None):
        return gitlab.api(self.fake.url, "glpat-good", method, path, params, body)

    def test_labels_issues_notes_boards(self):
        pid = urllib.parse.quote("g/p1", safe="")
        p, _ = self.call("GET", f"/projects/{pid}")
        self.assertEqual(p["path_with_namespace"], "g/p1")
        self.call("POST", f"/projects/{pid}/labels", body={"name": "adf::ticket", "color": "#112233"})
        with self.assertRaises(gitlab.GitLabError):
            self.call("POST", f"/projects/{pid}/labels", body={"name": "adf::ticket", "color": "#112233"})
        labels, _ = self.call("GET", f"/projects/{pid}/labels", {"per_page": 100})
        self.assertEqual([x["name"] for x in labels], ["adf::ticket"])
        for i in range(3):
            self.call("POST", f"/projects/{pid}/issues",
                      body={"title": f"t{i}", "description": "d", "labels": "adf::ticket,adf-status::new"})
        self.fake.issues[0]["state"] = "closed"
        self.fake.issues[0]["updated_at"] = "2026-01-01T00:00:00Z"
        got, h = self.call("GET", f"/projects/{pid}/issues",
                           {"labels": "adf::ticket", "state": "opened", "per_page": 1})
        self.assertEqual(len(got), 1)
        self.assertEqual(h["x-next-page"], "2")
        got, _ = self.call("GET", f"/projects/{pid}/issues", {"state": "closed"})
        self.assertEqual([i["iid"] for i in got], [1])
        got, _ = self.call("GET", f"/projects/{pid}/issues",
                           {"state": "all", "updated_after": "2026-06-01T00:00:00Z"})
        self.assertEqual(sorted(i["iid"] for i in got), [2, 3])
        one, _ = self.call("GET", f"/projects/{pid}/issues/2")
        self.assertEqual(one["title"], "t1")
        self.fake.notes[2] = [{"id": 1, "body": "sys", "system": True}, {"id": 2, "body": "hi", "system": False}]
        notes, _ = self.call("GET", f"/projects/{pid}/issues/2/notes", {"sort": "asc"})
        self.assertEqual(len(notes), 2)
        b, _ = self.call("POST", f"/projects/{pid}/boards", body={"name": "ADF"})
        l, _ = self.call("POST", f"/projects/{pid}/boards/{b['id']}/lists", body={"label_id": 1})
        self.assertEqual(l["label"]["name"], "adf::ticket")
        boards, _ = self.call("GET", f"/projects/{pid}/boards")
        self.assertEqual(len(boards[0]["lists"]), 1)

    def test_forbid(self):
        pid = urllib.parse.quote("g/p1", safe="")
        self.fake.forbid.update({"labels", "boards"})
        for path in ("labels", "boards"):
            with self.assertRaises(gitlab.GitLabError) as c:
                self.call("POST", f"/projects/{pid}/{path}", body={"name": "x"})
            self.assertEqual(c.exception.kind, "forbidden")

    def test_unknown_project(self):
        with self.assertRaises(gitlab.GitLabError) as c:
            self.call("GET", "/projects/nope%2Fnone/issues")
        self.assertEqual(c.exception.kind, "not_found")


class TicketsBase(GitLabBase):
    def setUp(self):
        super().setUp()
        self.base, self.tok, self.pid = self.fake.url, "glpat-good", "g/p1"

    def add_labels(self, names):
        for n in names:
            self.fake.labels.append({"id": len(self.fake.labels) + 100, "name": n, "color": "#000000"})

    def posts(self, suffix):
        return [r for r in self.fake.requests if r.method == "POST" and r.path.endswith(suffix)]

    def make_issue(self, iid, labels, state="opened", updated="2026-12-01T00:00:00Z", **kw):
        d = {"id": 1000 + iid, "iid": iid, "title": f"t{iid}", "description": "", "labels": labels,
             "state": state, "author": {"name": "王小明"}, "assignees": [], "created_at": updated,
             "updated_at": updated, "web_url": f"{self.fake.url}/g/p1/-/issues/{iid}"}
        d.update(kw)
        self.fake.issues.append(d)
        return d


class RulesTest(unittest.TestCase):
    def test_needed_labels(self):
        self.assertEqual(tickets.needed_labels("feature", "pm"),
                         ["adf::ticket", "adf-type::feature", "adf-status::new", "adf-from::pm"])
        self.assertFalse(any(x.startswith("adf-from") for x in tickets.needed_labels("bug", "other")))
        with self.assertRaises(ValueError):
            tickets.needed_labels("epic", "pm")

    def test_all_labels_status_colors_differ(self):
        st = [x["color"] for x in tickets.all_labels() if x["name"].startswith("adf-status::")]
        self.assertEqual(len(st), 8)
        self.assertEqual(len(set(st)), 8)

    def test_body_block_last(self):
        t = tickets.body("內容", ["![a](/u/a)", "[b](/u/b)"], "bug", "qa", "1.2.3")
        last = t.split("\n")[-1]
        m = re.fullmatch(r"<!-- adf-desktop:ticket (\{.*\}) -->", last)
        self.assertEqual(json.loads(m.group(1)), {"format": 1, "type": "bug", "from": "qa", "app": "1.2.3"})
        self.assertIn("附件\n\n![a](/u/a)\n[b](/u/b)", t)
        e = tickets.body("", [], "other", "other", "1")
        self.assertTrue(e.startswith("<!-- adf-desktop:ticket "))
        self.assertNotIn("附件", e)


class CreateTest(TicketsBase):
    def test_create_flow(self):
        self.add_labels(["adf::ticket", "adf-type::feature"])
        r = tickets.create(self.base, self.tok, self.pid, "feature", "新需求", "說明",
                           [("a.png", b"1"), ("b.txt", b"2")], "pm", "9.9")
        self.assertEqual(r["iid"], 1)
        self.assertIn("/issues/1", r["web_url"])
        self.assertEqual([x["name"] for x in self.fake.labels][2:], ["adf-status::new", "adf-from::pm"])
        self.assertEqual([u["filename"] for u in self.fake.uploads], ["a.png", "b.txt"])
        order = [x.path.rsplit("/", 1)[-1] for x in self.fake.requests if x.method == "POST"]
        self.assertEqual(order, ["labels", "labels", "uploads", "uploads", "issues"])
        issue = self.fake.issues[0]
        self.assertEqual(issue["labels"], ["adf::ticket", "adf-type::feature", "adf-status::new", "adf-from::pm"])
        for u in self.fake.uploads:
            self.assertIn(u["markdown"], issue["description"])

    def test_create_missing_label_forbidden(self):
        self.add_labels(["adf::ticket", "adf-type::bug", "adf-status::new"])
        self.fake.forbid = {"labels"}
        with self.assertRaises(gitlab.GitLabError) as c:
            tickets.create(self.base, self.tok, self.pid, "bug", "x", "", [("a", b"1")], "qa", "1")
        self.assertEqual(c.exception.kind, "labels")
        self.assertEqual(c.exception.message, tickets.LABEL_MSG)
        self.assertEqual(self.posts("/uploads"), [])
        self.assertEqual(self.posts("/issues"), [])

    def test_create_upload_fail_no_issue(self):
        self.fake.upload_fail["b.txt"] = 500
        with self.assertRaises(gitlab.GitLabError):
            tickets.create(self.base, self.tok, self.pid, "bug", "x", "", [("a.txt", b"1"), ("b.txt", b"2")],
                           "dev", "1")
        self.assertEqual(self.fake.issues, [])

    def test_create_upload_fail_names_file(self):
        self.fake.upload_fail["b.txt"] = 500
        with self.assertRaises(gitlab.GitLabError) as c:
            tickets.create(self.base, self.tok, self.pid, "bug", "x", "", [("a.txt", b"1"), ("b.txt", b"2")],
                           "dev", "1")
        self.assertEqual(c.exception.kind, "http")
        self.assertIn("b.txt", c.exception.message)
        self.assertNotIn("a.txt", c.exception.message)
        self.assertEqual(self.fake.issues, [])

    def test_create_limits(self):
        with self.assertRaises(ValueError):
            tickets.create(self.base, self.tok, self.pid, "bug", "x", "", [("a", b"1")] * 11, "dev", "1")
        with self.assertRaises(ValueError):
            tickets.create(self.base, self.tok, self.pid, "bug", "x", "", [("a", b"1" * (tickets.MAX_BYTES + 1))],
                           "dev", "1")
        self.assertEqual(self.fake.uploads, [])

    def test_create_upload_forbidden_large_body(self):
        self.add_labels([x["name"] for x in tickets.all_labels()])
        self.fake.forbid = {"uploads"}
        with self.assertRaises(gitlab.GitLabError) as c:
            tickets.create(self.base, self.tok, self.pid, "bug", "x", "", [("a", b"1" * 2_000_000)], "dev", "1")
        self.assertEqual(c.exception.kind, "forbidden")


class ColumnsTest(unittest.TestCase):
    def test_columns_unknown_status(self):
        def iss(iid, labels, state="opened", upd="2026-12-01T00:00:00Z"):
            return {"iid": iid, "title": f"t{iid}", "labels": labels, "state": state, "updated_at": upd,
                    "author": {"name": "A"}, "assignees": [], "web_url": ""}
        cols = tickets.columns([
            iss(1, ["adf::ticket"]),
            iss(2, ["adf-status::new", "adf-status::done"]),
            iss(3, ["adf-status::in-progress", "adf-type::bug"], "closed"),
            iss(4, ["adf-status::done"], "closed"),
            iss(5, ["adf-status::new"], upd="2026-12-02T00:00:00Z"),
            iss(6, ["adf-status::new"], upd="2026-12-03T00:00:00Z"),
        ])
        self.assertEqual([c["key"] for c in cols], ["unknown", "new", "need-info", "confirmed", "in-progress",
                                                    "waiting", "done", "closed", "rejected"])
        self.assertEqual([c["name"] for c in cols], ["狀態不明", "待確認", "退回補充", "已確認", "處理中", "等待",
                                                    "待驗收", "已結案", "不處理"])
        by = {c["key"]: c["cards"] for c in cols}
        self.assertEqual([c["iid"] for c in by["unknown"]], [1, 2])
        self.assertTrue(all(c["reason"] for c in by["unknown"]))
        self.assertEqual([c["iid"] for c in by["new"]], [6, 5])
        closed = {c["iid"]: c for c in by["closed"]}
        self.assertTrue(closed[3]["anomaly"])
        self.assertTrue(closed[3]["reason"])
        self.assertEqual(closed[3]["type_name"], "問題")
        self.assertFalse(closed[4]["anomaly"])
        self.assertEqual(by["new"][0]["assignee"], "未指派")


class BoardTest(TicketsBase):
    def test_board_paging_and_truncate(self):
        for i in range(620):
            self.make_issue(i + 1, ["adf::ticket", "adf-status::new"], updated=f"2026-12-01T00:{i // 60:02d}:{i % 60:02d}Z")
        self.make_issue(700, ["adf::ticket", "adf-status::done"], "closed", "2026-01-01T00:00:00Z")
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        r = tickets.board(self.base, self.tok, self.pid, now)
        self.assertTrue(r["truncated"])
        self.assertEqual(sum(len(c["cards"]) for c in r["columns"]), 500)
        self.assertTrue(r["fetched_at"].startswith("2026-12-10"))

    def test_board_closed_window(self):
        self.make_issue(1, ["adf::ticket", "adf-status::new"])
        self.make_issue(2, ["adf::ticket", "adf-status::closed"], "closed", "2026-10-01T00:00:00Z")
        self.make_issue(3, ["adf::ticket", "adf-status::closed"], "closed", "2026-06-01T00:00:00Z")
        self.make_issue(4, ["other"], "opened")
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        r = tickets.board(self.base, self.tok, self.pid, now)
        self.assertFalse(r["truncated"])
        by = {c["key"]: c["cards"] for c in r["columns"]}
        self.assertEqual([c["iid"] for c in by["closed"]], [2])
        self.assertEqual([c["iid"] for c in by["new"]], [1])
        q = [x.query for x in self.fake.requests if "state=closed" in x.query][0]
        self.assertIn("updated_after=2026-09-11T00%3A00%3A00Z", q)


class DetailTest(TicketsBase):
    def test_detail_strips_block(self):
        fake_block = '<!-- adf-desktop:ticket {"format":1,"type":"bug"} -->'
        real = '<!-- adf-desktop:ticket {"format":1,"type":"feature","from":"pm","app":"1"} -->'
        self.make_issue(1, ["adf::ticket", "adf-status::waiting"], description=f"前\n{fake_block}\n後\n\n{real}")
        self.fake.notes[1] = [{"id": 1, "body": "sys", "system": True, "author": {"name": "S"}, "created_at": "a"},
                              {"id": 2, "body": "hi", "system": False, "author": {"name": "B"}, "created_at": "b"}]
        d = tickets.detail(self.base, self.tok, self.pid, 1)
        self.assertEqual(d["description"], f"前\n{fake_block}\n後")
        self.assertEqual(d["status"], "waiting")
        self.assertEqual(d["notes"], [{"author": "B", "body": "hi", "created_at": "b"}])


class CreateBoardTest(TicketsBase):
    def lists(self, i=0):
        return [x["label"]["name"] for x in self.fake.boards[i]["lists"]]

    def test_create_board_new(self):
        r = tickets.create_board(self.base, self.tok, self.pid)
        self.assertEqual(self.fake.boards[0]["name"], "ADF 議題單")
        self.assertEqual(self.lists(), [f"adf-status::{k}" for k, _ in tickets.STATUSES])
        self.assertEqual(r["added"], self.lists())

    def test_create_board_fills_missing(self):
        self.add_labels([x["name"] for x in tickets.all_labels()])
        self.fake.boards.append({"id": 5, "name": "ADF 議題單", "lists": []})
        for k, _ in tickets.STATUSES[:6]:
            lab = next(x for x in self.fake.labels if x["name"] == f"adf-status::{k}")
            self.fake.boards[0]["lists"].append({"id": 1, "label": lab, "position": 0})
        r = tickets.create_board(self.base, self.tok, self.pid)
        self.assertEqual(r["added"], ["adf-status::closed", "adf-status::rejected"])
        self.assertEqual(len(self.lists()), 8)
        self.assertEqual(len(self.fake.boards), 1)

    def test_create_board_forbidden(self):
        self.fake.boards.append({"id": 9, "name": "團隊看板", "lists": []})
        self.fake.forbid = {"boards"}
        with self.assertRaises(gitlab.GitLabError) as c:
            tickets.create_board(self.base, self.tok, self.pid)
        self.assertEqual(c.exception.kind, "board_unavailable")
        self.assertEqual(self.posts("/lists"), [])
        self.assertEqual(self.fake.boards[0]["lists"], [])

    def test_create_board_404_405_are_board_unavailable(self):
        for status in (404, 405):
            with self.subTest(status=status):
                self.fake.board_post_status = status
                with self.assertRaises(gitlab.GitLabError) as c:
                    tickets.create_board(self.base, self.tok, self.pid)
                self.assertEqual(c.exception.kind, "board_unavailable")
                self.assertEqual(self.fake.boards, [])


class _FakeWindow:
    def __init__(self, files=None):
        self.files = files or []
        self.calls = []

    def create_file_dialog(self, *a, **kw):
        self.calls.append((a, kw))
        return tuple(self.files)


class ApiTicketTest(TicketsBase):
    def setUp(self):
        super().setUp()
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from adf_desktop import config
        from adf_desktop.app import Api
        self.api = Api(config.Store())
        self.api._store.update_settings({"gitlab_url": self.fake.url, "role": "pm"})
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.work = Path(td.name)
        self.proj = self.make_repo(f"{self.fake.url}/g/p1.git")
        self.win = _FakeWindow()
        self.api._window = self.win

    def make_repo(self, url, name="repo"):
        import subprocess
        d = self.work / name
        subprocess.run(["git", "init", "-q", "--initial-branch=main", str(d)], check=True)
        subprocess.run(["git", "-C", str(d), "remote", "add", "origin", url], check=True)
        return str(d)

    def mkfile(self, name, size=3, where=None):
        p = (where or self.work) / name
        p.write_bytes(b"x" * size)
        return str(p)

    def pick(self, *paths):
        self.win.files = list(paths)
        return self.api.ticket_pick_files(self.proj)

    def n_requests(self):
        return len(self.fake.requests)

    def no_token(self, r):
        self.assertNotIn("glpat-good", json.dumps(r, ensure_ascii=False))

    def test_context_kinds(self):
        r = self.api.ticket_context(self.proj)
        self.assertTrue(r["ok"])
        self.assertEqual(r["project_path"], "g/p1")
        self.assertEqual(r["role"], "pm")
        self.assertIn("web_url", r)
        gh = self.make_repo("https://github.com/o/r.git", "gh")
        r = self.api.ticket_context(gh)
        self.assertEqual(r["kind"], "not_gitlab")
        self.assertIn("無法使用議題單", r["error"])
        ssh = self.make_repo("git@127.0.0.1:g/p2.git", "ssh")
        r = self.api.ticket_context(ssh)
        self.assertTrue(r["ok"])
        self.assertEqual(r["project_path"], "g/p2")
        gitlab.disconnect(self.api._store.settings)
        self.assertEqual(self.api.ticket_context(self.proj)["kind"], "not_connected")

    def test_create_validation(self):
        ok = self.mkfile("ok.txt")
        big = self.mkfile("big.bin", tickets.MAX_BYTES + 1)
        other = self.mkfile("other.txt")
        self.pick(ok, big)
        before = self.n_requests()
        c = self.api.ticket_create
        self.assertIn("error", c(self.proj, "bug", "", "d", []))
        self.assertIn("error", c(self.proj, "bug", "   \t", "d", []))
        self.assertIn("error", c(self.proj, "bug", "x" * 256, "d", []))
        many = [self.mkfile(f"m{i}.txt") for i in range(tickets.MAX_FILES + 1)]
        self.pick(*many)
        self.assertIn("error", c(self.proj, "bug", "t", "d", many))
        self.pick(ok, big)
        self.assertIn("error", c(self.proj, "bug", "t", "d", [big]))
        r = c(self.proj, "bug", "t", "d", [other])
        self.assertEqual(r["kind"], "file_not_picked")
        r = c(self.proj, "bug", "t", "d", [ok, other])
        self.assertEqual(r["kind"], "file_not_picked")
        self.assertEqual(self.n_requests(), before)  # 驗證失敗不呼叫 GitLab
        self.assertEqual(self.fake.issues, [])
        r = c(self.proj, "bug", "t", "d", [ok])
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.api._ticket_picked, set())
        self.assertEqual(self.fake.uploads[0]["data"], b"xxx")
        # 成功後再用同一檔需重新選
        self.assertEqual(c(self.proj, "bug", "t", "d", [ok])["kind"], "file_not_picked")

    def test_pick_in_project_flag(self):
        inside = self.mkfile("in.txt", where=__import__("pathlib").Path(self.proj))
        outside = self.mkfile("out.txt")
        big = self.mkfile("big.bin", tickets.MAX_BYTES + 1)
        r = self.pick(inside, outside, big)
        by = {f["name"]: f for f in r["files"]}
        self.assertTrue(by["in.txt"]["in_project"])
        self.assertFalse(by["out.txt"]["in_project"])
        self.assertTrue(by["big.bin"]["too_big"])
        self.assertFalse(by["in.txt"]["too_big"])
        self.assertEqual(by["in.txt"]["size"], 3)

    def test_create_ok_and_role(self):
        from adf_desktop import app
        self.api._store.update_settings({"role": "sa"})
        r = self.api.ticket_create(self.proj, "feature", " 新需求 ", "說明", [])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["iid"], 1)
        issue = self.fake.issues[0]
        self.assertEqual(issue["title"], "新需求")
        self.assertIn("adf-from::sa", issue["labels"])
        self.assertIn("adf::ticket", issue["labels"])
        last = issue["description"].split("\n")[-1]
        m = re.fullmatch(r"<!-- adf-desktop:ticket (\{.*\}) -->", last)
        blk = json.loads(m.group(1))
        self.assertEqual(blk["app"], app.APP_VERSION)
        self.assertEqual(blk["from"], "sa")
        self.api._store.update_settings({"role": "other"})
        self.api.ticket_create(self.proj, "bug", "b", "", [])
        self.assertFalse(any(x.startswith("adf-from") for x in self.fake.issues[1]["labels"]))

    def test_401_marks_invalid(self):
        self.fake.token = "glpat-changed"
        r = self.api.ticket_board(self.proj)
        self.assertEqual(r["kind"], "unauthorized")
        self.assertEqual(r["error"], gitlab.INVALID_MSG)
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self.assertEqual(self.api.ticket_board(self.proj)["kind"], "unauthorized")  # 已失效：不再連網
        self.no_token(r)

    def test_403_404(self):
        self.add_labels([x["name"] for x in tickets.all_labels()])
        self.fake.forbid.add("issues")
        r = self.api.ticket_create(self.proj, "bug", "t", "", [])
        self.assertEqual(r["kind"], "forbidden")
        self.assertEqual(r["error"], "你在這個 GitLab 專案沒有需要的權限")
        nope = self.make_repo(f"{self.fake.url}/g/nope.git", "nope")
        r = self.api.ticket_board(nope)
        self.assertEqual(r["kind"], "not_found")
        self.assertEqual(r["error"], "GitLab 上找不到這個專案，或你不是成員")

    def test_detail_404_message(self):
        r = self.api.ticket_detail(self.proj, 999)
        self.assertEqual(r["kind"], "not_found")
        self.assertEqual(r["error"], "找不到這張議題單，可能已被刪除")

    def test_labels_and_board_pass_through(self):
        self.fake.forbid.add("labels")
        r = self.api.ticket_create(self.proj, "bug", "t", "", [])
        self.assertEqual(r["kind"], "labels")
        self.assertEqual(r["error"], tickets.LABEL_MSG)
        r = self.api.ticket_setup_labels(self.proj)
        self.assertEqual({x["result"] for x in r["results"]}, {"forbidden"})
        self.fake.forbid.clear()
        r = self.api.ticket_setup_labels(self.proj)
        self.assertEqual(len(r["results"]), len(tickets.all_labels()))
        self.fake.board_post_status = 405
        r = self.api.ticket_setup_board(self.proj)
        self.assertEqual(r["kind"], "board_unavailable")
        self.assertEqual(r["error"], tickets.BOARD_MSG)
        self.fake.board_post_status = None
        r = self.api.ticket_setup_board(self.proj)
        self.assertIn("board_id", r)
        self.assertEqual(len(r["added"]), 8)

    def test_board_and_detail(self):
        self.make_issue(1, ["adf::ticket", "adf-status::new"])
        r = self.api.ticket_board(self.proj)
        self.assertIn("columns", r)
        d = self.api.ticket_detail(self.proj, 1)
        self.assertEqual(d["iid"], 1)
        self.assertEqual(self.api.ticket_detail(self.proj, "x")["kind"], "invalid")

    def test_errors_redacted(self):
        from unittest import mock
        with mock.patch.object(tickets, "board", side_effect=gitlab.GitLabError("network", "壞了 glpat-good 見")):
            r = self.api.ticket_board(self.proj)
        self.assertEqual(r["kind"], "network")
        self.no_token(r)
        with mock.patch.object(tickets, "board", side_effect=RuntimeError("boom glpat-good")):
            r = self.api.ticket_board(self.proj)
        self.assertEqual(r["kind"], "error")
        self.no_token(r)
        self.assertIn("boom", r["error"])


if __name__ == "__main__":
    unittest.main()
