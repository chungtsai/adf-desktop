"""角色 → Skill 對照（設計 13.3）。

  .venv/bin/python -m unittest tests.test_roles
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adf_desktop import prompts, roles  # noqa: E402
from adf_desktop.agents.acp import AcpAgent  # noqa: E402
from adf_desktop.agents.runner import AgentRunner  # noqa: E402

FRAMEWORK = Path(os.environ.get("ADF_FRAMEWORK", ROOT.parent / "adf-framework")) / "skills/adf-project-install/references"


class TableTest(unittest.TestCase):
    def test_every_skill_is_assigned_once(self):
        d = roles.DATA
        known = set(d["adf_skills"])
        self.assertEqual(len(known), len(d["adf_skills"]), "adf_skills 有重複")
        used = set()
        for role, r in d["roles"].items():
            names = r["primary"] + r["available"]
            self.assertEqual(len(names), len(set(names)), f"{role} 重複分類")
            self.assertLessEqual(set(names), known, role)
            self.assertTrue(r["handoff"])
            used |= set(names)
        self.assertFalse(used & set(d["dev_only"]), "dev_only 不可同時分給角色")
        self.assertEqual(used | set(d["dev_only"]), known, "每一支 Skill 都要分配")

    @unittest.skipUnless((FRAMEWORK / "skills.json").exists(), "找不到 adf-framework")
    def test_matches_framework(self):
        """ADF 新增或移除 Skill 而對照沒有更新時失敗。"""
        self.assertEqual(sorted(roles.DATA["adf_skills"]), sorted(json.loads((FRAMEWORK / "skills.json").read_text("utf-8"))))

    def test_allowed(self):
        self.assertTrue(roles.allowed("pm", "adf-ask"))
        self.assertFalse(roles.allowed("pm", "/adf-develop"))
        self.assertFalse(roles.allowed("pm", "adf-development-complete"), "結案由工程師負責")
        self.assertTrue(roles.allowed("sa", "adf-develop"))
        self.assertFalse(roles.allowed("sa", "adf-brand-new"), "對照表沒有的視為工程師專用")
        self.assertTrue(roles.allowed("pm", "team-notes"), "專案自己的 Skill 不受影響")
        for role in ("dev", "qa", "other", None):
            self.assertTrue(roles.allowed(role, "adf-brand-new"))
        self.assertIn("由SA 或工程師負責", roles.deny_reason("pm", "adf-develop"))
        self.assertIn("由工程師負責", roles.deny_reason("sa", "adf-backend-development"))
        self.assertEqual(roles.unassigned(["adf-ask", "adf-brand-new", "x"]), ["adf-brand-new"])


class ApplyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for n in ("adf-ask", "adf-develop", "adf-brand-new", "team-notes", "bad name"):
            d = self.root / ".claude/skills" / n
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(f"---\nname: {n}\ndescription: d\n---\n", "utf-8")
        (self.root / ".claude/skills/empty").mkdir()

    def test_sdk_skills(self):
        self.assertEqual(roles.sdk_skills("pm", self.root), ["adf-ask", "team-notes"])
        self.assertEqual(roles.sdk_skills("sa", self.root), ["adf-ask", "adf-develop", "team-notes"])
        self.assertEqual(roles.sdk_skills("dev", self.root), "all")
        self.assertEqual(roles.sdk_skills("pm", self.root / "nope"), [])

    def test_claude_options_use_role(self):
        """改角色後下一則訊息就用新的名單（每次 run 重建 options）。"""
        import claude_agent_sdk
        from adf_desktop.agents.claude_sdk import ClaudeSdkAgent
        seen = []

        class Stop(Exception):
            pass

        def client(options):
            seen.append(options.skills)
            raise Stop
        agent = ClaudeSdkAgent(str(self.root), None, lambda s: "")
        runner = AgentRunner(lambda e: None)
        with mock.patch.object(claude_agent_sdk, "ClaudeSDKClient", client):
            for role in ("pm", "dev"):
                with self.assertRaises(Stop):
                    asyncio.run(agent.run(runner, "x", {"role": role}))
        self.assertEqual(seen, [["adf-ask", "team-notes"], "all"])

    def test_gate(self):
        runner = AgentRunner(lambda e: None)
        gate = lambda role, skill: asyncio.run(runner.gate("p", "Skill", {"skill": skill}, {"role": role}))  # noqa: E731
        ok, _, why = gate("pm", "adf-backend-development")
        self.assertFalse(ok)
        self.assertIn("交給工程師", why)
        self.assertTrue(gate("pm", "adf-ask")[0])
        self.assertTrue(gate("dev", "adf-backend-development")[0])

    def test_acp_gate(self):
        events = []
        agent = AcpAgent(str(self.root), ["x"], None, lambda s: "")
        agent.runner, agent.settings = AgentRunner(events.append), {"role": "pm"}
        self.assertFalse(asyncio.run(agent._decide({"kind": "read", "rawInput": {"skill": "adf-develop"}})))
        self.assertIn("由SA 或工程師負責", events[-1]["text"])
        self.assertTrue(asyncio.run(agent._decide({"kind": "read", "rawInput": {"path": "a.md"}})))

    def test_prompt(self):
        ctx = lambda role: prompts.context({"modules": []}, {"role": role}, {}, "claude_sdk")  # noqa: E731
        self.assertIn("## 你的分工（角色模式）", ctx("pm"))
        self.assertIn("結案交給工程師", ctx("pm"))
        self.assertLess(ctx("pm").index("## 你的分工"), ctx("pm").index("## 不可以做的事"))
        self.assertNotIn("你的分工", ctx("dev"))
        self.assertIn("不再適用", prompts.role_section({"role": "dev"}, standalone=True), "對話中改成工程師要解除限制")
        self.assertIn("取代先前", prompts.role_section({"role": "sa"}, standalone=True))

    def test_api(self):
        from adf_desktop.app import Api
        from adf_desktop.config import Store
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"ADF_DESKTOP_HOME": home}):
            store = Store()
            store.update_settings({"agent": "mock", "role": "pm"})
            api = Api(store)
            r = api.skills(str(self.root))
            self.assertEqual(r["unassigned"], ["adf-brand-new"])
            self.assertEqual(r["roles_adf_version"], roles.DATA["adf_version"])
            self.assertEqual(sorted(api.init_state()["role_skills"]), ["pm", "sa"])
            with mock.patch.object(api._runner, "send", return_value=True) as sent:
                r = api.send(str(self.root), "/adf-develop 做登入")
                self.assertEqual(r["kind"], "role")
                self.assertIn("我的角色", r["error"])
                sent.assert_not_called()
                self.assertTrue(api.send(str(self.root), "/adf-ask 進度")["ok"])
                self.assertTrue(api.send(str(self.root), "請說明 /adf-develop 是什麼")["ok"])
                store.update_settings({"role": "dev"})
                self.assertTrue(api.send(str(self.root), "/adf-develop 做登入")["ok"])


if __name__ == "__main__":
    unittest.main()
