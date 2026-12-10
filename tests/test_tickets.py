"""議題單：GitLab 專案路徑與附件上傳（設計 13.11.1–13.11.2）。"""
from __future__ import annotations

import unittest
import urllib.parse

from tests.test_gitlab import GitLabBase

from adf_desktop import gitlab  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
