"""ADF 版本查詢與一鍵更新（設計 12.1）。全部離線：假的 adf-framework repo（file://）與假的專案、假的 update 腳本。

  .venv/bin/python -m unittest tests.test_update -v
"""
from __future__ import annotations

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

from adf_desktop import project as proj, updater, versions  # noqa: E402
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
        self.assertIn("正在更新", api.send(p, "hi")["error"])                         # 更新期間停用送出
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


if __name__ == "__main__":
    unittest.main()
