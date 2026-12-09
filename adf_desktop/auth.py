"""AI 登入狀態檢查與登入引導。檢查都不送提問、不耗額度；登入一律由使用者自己在終端機完成，App 不經手帳密。

狀態：
  ok            已登入（detail 說明登入方式，例如訂閱、API 金鑰）
  logged_out    尚未登入或登入已過期
  not_installed 找不到執行檔
  error         其他原因無法使用（detail 是 AI 回的訊息，例如帳號類型不再支援）
"""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .config import available


def _run(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1"},
                          **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))


def _claude_status(defn: dict) -> dict:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return {"status": "ok", "detail": "使用 ANTHROPIC_API_KEY（API 金鑰計費）"}
    p = _run(defn["status_cmd"])
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return {"status": "error", "detail": (p.stderr or p.stdout).strip()[-300:] or "無法取得登入狀態"}
    if not data.get("loggedIn"):
        return {"status": "logged_out", "detail": "Claude Code 尚未登入"}
    plan = data.get("planTier") or data.get("subscriptionType") or ""
    method = {"claude.ai": "Claude 訂閱", "console": "Anthropic Console"}.get(data.get("authMethod"), data.get("authMethod", ""))
    return {"status": "ok", "detail": f"{method}{'（' + plan + '）' if plan else ''}"}


def _cmd_status(defn: dict) -> dict:
    p = _run(defn["status_cmd"])
    text = (p.stdout + p.stderr).strip()
    low = text.lower()
    if any(m.lower() in low for m in defn.get("logged_out_match", [])):
        return {"status": "logged_out", "detail": text[-300:]}
    if p.returncode == 0:
        return {"status": "ok", "detail": "已登入"}
    return {"status": "error", "detail": text[-300:] or f"檢查指令結束碼 {p.returncode}"}


def _acp_status(defn: dict) -> dict:
    """沒有檢查指令的 ACP agent：只做 initialize 與 session/new，不送提問。"""
    from .agents.acp import AcpAgent, is_auth_error

    async def probe():
        agent = AcpAgent(str(Path.home()), list(defn["cmd"]), None, lambda s: "", defn.get("label", "AI"))
        try:
            await asyncio.wait_for(agent._start(), 90)
            return {"status": "ok", "detail": "已登入"}
        except Exception as e:  # noqa: BLE001
            msg = str(e).split("：", 1)[-1]
            return {"status": "logged_out" if is_auth_error(msg) else "error", "detail": msg[-300:] or type(e).__name__}
        finally:
            await agent.close()

    return asyncio.run(probe())


def check(defn: dict) -> dict:
    if defn.get("kind") == "mock":
        return {"status": "ok", "detail": "模擬，不需要登入"}
    if not available(defn):
        return {"status": "not_installed", "detail": defn.get("hint", "")}
    try:
        if defn.get("status") == "claude":
            return _claude_status(defn)
        if defn.get("status_cmd"):
            return _cmd_status(defn)
        if defn.get("kind") == "acp":
            return _acp_status(defn)
    except subprocess.TimeoutExpired:
        return {"status": "error", "detail": "檢查逾時"}
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "detail": f"{type(e).__name__}: {e}"}
    return {"status": "ok", "detail": ""}


def login_command(defn: dict) -> str:
    return shlex.join(defn["login_cmd"]) if defn.get("login_cmd") else ""


def open_terminal(defn: dict) -> dict:
    """開一個新的終端機視窗執行登入指令；登入過程（瀏覽器授權、輸入帳密）完全由使用者自己操作。"""
    cmd = login_command(defn)
    if not cmd:
        return {"ok": False, "error": "這個 AI 沒有設定登入指令"}
    if sys.platform == "darwin":
        script = cmd.replace("\\", "\\\\").replace('"', '\\"')
        p = _run(["osascript", "-e", f'tell application "Terminal" to do script "{script}"',
                  "-e", 'tell application "Terminal" to activate'])
        return {"ok": p.returncode == 0, "error": p.stderr.strip() or None, "command": cmd}
    if sys.platform == "win32":
        subprocess.Popen(["cmd", "/c", "start", "ADF 登入", "cmd", "/k", *defn["login_cmd"]])
        return {"ok": True, "command": cmd}
    term = shutil.which("x-terminal-emulator") or shutil.which("gnome-terminal")
    if not term:
        return {"ok": False, "error": "找不到終端機程式，請自行開啟終端機執行指令", "command": cmd}
    subprocess.Popen([term, "--", *defn["login_cmd"]] if term.endswith("gnome-terminal") else [term, "-e", cmd])
    return {"ok": True, "command": cmd}
