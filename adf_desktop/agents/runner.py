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

from .. import roles

Emit = Callable[[dict], None]


class AuthRequired(RuntimeError):
    """AI 尚未登入或登入已過期。GUI 收到 result.auth 時顯示登入引導。"""

ADF_SCRIPT = "adf-project-install/scripts/"
GIT = r"\bgit\s+(?:(?:-C|-c|--git-dir|--work-tree|--namespace)\s+\S+\s+|--?\S+\s+)*"  # git 與全域選項（含 -C <路徑>）
DENY = (
    (re.compile(GIT + r"push\b.*(\s-f\b|\s--force|\s--mirror|\s--delete|\s-d\b|\s\+\S|\s:\S)"),
     "不允許強制推送或刪除遠端分支，請工程師處理"),
    (re.compile(r"\brm\s+-\w*[rf]"), "不允許刪除檔案"),
    (re.compile(r"\b(rm|mv|cp|tee|truncate|sed\s+-i)\b.*\.adf/"), "不允許直接改動 .adf/（由 ADF 工具管理）"),
    (re.compile(r"skills-lock\.json"), "不允許修改 skills-lock.json"),
    (re.compile(r"report\.mjs(?!.*--json)"), "報表網頁請使用者在畫面上按「開啟報表」，AI 只能用 --json"),
)
WRITE_PATH_DENY = (".adf/", "skills-lock.json", ".claude/skills/", ".agents/skills/", ".git/",  # .git/：hooks 與設定會在帶 token 的 git 操作中執行
                   ".adf-desktop/packs/",  # 個人 Skill 會帶到每個專案，只由使用者自己改
                   ".adf-desktop/portfolio/", ".adf-desktop/remote/")  # App 產生的彙總與遠端快捷內容的快取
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


# ---- 授權模式：AI 的操作要不要每次問使用者 ----
# role＝依角色（ROLE_APPROVAL）；ask＝每次詢問（只有唯讀的常見指令自動通過）；
# auto＝非危險操作自動通過（危險操作仍會詢問，DENY 的事項一律拒絕，修改檔案仍需開啟「允許修改檔案」）。
APPROVAL_MODES = {"role": "依角色", "ask": "每次詢問", "auto": "非危險操作自動通過"}
ROLE_APPROVAL = {"dev": "auto"}  # 沒列出的角色＝ask
AUTO_OTHER_TOOLS = {"WebFetch", "Task", "Agent", "BashOutput", "KillShell", "KillBash", "ExitPlanMode"}

# 危險操作：刪除或覆蓋後難以復原、改變版本控制狀態、安裝或執行外部程式、系統層級或碰到帳密。auto 模式也要詢問。
DANGER = (
    (re.compile(GIT + r"push\b"), "推送到遠端（團隊其他人會看到）"),
    (re.compile(r"(^|[\s;&|(])(sudo|su|doas)\s"), "以管理員權限執行"),
    (re.compile(r"(^|[\s;&|(])(rm|rmdir|unlink|shred|truncate|dd|mkfs\S*|diskutil|fdisk)\b"), "刪除或覆寫資料"),
    (re.compile(GIT + r"(reset|checkout|restore|clean|rebase|merge|commit|cherry-pick|revert|stash|switch|"
                r"pull|am|apply|tag|branch\s+-[dDmM]|filter-branch|filter-repo|update-ref|reflog|gc|worktree|submodule|rm|mv)\b"),
     "改變 Git 版本紀錄或工作區"),
    (re.compile(r"(^|[\s;&|(])(chmod|chown|chgrp|chflags|xattr)\s"), "修改檔案權限"),
    (re.compile(r"(^|[\s;&|(])(kill|killall|pkill|shutdown|reboot|halt|launchctl|crontab|systemctl|defaults\s+(write|delete))\b"),
     "影響系統或其他程式"),
    (re.compile(r"(^|[\s;&|(])(npm|pnpm|yarn|bun)\s+(i|install|add|remove|uninstall|rm|publish|unpublish|link|update|exec|dlx|x)\b"),
     "安裝、移除或發佈套件"),
    (re.compile(r"(^|[\s;&|(])(npx|bunx|pip3?|pipx|uv|brew|gem|cargo|go\s+install|apt(-get)?|yum|dnf|port)\b"),
     "安裝或下載並執行外部程式"),
    (re.compile(r"\b(curl|wget)\b.*(\s-(d|F|T|X)\b|--data|--upload|--form|-X\s*(POST|PUT|DELETE|PATCH))"), "把資料送到網路上"),
    (re.compile(r"\|\s*(sh|bash|zsh|fish|python3?|node|perl|ruby)\b|(sh|bash|zsh)\s+<\("), "執行從其他地方取得的程式"),
    (re.compile(r"(^|[\s;&|(])(eval|exec|source|osascript|open|xdg-open|ssh|scp|rsync|sftp|ftp|nc|telnet)\b"),
     "執行其他程式或連線到其他電腦"),
    (re.compile(r"(\.ssh/|\.aws/|\.netrc|\.npmrc|\.pypirc|id_rsa|id_ed25519|\bsecurity\s+find-|\.env\b|keychain)", re.I),
     "可能讀取或修改帳號密碼"),
)
_REDIRECT = re.compile(r"(?<![<>&\d])\d*>>?(?!&)\s*([^\s;&|]+)")
_WRITE_CMD = re.compile(r"(^|[\s;&|(])(tee|touch|mkdir|cp|mv|ln|install|patch|sed\s+(-\S*\s+)*-i|perl\s+-\S*i)\b")
_OUTSIDE = re.compile(r"(^|[\s=>'\"])(~|/(?!dev/null\b)|\.\./)")


