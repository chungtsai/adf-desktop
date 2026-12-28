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

from adf_desktop import config, gitlab, gitops, prompts  # noqa: E402
from adf_desktop.app import Api  # noqa: E402
from fake_gitlab import FakeGitLab  # noqa: E402

# 測試要與本機設定隔離：假 GitLab 會回 401，若系統 gitconfig 有 credential.helper=manager（Git Credential Manager），
# git 會跳出登入視窗。不讀系統 gitconfig、也不讓 GCM 互動。
_ISOLATE_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GCM_INTERACTIVE": "never", "GIT_TERMINAL_PROMPT": "0"}


def setUpModule():
    # 只在本模組的測試期間生效，結束後還原，不影響同一個程序裡的其他測試模組
    patcher = mock.patch.dict(os.environ, _ISOLATE_ENV)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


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

    def test_status_expired(self):
        self.fake.expires_at = (date.today() - timedelta(days=2)).isoformat()
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        st = gitlab.status({"gitlab_url": self.fake.url})
        self.assertTrue(st["expired"])
        self.assertTrue(st["expires_soon"])
        self.fake.expires_at = (date.today() + timedelta(days=10)).isoformat()
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        self.assertFalse(gitlab.status({"gitlab_url": self.fake.url})["expired"])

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
        start = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
        self.assertEqual(env["GIT_CONFIG_COUNT"], str(start + 5))
        keys = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(start, start + 5)}
        self.assertEqual(keys["credential.helper"], "")
        self.assertEqual(keys["core.fsmonitor"], "false")
        self.assertEqual(keys["http.followRedirects"], "false")
        hooks = Path(keys["core.hooksPath"])
        self.assertTrue(hooks.is_dir())
        self.assertEqual(list(hooks.iterdir()), [], "hooksPath 必須是空資料夾")
        self.assertEqual(hooks.parent, config.app_dir())
        self.assertEqual(keys[f"http.{self.fake.url}/.extraHeader"],
                         "Authorization: Basic " + base64.b64encode(b"adf-desktop:glpat-good").decode())
        self.assertIsNone(gitlab.git_env(self.settings, "https://github.com/x/y.git"))

    def test_planted_hook_not_used(self):
        """empty-hooks 被放了檔案：改指向不存在的資料夾。"""
        (config.app_dir() / "empty-hooks").mkdir()
        (config.app_dir() / "empty-hooks" / "post-merge").write_text("x")
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        hooks = next(env[k.replace("_KEY_", "_VALUE_")] for k, v in env.items() if v == "core.hooksPath")
        self.assertFalse(Path(hooks).exists())

    def test_env_keeps_own_git_schannel(self):
        from adf_desktop import tools
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ADF_DESKTOP_TOOLS_DIR": td}):
            bash = Path(td) / "git" / "bin" / "bash.exe"
            bash.parent.mkdir(parents=True)
            bash.write_bytes(b"")
            tools.apply_env()
            self.assertEqual(os.environ["GIT_CONFIG_COUNT"], "1")
            env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
            self.assertEqual(env["GIT_CONFIG_COUNT"], "6")
            self.assertNotIn("GIT_CONFIG_KEY_0", env)
            merged = {**os.environ, **env}
            self.assertEqual(merged["GIT_CONFIG_KEY_0"], "http.sslBackend")
            self.assertEqual(merged["GIT_CONFIG_VALUE_0"], "schannel")
            self.assertTrue(merged["GIT_CONFIG_KEY_1"].startswith("http."))
            self.assertEqual(merged["GIT_CONFIG_KEY_5"], "http.followRedirects")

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
        out = gitlab.redact(p.stderr + " glpat-good " + "".join(v for k, v in env.items() if k.startswith("GIT_CONFIG_VALUE_")), self.settings)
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
        r = gitops.push(self.a)
        self.assertEqual((r["ok"], r["count"], len(r["pushed"]), r["branch"]), (True, 1, 1, "main"))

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

    def test_no_push_permission(self):
        """Reporter 推送：GitLab 19.5.8 實際回的訊息；要說明沒有權限，不是登入失敗，也不是受保護分支。"""
        raw = ("remote: You are not allowed to push code to this project.\n"
               "fatal: unable to access 'https://g/a/b.git/': The requested URL returned error: 403")
        r = gitops._push_error(raw)
        self.assertEqual((r["ok"], r["reason"], r["error"]), (False, "forbidden", gitops.NO_PUSH_MSG))
        self.assertIn("沒有推送權限", r["error"])
        self.assertEqual(r["detail"], raw)

    def test_upstream_other_branch_refused(self):
        gitops._git(["switch", "-c", "feat", "origin/main"], cwd=self.a)
        self.assertEqual(gitops._git(["rev-parse", "--abbrev-ref", "@{u}"], cwd=self.a).stdout.strip(), "origin/main")
        self._commit(self.a, "f.md")
        before = gitops._git(["ls-remote", self.url]).stdout
        pv = gitops.push_preview(self.a)
        self.assertFalse(pv["ok"])
        self.assertEqual(pv["reason"], "upstream_mismatch")
        self.assertIn("這個分支追蹤的是〈origin/main〉，和目前分支不同，請工程師處理", pv["error"])
        r = gitops.push(self.a)
        self.assertEqual(r["reason"], "upstream_mismatch")
        self.assertEqual(gitops._git(["ls-remote", self.url]).stdout, before, "遠端不得有任何變動")

    def test_upstream_other_remote_refused(self):
        gitops._git(["remote", "add", "up", self.url], cwd=self.a)
        gitops._git(["fetch", "-q", "up"], cwd=self.a)
        gitops._git(["branch", "--set-upstream-to=up/main"], cwd=self.a)
        self._commit(self.a, "u.md")
        self.assertEqual(gitops.push_preview(self.a)["reason"], "upstream_mismatch")

    def test_push_args_no_verify_and_no_recurse(self):
        self._commit(self.a, "n.md")
        calls = []
        real = gitops._git

        def spy(args, *a, **k):
            calls.append(args)
            return real(args, *a, **k)
        with mock.patch.object(gitops, "_git", spy):
            self.assertTrue(gitops.push(self.a)["ok"])
        pushes = [c for c in calls if "push" in c]
        self.assertEqual(len(pushes), 1)
        self.assertIn("--no-verify", pushes[0])
        self.assertIn("push.recurseSubmodules=no", pushes[0])


