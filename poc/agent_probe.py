"""PoC 2／3：以 Claude Agent SDK 在已安裝 ADF 的專案中對話。

驗證：
  2. 以專案為 cwd 載入 .claude/skills，觸發 adf-ask 並串流回覆。
  3. can_use_tool 權限回呼能攔截寫入與指令；AskUserQuestion 能被攔截並由程式回答。

用法：
  .venv/Scripts/python poc/agent_probe.py <project-dir> ask|perm|question
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolUseBlock,
)

SCOPE_PROMPT = """你是 ADF Desktop 的助手，只處理目前專案的 ADF（AI Development Framework）工作：
Module 進度、下一步、規格、規範、Review Gate。非 ADF 問題請簡短婉拒。
一律使用繁體中文。不得把任何 Review 或 Stage 標記為 APPROVED，核准只能由使用者在畫面上操作。"""

ADF_SCRIPT = "adf-project-install/scripts/"
log: list[dict] = []


async def can_use_tool(tool: str, data: dict, ctx) -> PermissionResultAllow | PermissionResultDeny:
    """模擬 GUI 的權限卡片：記錄請求並依規則自動回答。"""
    entry = {"tool": tool, "input": data}
    if tool == "AskUserQuestion":
        # 模擬使用者在 GUI 按下每題的第一個選項
        answers = {q["question"]: q["options"][0]["label"] for q in data.get("questions", [])}
        entry["decision"] = f"answered {answers}"
        log.append(entry)
        return PermissionResultAllow(updated_input={**data, "answers": answers})
    if tool == "Bash" and ADF_SCRIPT in data.get("command", "") and "node " in data.get("command", ""):
        entry["decision"] = "allow (ADF 工具)"
        log.append(entry)
        return PermissionResultAllow()
    if tool in ("Write", "Edit", "Bash", "NotebookEdit"):
        entry["decision"] = "deny (模擬使用者拒絕)"
        log.append(entry)
        return PermissionResultDeny(message="使用者在 ADF Desktop 拒絕了此操作")
    entry["decision"] = "allow"
    log.append(entry)
    return PermissionResultAllow()


PROMPTS = {
    "ask": "請用 adf-ask 判斷 modules/order 目前卡在哪裡、下一步是什麼，用三行以內回答。",
    "perm": "請在 modules/order/notes.md 寫入一行「PoC 測試」。",
    "question": "我要新增功能，但還沒決定 Work Type。請使用 AskUserQuestion 工具問我要用 NEW 還是 CHANGE（各附一句說明），收到答案後只回覆我選了什麼。",
}


async def main(project: str, case: str) -> None:
    env = {}
    if os.environ.get("ANTHROPIC_API_KEY"):
        print("[注意] 環境有 ANTHROPIC_API_KEY，將以 API 金鑰計費")
    options = ClaudeAgentOptions(
        cwd=project,
        setting_sources=["project"],
        skills="all",
        allowed_tools=["Read", "Glob", "Grep"],
        system_prompt={"type": "preset", "preset": "claude_code", "append": SCOPE_PROMPT},
        can_use_tool=can_use_tool,
        max_turns=15,
        model=os.environ.get("POC_MODEL") or None,
        env=env,
    )
    start = time.time()
    async with ClaudeSDKClient(options=options) as client:
        await client.query(PROMPTS[case])
        async for msg in client.receive_response():
            if isinstance(msg, SystemMessage) and msg.subtype == "init":
                skills = [s for s in msg.data.get("skills", []) if str(s).startswith("adf-")]
                print(f"[init] model={msg.data.get('model')} apiKeySource={msg.data.get('apiKeySource')} adf_skills={len(skills)}")
            elif isinstance(msg, AssistantMessage):
                for b in msg.content:
                    if isinstance(b, TextBlock):
                        print(f"[text] {b.text}")
                    elif isinstance(b, ToolUseBlock):
                        print(f"[tool] {b.name} {json.dumps(b.input, ensure_ascii=False)[:160]}")
            elif isinstance(msg, ResultMessage):
                print(f"[result] {msg.subtype} turns={msg.num_turns} cost_usd={msg.total_cost_usd} "
                      f"elapsed={time.time() - start:.1f}s session={msg.session_id}")
    print("[permission log]")
    for e in log:
        print("  ", e["tool"], "→", e["decision"])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