def approval_mode(settings: dict | None) -> str:
    """實際生效的模式：ask 或 auto。"""
    s = settings or {}
    mode = s.get("approval_mode") or "role"
    if mode == "role":
        return ROLE_APPROVAL.get(s.get("role"), "ask")
    return mode if mode in ("ask", "auto") else "ask"


def danger_reason(cmd: str) -> str | None:
    for pat, reason in DANGER:
        if pat.search(cmd):
            return reason
    return None


def writes_files(cmd: str) -> bool:
    """指令看起來會寫檔（重導到檔案、tee、cp、mv、sed -i 等）。2>&1、>/dev/null 不算。"""
    if any(t != "/dev/null" for t in _REDIRECT.findall(cmd)):
        return True
    return bool(_WRITE_CMD.search(cmd))


def check_command(cmd: str, settings: dict | None = None) -> tuple[str, str]:
    """回傳 (allow|deny|ask, 原因)。ask 的原因是給使用者看的提醒（auto 模式下為什麼還要問）。"""
    for pat, reason in DENY:
        if pat.search(cmd):
            return "deny", reason
    reason = danger_reason(cmd)  # 每種模式都先看：例如用 cat 讀 ~/.ssh 也要問
    if reason:
        return "ask", f"危險操作：{reason}"
    if is_safe_command(cmd):
        return "allow", ""
    if approval_mode(settings) != "auto":
        return "ask", ""
    if writes_files(cmd):
        if not (settings or {}).get("allow_write"):
            return "ask", "這個指令可能會修改檔案，目前是唯讀模式"
        if _OUTSIDE.search(cmd) and _REDIRECT.search(cmd) or (_WRITE_CMD.search(cmd) and _OUTSIDE.search(cmd)):
            return "ask", "這個指令可能會寫到專案資料夾以外"
        if any(p in cmd.replace("\\", "/").lower() for p in WRITE_PATH_DENY):
            return "ask", "這個指令可能會改到由 ADF 工具管理的路徑"
    return "allow", ""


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
        if tool == "Skill":  # 依角色分工（設計 13.3）
            reason = roles.deny_reason(settings.get("role"), summarize(tool, data))
            if reason:
                return False, None, reason + "請向使用者說明這一步由誰做、要交給他什麼，不要自己執行。"
        if tool in READ_TOOLS:
            return True, None, ""
        if tool in WRITE_TOOLS:
            path = summarize(tool, data)
            if not settings.get("allow_write"):
                return False, None, "目前是唯讀模式：請說明要改什麼，並請使用者在畫面上開啟「允許修改檔案」或交給工程師"
            if any(p in path.replace("\\", "/").lower() for p in WRITE_PATH_DENY):
                return False, None, "這個路徑由 ADF 工具或使用者自己管理，不允許直接修改"
            if approval_mode(settings) == "auto":
                return True, None, ""
            return await self._ask_permission(project, tool, path)
        if tool == "Bash":
            cmd = data.get("command", "")
            verdict, reason = check_command(cmd, settings)
            if verdict == "deny":
                return False, None, reason
            if verdict == "allow":
                return True, None, ""
            return await self._ask_permission(project, tool, cmd, reason)
        if tool in AUTO_OTHER_TOOLS and approval_mode(settings) == "auto":
            return True, None, ""
        return await self._ask_permission(project, tool, summarize(tool, data))

    async def _ask_permission(self, project: str, tool: str, summary: str, reason: str = "") -> tuple[bool, None, str]:
        ev = {"type": "permission", "tool": tool, "summary": summary}
        if reason:
            ev["reason"] = reason
        choice = await self.ask_gui(project, ev)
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