class HooksTest(GitLabBase):
    """帶 token 的 git 操作不執行專案 hooks（hooks 可讀到環境變數中的 token）。"""

    def _hook(self, repo, name, out):
        h = Path(repo) / ".git" / "hooks" / name
        h.parent.mkdir(exist_ok=True)
        h.write_bytes(f'#!/bin/sh\nenv > "{Path(out).as_posix()}"\n'.encode())
        h.chmod(0o755)  # macOS／Linux 的 git 只執行有執行權限的 hook（Windows 不看這個）

    def setUp(self):
        super().setUp()
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        self.url = f"file://{make_bare(base).as_posix()}"
        self.a, self.b = str(base / "a"), str(base / "b")
        for d in (self.a, self.b):
            subprocess.run(["git", "clone", "-q", self.url, d], check=True)
            gitops._git(["config", "user.name", "t"], cwd=d)
            gitops._git(["config", "user.email", "t@t"], cwd=d)
        self.out = base / "hook-ran.txt"
        self.env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")

    def _commit(self, repo, name):
        (Path(repo) / name).write_text(name)
        gitops._git(["add", "."], cwd=repo)
        gitops._git(["commit", "-q", "-m", f"add {name}"], cwd=repo)

    def test_push_does_not_run_hooks(self):
        self._commit(self.a, "p.md")  # 先提交再放 hook（sh 啟動很慢，避免多次觸發）
        for h in ("pre-push", "reference-transaction"):
            self._hook(self.a, h, self.out)
        self.assertTrue(gitops.push(self.a, env=self.env)["ok"])
        self.assertFalse(self.out.exists(), "hook 不應被執行")

    def test_fetch_does_not_run_hooks(self):
        self._commit(self.b, "q.md")
        self.assertTrue(gitops.push(self.b)["ok"])
        for h in ("reference-transaction", "post-checkout"):
            self._hook(self.a, h, self.out)
        self.assertTrue(gitops.fetch(self.a, env=self.env)["ok"])
        self.assertFalse(self.out.exists(), "hook 不應被執行")

    def test_pull_filter_has_no_token(self):
        """更新工作區時執行的 filter（專案的 git 設定可以指定）拿不到 token。"""
        self._commit(self.b, "q.md")
        self.assertTrue(gitops.push(self.b)["ok"])
        dump = Path(self.a).parent / "env.txt"
        script = Path(self.a).parent / "dump.sh"
        script.write_text(f"env > '{dump.as_posix()}'\ncat\n", newline="\n")
        gitops._git(["config", "filter.x.smudge", f"sh '{script.as_posix()}'"], cwd=self.a)
        (Path(self.a) / ".git/info").mkdir(exist_ok=True)
        (Path(self.a) / ".git/info/attributes").write_text("*.md filter=x\n")
        r = gitops.pull(self.a, env=self.env)
        self.assertTrue(r["ok"], r)
        self.assertEqual((Path(self.a) / "q.md").read_text(), "q.md")
        text = dump.read_text("utf-8", errors="replace")
        self.assertIn("GIT_CONFIG_KEY_", text, "filter 真的有執行")
        self.assertNotIn(base64.b64encode(b"adf-desktop:glpat-good").decode(), text)
        self.assertNotIn("Authorization", text)

    def test_hooks_do_run_without_env(self):
        """對照組：沒有帶 token 的環境時 hook 照常執行，證明上面的測試有效。"""
        self._hook(self.a, "reference-transaction", self.out)
        self._commit(self.b, "r.md")
        self.assertTrue(gitops.push(self.b)["ok"])
        self.assertTrue(gitops.fetch(self.a)["ok"])
        self.assertTrue(self.out.exists())


