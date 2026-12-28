"""Agent Client Protocol（JSON-RPC over stdio）客戶端：agy、Gemini CLI、Codex／Grok 的 ACP adapter 等。

與 Claude SDK 的差異（見 docs/design.md 3.5）：
- 沒有系統提示詞欄位：第一則訊息前面附上情境說明。
- 寫檔不一定會詢問：唯讀時切到 plan 模式（agent 有提供時），權限請求也一律拒絕編輯。
- 提問（ask_question）會結束回合：選項做成按鈕，使用者的選擇當下一則訊息送出。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Callable

from .. import packs, prompts, roles
from .runner import (APPROVED_MSG, AgentRunner, AuthRequired, BaseAgent, approval_mode, approves_review, check_command,
                     check_write_path)

EDIT_KINDS = {"edit", "delete", "move"}
AUTH_HINTS = ("authentication required", "auth_required", "unauthenticated", "unauthorized", "not logged in",
              "sign in", "login required", "please log in")


def is_auth_error(message: str) -> bool:
    m = message.lower()
    return any(h in m for h in AUTH_HINTS)
READ_KINDS = {"read", "search", "think", "fetch"}


def _options(raw) -> list[dict]:
    out = []
    for o in raw or []:
        if isinstance(o, str):
            out.append({"label": o, "description": ""})
        elif isinstance(o, dict):
            out.append({"label": o.get("label") or o.get("title") or o.get("value") or json.dumps(o, ensure_ascii=False),
                        "description": o.get("description") or ""})
    return out


def parse_questions(raw_input) -> list[dict]:
    """把各家 ask_question 的 rawInput 轉成與 AskUserQuestion 相同的格式。"""
    if not isinstance(raw_input, dict):
        return []
    qs = raw_input.get("questions")
    if qs is None and raw_input.get("question"):
        qs = [raw_input]
    out = []
    for q in qs or []:
        if isinstance(q, dict) and (q.get("question") or q.get("text")):
            out.append({"question": q.get("question") or q.get("text"), "header": q.get("header", ""),
                        "options": _options(q.get("options") or q.get("choices"))})
    return out


class AcpAgent(BaseAgent):
    kind = "acp"

    def __init__(self, project: str, cmd: list[str], model: str | None, context: Callable[[dict], str],
                 label: str = "AI", login: str = ""):
        super().__init__(project)
        self.cmd, self.model, self.context = cmd, model or None, context
        self.label, self.login = label, login
        self.proc: asyncio.subprocess.Process | None = None
        self.sid: str | None = None
        self.modes: list[str] = []
        self.mode: str | None = None
        self.next_id = 0
        self.waiting: dict[int, asyncio.Future] = {}
        self.stderr: list[str] = []
        self.runner: AgentRunner | None = None
        self.settings: dict = {}
        self.questions: list[dict] = []
        self.streaming = False
        self.sent_context = False
        self.sent_style: str | None = None  # 已送出的對話方式（prompts.style_key）與個人 Skill
        self.sent_packs = ""

    # ---- JSON-RPC ----
    async def _write(self, obj: dict) -> None:
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict, timeout: float | None = 120) -> dict:
        self.next_id += 1
        fut = asyncio.get_running_loop().create_future()
        self.waiting[self.next_id] = fut
        await self._write({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        msg = await asyncio.wait_for(fut, timeout)
        if "error" in msg:
            raise RuntimeError(f"{method}：{msg['error'].get('message', msg['error'])}")
        return msg.get("result") or {}

    async def _read(self) -> None:
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "id" in msg and "method" not in msg:
                fut = self.waiting.pop(msg["id"], None)
                if fut and not fut.done():
                    fut.set_result(msg)
            elif msg.get("method") == "session/update":
                self._on_update((msg.get("params") or {}).get("update") or {})
            elif "id" in msg:
                asyncio.create_task(self._on_request(msg))
        err = RuntimeError("AI 程式已結束：" + " / ".join(self.stderr[-3:]))
        for fut in self.waiting.values():
            if not fut.done():
                fut.set_exception(err)
        self.waiting.clear()

    async def _read_stderr(self) -> None:
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").strip()
            if text:
                self.stderr = (self.stderr + [text[:300]])[-20:]

    # ---- agent → client ----
    def _emit(self, event: dict) -> None:
        if self.runner:
            self.runner.emitter(self.project)(event)

    def _end_stream(self) -> None:
        if self.streaming:
            self._emit({"type": "text_end"})
            self.streaming = False

    def _on_update(self, u: dict) -> None:
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            c = u.get("content") or {}
            if c.get("type") == "text" and c.get("text"):
                if not self.streaming:
                    self._emit({"type": "state", "state": "thinking"})
                self.streaming = True
                self.said = True
                self._emit({"type": "delta", "text": c["text"]})
        elif kind == "tool_call":
            self._end_stream()
            title = u.get("title") or u.get("kind") or "工具"
            raw = u.get("rawInput")
            qs = parse_questions(raw) if ("question" in title.lower() or (isinstance(raw, dict) and "questions" in raw)) else []
            if qs:
                self.questions = qs
                return
            self._emit({"type": "state", "state": "working"})
            self._emit({"type": "tool", "name": u.get("kind") or "tool", "summary": title})
        elif kind == "tool_call_update" and u.get("status") == "failed":
            self._emit({"type": "tool", "name": "失敗", "summary": u.get("title") or u.get("toolCallId", "")})

    async def _on_request(self, msg: dict) -> None:
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "session/request_permission":
            allow = await self._decide((params.get("toolCall") or {}))
            want = ("allow_once",) if allow else ("reject_once", "reject_always")
            options = params.get("options") or []
            pick = next((o for o in options if o.get("kind") in want), None)
            result = {"outcome": {"outcome": "selected", "optionId": pick["optionId"]}} if pick \
                else {"outcome": {"outcome": "cancelled"}}
            await self._write({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        else:
            await self._write({"jsonrpc": "2.0", "id": msg["id"],
                               "error": {"code": -32601, "message": f"ADF Desktop 不支援 {method}"}})

    async def _decide(self, tc: dict) -> bool:
        kind = tc.get("kind") or "other"
        raw = tc.get("rawInput") if isinstance(tc.get("rawInput"), dict) else {}
        title = tc.get("title") or kind
        diffs = [c for c in tc.get("content") or [] if isinstance(c, dict) and c.get("type") == "diff"]
        paths = [str(loc["path"]) for loc in tc.get("locations") or [] if isinstance(loc, dict) and loc.get("path")]
        locations = " ".join(paths)
        self._end_stream()
        reason = roles.deny_reason(self.settings.get("role"), raw.get("skill") or "")  # 多數 ACP 不會為 Skill 送授權詢問
        if reason:
            self._emit({"type": "notice", "text": f"已拒絕：{reason}"})
            return False
        if kind in READ_KINDS:
            return True
        if kind in EDIT_KINDS:
            if not self.settings.get("allow_write"):
                self._emit({"type": "notice", "text": f"已拒絕修改檔案（唯讀模式）：{title}"})
                return False
            targets = {*paths, *(str(c["path"]) for c in diffs if c.get("path"))}
            checks = [check_write_path(self.project, p) for p in targets or [title]]
            reason = next((r for v, r in checks if v == "deny"), "")
            if not reason and any(approves_review(self.project, str(c.get("path") or ""), [
                    (c.get("oldText"), str(c.get("newText") or ""), False)]) for c in diffs):
                reason = APPROVED_MSG
            if reason:
                self._emit({"type": "notice", "text": f"已拒絕：{reason}（{locations or title}）"})
                return False
            reason = next((r for v, r in checks if v == "ask"), "")
            auto = approval_mode(self.settings) == "auto"
            if auto and kind != "delete" and not reason:
                return True
            ev = {"type": "permission", "tool": kind, "summary": locations or title}
            if reason or auto:
                ev["reason"] = reason or "危險操作：刪除檔案"
            choice = await self.runner.ask_gui(self.project, ev)
            return choice == "allow"
        if kind == "execute":
            cmd = raw.get("command") or title
            if isinstance(cmd, list):
                cmd = " ".join(map(str, cmd))
            verdict, reason = check_command(str(cmd), self.settings, self.project)
            if verdict == "deny":
                self._emit({"type": "notice", "text": f"已拒絕：{reason}（{cmd}）"})
                return False
            if verdict == "allow":
                return True
            ev = {"type": "permission", "tool": "執行指令", "summary": str(cmd)}
            if reason:
                ev["reason"] = reason
            choice = await self.runner.ask_gui(self.project, ev)
            return choice == "allow"
        choice = await self.runner.ask_gui(self.project, {"type": "permission", "tool": kind,
                                                          "summary": title + (f"：{locations}" if locations else "")})
        return choice == "allow"

    # ---- 生命週期 ----
    async def _start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.cmd, cwd=self.project, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=32 * 1024 * 1024, env={**os.environ, "NO_COLOR": "1"})
        asyncio.create_task(self._read())
        asyncio.create_task(self._read_stderr())
        await self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, timeout=90)
        sess = await self.request("session/new", {"cwd": self.project, "mcpServers": []}, timeout=180)
        self.sid = sess["sessionId"]
        modes = sess.get("modes") or {}
        self.modes = [m.get("id") for m in modes.get("availableModes", [])]
        self.mode = modes.get("currentModeId")
        self.default_mode = self.mode
        self.sent_context = False
        if self.model:
            await self.request("session/set_model", {"sessionId": self.sid, "modelId": self.model}, timeout=60)

    async def _ensure_mode(self) -> None:
        want = (self.default_mode if self.settings.get("allow_write") else "plan")
        if want and want in self.modes and want != self.mode:
            await self.request("session/set_mode", {"sessionId": self.sid, "modeId": want}, timeout=60)
            self.mode = want
            self._emit({"type": "notice", "text": f"AI 模式：{'plan（唯讀）' if want == 'plan' else want}"})

    async def run(self, runner: AgentRunner, text: str, settings: dict) -> None:
        self.runner, self.settings, self.questions, self.said = runner, settings, [], False
        emit = runner.emitter(self.project)
        emit({"type": "state", "state": "thinking"})
        if not self.proc or self.proc.returncode is not None or not self.sid:
            await self.close()  # 上次啟動失敗（例如未登入）時，換一個新的程序重試
            self.sid = None
            emit({"type": "notice", "text": f"啟動 AI：{' '.join(self.cmd)}"})
            try:
                await self._start()
            except Exception as e:  # noqa: BLE001
                await self.close()
                self.sid = None
                if is_auth_error(str(e)):
                    raise AuthRequired(f"{self.label} 尚未登入或登入已過期。{self.login or '請先在終端機登入'}；"
                                       "完成後回到 App 再送一次訊息即可，不用重開 App。") from None
                raise
        await self._ensure_mode()
        prompt = text
        mine = await asyncio.to_thread(packs.active, settings, self.project)  # 不支援 plugin：提供 SKILL.md 路徑讓它自己讀
        pack_text = prompts.pack_section(mine, self.kind)
        key = prompts.style_key(settings)
        if not self.sent_context:
            prompt = f"<adf-desktop-context>\n{self.context(settings)}\n</adf-desktop-context>\n\n{text}"
            self.sent_context, self.sent_style, self.sent_packs = True, key, pack_text
        elif key != self.sent_style or pack_text != self.sent_packs:
            # 情境只在第一則送出；對話中改了對話方式、角色或個人 Skill 時，下一則前面補上新的說明，不用重開對話
            changed = f"{prompts.pack_section(mine, self.kind, standalone=True)}\n\n" if pack_text != self.sent_packs else ""
            prompt = (f"<adf-desktop-style>\n{prompts.role_section(settings, standalone=True)}\n\n{changed}"
                      f"{prompts.style_section(settings, standalone=True)}\n</adf-desktop-style>\n\n{text}")
            self.sent_style, self.sent_packs = key, pack_text
        res = await self.request("session/prompt", {"sessionId": self.sid,
                                                    "prompt": [{"type": "text", "text": prompt}]}, timeout=None)
        self._end_stream()
        if self.questions:
            emit({"type": "question", "id": "acp", "questions": self.questions, "followup": True})
        stop = res.get("stopReason")
        if not self.said and not self.questions and stop != "cancelled":
            emit({"type": "notice", "text": "AI 這回合沒有回覆文字（可能是需要的操作被拒絕）。可以換個方式再問一次，或請它說明需要做什麼。"})
        emit({"type": "result", "ok": stop in ("end_turn", "max_tokens", "cancelled", None), "cost_usd": None,
              "error": None if stop != "refusal" else "AI 拒絕回答"})
        emit({"type": "state", "state": "idle"})

    async def cancel(self) -> None:
        if self.proc and self.sid and self.proc.returncode is None:
            await self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.sid}})

    async def close(self) -> None:
        """結束 agent 程序。有些 CLI 的子程序會繼續握著輸出管道，所以每一步都有時限，最後直接關閉管道。"""
        if not self.proc:
            return
        if self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), 3)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass
        transport = getattr(self.proc, "_transport", None)  # 明確關閉，避免事件迴圈結束後才回收而出現警告
        if transport:
            transport.close()
        await asyncio.sleep(0)
