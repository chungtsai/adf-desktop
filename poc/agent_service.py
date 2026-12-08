"""PoC：Agent 服務層。GUI 與 Agent 之間只透過事件（emit）與回答（answer）溝通。

- SdkAgent：Claude Agent SDK（訂閱登入或 API 金鑰，依 Claude Code 自己的設定）。
- MockAgent：不耗用額度的模擬 Agent，產生與 SdkAgent 相同的事件，用來驗證 GUI 流程。

事件格式（dict）：
  {"type": "state", "state": "idle|thinking|working|asking|error"}
  {"type": "text", "text": "..."}
  {"type": "tool", "name": "...", "summary": "..."}
  {"type": "permission", "id": "...", "tool": "...", "summary": "..."}      → answer(id, "allow"|"deny")
  {"type": "question", "id": "...", "questions": [...]}                     → answer(id, {question: label})
  {"type": "result", "ok": bool, "cost_usd": float|None, "session": str, "error": str|None}
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from typing import Any, Callable

Emit = Callable[[dict], None]

SCOPE_PROMPT = """你是 ADF Desktop 的助手，只處理目前專案的 ADF（AI Development Framework）工作：
Module 進度、下一步、規格、規範、Review Gate。非 ADF 問題請簡短婉拒。
一律使用繁體中文。不得把任何 Review 或 Stage 標記為 APPROVED，核准只能由使用者在畫面上操作。
需要使用者做選擇時，使用 AskUserQuestion 工具提供選項。"""

ADF_SCRIPT = "adf-project-install/scripts/"
DENY_PATTERNS = ("git push", "rm -rf", ".adf/", "skills-lock.json")


def summarize(tool: str, data: dict) -> str:
    if tool == "Bash":
        return data.get("command", "")
    if tool in ("Write", "Edit", "Read"):
        return data.get("file_path", "")
    if tool == "Skill":
        return data.get("skill", "") or data.get("command", "")
    return json.dumps(data, ensure_ascii=False)[:200]


class AgentRunner:
    """在背景執行緒跑 asyncio 迴圈；GUI 執行緒呼叫 send()/answer()。"""

    def __init__(self, emit: Emit):
        self.emit = emit
        self.loop = asyncio.new_event_loop()
        self.pending: dict[str, asyncio.Future] = {}
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    # ---- GUI 執行緒呼叫 ----
    def send(self, agent: "BaseAgent", text: str) -> None:
        asyncio.run_coroutine_threadsafe(agent.run(self, text), self.loop)

    def answer(self, req_id: str, value: Any) -> None:
        fut = self.pending.pop(req_id, None)
        if fut and not fut.done():
            self.loop.call_soon_threadsafe(fut.set_result, value)

    # ---- Agent 執行緒呼叫 ----
    async def ask_gui(self, event: dict) -> Any:
        req_id = uuid.uuid4().hex[:8]
        fut = self.loop.create_future()
        self.pending[req_id] = fut
        self.emit({**event, "id": req_id})
        self.emit({"type": "state", "state": "asking"})
        value = await fut
        self.emit({"type": "state", "state": "working"})
        return value

    async def gate(self, tool: str, data: dict) -> tuple[bool, dict | None, str]:
        """權限判斷：回傳 (允許, 更新後輸入, 拒絕原因)。SdkAgent 與 MockAgent 共用。"""
        if tool == "AskUserQuestion":
            answers = await self.ask_gui({"type": "question", "questions": data.get("questions", [])})
            return True, {**data, "answers": answers}, ""
        cmd = data.get("command", "") if tool == "Bash" else ""
        if any(p in cmd for p in DENY_PATTERNS):
            return False, None, "此操作在 ADF Desktop 禁止清單中"
        if tool == "Bash" and "node " in cmd and ADF_SCRIPT in cmd:
            return True, None, ""  # ADF 官方唯讀工具，自動允許
        choice = await self.ask_gui({"type": "permission", "tool": tool, "summary": summarize(tool, data)})
        return (choice == "allow"), None, "使用者在 ADF Desktop 拒絕了此操作"


class BaseAgent:
    async def run(self, runner: AgentRunner, text: str) -> None:  # pragma: no cover
        raise NotImplementedError


class SdkAgent(BaseAgent):
    def __init__(self, project: str, model: str | None = None):
        self.project = project
        self.model = model
        self.session: str | None = None

    async def run(self, runner: AgentRunner, text: str) -> None:
        from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient,
                                      PermissionResultAllow, PermissionResultDeny, ResultMessage,
                                      TextBlock, ToolUseBlock)
        emit = runner.emit

        async def can_use_tool(tool, data, ctx):
            ok, updated, reason = await runner.gate(tool, data)
            return PermissionResultAllow(updated_input=updated) if ok else PermissionResultDeny(message=reason)

        options = ClaudeAgentOptions(
            cwd=self.project, setting_sources=["project"], skills="all",
            allowed_tools=["Read", "Glob", "Grep"],
            system_prompt={"type": "preset", "preset": "claude_code", "append": SCOPE_PROMPT},
            can_use_tool=can_use_tool, max_turns=30, model=self.model, resume=self.session,
        )
        emit({"type": "state", "state": "thinking"})
        error = None
        try:
            async with ClaudeSDKClient(options=options) as client:
                await client.query(text)
                async for msg in client.receive_response():
                    if isinstance(msg, AssistantMessage):
                        if msg.error:
                            error = str(msg.error)
                        for b in msg.content:
                            if isinstance(b, TextBlock):
                                emit({"type": "text", "text": b.text})
                            elif isinstance(b, ToolUseBlock):
                                emit({"type": "state", "state": "working"})
                                emit({"type": "tool", "name": b.name, "summary": summarize(b.name, b.input)})
                    elif isinstance(msg, ResultMessage):
                        self.session = msg.session_id
                        emit({"type": "result", "ok": not (msg.is_error or error), "cost_usd": msg.total_cost_usd,
                              "session": msg.session_id, "error": error})
        except Exception as e:  # noqa: BLE001
            emit({"type": "result", "ok": False, "cost_usd": None, "session": self.session, "error": str(e)})
        emit({"type": "state", "state": "error" if error else "idle"})


class MockAgent(BaseAgent):
    """模擬一段含 Skill 呼叫、權限確認與 Evidence-Guided Q&A 的對話。"""

    def __init__(self, project: str):
        self.project = project

    async def _stream(self, emit: Emit, text: str) -> None:
        for i in range(0, len(text), 6):
            emit({"type": "delta", "text": text[i:i + 6]})
            await asyncio.sleep(0.03)
        emit({"type": "text_end"})

    async def run(self, runner: AgentRunner, text: str) -> None:
        emit = runner.emit
        emit({"type": "state", "state": "thinking"})
        await asyncio.sleep(0.6)
        emit({"type": "state", "state": "working"})
        emit({"type": "tool", "name": "Skill", "summary": "adf-ask"})
        cmd = f"node .claude/skills/{ADF_SCRIPT}module-check.mjs modules/order --gate --json"
        await runner.gate("Bash", {"command": cmd})
        emit({"type": "tool", "name": "Bash", "summary": cmd + "（自動允許：ADF 工具）"})
        await asyncio.sleep(0.5)
        emit({"type": "state", "state": "thinking"})
        await self._stream(emit, "modules/order 目前在 **specification** 階段，REQ-001 仍是 DRAFT。\n\n"
                                 "在進行下一步之前，有一個問題需要你決定：")
        answers = await runner.gate("AskUserQuestion", {"questions": [{
            "question": "REQ-001「訂單查詢」的日期區間上限要怎麼定？",
            "header": "REQ-001",
            "multiSelect": False,
            "options": [
                {"label": "90 天（推薦）", "description": "Evidence：legacy OrderAction.java:120 檢查 90 天"},
                {"label": "不限制", "description": "與 Legacy 行為不同，需走 APPROVED_BEHAVIOR_CHANGE"},
                {"label": "保留 REVIEW_REQUIRED", "description": "之後再決定，Stage 不會完成"},
            ]}]})
        picked = list(answers[1]["answers"].values())[0] if answers[0] else "（無）"
        await self._stream(emit, f"\n\n已記錄你的選擇：**{picked}**。接下來要把它寫進 spec/requirements.md。")
        ok, _, _ = await runner.gate("Edit", {"file_path": "modules/order/spec/requirements.md"})
        emit({"type": "tool", "name": "Edit", "summary": "modules/order/spec/requirements.md → " + ("已允許" if ok else "已拒絕")})
        emit({"type": "state", "state": "thinking"})
        await self._stream(emit, "\n\n" + ("已更新需求。建議下一步：`adf-business-rule`。" if ok
                                         else "你拒絕了寫入，需求檔維持不變。"))
        emit({"type": "result", "ok": True, "cost_usd": 0, "session": "mock", "error": None})
        emit({"type": "state", "state": "idle"})
