"""核心功能測試。需要 node 與 git；SAMPLE 指向已安裝 ADF 的專案（預設 ../ADF-sample-）。

  .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SAMPLE = Path(os.environ.get("ADF_SAMPLE", ROOT.parent / "ADF-sample-"))

from adf_desktop import gitops, project as proj, prompts, responses  # noqa: E402
from adf_desktop.agents.acp import AcpAgent, parse_questions  # noqa: E402
from adf_desktop.agents.runner import AgentRunner, check_command  # noqa: E402

HAS_SAMPLE = (SAMPLE / ".adf/migration.json").exists()


class CommandGateTest(unittest.TestCase):
    def test_check_command(self):
        cases = {
            "git push origin main": "deny",
            "rm -rf modules": "deny",
            "node .claude/skills/adf-project-install/scripts/report.mjs .": "deny",  # 報表網頁只能由使用者開
            "node .claude/skills/adf-project-install/scripts/report.mjs . --json --no-git": "allow",
            "git log --oneline -5": "allow",
            "ls modules | head -3": "allow",
            "cat modules/a/manifest.yaml": "allow",
            "cat .adf/project.yaml": "allow",
            "cp x .adf/project.yaml": "deny",
            "echo hi > notes.md": "ask",
            "npm install": "ask",
            "find . -name '*.md' -delete": "ask",
            "git checkout -- .": "ask",
        }
        for cmd, want in cases.items():
            self.assertEqual(check_command(cmd)[0], want, cmd)

    def test_parse_questions(self):
        qs = parse_questions({"questions": [{"question": "選哪個？", "options": ["A", {"label": "B", "description": "b"}]}]})
        self.assertEqual(qs[0]["options"], [{"label": "A", "description": ""}, {"label": "B", "description": "b"}])
        self.assertEqual(parse_questions({"question": "單題", "choices": ["x"]})[0]["question"], "單題")
        self.assertEqual(parse_questions("x"), [])


@unittest.skipUnless(HAS_SAMPLE, "找不到 sample 專案")
class SampleProjectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = proj.detect(SAMPLE)
        cls.data = proj.raw_report(cls.info)

    def test_detect(self):
        self.assertEqual(self.info["state"], "installed")
        self.assertEqual(self.info["skills_dir"], ".claude/skills")
        self.assertEqual(self.info["module_root"], ".")
        self.assertIn("admin-auth", self.info["modules"])
        self.assertTrue(self.info["version"])

    def test_summary_and_issues(self):
        s = proj.summarize(self.data)
        self.assertEqual(s["totals"]["modules"], len(self.info["modules"]))
        for m in s["modules"]:
            self.assertIn(m["verdict"], proj.VERDICT_TEXT)
            self.assertTrue(m["stages"])
        items = proj.issues(self.data)
        self.assertTrue(items)
        self.assertEqual(len({i["key"] for i in items}), len(items), "事項 key 必須唯一（回應紀錄靠它對應）")
        levels = [i["level"] for i in items]
        self.assertEqual(levels, sorted(levels, key=lambda x: {"BLOCKED": 0, "ERROR": 1, "HUMAN": 2, "WARN": 3}[x]))

    def test_glossary_and_context(self):
        g = proj.glossary(self.info)
        self.assertGreater(len(g["terms"]), 20)
        self.assertIn("work", g["categories"])
        ctx = prompts.context(self.info, {"role": "pm", "user_name": "小明", "allow_write": False}, g, "acp")
        self.assertIn("專案經理", ctx)
        self.assertIn("HUMAN_REQUIRED", ctx)
        self.assertIn("SKILL.md", ctx)  # 非 Claude agent 要提示 Skill 位置
        self.assertIn("不允許修改", ctx)

    def test_export_report_does_not_touch_project(self):
        before = subprocess.run(["git", "status", "--porcelain"], cwd=SAMPLE, capture_output=True, text=True).stdout
        with tempfile.TemporaryDirectory() as d:
            out = proj.export_report(self.info, Path(d) / "r.html")
            self.assertGreater(out.stat().st_size, 10000)
        after = subprocess.run(["git", "status", "--porcelain"], cwd=SAMPLE, capture_output=True, text=True).stdout
        self.assertEqual(before, after)


@unittest.skipUnless(HAS_SAMPLE, "找不到 sample 專案")
class GitAndResponsesTest(unittest.TestCase):
    def test_clone_status_pull_and_responses(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(gitops.clone("not a url", d)["ok"])
            r = gitops.clone(str(SAMPLE), d, "copy")
            self.assertTrue(r["ok"], r)
            self.assertFalse(gitops.clone(str(SAMPLE), d, "copy")["ok"], "已存在的資料夾不能覆蓋")
            st = gitops.status(r["path"])
            self.assertTrue(st["git"])
            self.assertTrue(st["commits"])
            self.assertEqual(st["change_count"], 0)
            self.assertTrue(st["upstream"])
            self.assertTrue(gitops.pull(r["path"])["ok"])
            info = proj.detect(r["path"])
            self.assertEqual(info["state"], "installed")
            issue = proj.issues(proj.raw_report(info))[0]
            with self.assertRaises(ValueError):
                responses.add(r["path"], issue, "confirmed", "", "", "pm")
            responses.add(r["path"], issue, "need_dev", "請工程師補測試報告", "小明", "pm")
            responses.add(r["path"], issue, "confirmed", "", "小華", "sa")
            hist = responses.latest_by_issue(r["path"])[issue["key"]]
            self.assertEqual([h["author"] for h in hist], ["小明", "小華"])
            self.assertTrue(gitops.status(r["path"])["change_count"] >= 1)  # 回應檔出現在本機修改中，可提交分享


class AcpAgentTest(unittest.TestCase):
    def test_fake_agent_flow(self):
        events = []
        runner = AgentRunner(events.append)
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "log.json"
            os.environ["FAKE_ACP_LOG"] = str(log)
            agent = AcpAgent(d, [sys.executable, str(ROOT / "tests/fake_acp_agent.py")], None,
                             lambda s: "CONTEXT-MARK")
            runner.send(agent, "第一個問題", {"allow_write": False})
            end = time.time() + 20
            while time.time() < end and not any(e["type"] == "result" for e in events):
                time.sleep(0.05)
            asyncio.run_coroutine_threadsafe(agent.close(), runner.loop).result(10)
            got = json.loads(log.read_text("utf-8"))
        perms = next(x["permissions"] for x in got if "permissions" in x)
        self.assertEqual(perms, {"push": "r", "ls": "a", "edit": "r"})
        modes = [x["params"]["modeId"] for x in got if x.get("method") == "session/set_mode"]
        self.assertEqual(modes, ["plan"], "唯讀時切到 plan 模式")
        prompt = next(x for x in got if x.get("method") == "session/prompt")["params"]["prompt"][0]["text"]
        self.assertIn("CONTEXT-MARK", prompt)
        text = "".join(e["text"] for e in events if e["type"] == "delta")
        self.assertEqual(text, "你好，這是測試。")
        q = next(e for e in events if e["type"] == "question")
        self.assertTrue(q["followup"])
        self.assertEqual([o["label"] for o in q["questions"][0]["options"]], ["NEW", "CHANGE"])
        self.assertTrue(next(e for e in events if e["type"] == "result")["ok"])
        self.assertTrue(all(e["project"] == d for e in events))


if __name__ == "__main__":
    unittest.main()