BASIC_GOOD = base64.b64encode(b"adf-desktop:glpat-good").decode()
INVALID = "GitLab token 已失效或被撤銷，請重新設定"


class ApiGitLabTest(GitLabBase):
    def setUp(self):
        super().setUp()
        self.api = Api(config.Store())
        self.api._store.update_settings({"gitlab_url": self.fake.url})
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.work = Path(td.name)

    def _clone_with_origin(self, url, name="repo"):
        d = self.work / name
        subprocess.run(["git", "init", "-q", "--initial-branch=main", str(d)], check=True)
        (d / "a.txt").write_text("x")
        g = ["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*g, "add", "."], check=True)
        subprocess.run([*g, "commit", "-q", "-m", "init"], check=True)
        subprocess.run([*g, "remote", "add", "origin", url], check=True)
        return str(d)

    def _no_token(self, r):
        self.assertNotIn("glpat-good", json.dumps(r, ensure_ascii=False))
        self.assertNotIn(BASIC_GOOD, json.dumps(r, ensure_ascii=False))

    def test_git_401_marks_invalid(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        r = self.api.git_fetch(proj)
        self.assertIn(INVALID, r["error"])
        self.assertEqual(r["kind"], "unauthorized")
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self._no_token(r)

    def test_pull_401_marks_invalid(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        r = self.api.git_pull(proj)
        self.assertIn(INVALID, r["error"])
        self.assertEqual(r["kind"], "unauthorized")
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self._no_token(r)

    def test_push_preview_fetch_401_marks_invalid(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        r = self.api.git_push_preview(proj)
        self.assertEqual(r["kind"], "unauthorized")
        self.assertIn(INVALID, r["error"])
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self._no_token(r)

    def test_push_auth_marks_invalid(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        bad = {"ok": False, "reason": "auth", "error": gitops.AUTH_MSG, "detail": "x glpat-good " + BASIC_GOOD}
        with mock.patch.object(gitops, "push", return_value=bad):
            r = self.api.git_push(proj)
        self.assertEqual(r["kind"], "unauthorized")
        self.assertIn(INVALID, r["error"])
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self._no_token(r)

    def test_push_when_invalid_reports_unauthorized(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        gitlab.mark_invalid(self.fake.url)
        r = self.api.git_push(proj)
        self.assertEqual(r["kind"], "unauthorized")

    def test_non_auth_git_error_is_redacted_and_not_invalid(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        bad = {"ok": False, "error": "boom glpat-good " + BASIC_GOOD}
        with mock.patch.object(gitops, "fetch", return_value=bad), mock.patch.object(gitops, "pull", return_value=bad):
            for r in (self.api.git_fetch(proj), self.api.git_pull(proj)):
                self.assertIn("boom", r["error"])
                self._no_token(r)
        self.assertFalse(self.api.gitlab_status()["invalid"])

    def test_auth_text_on_other_remote_does_not_mark_invalid(self):
        proj = self._clone_with_origin("https://github.com/x/y.git")
        with mock.patch.object(gitops, "fetch", return_value={"ok": False, "error": "fatal: Authentication failed"}):
            r = self.api.git_fetch(proj)
        self.assertNotIn("kind", r)
        self.assertFalse(self.api.gitlab_status()["invalid"])

    def test_is_auth_error_keywords(self):
        for k in ("HTTP Basic: Access denied", "Authentication failed", "could not read Username",
                  "HTTP 401", "error: 401", "401 Unauthorized"):
            self.assertTrue(gitops.is_auth_error(f"fatal: {k} for x"))
        self.assertFalse(gitops.is_auth_error("fatal: repository not found"))

    def test_clone_403_message(self):
        r = self.api._clone_error("remote: The project you were looking for could not be found or you don't have permission to view it.\nfatal: repository '...' not found")
        self.assertIn("沒有這個專案的程式碼讀取權限", r["error"])

    def test_clone_error_auth_and_redact(self):
        r = self.api._clone_error("fatal: Authentication failed for glpat-good")
        self.assertEqual(r["kind"], "unauthorized")
        self.assertIn(INVALID, r["error"])
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self._no_token(r)

    def test_clone_error_other_is_redacted_tail(self):
        r = self.api._clone_error("x" * 3000 + " glpat-good")
        self.assertLessEqual(len(r["error"]), 1500)
        self._no_token(r)
        self.assertFalse(self.api.gitlab_status()["invalid"])

    def test_push_refused_for_non_gitlab(self):
        proj = self._clone_with_origin("https://github.com/x/y.git")
        self.assertEqual(self.api.git_push(proj)["reason"], "not_gitlab")
        self.assertEqual(self.api.git_push_preview(proj)["reason"], "not_gitlab")

    def test_set_url_readonly_under_env(self):
        with mock.patch.dict(os.environ, {"ADF_DESKTOP_GITLAB_URL": "https://a.example.com"}):
            self.assertIn("error", self.api.gitlab_set_url("https://b.example.com"))

    def test_set_url_validates_saves_and_clears(self):
        self.assertIn("error", self.api.gitlab_set_url("http://evil.example.com"))
        self.assertTrue(self.api.gitlab_set_url("https://g.example.com/").get("ok"))
        self.assertEqual(self.api._store.settings["gitlab_url"], "https://g.example.com")
        self.assertTrue(self.api.gitlab_set_url("").get("ok"))
        self.assertEqual(self.api._store.settings["gitlab_url"], "")

    def test_prompt_line(self):
        txt = prompts.context({"gitlab_push": True, "modules": []}, {"role": "pm"}, {}, "claude")
        self.assertIn("這個專案的推送由 App 處理：需要推送時，不要執行 git push，請使用者按提醒列的『推送到 GitLab』。", txt)
        self.assertNotIn("推送到 GitLab", prompts.context({"modules": []}, {"role": "pm"}, {}, "claude"))

    def test_context_sets_gitlab_push(self):
        gl = self._clone_with_origin(f"{self.fake.url}/g/p1.git", "gl")
        gh = self._clone_with_origin("https://github.com/x/y.git", "gh")
        s = self.api._store.settings
        self.assertIn("推送到 GitLab", self.api._context(gl, s, "claude"))
        self.assertNotIn("推送到 GitLab", self.api._context(gh, s, "claude"))

    def test_git_changes_gitlab_flag(self):
        gl = self._clone_with_origin(f"{self.fake.url}/g/p1.git", "gl")
        gh = self._clone_with_origin("https://github.com/x/y.git", "gh")
        self.assertTrue(self.api.git_changes(gl)["gitlab"])
        self.assertFalse(self.api.git_changes(gh)["gitlab"])
        gitlab.mark_invalid(self.fake.url)
        self.assertFalse(self.api.git_changes(gl)["gitlab"])

    def test_token_not_in_files(self):
        self.api.gitlab_connect("glpat-good")
        for f in Path(os.environ["ADF_DESKTOP_HOME"]).rglob("*"):
            if f.is_file():
                self.assertNotIn("glpat-good", f.read_text(errors="ignore"))

    def test_status_connect_disconnect_test(self):
        st = self.api.gitlab_status()
        self.assertTrue(st["connected"])
        self.assertIn("/-/user_settings/personal_access_tokens", st["token_page"])
        self.assertEqual(self.api.gitlab_connect("glpat-bad")["kind"], "unauthorized")
        self.assertTrue(self.api.gitlab_connect("glpat-good")["ok"])
        self.assertEqual(self.api.gitlab_test()["steps"][0]["step"], "host")
        self.api.gitlab_disconnect()
        self.assertFalse(self.api.gitlab_status()["connected"])

    def test_projects_local_and_401(self):
        d = self._clone_with_origin(f"{self.fake.url}/g/p3.git", "p3")
        self.api._store.add_project(d)
        items = self.api.gitlab_projects()["items"]
        self.assertEqual(next(x for x in items if x["name"] == "p3")["local_path"], str(Path(d).resolve()))
        self.fake.token = "rotated"
        r = self.api.gitlab_projects()
        self.assertEqual(r["kind"], "unauthorized")
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self.assertEqual(self.api.gitlab_projects(search="x")["kind"], "unauthorized")

    def _poll(self, job):
        end = time.time() + 20
        while time.time() < end:
            r = self.api.gitlab_clone_poll(job)
            if r.get("done"):
                return r
            time.sleep(0.1)
        self.fail("clone 沒有結束")

    def test_clone_success_adds_project(self):
        bare = make_bare(self.work)
        url = f"file://{bare.as_posix()}"
        parent = str(self.work / "ws")
        with mock.patch.object(gitlab, "git_env", return_value={}):
            r = self.api.gitlab_clone(url, parent, "proj")
        self.assertIn("job", r)
        done = self._poll(r["job"])
        self.assertTrue(done["ok"], done)
        path = str((Path(parent) / "proj").resolve())
        self.assertEqual(done["project"]["path"], path)
        self.assertIn(path, [p["path"] for p in self.api._store.projects])
        self.assertEqual(self.api._store.settings["workspace"], str(Path(path).parent))

    def test_clone_401_poll_unauthorized(self):
        parent = str(self.work / "ws")
        r = self.api.gitlab_clone(f"{self.fake.url}/g/p1.git", parent, "p1")
        done = self._poll(r["job"])
        self.assertFalse(done["ok"])
        self.assertEqual(done["kind"], "unauthorized")
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self._no_token(done)

    def test_clone_bad_name_and_exists(self):
        parent = str(self.work)
        self.assertIn("error", self.api.gitlab_clone(f"{self.fake.url}/g/p1.git", parent, "a/b"))
        self._clone_with_origin(f"{self.fake.url}/g/p1.git", "p1")
        r = self.api.gitlab_clone(f"{self.fake.url}/g/p1.git", parent, "p1")
        self.assertEqual(r["exists"], "same")
        self.assertEqual(self.api.gitlab_clone(f"{self.fake.url}/g/other.git", parent, "p1")["exists"], "other")

    def test_clone_requires_connection(self):
        self.api.gitlab_disconnect()
        r = self.api.gitlab_clone(f"{self.fake.url}/g/p1.git", str(self.work / "w"), "p1")
        self.assertEqual(r["error"], "尚未連線 GitLab，請先完成 GitLab 連線設定")
        self.assertEqual(r["kind"], "not_connected")
        self.assertNotIn("job", r)

    def test_no_env_reasons_for_push_and_clone(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        url = f"{self.fake.url}/g/p1.git"
        with mock.patch.object(gitops, "git_version_ok", return_value=False):
            for r in (self.api.git_push(proj), self.api.git_push_preview(proj),
                      self.api.gitlab_clone(url, str(self.work / "w"), "p1")):
                self.assertEqual(r["error"], "需要 git 2.31 以上，請 IT 更新 git")
                self.assertEqual(r["kind"], "git_version")
        self.api.gitlab_disconnect()
        for r in (self.api.git_push(proj), self.api.git_push_preview(proj)):
            self.assertEqual(r["error"], "尚未連線 GitLab，請先完成 GitLab 連線設定")
            self.assertEqual(r["kind"], "not_connected")
        self.api.gitlab_connect("glpat-good")
        gitlab.mark_invalid(self.fake.url)
        self.assertEqual(self.api.git_push(proj)["kind"], "unauthorized")
        self.assertEqual(self.api.gitlab_clone(url, str(self.work / "w"), "p1")["error"], INVALID)

    def test_prompt_commit_push_rule_variants(self):
        on = prompts.context({"gitlab_push": True, "modules": []}, {"role": "pm"}, {}, "claude")
        off = prompts.context({"modules": []}, {"role": "pm"}, {}, "claude")
        self.assertNotIn("git commit 與 git push 只在", on)
        self.assertIn("git commit 只在使用者要求時進行", on)
        self.assertIn("git commit 與 git push 只在", off)

    def test_clone_error_not_found_is_loose_no_more(self):
        r = self.api._clone_error("git: 'remote-https' is not a git command... 'remote-https' not found")
        self.assertNotIn("沒有這個專案", r["error"])
        for t in ("fatal: repository 'http://x/g/p.git/' not found", "error: 403", "HTTP 404"):
            self.assertIn("沒有這個專案", self.api._clone_error(t)["error"])

    def test_add_existing(self):
        d = self._clone_with_origin(f"{self.fake.url}/g/p1.git", "p1")
        r = self.api.gitlab_add_existing(d)
        self.assertEqual(r["path"], str(Path(d).resolve()))
        self.assertIn(str(Path(d).resolve()), [p["path"] for p in self.api._store.projects])
        self.assertIn("error", self.api.gitlab_add_existing(str(self.work / "nope")))

    def test_cancel(self):
        self.assertTrue(self.api.gitlab_clone_cancel("nojob")["ok"])

    def test_test_allow_http_env(self):
        out = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]);"
                              "from adf_desktop import gitlab; print(gitlab.ALLOW_HTTP_LOOPBACK)", str(ROOT)],
                             env={**os.environ, "ADF_DESKTOP_TEST_ALLOW_HTTP": "1"}, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "True", out.stderr)

    def test_tokenless_git_on_gitlab_remote_does_not_run_or_invalidate(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        n = len(self.fake.requests)
        with mock.patch.object(gitops, "git_version_ok", return_value=False):
            for fn in (self.api.git_fetch, self.api.git_pull):
                r = fn(proj)
                self.assertEqual(r["kind"], "git_version")
                self.assertFalse(r["ok"])
        self.assertFalse(self.api.gitlab_status()["invalid"])
        self.assertEqual(len(self.fake.requests), n, "不應對 GitLab 發出請求")
        self.api.gitlab_disconnect()
        for fn in (self.api.git_fetch, self.api.git_pull):
            self.assertEqual(fn(proj)["kind"], "not_connected")
        self.assertEqual(len(self.fake.requests), n)
        self.assertFalse(self.api.gitlab_status()["invalid"])

    def test_projects_skip_missing_folder(self):
        gone = self.work / "gone"
        self.api._store.add_project(str(self._clone_with_origin(f"{self.fake.url}/g/p1.git", "here")))
        self.api._store.projects.append({"path": str(gone)})
        self.assertEqual(gitops.remote_url(str(gone)), "")
        r = self.api.gitlab_projects()
        self.assertNotIn("error", r)
        self.assertEqual(Path(r["items"][0]["local_path"]).resolve(), (self.work / "here").resolve())  # macOS 的暫存路徑有 /private 符號連結

    def test_cert_errors_classified(self):
        for t in ("fatal: unable to access: SSL certificate problem: self-signed certificate",
                  "schannel: SEC_E_UNTRUSTED_ROOT", "error: certificate verify failed"):
            r = self.api._clone_error(t)
            self.assertEqual(r["kind"], "cert")
            self.assertIn("ADF_DESKTOP_CA_FILE", r["error"])
            self.assertIn("IT", r["error"])
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        g = self.api._guard(f"{self.fake.url}/g/p1.git", {"ok": False, "error": "SSL certificate problem: x"})
        self.assertEqual(g["kind"], "cert")
        self.assertFalse(self.api.gitlab_status()["invalid"])
        g = self.api._guard(f"{self.fake.url}/g/p1.git", {"ok": False, "reason": "other", "error": "x", "detail": "schannel: bad"})
        self.assertEqual((g["kind"], g["reason"]), ("cert", "other"))
        f = self.api._guard(f"{self.fake.url}/g/p1.git", gitops._push_error("remote: You are not allowed to push code to this project."))
        self.assertEqual((f["reason"], f["error"]), ("forbidden", gitops.NO_PUSH_MSG))
        self.assertNotIn(self.fake.url, gitlab._invalid)  # 沒有權限不是 token 失效
        o = self.api._guard("https://github.com/x/y.git", {"ok": False, "error": "SSL certificate problem: x"})
        self.assertNotIn("kind", o)

    def test_push_log_has_no_token(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")
        with mock.patch.object(gitops, "push", return_value={
                "ok": False, "reason": "other", "error": "boom glpat-good " + BASIC_GOOD}):
            self.api.git_push(proj)
        log = (config.app_dir() / "logs" / "git-push.log").read_text(encoding="utf-8")
        self.assertEqual(len(log.splitlines()), 1)
        self.assertIn(proj, log)
        self.assertIn("main", log)
        self.assertIn("fail", log)
        self.assertNotIn("glpat-good", log)
        self.assertNotIn(BASIC_GOOD, log)
        self.api.gitlab_disconnect()
        self.api.git_push(proj)
        self.assertEqual(len((config.app_dir() / "logs" / "git-push.log").read_text(encoding="utf-8").splitlines()), 2)

    def test_redact_obj_queries_keyring_once(self):
        obj = {"a": ["glpat-good x"] * 5, "b": {"c": BASIC_GOOD}, "d": 1}
        with mock.patch.object(gitlab, "get_token", wraps=gitlab.get_token) as g:
            r = self.api._redact_obj(obj)
        self.assertEqual(g.call_count, 1)
        self.assertEqual(r, {"a": ["*** x"] * 5, "b": {"c": "***"}, "d": 1})

    def test_status_and_disconnect_do_not_raise(self):
        with mock.patch.object(gitlab, "status", side_effect=RuntimeError("boom")):
            r = self.api.gitlab_status()
        self.assertEqual((r["error"], r["kind"]), ("boom", "error"))
        with mock.patch.object(gitlab, "disconnect", side_effect=gitlab.GitLabError("config", "壞了")):
            self.assertEqual(self.api.gitlab_disconnect(), {"error": "壞了", "kind": "config"})
        with mock.patch.object(gitlab, "disconnect", side_effect=OSError("x")):
            self.assertEqual(self.api.gitlab_disconnect()["kind"], "error")

    def test_set_url_change_deletes_old_token(self):
        self.assertEqual(gitlab.get_token(self.fake.url), "glpat-good")
        self.assertTrue(self.api.gitlab_set_url(self.fake.url + "/").get("ok"))
        self.assertEqual(gitlab.get_token(self.fake.url), "glpat-good", "位址沒變不刪")
        self.assertTrue(self.api.gitlab_set_url("https://g.example.com").get("ok"))
        self.assertIsNone(gitlab.get_token(self.fake.url))

    def test_prompt_rule_when_remote_is_gitlab_but_not_pushable(self):
        gl = self._clone_with_origin(f"{self.fake.url}/g/p1.git", "gl")
        gh = self._clone_with_origin("https://github.com/x/y.git", "gh")
        s = self.api._store.settings
        gitlab.mark_invalid(self.fake.url)
        c = self.api._context(gl, s, "claude")
        self.assertIn("推送不由你處理", c)
        self.assertNotIn("推送到 GitLab", c)
        self.assertIn("git commit 與 git push 只在", self.api._context(gh, s, "claude"))
        self.api.gitlab_disconnect()
        self.assertIn("推送不由你處理", self.api._context(gl, s, "claude"))

    def test_git_changes_detached_flag(self):
        gl = self._clone_with_origin(f"{self.fake.url}/g/p1.git", "gl")
        self.assertFalse(self.api.git_changes(gl)["detached"])
        subprocess.run(["git", "-C", gl, "checkout", "-q", "--detach"], check=True)
        r = self.api.git_changes(gl)
        self.assertTrue(r["detached"])
        self.assertTrue(r["gitlab"])


if __name__ == "__main__":
    unittest.main()
