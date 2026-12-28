"""個人 Skill 補充包（設計 13.4）。

  .venv/bin/python -m unittest tests.test_packs
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adf_desktop import packs, prompts  # noqa: E402
from adf_desktop.agents.acp import AcpAgent  # noqa: E402
from adf_desktop.agents.runner import AgentRunner  # noqa: E402

SKILL = "---\nname: customer-reply\ndescription: 寫給客戶的回覆信\n---\n\n1. 先問清楚\n"
ON = {"id": "pm-kit", "enabled": True, "roles": ["pm"], "projects": "all"}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"ADF_DESKTOP_HOME": str(self.root / "home")})
        env.start()
        self.addCleanup(env.stop)

    def folder(self, files: dict | None = None, name: str = "src") -> Path:
        d = self.root / name
        for rel, text in {".claude-plugin/plugin.json": '{"name": "pm-kit", "version": "1.2.0", "description": "PM"}',
                          "skills/customer-reply/SKILL.md": SKILL, **(files or {})}.items():
            if text is None:
                continue
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return d

    def zip(self, files: dict, name: str = "a.zip") -> Path:
        p = self.root / name
        with zipfile.ZipFile(p, "w") as z:
            for rel, text in files.items():
                z.writestr(rel, text)
        return p

    def problems(self, files: dict) -> str:
        """匯入會被拒絕，回傳原因；同一份內容放進已安裝的包也不會載入。"""
        with tempfile.TemporaryDirectory(dir=self.root) as d:
            src = self.folder(files, Path(d).name + "/pm-kit")
            r = packs.import_from(src)
            self.assertIn("error", r, files)
            self.assertEqual(packs.installed(), [])
            with mock.patch.object(packs, "packs_dir", return_value=src.parent):
                self.assertEqual(packs.active({"role": "pm", "packs": [ON]}, "/p"), [], files)
        return "\n".join(r["problems"])


class CheckTest(Base):
    def test_forbidden_components(self):
        for rel in ("hooks/hooks.json", "Hooks/hooks.json", ".mcp.json", "agents/a.md", "commands/a.md", "bin/x", ".lsp.json"):
            self.assertIn("不接受", self.problems({rel: "{}"}), rel)
        for key in ("hooks", "mcpServers", "lspServers", "commands", "agents", "skills", "experimental", "brandNew"):
            self.assertIn(key, self.problems({".claude-plugin/plugin.json": json.dumps({"name": "pm-kit", key: {}})}))

    def test_names(self):
        self.assertIn("adf", self.problems({".claude-plugin/plugin.json": '{"name": "adf-kit"}'}))
        self.assertIn("小寫", self.problems({".claude-plugin/plugin.json": '{"name": "../x"}'}))
        self.assertIn("adf", self.problems({"skills/adf-ask/SKILL.md": SKILL.replace("customer-reply", "adf-ask")}))
        self.assertIn("相同", self.problems({"skills/customer-reply/SKILL.md": SKILL.replace("customer-reply", "adf-ask")}))
        self.assertIn("位置或大小寫", self.problems({"skills/customer-reply/sub/SKILL.md": SKILL}))

    def test_frontmatter_cannot_grant_or_run(self):
        """allowed-tools、hooks 與載入時執行的指令會繞過 runner.gate。"""
        path = "skills/customer-reply/SKILL.md"
        for bad in ("allowed-tools: Bash", "Hooks:\n  PreToolUse: x", "context: fork", "shell: bash", '"hooks": {}',
                    "? hooks\n: x", "<<: {hooks: 1}", "{hooks: 1}"):
            self.problems({path: SKILL.replace("description:", bad + "\ndescription:")})
        for body in ("現況：!`git status`", "```!\nls\n```", "> ````!\nls\n````", "~~~ !\nls\n~~~"):
            self.assertIn("不接受", self.problems({path: SKILL + body}), body)
        self.assertIn("特殊的換行", self.problems({path: SKILL.replace("寫給", "寫給\u2028hooks: ")}))
        self.assertIn("---", self.problems({path: "沒有設定"}))
        self.assertIn("description", self.problems({path: "---\nname: customer-reply\n---\n"}))
        self.assertIn("UTF-8", self.problems({path: "中文".encode("big5")}))

    def test_limits(self):
        path = "skills/customer-reply/SKILL.md"
        self.assertIn("64 KB", self.problems({path: SKILL + "x" * packs.MAX_SKILL}))
        self.assertIn("2 MB", self.problems({"skills/customer-reply/big.bin": b"0" * (packs.MAX_TOTAL + 1)}))
        with mock.patch.object(packs, "MAX_FILES", 1):
            self.assertIn("檔案超過", self.problems({}))

    @unittest.skipIf(os.name == "nt", "Windows 建立 symlink 需要權限")
    def test_symlink(self):
        src = self.folder()
        (src / "skills/customer-reply/link").symlink_to("/etc/hosts")
        self.assertIn("symlink", packs.import_from(src)["problems"][0])

    def test_accepts_normal(self):
        text = ("\ufeff---\r\nname: customer-reply\r\ndescription: >\r\n  第一行\r\n  第二行\r\nmetadata:\r\n  hooks: 只是資料\r\n"
                "tags:\r\n- a\r\n---\r\n太好了! `code`\r\n")
        r = packs.import_from(self.folder({"skills/customer-reply/SKILL.md": text, "skills/customer-reply/ref/表.md": "x",
                                           "README.md": "x", ".DS_Store": "x", "adf-desktop.json": '{"roles": ["pm", "boss"]}'}))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual((r["skipped"], r["roles"]), (["README.md"], ["pm"]))
        info = packs.load("pm-kit")
        self.assertEqual((info["problems"], info["version"], info["skills"][0]["description"]), ([], "1.2.0", "第一行 第二行"))
        self.assertFalse((packs.packs_dir() / "pm-kit/README.md").exists())


class ImportTest(Base):
    def test_zip_round_trip_and_replace(self):
        packs.import_from(self.folder({"skills/customer-reply/附件.txt": "x"}))
        out = self.root / "o.zip"
        self.assertTrue(packs.export("pm-kit", out)["ok"])
        self.assertIn("pm-kit/skills/customer-reply/附件.txt", zipfile.ZipFile(out).namelist())
        r = packs.import_from(out)
        self.assertEqual((r["exists"], r["old_version"]), (True, "1.2.0"))
        (packs.packs_dir() / "pm-kit/skills/customer-reply/SKILL.md").write_text(SKILL + "我改過", "utf-8")
        self.assertTrue(packs.import_from(out, replace=True)["replaced"])
        self.assertIn("我改過", (self.root / "home/packs-old/pm-kit/skills/customer-reply/SKILL.md").read_text("utf-8"))
        self.assertTrue(packs.remove("pm-kit")["ok"])
        self.assertEqual(packs.installed(), [])
        self.assertTrue((self.root / "home/packs-old/pm-kit").is_dir())
        self.assertIn("error", packs.remove("../home"))
        self.assertEqual([p.name for p in (self.root / "home").iterdir() if p.name.startswith("pack-")], [], "暫存要清掉")

    def test_unsafe_zip(self):
        ok = {".claude-plugin/plugin.json": '{"name": "pm-kit"}', "skills/customer-reply/SKILL.md": SKILL}
        for bad in ("skills/../../x", "/skills/x", "skills/C:/x"):
            self.assertIn("不安全", packs.import_from(self.zip({**ok, bad: "x"}))["problems"][0])
        self.assertIn("2 MB", packs.import_from(self.zip({**ok, "skills/a/x": b"0" * (packs.MAX_TOTAL + 1)}))["problems"][0])
        self.assertIn("重複", packs.import_from(self.zip({**ok, "skills/customer-reply/skill.md": "x"}))["problems"][0])
        link = zipfile.ZipInfo("skills/customer-reply/l")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        p = self.zip(ok)
        with zipfile.ZipFile(p, "a") as z:
            z.writestr(link, "/etc/hosts")
        self.assertIn("symlink", packs.import_from(p)["problems"][0])
        (self.root / "no.zip").write_text("x")
        self.assertIn("無法讀取", packs.import_from(self.root / "no.zip")["problems"][0])

    def test_finder_zip_names(self):
        info = zipfile.ZipInfo("x")
        info.filename, info.flag_bits = "附件.txt".encode("utf-8").decode("cp437"), 0
        self.assertEqual(packs._zip_name(info), "附件.txt")

    def test_create(self):
        r = packs.create("my-kit", "說明", "say-hi", '客戶說 "你好": 時', "1. 說你好")
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(packs.load("my-kit")["skills"], [{"name": "say-hi", "description": '客戶說 "你好": 時'}])
        self.assertIn("已經有", packs.create("my-kit", "", "a", "b", "")["problems"][0])
        self.assertEqual(len(packs.create("我的", "", "adf-x", "", "")["problems"]), 3)
        self.assertIn("不接受", packs.create("k2", "", "a", "b", "!`ls`")["problems"][0])


class ActiveTest(Base):
    def setUp(self):
        super().setUp()
        packs.import_from(self.folder())

    def test_role_and_project(self):
        names = lambda role, project="/p", **conf: packs.skill_names(  # noqa: E731
            packs.active({"role": role, "packs": [{**ON, **conf}]}, project))
        self.assertEqual(names("pm"), ["pm-kit:customer-reply"])
        self.assertEqual(names("dev"), [])
        self.assertEqual(names("dev", roles=[]), ["pm-kit:customer-reply"])
        self.assertEqual(names("pm", projects=["/q"]), [])
        self.assertEqual(names("pm", projects=["/p"]), ["pm-kit:customer-reply"])
        self.assertEqual(names("pm", projects=[]), [])
        self.assertEqual(names("pm", enabled=False), [])
        self.assertEqual(packs.active({"role": "pm"}, "/p"), [], "自己放進資料夾、沒有啟用過的不載入")

    def test_recheck_after_edit(self):
        """匯入後才加 hook：下一則訊息就不載入。"""
        s = {"role": "pm", "packs": [ON]}
        self.assertEqual(len(packs.active(s, "/p")), 1)
        (packs.packs_dir() / "pm-kit/hooks").mkdir()
        self.assertEqual(packs.active(s, "/p"), [])

    def test_claude_options(self):
        import claude_agent_sdk
        from adf_desktop.agents.claude_sdk import ClaudeSdkAgent
        seen = []

        class Stop(Exception):
            pass

        def client(options):
            seen.append((options.skills, [p["path"] for p in options.plugins]))
            raise Stop
        agent = ClaudeSdkAgent(str(self.root), None, lambda s: "")
        path = str(packs.packs_dir() / "pm-kit")
        with mock.patch.object(claude_agent_sdk, "ClaudeSDKClient", client):
            for role, roles in (("pm", []), ("dev", []), ("sa", ["pm"])):
                with self.assertRaises(Stop):
                    asyncio.run(agent.run(AgentRunner(lambda e: None), "x", {"role": role, "packs": [{**ON, "roles": roles}]}))
        self.assertEqual(seen, [(["pm-kit:customer-reply"], [path]), ("all", [path]), ([], [])])

    def test_prompt(self):
        mine = packs.active({"role": "pm", "packs": [ON]}, "/p")
        ctx = lambda p, kind: prompts.context({"modules": [], "packs": p}, {"role": "pm"}, {}, kind)  # noqa: E731
        file = str(packs.packs_dir() / "pm-kit/skills/customer-reply/SKILL.md")
        self.assertIn("`pm-kit:customer-reply`", ctx(mine, "claude_sdk"))
        self.assertNotIn(file, ctx(mine, "claude_sdk"))
        self.assertIn(file, ctx(mine, "acp"))
        self.assertGreater(ctx(mine, "acp").index("## 個人 Skill"), ctx(mine, "acp").index("## 不可以做的事"))
        self.assertNotIn("個人 Skill", ctx([], "acp"))
        self.assertIn("不再使用", prompts.pack_section([], "acp", standalone=True))
        self.assertEqual(prompts.skill_for_acp("/pm-kit:customer-reply 說明", mine),
                         f"請讀取 `{file}` 並依其步驟進行（個人 Skill `pm-kit:customer-reply`）：說明")
        self.assertEqual(prompts.skill_for_acp("/x:y z", mine), "/x:y z")

    def test_acp_resends_on_change(self):
        sent = []
        agent = AcpAgent(str(self.root), ["x"], None, lambda s: "CTX")
        agent.proc, agent.sid = mock.Mock(returncode=None), "s"

        async def request(method, params, timeout=None):
            sent.append(params["prompt"][0]["text"])
            return {"stopReason": "end_turn"}
        agent.request = request
        runner = AgentRunner(lambda e: None)

        async def go():
            for conf in ([], [ON], [ON], []):
                await agent.run(runner, "嗨", {"role": "pm", "packs": conf})
        asyncio.run(go())
        self.assertIn("CTX", sent[0])
        self.assertIn("`pm-kit:customer-reply`", sent[1])
        self.assertEqual(sent[2], "嗨")
        self.assertIn("不再使用", sent[3])

    def test_ai_cannot_write_packs(self):
        runner = AgentRunner(lambda e: None)
        path = "/Users/x/.adf-desktop/packs/pm-kit/skills/a/SKILL.md"
        ok, _, _ = asyncio.run(runner.gate("p", "Write", {"file_path": path}, {"role": "dev", "allow_write": True}))
        self.assertFalse(ok)


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        from adf_desktop.app import Api
        from adf_desktop.config import Store
        self.store = Store()
        self.store.update_settings({"agent": "mock", "role": "pm"})
        self.api = Api(self.store)
        self.project = str(self.root / "proj")
        Path(self.project).mkdir()

    def test_flow(self):
        api = self.api
        self.assertTrue(api.pack_import("zip")["cancelled"])
        self.assertIn("重新選擇", api.pack_import_replace()["error"])
        src = self.folder({"adf-desktop.json": '{"roles": ["pm"]}'})
        with mock.patch.object(api, "_pack_dialog", return_value=str(src)):
            self.assertTrue(api.pack_import("folder")["ok"])
            self.assertEqual(self.store.settings["packs"], [ON])
            api.pack_set("pm-kit", {"projects": [self.project]})
            self.assertTrue(api.pack_import("folder")["exists"])
        self.assertTrue(api.pack_import_replace()["replaced"])
        self.assertEqual(self.store.settings["packs"][0]["projects"], [self.project], "覆蓋時保留啟用設定")
        self.assertEqual(api.skills(self.project)["personal"][0]["name"], "pm-kit:customer-reply")
        self.assertEqual(api.packs_list(self.project)["packs"][0]["why"], "")
        self.assertIn("專案", api.packs_list("/other")["packs"][0]["why"])
        with mock.patch.object(api._runner, "send", return_value=True) as sent:
            self.assertTrue(api.send(self.project, "/pm-kit:customer-reply 嗨")["ok"])
            api.pack_set("pm-kit", {"enabled": False})
            self.assertIn("沒有啟用", api.send(self.project, "/pm-kit:customer-reply 嗨")["error"])
            self.assertEqual(sent.call_count, 1)
        with mock.patch.object(api, "_pack_dialog", return_value=str(self.root / "out")):
            self.assertTrue(api.pack_export("pm-kit")["file"].endswith("out.zip"))
        self.assertTrue(api.pack_delete("pm-kit")["ok"])
        self.assertEqual(self.store.settings["packs"], [])
        self.assertIn("error", api.pack_set("pm-kit", {}))
        self.assertIn("error", api.pack_reveal("../x"))


if __name__ == "__main__":
    unittest.main()
