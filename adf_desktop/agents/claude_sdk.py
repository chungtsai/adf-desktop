"""Claude Code（Claude Agent SDK）。沿用使用者自己的 Claude Code 登入；有 ANTHROPIC_API_KEY 時走金鑰計費。"""
from __future__ import annotations

import asyncio
import warnings
from typing import Callable

from .. import packs, portfolio, roles
from .runner import AgentRunner, BaseAgent, summarize

# Read／Glob／Grep／Skill 是唯讀工具，本來就要自動允許、不經 can_use_tool
warnings.filterwarnings("ignore", message=".*can_use_tool will not be invoked.*")


class ClaudeSdkAgent(BaseAgent):
    kind = "claude_sdk"

    def __init__(self, project: str, model: str | None, context: Callable[[dict], str]):
        super().__init__(project)
        self.model = model or None
        self.context = context
        self.session: str | None = None
        self.client = None

    async def run(self, runner: AgentRunner, text: str, settings: dict) -> None:
        from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient,
                                      PermissionResultAllow, PermissionResultDeny, ResultMessage,
                                      TextBlock, ToolUseBlock)
        emit = runner.emitter(self.project)

        async def can_use_tool(tool, data, ctx):
            ok, updated, reason = await runner.gate(self.project, tool, data, settings)
            return PermissionResultAllow(updated_input=updated) if ok else PermissionResultDeny(message=reason)

        mine = await asyncio.to_thread(packs.active, settings, self.project)  # 個人 Skill（設計 13.4），每則訊息重新檢查
        skills = roles.sdk_skills(settings.get("role"), self.project)  # 依角色分工（設計 13.3）
        options = ClaudeAgentOptions(
            cwd=self.project, setting_sources=["project"],
            skills=skills if skills == "all" else skills + packs.skill_names(mine),
            plugins=[{"type": "local", "path": p["path"]} for p in mine],
            allowed_tools=["Read", "Glob", "Grep"],
            add_dirs=[str(portfolio.folder())] if settings.get("role") == "pm" and portfolio.latest_file().is_file() else [],  # 跨專案總覽（設計 13.5）
            system_prompt={"type": "preset", "preset": "claude_code", "append": self.context(settings)},
            can_use_tool=can_use_tool, max_turns=40, model=self.model, resume=self.session,
        )
        emit({"type": "state", "state": "thinking"})
        error, said = None, False
        async with ClaudeSDKClient(options=options) as client:
            self.client = client
            try:
                await client.query(text)
                async for msg in client.receive_response():
                    if isinstance(msg, AssistantMessage):
                        if getattr(msg, "error", None):  # 用量達上限等錯誤不會丟例外，而是一般訊息
                            error = str(msg.error)
                        for b in msg.content:
                            if isinstance(b, TextBlock) and b.text.strip():
                                said = True
                                emit({"type": "text", "text": b.text})
                            elif isinstance(b, ToolUseBlock):
                                emit({"type": "state", "state": "working"})
                                emit({"type": "tool", "name": b.name, "summary": summarize(b.name, b.input)})
                    elif isinstance(msg, ResultMessage):
                        self.session = msg.session_id
                        if not said and not error:
                            emit({"type": "notice", "text": "AI 這回合沒有回覆文字（可能是需要的操作被拒絕）。可以換個方式再問一次。"})
                        auth = bool(error) and any(k in error.lower() for k in ("auth", "login", "oauth", "credential"))
                        emit({"type": "result", "ok": not (msg.is_error or error),
                              "cost_usd": msg.total_cost_usd, "auth": auth,
                              "error": "Claude Code 尚未登入或登入已過期" if auth else error})
            finally:
                self.client = None
        emit({"type": "state", "state": "error" if error else "idle"})

    async def cancel(self) -> None:
        if self.client:
            await self.client.interrupt()
