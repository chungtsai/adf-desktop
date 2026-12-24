"""一次性 AI 呼叫（設計 13.26.1）：不進對話、不給 AI 任何工具，只看得到 App 給的資料。

- Claude（Agent SDK）：每次新 session；cwd 是空的暫存資料夾、不載入設定與 Skill、tools=[]、權限一律拒絕。
- ACP：每次另外啟動程序、開新 session；能切 plan 就切，所有權限請求一律拒絕，收完就關閉。
- 模擬：依 task 回固定內容（自測用）。

run() 是同步函式，在背景執行緒中呼叫；job["cancel"] 為 True 或呼叫 job["cancel_fn"]() 時中止。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from typing import Any

from .acp import AcpAgent
from .runner import AuthRequired

TIMEOUT = 90
CANCELLED_MSG = "已取消"
TIMEOUT_MSG = f"AI 超過 {TIMEOUT} 秒沒有完成，請再試一次"
EMPTY_MSG = "AI 沒有回覆文字，請再試一次"
MOCK_DELAY = 1.0  # 模擬 AI 的等待秒數（畫面自測調長，才看得到進度、來得及取消）


class OneshotError(RuntimeError):
    def __init__(self, message: str, kind: str = "error"):
        super().__init__(message)
        self.kind = kind


class _Capture:
    """給 AcpAgent 用的假 runner：只收文字，提問與權限一律拒絕。"""

    def __init__(self):
        self.parts: list[str] = []

    def emitter(self, _project: str):
        def emit(e: dict) -> None:
            if e.get("type") in ("delta", "text") and e.get("text"):
                self.parts.append(e["text"])
        return emit

    async def ask_gui(self, _project: str, _event: dict) -> Any:
        return "deny"

    async def gate(self, *_a, **_k):
        return False, None, "這次呼叫不能使用工具"


class _OneshotAcp(AcpAgent):
    async def _decide(self, tc: dict) -> bool:  # 不給任何工具（連讀檔也不行）
        return False


async def _acp(defn: dict, model: str | None, system: str, prompt: str, cwd: str) -> str:
    cap = _Capture()
    agent = _OneshotAcp(cwd, list(defn["cmd"]), model, lambda _s: system, defn.get("label", "AI"), defn.get("login", ""))
    try:
        await agent.run(cap, prompt, {"allow_write": False, "approval_mode": "ask"})
    finally:
        await agent.close()
    return "".join(cap.parts)


async def _claude(model: str | None, system: str, prompt: str, cwd: str) -> str:
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, PermissionResultDeny,
                                  ResultMessage, TextBlock)

    async def deny(_tool, _data, _ctx):
        return PermissionResultDeny(message="這次呼叫不能使用工具")

    options = ClaudeAgentOptions(cwd=cwd, setting_sources=[], skills=[], tools=[], allowed_tools=[], mcp_servers={},
                                 system_prompt=system, can_use_tool=deny, max_turns=1, model=model or None)
    parts: list[str] = []
    error = None
    async with ClaudeSDKClient(options=options) as client:
        await client.query(prompt)
        async for msg in client.receive_response():
            if isinstance(msg, AssistantMessage):
                if getattr(msg, "error", None):
                    error = str(msg.error)
                parts += [b.text for b in msg.content if isinstance(b, TextBlock) and b.text]
            elif isinstance(msg, ResultMessage) and msg.is_error and not parts:
                error = error or str(getattr(msg, "result", "") or "AI 回覆失敗")
    if error and not parts:
        if any(k in error.lower() for k in ("auth", "login", "oauth", "credential")):
            raise OneshotError("Claude Code 尚未登入或登入已過期", "auth")
        raise OneshotError(error)
    return "".join(parts)


def mock_reply(task: str, data: dict) -> str:
    """模擬 AI：adf 依提供的第一個 Module 回 JSON；reply 在範本後加一句含路徑的話（讓規則檢查標示）。"""
    if task == "adf":
        mods = data.get("modules") or []
        first = mods[0] if mods else None
        return "```json\n" + json.dumps({
            "title": "（模擬）" + (data.get("title") or "需求") + "：依 ADF 用語整理",
            "summary": "（模擬 AI 整理）" + (data.get("title") or "") + "。請工程師依 Module 現有規格確認影響範圍。",
            "modules": [{"id": first, "reason": "（模擬）名稱與需求相近"}] if first else [],
            "new_module": None if first else "new-module",
            "kind": "CHANGE" if first else "NEW", "intent": "BUGFIX" if data.get("type") == "bug" else "FEATURE",
            "questions": ["（模擬）期望的完成日期是否可以調整？"],
        }, ensure_ascii=False) + "\n```"
    return (data.get("draft") or "") + "\n\n（模擬 AI 改寫）詳細內容可參考 src/report/app.py。"


async def _mock(task: str, data: dict) -> str:
    await asyncio.sleep(MOCK_DELAY)  # 讓畫面看得到「AI 整理中」、來得及取消
    return mock_reply(task, data)


def run(defn: dict, model: str | None, system: str, prompt: str, job: dict, task: str = "", mock_data: dict | None = None) -> str:
    """同步執行一次呼叫並回傳 AI 的文字；失敗拋 OneshotError（kind：auth、timeout、cancelled、empty、error）。"""
    kind = defn.get("kind")
    cwd = tempfile.mkdtemp(prefix="adf-assist-")
    loop = asyncio.new_event_loop()
    coro = None
    try:
        if job.get("cancel"):
            raise OneshotError(CANCELLED_MSG, "cancelled")
        if kind == "mock":
            coro = _mock(task, mock_data or {})
        elif kind == "claude_sdk":
            coro = _claude(model, system, prompt, cwd)
        elif kind == "acp":
            coro = _acp(defn, model, system, prompt, cwd)
        else:
            raise OneshotError(f"未知的 AI 類型：{kind}")
        task_ = loop.create_task(asyncio.wait_for(coro, TIMEOUT))
        job["cancel_fn"] = lambda: loop.call_soon_threadsafe(task_.cancel)
        try:
            text = loop.run_until_complete(task_)
        except asyncio.CancelledError:
            raise OneshotError(CANCELLED_MSG, "cancelled") from None
        except asyncio.TimeoutError:
            raise OneshotError(TIMEOUT_MSG, "timeout") from None
        except AuthRequired as e:
            raise OneshotError(str(e), "auth") from None
        except OneshotError:
            raise
        except Exception as e:  # noqa: BLE001
            raise OneshotError(str(e) or type(e).__name__) from None
        if not (text or "").strip():
            raise OneshotError(EMPTY_MSG, "empty")
        return text
    finally:
        job["cancel_fn"] = None
        if coro is not None:
            coro.close()  # 還沒開始就被取消時避免「coroutine 沒有被執行」的警告；已結束的 coroutine 不受影響
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:  # noqa: BLE001
            pass
        loop.close()
        shutil.rmtree(cwd, ignore_errors=True)
