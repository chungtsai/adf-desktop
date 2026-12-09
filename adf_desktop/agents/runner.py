"""Agent 執行緒與權限閘門。GUI 與各種 AI 之間只透過事件（emit）與回答（answer）溝通。

事件（dict，都帶 project 欄位）：
  {"type": "state", "state": "idle|thinking|working|asking|error"}
  {"type": "delta", "text": "..."} / {"type": "text_end"}         串流文字
  {"type": "text", "text": "..."}                                 整段文字
  {"type": "tool", "name": "...", "summary": "..."}
  {"type": "permission", "id": "...", "tool": "...", "summary": "..."}  → answer(id, "allow"|"deny")
  {"type": "question", "id": "...", "questions": [...], "followup": bool}
      followup=False → answer(id, {問題: 選項})；followup=True（ACP）→ GUI 把選擇當下一則訊息送出
  {"type": "notice", "text": "..."}                               系統提示（不是 AI 說的話）
  {"type": "result", "ok": bool, "cost_usd": float|None, "error": str|None}
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import uuid
from typing import Any, Callable

Emit = Callable[[dict], None]


class AuthRequired(RuntimeError):
    """AI 尚未登入或登入已過期。GUI 收到 result.auth 時顯示登入引導。"""

ADF_SCRIPT = "adf-project-install/scripts/"
DENY = (
    (re.compile(r"\bgit\s+push\b"), "不允許 git push，發佈請由使用者自己決定"),
    (re.compile(r"\brm\s+-\w*[rf]"), "不允許刪除檔案"),
    (re.compile(r"\b(rm|mv|cp|tee|truncate|sed\s+-i)\b.*\.adf/"), "不允許直接改動 .adf/（由 ADF 工具管理）"),
    (re.compile(r"skills-lock\.json"), "不允許修改 skills-lock.json"),
    (re.compile(r"report\.mjs(?!.*--json)"), "報表網頁請使用者在畫面上按「開啟報表」，AI 只能用 --json"),
)
WRITE_PATH_DENY = (".adf/", "skills-lock.json", ".claude/skills/", ".agents/skills/")
SAFE_CMDS = {"ls", "cat", "head", "tail", "wc", "grep", "rg", "find", "pwd", "echo", "sort", "uniq", "tree", "stat"}
SAFE_GIT = {"status", "log", "diff", "show", "branch", "ls-files", "blame", "rev-parse", "remote", "shortlog", "describe"}
READ_TOOLS = {"Read", "Glob", "Grep", "LS", "Skill", "TodoWrite", "WebSearch", "ToolSearch", "ListMcpResourcesTool"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def summarize(tool: str, data: dict) -> str:
    if tool == "Bash":
        return data.get("command", "")
    if tool in ("Write", "Edit", "MultiEdit", "Read", "NotebookEdit"):
        return data.get("file_path", "") or data.get("notebook_path", "")
    if tool == "Skill":
        return data.get("skill", "") or data.get("command", "")
    if tool in ("Glob", "Grep"):
        return data.get("pattern", "")
    return json.dumps(data, ensure_ascii=False)[:200]


def is_safe_command(cmd: str) -> bool:
    """唯讀的常見指令（可用 | 串接）自動允許；有重導、串接或子指令就交給使用者確認。"""
    if re.search(r"[;&><`]|\$\(", cmd):
        return False
    if re.search(r"\bfind\b.*\s-(delete|exec|execdir|ok|fprint)", cmd):
        return False
    for seg in cmd.split("|"):
        words = seg.strip().split()
        if not words:
            return False
        if words[0] == "git":
            if len(words) < 2 or words[1] not in SAFE_GIT:
                return False
        elif words[0] == "node":
            if not (len(words) > 1 and ADF_SCRIPT in words[1]):
                return False
        elif words[0] not in SAFE_CMDS:
            return False
    return True


def check_command(cmd: str) -> tuple[str, str]:
    """回傳 (allow|deny|ask, 原因)。"""
    for pat, reason in DENY:
        if pat.search(cmd):
            return "deny", reason
    if is_safe_command(cmd):
        return "allow", ""
    return "ask", ""


class AgentRunner:
    """在背景執行緒跑 asyncio 迴圈；GUI 執行緒呼叫 send()/answer()/cancel()。"""

    def __init__(self, emit: Emit):
        self._emit = emit
        self.loop = asyncio.new_event_loop()
        self.pending: dict[str, tuple[str, asyncio.Future]] = {}
        self.busy: dict[str, bool] = {}
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def emitter(self, project: str) -> Emit:
        return lambda e: self._emit({**e, "project": project})

    # ---- GUI 執行緒呼叫 ----
    def send(self, agent, text: str, settings: dict) -> bool:
        if self.busy.get(agent.project):
            return False
        self.busy[agent.project] = True
        asyncio.run_coroutine_threadsafe(self._run(agent, text, settings), self.loop)
        return True

    async def _run(self, agent, text: str, settings: dict) -> None:
        emit = self.emitter(agent.project)
        try:
            await agent.run(self, text, settings)
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}"
            emit({"type": "result", "ok": False, "cost_usd": None, "error": msg,
                  "auth": isinstance(e, AuthRequired)})
            emit({"type": "state", "state": "error"})
        finally:
            self.busy[agent.project] = False
            for rid, (proj, fut) in list(self.pending.items()):  # 這回合沒回答的卡片一律視為拒絕
                if proj == agent.project and not fut.done():
                    fut.cancel()
                    self.pending.pop(rid, None)

    def answer(self, req_id: str, value: Any) -> None:
        item = self.pending.pop(req_id, None)
        if item and not item[1].done():
            self.loop.call_soon_threadsafe(item[1].set_result, value)

    def cancel(self, agent) -> None:
        for rid, (proj, fut) in list(self.pending.items()):
            if proj == agent.project:
                self.pending.pop(rid, None)
                self.loop.call_soon_threadsafe(fut.set_result, "deny")
        asyncio.run_coroutine_threadsafe(agent.cancel(), self.loop)

    def close(self, agent) -> None:
        asyncio.run_coroutine_threadsafe(agent.close(), self.loop)

    # ---- Agent（事件迴圈內）呼叫 ----
    async def ask_gui(self, project: str, event: dict) -> Any:
        emit = self.emitter(project)
        req_id = uuid.uuid4().hex[:8]
        fut = self.loop.create_future()
        self.pending[req_id] = (project, fut)
        emit({**event, "id": req_id})
        emit({"type": "state", "state": "asking"})
        try:
            return await fut
        except asyncio.CancelledError:
            return "deny"
        finally:
            emit({"type": "state", "state": "working"})

    async def gate(self, project: str, tool: str, data: dict, settings: dict) -> tuple[bool, dict | None, str]:
        """Claude 工具的權限判斷：回傳 (允許, 更新後輸入, 拒絕原因)。"""
        if tool == "AskUserQuestion":
            answers = await self.ask_gui(project, {"type": "question", "questions": data.get("questions", []),
                                                   "followup": False})
            if not isinstance(answers, dict):
                return False, None, "使用者沒有回答"
            return True, {**data, "answers": answers}, ""
        if tool in READ_TOOLS:
            return True, None, ""
        if tool in WRITE_TOOLS:
            path = summarize(tool, data)
            if not settings.get("allow_write"):
                return False, None, "目前是唯讀模式：請說明要改什麼，並請使用者在畫面上開啟「允許修改檔案」或交給工程師"
            if any(p in path.replace("\\", "/") for p in WRITE_PATH_DENY):
                return False, None, "這個路徑由 ADF 工具管理，不允許直接修改"
            return await self._ask_permission(project, tool, path)
        if tool == "Bash":
            cmd = data.get("command", "")
            verdict, reason = check_command(cmd)
            if verdict == "deny":
                return False, None, reason
            if verdict == "allow":
                return True, None, ""
            return await self._ask_permission(project, tool, cmd)
        return await self._ask_permission(project, tool, summarize(tool, data))

    async def _ask_permission(self, project: str, tool: str, summary: str) -> tuple[bool, None, str]:
        choice = await self.ask_gui(project, {"type": "permission", "tool": tool, "summary": summary})
        return (choice == "allow"), None, "使用者在 ADF Desktop 拒絕了此操作"


class BaseAgent:
    kind = "base"

    def __init__(self, project: str):
        self.project = project

    async def run(self, runner: AgentRunner, text: str, settings: dict) -> None:  # pragma: no cover
        raise NotImplementedError

    async def cancel(self) -> None:
        pass

    async def close(self) -> None:
        pass
