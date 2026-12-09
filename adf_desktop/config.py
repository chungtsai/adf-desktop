"""App 設定：資料目錄、專案登錄、使用者設定與可切換的 AI 清單。

資料存在 ~/.adf-desktop/（可用環境變數 ADF_DESKTOP_HOME 改位置）：
  projects.json  專案清單（只存路徑與名稱，不複製專案內容）
  settings.json  使用者名稱、角色、選用的 AI、各 AI 的模型
  agents.json    （選填）覆寫或新增 AI 的啟動指令，格式同 DEFAULT_AGENTS 的項目
  cache/         匯出的報表網頁
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
from pathlib import Path


def app_dir() -> Path:
    d = Path(os.environ.get("ADF_DESKTOP_HOME") or Path.home() / ".adf-desktop")
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


ROLES = {
    "pm": "專案經理（PM）",
    "sa": "系統分析師（SA）",
    "qa": "測試／驗收人員",
    "dev": "工程師",
    "other": "其他參與者",
}

# kind：claude_sdk＝Claude Agent SDK；acp＝Agent Client Protocol（JSON-RPC over stdio）；mock＝模擬
# check：PATH 中要找得到的執行檔，找不到時畫面顯示「未安裝」
DEFAULT_AGENTS = [
    {"id": "claude", "label": "Claude Code", "kind": "claude_sdk", "check": "claude",
     "models": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"],
     "hint": "安裝 Claude Code 後在終端機執行 claude 登入"},
    {"id": "codex", "label": "Codex", "kind": "acp", "check": "codex",
     "cmd": ["npx", "-y", "@zed-industries/codex-acp"],
     "hint": "安裝 Codex CLI（npm i -g @openai/codex）並執行 codex 登入"},
    {"id": "agy", "label": "Antigravity（agy）", "kind": "acp", "check": "agy",
     "cmd": ["agy", "acp", "--app-data-dir", "adf-desktop"],
     "hint": "安裝 Antigravity CLI 並以 Google 帳號登入"},
    {"id": "gemini", "label": "Gemini CLI", "kind": "acp", "check": "gemini",
     "cmd": ["gemini", "--acp"],
     "hint": "安裝 Gemini CLI（npm i -g @google/gemini-cli）並登入"},
    {"id": "grok", "label": "Grok", "kind": "acp", "check": "grok",
     "cmd": ["grok", "--acp"],
     "hint": "安裝支援 ACP 的 Grok CLI，並在 ~/.adf-desktop/agents.json 設定它的啟動指令"},
    {"id": "mock", "label": "模擬（不耗額度，練習用）", "kind": "mock"},
]


def agents() -> list[dict]:
    """預設清單合併使用者的 agents.json（同 id 覆寫欄位，新 id 加在模擬前面）。"""
    merged = {a["id"]: dict(a) for a in DEFAULT_AGENTS}
    order = [a["id"] for a in DEFAULT_AGENTS]
    for a in load_json(app_dir() / "agents.json", []):
        if not isinstance(a, dict) or not a.get("id"):
            continue
        if a["id"] in merged:
            merged[a["id"]].update(a)
        else:
            merged[a["id"]] = {"kind": "acp", **a}
            order.insert(len(order) - 1, a["id"])
    out = []
    for i in order:
        a = merged[i]
        a["available"] = available(a)
        out.append(a)
    return out


def available(agent: dict) -> bool:
    kind = agent.get("kind")
    if kind == "mock":
        return True
    if kind == "claude_sdk" and importlib.util.find_spec("claude_agent_sdk") is None:
        return False
    if kind == "acp" and not agent.get("cmd"):
        return False
    check = agent.get("check") or (agent.get("cmd") or [None])[0]
    return bool(check and shutil.which(check))


DEFAULT_SETTINGS = {
    "user_name": "",
    "role": "pm",
    "agent": "claude",
    "models": {},
    "allow_write": False,
    "workspace": str(Path.home() / "ADF-projects"),
}


class Store:
    def __init__(self):
        self.dir = app_dir()
        self.projects: list[dict] = load_json(self.dir / "projects.json", [])
        self.settings: dict = {**DEFAULT_SETTINGS, **load_json(self.dir / "settings.json", {})}

    def add_project(self, path: str) -> dict:
        p = str(Path(path).resolve())
        for x in self.projects:
            if x["path"] == p:
                return x
        entry = {"path": p, "name": Path(p).name}
        self.projects.append(entry)
        save_json(self.dir / "projects.json", self.projects)
        return entry

    def remove_project(self, path: str) -> None:
        self.projects = [x for x in self.projects if x["path"] != path]
        save_json(self.dir / "projects.json", self.projects)

    def update_settings(self, changes: dict) -> dict:
        for k, v in changes.items():
            if k in DEFAULT_SETTINGS:
                self.settings[k] = v
        save_json(self.dir / "settings.json", self.settings)
        return self.settings
