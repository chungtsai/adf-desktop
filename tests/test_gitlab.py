"""GitLab 連線測試（假 GitLab + 記憶體鑰匙圈）。"""
from __future__ import annotations

import json
import os
import ssl
import sys
import tempfile
import unittest
import urllib.error
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import keyring  # noqa: E402
import keyring.backend  # noqa: E402
import keyring.errors  # noqa: E402

from adf_desktop import config, gitlab  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
