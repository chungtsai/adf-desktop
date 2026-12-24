"""ADF 版本查詢與一鍵更新（設計 12.1）。全部離線：假的 adf-framework repo（file://）與假的專案、假的 update 腳本。

  .venv/bin/python -m unittest tests.test_update -v
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from adf_desktop import gitops, project as proj, updater, versions  # noqa: E402
import fake_framework as ff  # noqa: E402

POSIX = os.name != "nt"


class HomeMixin:
    """每個測試用自己的 ADF_DESKTOP_HOME 與假 repo（ADF_FRAMEWORK_REPO）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="adf-upd-test-"))
        self.env = mock.patch.dict(os.environ, {"ADF_DESKTOP_HOME": str(self.tmp / "home")})
        self.env.start()
        self.repo = ff.make_repo(self.tmp / "framework")
        os.environ["ADF_FRAMEWORK_REPO"] = self.repo

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def project(self, name="proj", **kw) -> str:
        return ff.make_project(self.tmp / name, **kw)


class GitEnvTest(unittest.TestCase):
    def test_background_git_never_shows_gcm_ui(self):
        with mock.patch.object(gitops.subprocess, "run") as run:
            gitops._git(["ls-remote", "--tags", "https://example.invalid/x.git"])
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["GCM_INTERACTIVE"], "never")
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")


class PowerShellScriptTest(unittest.TestCase):
    """Windows PowerShell 5.1 讀取 update.ps1 與其輸出的編碼（不需要 bash）。"""

    def test_ps1_gets_utf8_bom(self):
        bom = b"\xef\xbb\xbf"
        src = "Write-Host '[ADF] 更新完成'".encode("utf-8")
        self.assertEqual(updater.with_bom("update.ps1", src), bom + src)
        self.assertEqual(updater.with_bom("update.PS1", bom + src), bom + src)  # 已有 BOM 不重複
        self.assertEqual(updater.with_bom("update.sh", src), src)  # bash 腳本不加

    def test_decode_line(self):
        # 官方腳本的 UTF-8 中文
        self.assertEqual(updater.decode_line("[ADF] 更新完成\r\n".encode("utf-8")), "[ADF] 更新完成")
        # Windows PowerShell 自己的錯誤訊息（主控台字碼頁）
        if os.name == "nt":
            raw = "語法錯誤".encode("oem")
            self.assertEqual(updater.decode_line(raw), raw.decode("oem"))
        # 去掉顏色與游標控制碼、轉圈動畫只留最後一段
        spin = b"\x1b[?25l\xe2\x94\x82  Cloning\x1b[1G\x1b[J\xe2\x94\x82  Cloning.\x1b[1G\x1b[J\xe2\x94\x82  Repository cloned\x1b[?25h\n"
        self.assertEqual(updater.decode_line(spin), "│  Repository cloned")


