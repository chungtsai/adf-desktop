"""GitLab 連線測試（假 GitLab + 記憶體鑰匙圈）。"""
from __future__ import annotations

import base64
import json
import os
import ssl
import sys
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import keyring  # noqa: E402
import keyring.backend  # noqa: E402
import keyring.errors  # noqa: E402

from adf_desktop import config, gitlab, gitops  # noqa: E402
from fake_gitlab import FakeGitLab  # noqa: E402


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        self.d: dict = {}

    def get_password(self, service, username):
        return self.d.get((service, username))

    def set_password(self, service, username, password):
        self.d[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.d:
            raise keyring.errors.PasswordDeleteError("not found")
        del self.d[(service, username)]


class GitLabBase(unittest.TestCase):
    """已連線（token glpat-good）的假 GitLab 環境。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.dict(os.environ, {"ADF_DESKTOP_HOME": self._tmp.name})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("ADF_DESKTOP_GITLAB_URL", None)
        self._old_kr = keyring.get_keyring()
        keyring.set_keyring(MemoryKeyring())
        self.addCleanup(keyring.set_keyring, self._old_kr)
        gitlab.ALLOW_HTTP_LOOPBACK = True
        self.addCleanup(setattr, gitlab, "ALLOW_HTTP_LOOPBACK", False)
        gitlab._invalid.clear()
        self.fake = FakeGitLab().start()
        self.addCleanup(self.fake.stop)
        self.settings = {"gitlab_url": self.fake.url}
        gitlab.connect(self.settings, "glpat-good")


class GitLabConnectTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.dict(os.environ, {"ADF_DESKTOP_HOME": self._tmp.name})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("ADF_DESKTOP_GITLAB_URL", None)
        self.store = config.Store()
        keyring.set_keyring(MemoryKeyring())
        gitlab.ALLOW_HTTP_LOOPBACK = True
        self.addCleanup(setattr, gitlab, "ALLOW_HTTP_LOOPBACK", False)
        gitlab._invalid.clear()
        self.fake = FakeGitLab().start()
        self.addCleanup(self.fake.stop)

    def test_base_url_priority(self):
        with mock.patch.dict(os.environ, {"ADF_DESKTOP_GITLAB_URL": "https://a.example.com/"}):
            self.assertEqual(gitlab.base_url({"gitlab_url": "https://b.example.com"}), ("https://a.example.com", "env"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ADF_DESKTOP_GITLAB_URL", None)
            self.assertEqual(gitlab.base_url({"gitlab_url": "https://b.example.com/gl/"}), ("https://b.example.com/gl", "settings"))
            self.assertEqual(gitlab.base_url({"gitlab_url": ""}), ("", ""))

    def test_reject_bad_urls(self):
        gitlab.ALLOW_HTTP_LOOPBACK = False
        for u in ("http://gitlab.example.com", "https://u:p@gitlab.example.com", "C:\\x", "gitlab.example.com"):
            with self.assertRaises(gitlab.GitLabError) as c:
                gitlab.validate_url(u)
            self.assertEqual(c.exception.kind, "config")

    def test_token_page_url(self):
        self.assertEqual(gitlab.token_page_url("https://g.example.com/gl"),
                         "https://g.example.com/gl/-/user_settings/personal_access_tokens?name=ADF+Desktop&scopes=api")

    def test_connect_ok_stores_in_keyring_only(self):
        r = gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        self.assertEqual(r["user"]["username"], "wang.xm")
        self.assertEqual(gitlab.get_token(self.fake.url), "glpat-good")
        self.assertNotIn("glpat-good", json.dumps(self.store.settings))
        self.assertNotIn("glpat-good", (Path(self._tmp.name) / "gitlab.json").read_text(encoding="utf-8"))

    def test_connect_rejects_without_api_scope(self):
        self.fake.scopes = ["read_api"]
        with self.assertRaises(gitlab.GitLabError) as c:
            gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        self.assertEqual(c.exception.kind, "scope")
        self.assertIsNone(gitlab.get_token(self.fake.url))

    def test_connect_bad_token(self):
        with self.assertRaises(gitlab.GitLabError) as c:
            gitlab.connect({"gitlab_url": self.fake.url}, "glpat-bad")
        self.assertEqual(c.exception.kind, "unauthorized")
        self.assertNotIn("glpat-bad", c.exception.message)

    def test_status_expires_soon_and_invalid(self):
        self.fake.expires_at = (date.today() + timedelta(days=10)).isoformat()
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        st = gitlab.status({"gitlab_url": self.fake.url})
        self.assertTrue(st["connected"])
        self.assertTrue(st["expires_soon"])
        gitlab.mark_invalid(self.fake.url)
        self.assertTrue(gitlab.status({"gitlab_url": self.fake.url})["invalid"])

    def test_disconnect_deletes_token(self):
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        gitlab.disconnect({"gitlab_url": self.fake.url})
        self.assertIsNone(gitlab.get_token(self.fake.url))

    def test_test_connection_steps(self):
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        steps = gitlab.test_connection({"gitlab_url": self.fake.url})
        self.assertEqual([s["step"] for s in steps], ["host", "cert", "token", "scope"])
        self.assertTrue(all(s["ok"] for s in steps))
        self.fake.token = "rotated"
        self.assertFalse(next(s for s in gitlab.test_connection({"gitlab_url": self.fake.url}) if s["step"] == "token")["ok"])

    def test_keyring_service_and_account(self):
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        self.assertEqual(keyring.get_password("adf-desktop", self.fake.url), "glpat-good")

    def test_redirect_does_not_leak_token(self):
        other = FakeGitLab().start()
        self.addCleanup(other.stop)
        self.fake.redirect_to = other.url + "/api/v4/user"
        with self.assertRaises(gitlab.GitLabError) as c:
            gitlab.api(self.fake.url, "glpat-good", "GET", "/user")
        self.assertEqual(c.exception.kind, "http")
        self.assertEqual(other.requests, [])

    def test_test_connection_uses_opener(self):
        with mock.patch.object(gitlab, "_opener", wraps=gitlab._opener) as op:
            steps = gitlab.test_connection({"gitlab_url": self.fake.url})
        self.assertTrue(op.called)  # 走與 api() 相同的 opener（含代理設定）
        self.assertTrue(steps[0]["ok"] and steps[1]["ok"])

    def test_cert_error_message_mentions_ca_env(self):
        e = gitlab._classify_url_error(urllib.error.URLError(ssl.SSLCertVerificationError("x")))
        self.assertEqual(e.kind, "cert")
        self.assertIn("ADF_DESKTOP_CA_FILE", e.message)

class ProjectsTest(GitLabBase):
    def _q(self):
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.fake.requests[-1].query).items()}

    def test_paging_and_params(self):
        r = gitlab.projects(self.settings)
        self.assertEqual(len(r["items"]), 50)
        self.assertEqual(r["next_page"], 2)
        q = self._q()
        for k, v in {"membership": "true", "archived": "false", "simple": "true",
                     "order_by": "last_activity_at", "sort": "desc", "per_page": "50"}.items():
            self.assertEqual(q[k], v)
        self.assertIsNone(gitlab.projects(self.settings, page=3)["next_page"])

    def test_search_passed_to_server(self):
        r = gitlab.projects(self.settings, search="p11")
        self.assertEqual(self._q()["search"], "p11")
        self.assertTrue(all("p11" in x["name"] for x in r["items"]))

    def test_local_match(self):
        local = {gitops.normalize_remote("git@127.0.0.1:g/p3.git"): "C:/w/p3"}
        items = gitlab.projects(self.settings, local=local)["items"]
        self.assertEqual(next(x for x in items if x["name"] == "p3")["local_path"], "C:/w/p3")
        self.assertIsNone(next(x for x in items if x["name"] == "p4")["local_path"])
        self.assertEqual(items[0]["namespace"], "G")

    def test_401_marks_invalid(self):
        self.fake.token = "rotated"
        with self.assertRaises(gitlab.GitLabError) as c:
            gitlab.projects(self.settings)
        self.assertEqual(c.exception.kind, "unauthorized")
        self.assertIn("GitLab token 已失效或被撤銷，請重新設定", c.exception.message)
        self.assertTrue(gitlab.status(self.settings)["invalid"])

    def test_not_connected(self):
        with self.assertRaises(gitlab.GitLabError) as c:
            gitlab.projects({})
        self.assertEqual(c.exception.kind, "config")


class GitAuthEnvTest(GitLabBase):
    def test_auth_env_prefix_boundary(self):
        b = "https://g.example.com/gl"
        self.assertTrue(gitlab.matches(b, "https://G.EXAMPLE.com/gl/grp/p.git"))
        self.assertFalse(gitlab.matches(b, "https://g.example.com/gl2/grp/p.git"))
        self.assertFalse(gitlab.matches(b, "git@g.example.com:gl/grp/p.git"))
        self.assertFalse(gitlab.matches(b, "https://github.com/x/y.git"))

    def test_env_shape(self):
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        self.assertEqual(env["GIT_CONFIG_COUNT"], "2")
        keys = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(2)}
        self.assertEqual(keys["credential.helper"], "")
        self.assertEqual(keys[f"http.{self.fake.url}/.extraHeader"],
                         "Authorization: Basic " + base64.b64encode(b"adf-desktop:glpat-good").decode())
        self.assertIsNone(gitlab.git_env(self.settings, "https://github.com/x/y.git"))

    def test_header_reaches_gitlab_only(self):
        before = dict(os.environ)
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        gitops._git(["ls-remote", f"{self.fake.url}/g/p1.git"], env=env)
        auth = [r for r in self.fake.requests if r.path.endswith("/info/refs")][-1].authorization
        self.assertTrue(auth.startswith("Basic "))
        self.assertEqual(dict(os.environ), before)                 # App 的環境沒被改

    def test_header_not_sent_to_other_host(self):
        other = FakeGitLab().start()
        self.addCleanup(other.stop)
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        gitops._git(["ls-remote", f"{other.url}/g/p1.git"], env=env)
        reqs = [r for r in other.requests if r.path.endswith("/info/refs")]
        self.assertTrue(reqs)
        self.assertTrue(all(r.authorization is None for r in reqs))

    def test_redact_in_git_error(self):
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        p = gitops._git(["ls-remote", f"{self.fake.url}/g/p1.git"], env=env)
        out = gitlab.redact(p.stderr + " glpat-good " + env["GIT_CONFIG_VALUE_0"] + env.get("GIT_CONFIG_VALUE_1", ""), self.settings)
        self.assertNotIn("glpat-good", out)
        self.assertNotIn(base64.b64encode(b"adf-desktop:glpat-good").decode(), out)

    def test_normalize_remote(self):
        for u in ("https://G.example.com/grp/P.git", "git@g.example.com:grp/p.git",
                  "ssh://git@g.example.com:2222/grp/p", "https://user@g.example.com/grp/p/"):
            self.assertEqual(gitops.normalize_remote(u), "g.example.com/grp/p")

    def test_invalid_token_gives_no_env(self):
        gitlab.mark_invalid(self.fake.url)
        self.assertIsNone(gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git"))

    def test_old_git_gives_no_env(self):
        with mock.patch.object(gitops, "git_version_ok", return_value=False):
            self.assertIsNone(gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git"))

    def test_git_version_transient_failure_not_cached(self):
        gitops._git_ok = None
        self.addCleanup(setattr, gitops, "_git_ok", None)
        with mock.patch.object(gitops, "_git", side_effect=OSError("x")):
            self.assertFalse(gitops.git_version_ok())
        self.assertIsNone(gitops._git_ok)

    def test_git_version_parse(self):
        gitops._git_ok = None
        self.addCleanup(setattr, gitops, "_git_ok", None)
        with mock.patch.object(gitops, "_git") as g:
            g.return_value.stdout = "git version 2.30.1.windows.1\n"
            self.assertFalse(gitops.git_version_ok())
            gitops._git_ok = None
            g.return_value.stdout = "git version 2.43.0.windows.1\n"
            self.assertTrue(gitops.git_version_ok())


def make_bare(base: Path) -> Path:
    """建立含一個提交（main）的 file:// 用 bare repo。"""
    bare, work = base / "bare.git", base / "work"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    (work / "a.txt").write_text("x")
    g = ["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*g, "add", "."], check=True)
    subprocess.run([*g, "commit", "-q", "-m", "init"], check=True)
    subprocess.run([*g, "push", "-q", f"file://{bare.as_posix()}", "HEAD:refs/heads/main"], check=True)
    return bare


class CloneTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeGitLab().start()
        self.addCleanup(self.fake.stop)
        self.slow_url = self.fake.slow_url
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        self.tmp = str(base / "dest")
        Path(self.tmp).mkdir()
        bare = make_bare(base)
        self.bare_url = f"file://{bare.as_posix()}"

    def _wait_done(self, job_id, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            job = gitops.clone_job(job_id)
            if job["done"]:
                return job
            time.sleep(0.1)
        self.fail("clone job 沒有結束")

    def test_existing_folder_same_and_other(self):
        self.assertTrue(gitops.clone(self.bare_url, self.tmp, "a")["ok"])
        self.assertEqual(gitops.clone_target(self.tmp, "a", self.bare_url)["exists"], "same")
        self.assertEqual(gitops.clone_target(self.tmp, "a", "https://other/x.git")["exists"], "other")
        (Path(self.tmp) / "plain").mkdir()
        self.assertEqual(gitops.clone_target(self.tmp, "plain", self.bare_url)["exists"], "other")

    def test_bad_name(self):
        for n in (".", "..", "a/b", "a\\b"):
            self.assertFalse(gitops.clone_target(self.tmp, n, self.bare_url)["ok"])

    def test_clone_start_success(self):
        t = gitops.clone_target(self.tmp, "ok", self.bare_url)["target"]
        gitops.clone_start("j0", self.bare_url, t)
        job = self._wait_done("j0")
        self.assertTrue(job["ok"], job)
        self.assertTrue((Path(t) / "a.txt").exists())
        self.assertEqual(Path(job["path"]), Path(t).resolve())

    def test_cancel_removes_only_new_dir(self):
        t = gitops.clone_target(self.tmp, "c", self.slow_url)["target"]
        gitops.clone_start("j1", self.slow_url, t)
        time.sleep(0.5)
        gitops.clone_cancel("j1")
        self._wait_done("j1")
        self.assertFalse(Path(t).exists())
        self.assertTrue(Path(self.tmp).exists())

    def test_failed_clone_cleans_up(self):
        t = gitops.clone_target(self.tmp, "d", "file:///nonexistent/x.git")["target"]
        gitops.clone_start("j2", "file:///nonexistent/x.git", t)
        job = self._wait_done("j2")
        self.assertFalse(job["ok"])
        self.assertFalse(Path(t).exists())

    def test_rmtree_removes_readonly_files(self):
        d = Path(self.tmp) / "ro"
        (d / "objects").mkdir(parents=True)
        f = d / "objects" / "pack.idx"
        f.write_text("x")
        os.chmod(f, 0o444)
        gitops._rmtree_retry(d)
        self.assertFalse(d.exists())

    def test_preexisting_dir_not_removed(self):
        t = Path(self.tmp) / "pre"
        t.mkdir()
        (t / "keep.txt").write_text("k")
        gitops.clone_start("j3", "file:///nonexistent/x.git", str(t))
        self.assertFalse(self._wait_done("j3")["ok"])
        self.assertTrue((t / "keep.txt").exists())


class PushTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        self.url = f"file://{make_bare(base).as_posix()}"
        self.a, self.b = str(base / "a"), str(base / "b")
        for d in (self.a, self.b):
            subprocess.run(["git", "clone", "-q", self.url, d], check=True)
            gitops._git(["config", "user.name", "t"], cwd=d)
            gitops._git(["config", "user.email", "t@t"], cwd=d)

    def _commit(self, repo, name):
        (Path(repo) / name).write_text(name)
        gitops._git(["add", "."], cwd=repo)
        gitops._git(["commit", "-q", "-m", f"add {name}"], cwd=repo)

    def test_normal_push(self):
        self._commit(self.a, "x.md")
        pv = gitops.push_preview(self.a)
        self.assertEqual(len(pv["commits"]), 1)
        self.assertFalse(pv["first_push"])
        self.assertEqual(pv["branch"], "main")
        self.assertEqual(gitops.push(self.a), {"ok": True, "count": 1})

    def test_first_push_sets_upstream(self):
        gitops._git(["switch", "-c", "feat"], cwd=self.a)
        self._commit(self.a, "y.md")
        self.assertTrue(gitops.push_preview(self.a)["first_push"])
        self.assertTrue(gitops.push(self.a)["ok"])
        self.assertEqual(gitops.status(self.a)["upstream"], "origin/feat")

    def test_diverged_not_pushed(self):
        self._commit(self.b, "b.md")
        gitops.push(self.b)
        self._commit(self.a, "a.md")
        pv = gitops.push_preview(self.a)
        self.assertEqual(pv["reason"], "diverged")
        self.assertIn("請工程師協助", pv["error"])
        r = gitops.push(self.a)
        self.assertEqual((r["ok"], r["reason"]), (False, "diverged"))
        self.assertEqual(gitops._git(["rev-list", "--count", "origin/main..HEAD"], cwd=self.a).stdout.strip(), "1")

    def test_diverged_new_branch_existing_on_origin(self):
        gitops._git(["switch", "-c", "feat"], cwd=self.b)
        self._commit(self.b, "b.md")
        gitops.push(self.b)
        gitops._git(["switch", "-c", "feat"], cwd=self.a)
        self._commit(self.a, "a.md")
        self.assertEqual(gitops.push_preview(self.a)["reason"], "diverged")

    def test_detached_and_nothing(self):
        self.assertEqual(gitops.push_preview(self.a)["reason"], "nothing")
        gitops._git(["checkout", "--detach"], cwd=self.a)
        self.assertEqual(gitops.push_preview(self.a)["reason"], "detached")

    def test_fetch_failure(self):
        gitops._git(["remote", "set-url", "origin", "file:///nonexistent/x.git"], cwd=self.a)
        self.assertEqual(gitops.push_preview(self.a)["reason"], "fetch")

    def test_limit_50_and_more(self):
        for i in range(52):
            self._commit(self.a, f"f{i}.md")
        pv = gitops.push_preview(self.a)
        self.assertEqual((len(pv["commits"]), pv["more"]), (50, 2))
        self.assertEqual(gitops.push(self.a)["count"], 52)

    def test_dirty_flag_and_no_force(self):
        self._commit(self.a, "x.md")
        (Path(self.a) / "w.md").write_text("w")
        self.assertTrue(gitops.push_preview(self.a)["dirty"])
        with mock.patch.object(gitops, "_git", wraps=gitops._git) as g:
            gitops.push(self.a)
        pushes = [[a for a in c.args[0] if a != "push.followTags=false"]
                  for c in g.call_args_list if "push" in c.args[0]]
        self.assertTrue(pushes)
        self.assertTrue(all(not any(a.startswith(("-f", "--force", "+")) or a in ("--tags", "--mirror", "--delete")
                                    for a in p) for p in pushes))

    def test_push_config_cannot_widen_scope(self):
        for k, v in (("push.default", "matching"), ("push.followTags", "true")):
            gitops._git(["config", k, v], cwd=self.a)
        gitops._git(["branch", "other"], cwd=self.a)
        gitops._git(["switch", "other"], cwd=self.a)
        self._commit(self.a, "o.md")
        gitops._git(["tag", "-a", "v1", "-m", "v1"], cwd=self.a)
        gitops._git(["switch", "main"], cwd=self.a)
        self._commit(self.a, "m.md")
        self.assertTrue(gitops.push(self.a)["ok"])
        heads = gitops._git(["ls-remote", "--heads", "--tags", self.url]).stdout
        self.assertIn("refs/heads/main", heads)
        self.assertNotIn("refs/heads/other", heads)
        self.assertNotIn("refs/tags/v1", heads)

    def test_push_result_keeps_preview_reason(self):
        self.assertEqual(gitops.push(self.a)["reason"], "nothing")
        gitops._git(["checkout", "--detach"], cwd=self.a)
        self.assertEqual(gitops.push(self.a)["reason"], "detached")

    def test_error_classification(self):
        e = gitops._push_error
        r = e("remote: GitLab: You are not allowed to push code to protected branches\n"
              " ! [remote rejected] main -> main (pre-receive hook declined)")
        self.assertEqual(r["reason"], "protected")
        self.assertIn("Maintainer", r["error"])
        for s in ("remote: HTTP Basic: Access denied", "fatal: Authentication failed for x",
                  "fatal: could not read Username for 'https://g'", "error: RPC failed; HTTP 401"):
            self.assertEqual(e(s)["reason"], "auth", s)
        for s in ("! [rejected] main -> main (non-fast-forward)", "hint: fetch first"):
            self.assertEqual(e(s)["reason"], "diverged", s)
        self.assertEqual(e("fatal: something else")["reason"], "other")
        self.assertEqual(e("To https://gitlab.x/group401/proj401.git\nfatal: unable to access: timeout")["reason"], "other")
        self.assertEqual(e("! [remote rejected] feat -> feat (pre-receive hook failed)")["reason"], "other")
        self.assertEqual(e("! [remote rejected] feat -> feat (hook declined)")["reason"], "other")
        self.assertEqual(e("! [rejected] main -> main (fetch first)")["reason"], "diverged")
        self.assertEqual(e("! [rejected] main -> main (stale info)")["reason"], "diverged")


if __name__ == "__main__":
    unittest.main()