class VersionLogicTest(unittest.TestCase):
    TAGS = versions.sort_tags(ff.TAGS)

    def test_sort_and_filter(self):
        self.assertEqual(self.TAGS, ["v6.0.0-beta.1", "v5.10.0-beta.1", "v5.9.0", "v5.9.0-rc.1",
                                     "v5.9.0-beta.6", "v5.9.0-beta.4", "v5.8.0"])
        for bad in ("v5.9", "latest", "v5.9.0-alpha.1", "v5.9.0-beta.0", "5.9.0", "v5.9.0-beta.1x", "v5.9.0 "):
            self.assertIsNone(versions.parse(bad), bad)
        self.assertGreater(versions.parse("v5.10.0"), versions.parse("v5.9.9"))  # 數字比較，不是字串

    def c(self, current, tags=None, pre=False):
        return versions.choose(current, versions.sort_tags(tags if tags is not None else self.TAGS), pre)

    def test_cases(self):
        r = self.c("v5.8.0")
        self.assertEqual((r["status"], r["target"]), ("newer", "v5.9.0"))
        self.assertEqual(self.c("v5.9.0")["status"], "latest")
        # 測試版：同版號的較新測試版與正式版列入比較；正式版已發布 → 改用正式版
        r = self.c("v5.9.0-beta.4")
        self.assertEqual((r["status"], r["target"]), ("to_final", "v5.9.0"))
        r = self.c("v5.9.0-beta.4", ["v5.8.0", "v5.9.0-beta.4", "v5.9.0-beta.6", "v5.9.0-rc.1", "v5.10.0-beta.1"])
        self.assertEqual((r["status"], r["target"]), ("newer", "v5.9.0-rc.1"))  # 不同版號的測試版不列入
        # 絕不降版：測試版比最新正式版新
        r = self.c("v5.9.0-beta.6", ["v5.8.0", "v5.9.0-beta.4", "v5.9.0-beta.6"])
        self.assertEqual((r["status"], r["target"], r["latest_final"]), ("pre_ahead", None, "v5.8.0"))
        self.assertEqual(self.c("v5.9.0-beta.6", ["v5.9.0-beta.1"])["status"], "pre_ahead")
        r = self.c("v6.1.0", ["v5.8.0", "v6.0.0"])
        self.assertEqual((r["status"], r["target"]), ("ahead", None))
        # 顯示測試版
        r = self.c("v5.9.0", pre=True)
        self.assertEqual((r["status"], r["target"]), ("newer", "v6.0.0-beta.1"))
        self.assertEqual(self.c("v5.9.0-beta.6", pre=True)["target"], "v6.0.0-beta.1")
        self.assertEqual(self.c("abc")["status"], "unknown")
        self.assertEqual(self.c(None)["status"], "unknown")
        self.assertEqual(self.c("v5.9.0", [])["status"], "no_tags")
        self.assertEqual(self.c("v5.9.0-beta.1", [])["status"], "no_tags")

    def test_compatible_and_urls(self):
        self.assertTrue(versions.compatible({"version": "5.9.0", "compatible_tool_versions": ["5.8.0"]}, "5.8.0"))
        self.assertFalse(versions.compatible({"version": "5.9.0", "compatible_tool_versions": ["5.8.0"]}, "5.7.0"))
        self.assertTrue(versions.compatible({"version": "5.9.0"}, "5.9.0"))  # 沒有清單時只接受同版
        self.assertFalse(versions.compatible({"version": "5.9.0", "compatible_tool_versions": ["5.9.0"]}, ""))
        gh = "https://github.com/chungtsai/adf-framework"
        self.assertEqual(versions.raw_url(gh + ".git", "v5.9.0", versions.RESOURCES),
                         "https://raw.githubusercontent.com/chungtsai/adf-framework/v5.9.0/" + versions.RESOURCES)
        self.assertEqual(versions.file_url(gh, "v5.9.0", "docs/releases/5.9.md"), gh + "/blob/v5.9.0/docs/releases/5.9.md")
        self.assertIsNone(versions.raw_url("https://git.example.com/adf.git", "v5.9.0", "x"))
        self.assertIsNone(versions.raw_url("file:///tmp/x", "v5.9.0", "x"))
        with self.assertRaises(ValueError):
            versions.fetch_files(gh, "main", ["scripts/update.sh"])  # 只接受版本 tag

    def test_tool_version(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(versions.tool_version(d), "")
            (Path(d) / ".adf").mkdir()
            (Path(d) / ".adf/project.yaml").write_text("tool_version: 5.8.0\n", "utf-8")  # 不是 JSON：與 update.sh 一樣視為未知
            self.assertEqual(versions.tool_version(d), "")
            (Path(d) / ".adf/project.yaml").write_text('{"tool_version": "5.8.0"}', "utf-8")
            self.assertEqual(versions.tool_version(d), "5.8.0")


class RemoteAndCacheTest(HomeMixin, unittest.TestCase):
    def cache(self) -> dict:
        return json.loads((self.tmp / "home/cache/versions.json").read_text("utf-8"))

    def test_ls_remote_and_cache(self):
        r = versions.remote_tags()
        self.assertEqual(r["tags"], VersionLogicTest.TAGS)
        self.assertFalse(r["offline"])
        self.assertIn(self.repo, self.cache()["repos"])
        with mock.patch.object(versions, "ls_remote", side_effect=AssertionError("6 小時內不應重查")):
            self.assertEqual(versions.remote_tags()["tags"], r["tags"])
        # 強制重查但連不上：沿用快取並註明時間
        shutil.move(str(self.tmp / "framework"), str(self.tmp / "gone"))
        r2 = versions.remote_tags(refresh=True)
        self.assertTrue(r2["offline"])
        self.assertEqual((r2["tags"], r2["checked_at"]), (r["tags"], r["checked_at"]))
        self.assertTrue(r2["error"])
        # 快取過期且連不上：仍沿用
        c = self.cache()
        c["repos"][self.repo]["checked_at"] = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
        (self.tmp / "home/cache/versions.json").write_text(json.dumps(c), "utf-8")
        self.assertTrue(versions.remote_tags()["offline"])
        # 不同的來源位址分開快取；沒有快取又連不上
        r3 = versions.remote_tags(repo=(self.tmp / "nothing").as_uri())
        self.assertEqual((r3["tags"], r3["offline"]), ([], True))

    def test_stale_cache_refreshes(self):
        versions.remote_tags()
        c = self.cache()
        c["repos"][self.repo]["checked_at"] = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
        c["repos"][self.repo]["tags"] = ["v1.0.0"]
        (self.tmp / "home/cache/versions.json").write_text(json.dumps(c), "utf-8")
        self.assertEqual(versions.remote_tags()["tags"][0], "v6.0.0-beta.1")

    def test_target_resources_from_tag(self):
        rs = versions.target_resources("v5.8.0")
        self.assertEqual(rs, {"version": "5.8.0", "compatible_tool_versions": ["5.7.0", "5.8.0"], "notes": True})
        self.assertFalse(versions.target_resources("v5.9.0-rc.1")["notes"])  # 沒有 docs/releases/5.9.md
        shutil.move(str(self.tmp / "framework"), str(self.tmp / "gone"))
        self.assertEqual(versions.target_resources("v5.8.0"), rs)  # tag 內容不變：快取不過期
        self.assertIsNone(versions.target_resources("v5.9.0"))      # 沒有快取又連不上

    def test_check_project(self):
        info = proj.detect(self.project(ref="v5.9.0-beta.4"))
        v = versions.check(info)
        self.assertEqual((v["status"], v["target"], v["button"], v["compat"]),
                         ("to_final", "v5.9.0", "改用正式版 v5.9.0", True))
        self.assertEqual((v["other"], v["notes"]), ("v5.9.0", True))
        self.assertIsNone(v["notes_url"])  # 測試用的 file:// 來源沒有網頁連結
        # 新版不接受專案格式：不給按鈕，請工程師依 SOP
        info = proj.detect(self.project("old", ref="v5.8.0", tool_version="5.7.0"))
        v = versions.check(info)
        self.assertEqual((v["status"], v["target"], v["button"]), ("needs_sop", "v5.9.0", None))
        self.assertIn("5.7.0", v["message"])
        # 顯示測試版：v6.0.0-beta.1 只接受 6.0.0
        info = proj.detect(self.project("cur", ref="v5.9.0", tool_version="5.9.0"))
        self.assertEqual(versions.check(info)["status"], "latest")
        v = versions.check(info, show_pre=True)
        self.assertEqual((v["status"], v["target"], v["button"]), ("needs_sop", "v6.0.0-beta.1", None))
        # 測試版比最新正式版新：不給按鈕
        info = proj.detect(self.project("pre", ref="v5.10.0-beta.1", tool_version="5.9.0"))
        v = versions.check(info)
        self.assertEqual((v["status"], v["button"], v["other"], v["notes"]), ("pre_ahead", None, "v5.9.0", True))
        self.assertIn("v5.9.0", v["message"])
        # 未安裝
        (self.tmp / "empty").mkdir()
        self.assertEqual(versions.check(proj.detect(self.tmp / "empty"))["status"], "not_installed")

    def test_raw_failure_falls_back_to_git(self):
        """GitHub raw 讀不到（例如 SSL 根憑證缺少）時改用 git 讀同一個 tag。"""
        import urllib.error
        with mock.patch.object(versions, "raw_url", return_value="https://raw.invalid/x"), \
                mock.patch.object(versions.urllib.request, "urlopen", side_effect=urllib.error.URLError("CERTIFICATE_VERIFY_FAILED")):
            data = versions.fetch_files(self.repo, "v5.8.0", ["scripts/update.sh", versions.RESOURCES])
        self.assertIn(b"FAKE-UPDATE v5.8.0", data["scripts/update.sh"])
        self.assertIn(b'"5.7.0"', data[versions.RESOURCES])

    def test_github_notes_url(self):
        """來源是 GitHub 且該版有版本說明時才給連結。"""
        os.environ.pop("ADF_FRAMEWORK_REPO")
        info = proj.detect(self.project(ref="v5.8.0"))
        tags = {"tags": ["v5.9.0", "v5.8.0"], "checked_at": "2026-12-09T00:00:00+00:00", "offline": False, "error": None}
        rs = {"version": "5.9.0", "compatible_tool_versions": ["5.8.0"], "notes": True}
        with mock.patch.object(versions, "remote_tags", return_value=tags), \
                mock.patch.object(versions, "target_resources", return_value=rs):
            v = versions.check(info)
            self.assertEqual(v["notes_url"], "https://github.com/chungtsai/adf-framework/blob/v5.9.0/docs/releases/5.9.md")
            self.assertEqual(v["repo"], versions.DEFAULT_REPO)
            with mock.patch.object(versions, "target_resources", return_value={**rs, "notes": False}):
                self.assertIsNone(versions.check(info)["notes_url"])

    def test_offline_without_resources_still_offers(self):
        info = proj.detect(self.project(ref="v5.8.0"))
        versions.remote_tags()
        shutil.move(str(self.tmp / "framework"), str(self.tmp / "gone"))
        v = versions.check(info)
        self.assertEqual((v["target"], v["compat"]), ("v5.9.0", None))
        self.assertEqual(v["button"], "更新到 v5.9.0")
        self.assertIn("無法確認相容性", v["message"])


@unittest.skipUnless(POSIX, "假的更新腳本是 bash")
class UpdaterTest(HomeMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from adf_desktop.app import Api
        from adf_desktop.config import Store
        self.api = Api(Store())
        self.api.save_settings({"role": "dev"})  # 只有工程師可以執行更新

    def end_event(self, job, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            ev = next((e for e in self.api._events if e.get("job") == job and e.get("phase") == "end"), None)
            if ev:
                return ev
            time.sleep(0.05)
        self.fail("沒有收到 end 事件")

    def codes(self, path, busy=False):
        return [r["code"] for r in updater.precheck(proj.detect(path), "v5.9.0", busy)]

    def test_precheck_reasons(self):
        p = self.project()
        self.assertEqual(self.codes(p), [])
        self.assertEqual(self.codes(p, busy=True), ["busy"])
        Path(p, "skills-lock.json").write_text(Path(p, "skills-lock.json").read_text() + "\n", "utf-8")
        self.assertEqual(self.codes(p), ["dirty"])
        ff.git(["checkout", "--", "skills-lock.json"], Path(p))
        Path(p, ".adf/new.json").write_text("{}", "utf-8")  # 未追蹤也算
        r = updater.precheck(proj.detect(p), "v5.9.0", False)
        self.assertEqual([x["code"] for x in r], ["dirty"])
        self.assertIn(".adf/new.json", r[0]["detail"])
        os.unlink(Path(p, ".adf/new.json"))
        Path(p, "notes.md").write_text("x", "utf-8")  # 範圍外的修改不影響
        self.assertEqual(self.codes(p), [])
        # VERIFY 失敗（已提交，git 乾淨）
        Path(p, "verify-fail.txt").write_text("x", "utf-8")
        ff.git(["add", "-A"], Path(p))
        ff.git(["commit", "-q", "-m", "x"], Path(p))
        r = updater.precheck(proj.detect(p), "v5.9.0", True)
        self.assertEqual([x["code"] for x in r], ["busy", "verify"])
        self.assertIn("differs", r[1]["detail"])
        # 不是 git 專案：無法檢查未提交修改，不擋
        self.assertEqual(self.codes(self.project("nogit", git_init=False)), [])
        self.assertEqual([x["code"] for x in updater.precheck(proj.detect(p), "../x", False)], ["bad_tag"])
        (self.tmp / "empty").mkdir()
        self.assertEqual([x["code"] for x in updater.precheck(proj.detect(self.tmp / "empty"), "v5.9.0", False)],
                         ["not_installed"])

    def test_download_uses_target_tag(self):
        f = updater.download_script("v5.9.0")
        self.assertEqual(f, self.tmp / "home/cache/v5.9.0/update.sh")
        self.assertIn("FAKE-UPDATE v5.9.0", f.read_text("utf-8"))
        self.assertNotIn("FROM-MAIN", f.read_text("utf-8"))
        for bad in ("main", "../../x", "v5.9.0;rm"):
            with self.assertRaises(ValueError):
                updater.download_script(bad)

    def test_update_success_via_api(self):
        p = self.project()
        api = self.api

        class Dummy:  # 專案的 AI 連線：更新成功後要被關閉
            project = p
            closed = False

            async def close(self):
                Dummy.closed = True
        api._agents[(p, "mock", "")] = Dummy()
        api._glossary[p] = {"x": 1}
        v = api.adf_version(p)
        self.assertEqual(v["button"], "改用正式版 v5.9.0")
        self.assertTrue(api.adf_update_check(p, "v5.9.0")["ok"])
        # 不接受畫面沒有提供的版本（降版、任意 tag）
        for tag in ("v5.8.0", "v5.9.0-beta.6", "v6.0.0-beta.1"):
            r = api.adf_update(p, tag)
            self.assertEqual([x["code"] for x in r["reasons"]], ["not_offered"], tag)
        r = api.adf_update(p, "v5.9.0")
        self.assertTrue(r["ok"], r)
        self.assertEqual(api.adf_update(p, "v5.9.0")["reasons"][0]["code"], "updating")  # 同一專案不能重複
        self.assertIn("正在安裝或更新", api.send(p, "hi")["error"])                         # 更新期間停用送出
        end = self.end_event(r["job"])
        self.assertTrue(end["ok"], end)
        self.assertEqual((end["outcome"], end["code"]), ("ok", 0))
        self.assertEqual(end["commit_message"], "chore: 更新 ADF 至 v5.9.0")
        self.assertEqual(end["changes"], 1)
        self.assertEqual(end["info"]["ref"], "v5.9.0")
        evs = [e for e in api._events if e.get("job") == r["job"]]
        self.assertEqual([evs[0]["phase"], evs[-1]["phase"]], ["start", "end"])
        lines = [e["text"] for e in evs if e["phase"] == "line"]
        self.assertTrue(any("FAKE-UPDATE v5.9.0 args=v5.9.0" in x for x in lines), lines)
        self.assertIn("[ADF] 錯誤輸出測試", lines)  # stderr 也串流
        log = Path(end["log"])
        self.assertTrue(log.is_relative_to(self.tmp / "home/logs"))
        text = log.read_text("utf-8")
        self.assertIn("FAKE-UPDATE v5.9.0", text)
        self.assertIn("結束碼：0", text)
        self.assertEqual(json.loads(Path(p, "skills-lock.json").read_text())["skills"]["adf-ask"]["ref"], "v5.9.0")
        self.assertEqual(api._updating, {})
        self.assertNotIn(p, api._glossary)
        self.assertFalse([k for k in api._agents if k[0] == p])
        time.sleep(0.2)
        self.assertTrue(Dummy.closed)
        self.assertEqual(api.adf_version(p)["status"], "latest")

    def test_update_failure_keeps_log(self):
        repo = ff.make_repo(self.tmp / "fw2", {"v5.9.0-beta.4": (["5.8.0"], ff.OK_SH), "v5.9.0": (["5.8.0"], ff.FAIL_SH)})
        os.environ["ADF_FRAMEWORK_REPO"] = repo
        p = self.project()
        before = Path(p, "skills-lock.json").read_bytes()
        r = self.api.adf_update(p, "v5.9.0")
        self.assertTrue(r["ok"], r)
        end = self.end_event(r["job"])
        self.assertEqual((end["ok"], end["code"], end["outcome"]), (False, 1, "restored"))
        self.assertNotIn("commit_message", end)
        self.assertIn("npx skills add 失敗", Path(end["log"]).read_text("utf-8"))
        self.assertEqual(Path(p, "skills-lock.json").read_bytes(), before)
        self.assertEqual(self.api._updating, {})
        self.assertEqual(updater.outcome(1, ["[ADF] 自動還原未完成；更新前備份保留在：/x"]), "restore_failed")
        self.assertEqual(updater.outcome(1, ["[ADF] 停止：找不到 npx"]), "failed")

    def test_only_engineer_can_update(self):
        p = self.project()
        for role in ("pm", "sa", "qa", "other"):
            self.api.save_settings({"role": role})
            v = self.api.adf_version(p)
            self.assertEqual((v["button"], v["can_run"]), ("改用正式版 v5.9.0", False), role)  # 版本資訊照常顯示
            self.assertIn("工程師", v["run_note"])
            for fn in (self.api.adf_update_check, self.api.adf_update):
                r = fn(p, "v5.9.0")
                self.assertEqual((r["ok"], [x["code"] for x in r["reasons"]]), (False, ["role"]), role)
        self.assertEqual(self.api._updating, {})
        self.assertFalse([e for e in self.api._events if e.get("type") == "job"])
        self.assertEqual(json.loads(Path(p, "skills-lock.json").read_text())["skills"]["adf-ask"]["ref"], "v5.9.0-beta.4")
        self.api.save_settings({"role": "dev"})
        v = self.api.adf_version(p)
        self.assertTrue(v["can_run"])
        self.assertNotIn("run_note", v)
        self.assertTrue(self.api.adf_update_check(p, "v5.9.0")["ok"])

    def test_precheck_blocks_api(self):
        p = self.project()
        self.api._runner.busy[p] = True
        r = self.api.adf_update(p, "v5.9.0")
        self.assertFalse(r["ok"])
        self.assertEqual([x["code"] for x in r["reasons"]], ["busy"])
        self.assertEqual(self.api._updating, {})
        self.assertFalse([e for e in self.api._events if e.get("type") == "job"])

    def test_download_failure_not_started(self):
        p = self.project()
        info = proj.detect(p)
        events = []
        r = updater.run(info, "v5.9.0", events.append, repo=(self.tmp / "nothing").as_uri())
        self.assertEqual((r["ok"], r["outcome"]), (False, "not_started"))
        self.assertTrue(Path(r["log"]).exists())
        self.assertEqual([e["phase"] for e in events][0], "start")

    def test_log_rotation(self):
        d = self.tmp / "home/logs"
        d.mkdir(parents=True)
        for i in range(updater.LOG_KEEP + 5):
            (d / f"adf-update-2026{i:04d}-x.log").write_text("x")
        updater.log_path("/x/proj", "v5.9.0")
        self.assertEqual(len(list(d.glob("adf-update-*.log"))), updater.LOG_KEEP - 1)

    def test_settings_show_prerelease(self):
        p = self.project(ref="v5.9.0", tool_version="5.9.0")
        self.assertEqual(self.api.adf_version(p)["status"], "latest")
        self.api.save_settings({"show_prerelease": True})
        self.assertEqual(self.api.adf_version(p)["target"], "v6.0.0-beta.1")


def _bash() -> str | None:
    """Windows 上 PATH 的 bash 可能是 WSL；優先用 Git for Windows 的 bash。"""
    git = shutil.which("git")
    if os.name == "nt" and git:
        b = Path(git).resolve().parents[1] / "bin/bash.exe"
        if b.exists():
            return str(b)
    return shutil.which("bash")


BASH = _bash()
TOOLS_OK = {"shutil": mock.patch.object(updater.shutil, "which", lambda exe: f"/usr/bin/{exe}"),
            "node": mock.patch.object(updater, "node_major", lambda: 20)}


class InstallTest(HomeMixin, unittest.TestCase):
    """安裝 ADF（設計 13.11.4）：未安裝專案由工程師一鍵安裝。"""

    def setUp(self):
        super().setUp()
        from adf_desktop.app import Api
        from adf_desktop.config import Store
        self.api = Api(Store())
        self.api.save_settings({"role": "dev"})
        # 測試資料夾不應被上層（例如使用者家目錄）的 git 工作區吃進去
        env = mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.tmp.parent)})
        env.start()
        self.addCleanup(env.stop)
        for m in TOOLS_OK.values():  # 不依賴本機有沒有 node／npx／bash
            m.start()
            self.addCleanup(m.stop)

    def empty(self, name="empty", git_init=True) -> str:
        p = self.tmp / name
        p.mkdir()
        if git_init:
            ff.git(["init", "-q", "-b", "main"], p)
            (p / "README.md").write_text("x", "utf-8")
            ff.git(["add", "-A"], p)
            ff.git(["commit", "-q", "-m", "init"], p)
        return str(p.resolve())

    def codes(self, path, tag="v5.9.0", busy=False):
        return [r["code"] for r in updater.precheck_install(proj.detect(path), tag, busy)]

    def end_event(self, job, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            ev = next((e for e in self.api._events if e.get("job") == job and e.get("phase") == "end"), None)
            if ev:
                return ev
            time.sleep(0.05)
        self.fail("沒有收到 end 事件")

    def test_detect_partial(self):
        p = self.empty("a", git_init=False)
        self.assertEqual(proj.detect(p)["state"], "not_installed")
        d = Path(self.tmp / "b")
        (d / ".claude/skills/adf-ask").mkdir(parents=True)
        (d / ".claude/skills/adf-ask/SKILL.md").write_text("x", "utf-8")
        self.assertEqual(proj.detect(d)["state"], "partial")
        d = Path(self.tmp / "c")
        (d / ".agents/skills/other").mkdir(parents=True)  # 不是 adf- 開頭
        self.assertEqual(proj.detect(d)["state"], "not_installed")
        d = Path(self.tmp / "e")
        d.mkdir()
        (d / "skills-lock.json").write_text(json.dumps({"skills": {"adf-ask": {"ref": "v5.9.0"}}}), "utf-8")
        self.assertEqual(proj.detect(d)["state"], "partial")
        (d / "skills-lock.json").write_text(json.dumps({"skills": {"other": {}}}), "utf-8")
        self.assertEqual(proj.detect(d)["state"], "not_installed")
        (d / "skills-lock.json").write_text("not json", "utf-8")
        self.assertEqual(proj.detect(d)["state"], "not_installed")
        # installed／legacy 判斷不變
        self.assertEqual(proj.detect(self.project())["state"], "installed")
        d = Path(self.tmp / "f")
        (d / ".adf").mkdir(parents=True)
        self.assertEqual(proj.detect(d)["state"], "legacy")

    def test_version_offers_install_target(self):
        p = self.empty()
        v = versions.check(proj.detect(p))
        self.assertEqual((v["status"], v["install_target"], v["button"]), ("not_installed", "v5.9.0", None))
        self.assertFalse(v["offline"])
        self.assertTrue(v["checked_at"])
        v = versions.check(proj.detect(p), show_pre=True)
        self.assertEqual((v["install_target"], v["button"]), ("v6.0.0-beta.1", None))
        # 已安裝的專案沒有 install_target
        self.assertNotIn("install_target", versions.check(proj.detect(self.project())))
        # 離線且沒有快取：沒有安裝目標
        shutil.move(str(self.tmp / "framework"), str(self.tmp / "gone"))
        os.unlink(self.tmp / "home/cache/versions.json")
        v = versions.check(proj.detect(p), refresh=True)
        self.assertEqual((v["install_target"], v["offline"]), (None, True))
        # Api：工程師可安裝
        self.assertFalse(self.api.adf_version(p)["can_install"])  # 沒有安裝目標

    def test_api_version_can_install(self):
        p = self.empty()
        v = self.api.adf_version(p)
        self.assertEqual((v["install_target"], v["can_install"]), ("v5.9.0", True))
        self.api.save_settings({"role": "pm"})
        self.assertFalse(self.api.adf_version(p)["can_install"])

    def test_install_role(self):
        p = self.empty()
        for role in ("pm", "sa", "qa", "other"):
            self.api.save_settings({"role": role})
            for fn in (self.api.adf_install_check, self.api.adf_install):
                r = fn(p, "v5.9.0")
                self.assertEqual((r["ok"], r["reasons"][0]["code"]), (False, "role"), role)
        self.assertEqual(self.api._updating, {})
        self.assertFalse([e for e in self.api._events if e.get("type") == "job"])
        self.assertEqual(proj.detect(p)["state"], "not_installed")
        self.assertFalse(Path(p, ".claude").exists())

    def test_install_precheck(self):
        p = self.empty()
        self.assertEqual(self.codes(p), [])
        self.assertEqual(self.codes(p, busy=True), ["busy"])
        self.assertEqual(self.codes(p, tag="../x"), ["bad_tag"])
        # 有未提交檔案（含未追蹤）
        Path(p, "notes.md").write_text("x", "utf-8")
        r = updater.precheck_install(proj.detect(p), "v5.9.0", False)
        self.assertEqual([x["code"] for x in r], ["dirty"])
        self.assertIn("notes.md", r[0]["detail"])
        # 不是 git repo
        self.assertEqual(self.codes(self.empty("nogit", git_init=False)), ["not_git"])
        # 其他狀態
        texts = {}
        for name, state, setup in (("inst", "installed", lambda: self.project("inst")),
                                   ("part", "partial", None), ("leg", "legacy", None)):
            q = setup() if setup else str(self.tmp / name)
            if state == "partial":
                Path(q, ".claude/skills/adf-ask").mkdir(parents=True)
                Path(q, ".claude/skills/adf-ask/SKILL.md").write_text("x", "utf-8")
            if state == "legacy":
                Path(q, ".adf").mkdir(parents=True)
            r = updater.precheck_install(proj.detect(q), "v5.9.0", False)
            self.assertEqual([x["code"] for x in r], ["state"], state)
            texts[state] = r[0]["text"]
        self.assertIn("更新", texts["installed"])
        self.assertIn("還原", texts["partial"])
        self.assertIn("SOP", texts["legacy"])
        # 缺工具
        with mock.patch.object(updater.shutil, "which", lambda exe: None if exe in ("npx", "git") else "/x"):
            r = updater.precheck_install(proj.detect(self.empty("clean")), "v5.9.0", False)
            self.assertEqual([x["code"] for x in r][:2], ["missing_tool", "missing_tool"])
        with mock.patch.object(updater, "node_major", lambda: 16):
            r = updater.precheck_install(proj.detect(self.empty("clean2")), "v5.9.0", False)
            self.assertEqual([x["code"] for x in r], ["missing_tool"])
            self.assertIn("18", r[0]["text"])
        # 經 Api 也要看到狀態原因（不是 not_offered），且沒有事件、沒有寫入
        for q, word in ((self.project("api_inst"), "更新"), (str(self.tmp / "part"), "還原"), (str(self.tmp / "leg"), "SOP")):
            for fn in (self.api.adf_install_check, self.api.adf_install):
                r = fn(q, "v5.9.0")
                self.assertEqual((r["ok"], [x["code"] for x in r["reasons"]]), (False, ["state"]), q)
                self.assertIn(word, r["reasons"][0]["text"])
        self.assertFalse([e for e in self.api._events if e.get("type") == "job"])
        self.assertEqual(self.api._updating, {})
        # tag 必須是畫面提供的
        clean = self.empty("clean3")
        for tag in ("v5.8.0", "v6.0.0-beta.1", "v5.9.0-rc.1"):
            r = self.api.adf_install_check(clean, tag)
            self.assertEqual((r["ok"], r["reasons"][0]["code"]), (False, "not_offered"), tag)
            self.assertEqual(self.api.adf_install(clean, tag)["reasons"][0]["code"], "not_offered")
        r = self.api.adf_install_check(clean, "v5.9.0")
        self.assertEqual((r["ok"], r["commit_message"]), (True, "chore: 安裝 ADF v5.9.0"))
        self.assertEqual(self.api._updating, {})

    def test_install_cmd(self):
        script = str(self.tmp / "install.sh")
        with mock.patch.object(updater.os, "name", "posix"):
            self.assertEqual(updater.runner_cmd(script, "/p", "v5.9.0", mode="install"),
                             ["bash", script, "--project", "/p", "--version", "v5.9.0", "--agent", "claude-code",
                              "--copy", "--yes"])
            self.assertEqual(updater.runner_cmd(script, "/p", "v5.9.0"),
                             ["bash", script, "--project", "/p", "--version", "v5.9.0", "--yes"])
            self.assertEqual(updater.script_rel("install"), "scripts/install.sh")
        with mock.patch.object(updater.os, "name", "nt"):
            self.assertEqual(updater.runner_cmd(script, "C:/p", "v5.9.0", mode="install"),
                             ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
                              "-Project", "C:/p", "-Version", "v5.9.0", "-Agent", "claude-code", "-Copy", "-Yes"])
            self.assertEqual(updater.script_rel("install"), "scripts/install.ps1")
        self.assertEqual(updater.install_commit_message("v5.9.0"), "chore: 安裝 ADF v5.9.0")

    def run_cmd_posix(self):
        """測試機是 Windows 時，假腳本仍用 bash 執行（只換腳本與指令，下載、串流、記錄與結果判斷照常）。"""
        def cmd(script, project, tag, mode="update"):
            return [BASH, str(script).replace("\\", "/"), "--project", project.replace("\\", "/"),
                    "--version", tag, "--agent", "claude-code", "--copy", "--yes"]
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(updater, "runner_cmd", cmd))
        stack.enter_context(mock.patch.object(updater, "script_rel", lambda mode="update": updater.SCRIPTS_INSTALL["posix"]))
        return stack

    @unittest.skipUnless(BASH, "假的安裝腳本是 bash")
    def test_install_run_success(self):
        p = self.empty()
        events = []
        with self.run_cmd_posix():
            r = updater.run(proj.detect(p), "v5.9.0", events.append, mode="install")
        self.assertEqual((r["ok"], r["outcome"], r["code"]), (True, "ok", 0))
        self.assertEqual(Path(r["log"]).name[:12], "adf-install-")
        self.assertTrue(Path(r["log"]).is_relative_to(self.tmp / "home/logs"))
        self.assertIn("FAKE-INSTALL v5.9.0 args=v5.9.0 agent=claude-code copy=1", "\n".join(r["lines"]))
        self.assertNotIn("FROM-MAIN", "\n".join(r["lines"]))
        self.assertEqual({e["kind"] for e in events}, {"adf_install"})
        self.assertEqual(proj.detect(p)["state"], "installed")
        self.assertTrue(Path(self.tmp / "home/cache/v5.9.0/install.sh").exists())
        self.assertIn("ADF Desktop 安裝記錄", Path(r["log"]).read_text("utf-8"))

    @unittest.skipUnless(BASH, "假的安裝腳本是 bash")
    def test_install_run_partial(self):
        p = self.empty()
        with self.run_cmd_posix(), mock.patch.dict(os.environ, {"FAKE_INSTALL": "partial"}):
            r = updater.run(proj.detect(p), "v5.9.0", lambda e: None, mode="install")
        self.assertEqual((r["ok"], r["outcome"], r["code"]), (False, "partial", 1))
        self.assertEqual(proj.detect(p)["state"], "partial")
        # 下載失敗：沒有開始
        r = updater.run(proj.detect(self.empty("n")), "v5.9.0", lambda e: None,
                        repo=(self.tmp / "nothing").as_uri(), mode="install")
        self.assertEqual(r["outcome"], "not_started")

    def test_install_outcome_classification(self):
        # 結束碼非 0、仍是 not_installed 且 git 乾淨：refused（確定沒留下東西）
        p = self.empty()
        self.assertEqual(updater.install_outcome(1, p), "refused")
        # 結束碼 0 但沒有裝好：不算成功
        self.assertEqual(updater.install_outcome(0, p), "partial")
        # 只留下 .adf/：偵測為 legacy，仍要當作留下檔案
        q = self.empty("legacy")
        Path(q, ".adf").mkdir()
        Path(q, ".adf", "x.json").write_text("{}", "utf-8")
        self.assertEqual(proj.detect(q)["state"], "legacy")
        self.assertEqual(updater.install_outcome(1, q), "partial")
        # 仍是 not_installed 但工作區不乾淨（腳本寫了別的檔案）：partial
        d = self.empty("dirty")
        Path(d, "stray.txt").write_text("x", "utf-8")
        self.assertEqual(proj.detect(d)["state"], "not_installed")
        self.assertEqual(updater.install_outcome(1, d), "partial")
        # 檔案寫完才失敗（重新偵測為 installed）：partial，結束碼 0 才是 ok
        i = self.empty("done")
        Path(i, ".claude/skills/adf-project-install/scripts").mkdir(parents=True)
        Path(i, ".claude/skills/adf-project-install/scripts/project.mjs").write_text("x", "utf-8")
        Path(i, ".adf").mkdir()
        Path(i, ".adf/migration.json").write_text("{}", "utf-8")
        self.assertEqual(proj.detect(i)["state"], "installed")
        self.assertEqual(updater.install_outcome(1, i), "partial")
        self.assertEqual(updater.install_outcome(0, i), "ok")

    def test_install_exit0_not_installed_is_not_ok(self):
        p = self.empty()
        fake = {"state": "not_installed", "path": p}
        with mock.patch.object(updater.proj, "detect", lambda path: fake), \
                mock.patch.object(updater.subprocess, "Popen") as po:
            po.return_value.__enter__.return_value.stdout = iter([b"done\n"])
            po.return_value.__enter__.return_value.wait.return_value = 0
            with mock.patch.object(updater, "download_script", return_value=Path(p) / "i.sh"):
                r = updater.run(fake, "v5.9.0", lambda e: None, mode="install")
        self.assertEqual((r["ok"], r["outcome"], r["code"]), (False, "partial", 0))

    @unittest.skipUnless(BASH, "假的安裝腳本是 bash")
    def test_install_via_api(self):
        p = self.empty()
        self.api._glossary[p] = {"x": 1}
        with self.run_cmd_posix():
            self.api._updating[p] = "x"
            self.assertEqual(self.api.adf_install(p, "v5.9.0")["reasons"][0]["code"], "updating")
            self.assertEqual(self.api.adf_install_check(p, "v5.9.0")["reasons"][0]["code"], "updating")
            self.api._updating.pop(p)
            r = self.api.adf_install(p, "v5.9.0")
            self.assertTrue(r["ok"], r)
            end = self.end_event(r["job"])
        self.assertEqual((end["kind"], end["outcome"], end["state"]), ("adf_install", "ok", "installed"))
        self.assertEqual(end["commit_message"], "chore: 安裝 ADF v5.9.0")
        self.assertEqual(end["info"]["state"], "installed")
        self.assertEqual(self.api._updating, {})
        self.assertNotIn(p, self.api._glossary)


if __name__ == "__main__":
    unittest.main()
