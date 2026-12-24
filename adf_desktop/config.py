"""App 設定：資料目錄、專案登錄、使用者設定與可切換的 AI 清單。

資料存在 ~/.adf-desktop/（可用環境變數 ADF_DESKTOP_HOME 改位置）：
  projects.json  專案清單（只存路徑與名稱，不複製專案內容）
  settings.json  使用者名稱、角色、選用的 AI、各 AI 的模型
  agents.json    （選填）覆寫或新增 AI 的啟動指令，格式同 DEFAULT_AGENTS 的項目
  cache/         匯出的報表網頁、ADF 版本清單（versions.json）、下載的更新腳本（<tag>/）
  logs/          ADF 更新記錄（adf-update-*.log，保留最近 50 份）
  clips/         個人的補充詞，每個專案一個檔（clips.py）
  packs/         個人 Skill 補充包（packs.py）；packs-old/ 是刪除或覆蓋前的最後一份
  snippets.json  自己寫的常用文字（quick.py）
  portfolio/     跨專案總覽的彙總 latest.json（portfolio.py）
  remote/        快捷內容的快取（remote_quick.py）
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import tempfile
import threading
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


_SAVE_LOCK = threading.Lock()


def save_json(path: Path, data) -> None:
    """原子寫入。pywebview 會在不同執行緒同時呼叫 API，所以序列化寫入，且暫存檔名不重複。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    with _SAVE_LOCK:
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


ROLES = {
    "pm": "專案經理／主管（PM）",
    "sa": "系統分析師（SA）",
    "qa": "測試／驗收人員",
    "dev": "工程師",
    "other": "其他參與者",
}

# kind：claude_sdk＝Claude Agent SDK；acp＝Agent Client Protocol（JSON-RPC over stdio）；mock＝模擬
# check：PATH 中要找得到的執行檔，找不到時畫面顯示「未安裝」
# 登入相關（auth.py）：
#   status="claude" 或 status_cmd＝檢查指令（不耗額度）；logged_out_match＝輸出含這些字表示未登入
#   沒有檢查指令的 ACP agent 以 initialize＋session/new 判斷（不送提問）
#   login_cmd＝在終端機執行的登入指令；login_steps＝給非工程背景使用者的步驟；login＝錯誤訊息中的一句話說明
DEFAULT_AGENTS = [
    {"id": "claude", "label": "Claude Code", "kind": "claude_sdk", "check": "claude",
     "models": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"],
     "hint": "安裝 Claude Code 後在終端機執行 claude 登入",
     "status": "claude", "status_cmd": ["claude", "auth", "status"],
     "login_cmd": ["claude", "auth", "login"],
     "login": "請在終端機執行 claude auth login 依畫面登入",
     "login_steps": ["按「開啟終端機登入」，會開一個終端機視窗並執行 claude auth login",
                     "瀏覽器會打開 Claude 登入頁，用公司或個人的 Claude 帳號（Pro／Max／Team）登入並按「授權」",
                     "終端機顯示登入成功後即可關閉視窗，回到這裡按「我已完成登入，重新檢查」"],
     "alt": "也可以改用 Anthropic API 金鑰：由 IT 設定環境變數 ANTHROPIC_API_KEY 後重新開啟 App（App 不儲存金鑰，依用量計費）"},
    {"id": "codex", "label": "Codex", "kind": "acp", "check": "codex",
     "cmd": ["npx", "-y", "@zed-industries/codex-acp"],
     "hint": "安裝 Codex CLI（npm i -g @openai/codex）並執行 codex 登入",
     "status_cmd": ["codex", "login", "status"], "logged_out_match": ["not logged in"],
     "login_cmd": ["codex", "login"],
     "login": "請在終端機執行 codex login 依畫面登入",
     "login_steps": ["按「開啟終端機登入」，會執行 codex login",
                     "瀏覽器會打開 ChatGPT 登入頁，用有 Codex 權限的帳號登入",
                     "終端機顯示登入成功後關閉視窗，回到這裡重新檢查"],
     "alt": "也可以改用 OpenAI API 金鑰：由 IT 設定環境變數 OPENAI_API_KEY 後重新開啟 App"},
    {"id": "agy", "label": "Antigravity（agy）", "kind": "acp", "check": "agy",
     "cmd": ["agy", "acp", "--app-data-dir", "adf-desktop"],
     "hint": "安裝 Antigravity CLI 並以 Google 帳號登入",
     "status_cmd": ["agy", "usage"], "logged_out_match": ["sign in", "not signed", "login"],
     "login_cmd": ["agy"],
     "login": "請在終端機執行 agy（不帶任何參數），依畫面以 Google 帳號登入，看到對話畫面後輸入 /exit 離開",
     "login_steps": ["按「開啟終端機登入」，會開一個終端機視窗並執行 agy",
                     "依終端機畫面選擇登入，瀏覽器會打開 Google 登入頁，用有 Antigravity 權限的 Google 帳號登入並允許存取",
                     "終端機出現對話畫面後輸入 /exit 離開（不需要在那裡問問題）",
                     "回到這裡按「我已完成登入，重新檢查」"]},
    {"id": "gemini", "label": "Gemini CLI", "kind": "acp", "check": "gemini",
     "cmd": ["gemini", "--acp"],
     "hint": "安裝 Gemini CLI（npm i -g @google/gemini-cli）並登入",
     "login_cmd": ["gemini"],
     "login": "請在終端機執行 gemini（不帶任何參數）依畫面登入",
     "login_steps": ["按「開啟終端機登入」，會執行 gemini",
                     "依畫面選擇「Login with Google」並在瀏覽器完成登入",
                     "看到對話畫面後輸入 /quit 離開，回到這裡重新檢查"],
     "alt": "Google 已停止個人帳號使用 Gemini CLI；個人帳號請改用 Antigravity（agy），公司帳號請洽 IT 確認授權"},
    {"id": "grok", "label": "Grok", "kind": "acp", "check": "grok",
     "cmd": ["grok", "--acp"],
     "hint": "安裝支援 ACP 的 Grok CLI，並在 ~/.adf-desktop/agents.json 設定它的啟動指令",
     "login_cmd": ["grok"],
     "login_steps": ["按「開啟終端機登入」，依 Grok CLI 的畫面登入 xAI 帳號",
                     "完成後回到這裡重新檢查"],
     "alt": "也可以由 IT 設定環境變數 XAI_API_KEY（依 Grok CLI 的說明）後重新開啟 App"},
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
    "approval_mode": "role",  # AI 操作授權：role（依角色）／ask（每次詢問）／auto（非危險操作自動通過），見 agents/runner.py
    "chat_style": "",       # 個人對話策略 id；空白＝依角色預設（prompts.ROLE_STYLE）
    "chat_styles": [],      # 自訂策略
    "packs": [],            # 個人 Skill 補充包的啟用設定：[{id, enabled, roles, projects}]，見 packs.py
    "quick": {},            # 快捷按鈕的個人調整 {hidden, order, custom}，見 quick.py
    "quick_url": "",        # 快捷內容來源（環境變數 ADF_DESKTOP_QUICK_URL 優先），見 remote_quick.py
    "quick_builtin": False,  # 暫時只用 App 內建的快捷內容
    "workspace": str(Path.home() / "ADF-projects"),
    "show_prerelease": False,  # ADF 版本檢查是否列入測試版（-beta／-rc）
    "gitlab_url": "",  # GitLab 位址（環境變數 ADF_DESKTOP_GITLAB_URL 優先），見 gitlab.py
    "ticket_sync": "preview",  # 議題單進度回填：preview（每次先給我看）／auto／off，見 ticket_sync.py
    "pinned_projects": [],  # 釘選在清單最上面的專案路徑
    "last_project": "",  # 上次使用的專案路徑，開啟時直接選取
    "panel_width": 390,  # 右側面板寬度（像素），存入時限制在 PANEL_W_MIN～PANEL_W_MAX
}
PANEL_W_MIN, PANEL_W_MAX = 320, 2000


class Store:
    def __init__(self):
        self.dir = app_dir()
        self.projects: list[dict] = load_json(self.dir / "projects.json", [])
        self.settings: dict = {**DEFAULT_SETTINGS, **load_json(self.dir / "settings.json", {})}
        self._lock = threading.RLock()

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
        with self._lock:
            pinned = self.settings["pinned_projects"]
            if path in pinned:
                self.update_settings({"pinned_projects": [x for x in pinned if x != path]})

    def update_settings(self, changes: dict) -> dict:
        with self._lock:
            for k, v in changes.items():
                if k == "panel_width":
                    try:
                        v = max(PANEL_W_MIN, min(PANEL_W_MAX, int(v)))
                    except (TypeError, ValueError):
                        continue
                if k == "ticket_sync" and v not in ("preview", "auto", "off"):
                    continue
                if k == "pinned_projects" and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                    continue
                if k == "last_project" and not isinstance(v, str):
                    continue
                if k in DEFAULT_SETTINGS:
                    self.settings[k] = v
            save_json(self.dir / "settings.json", self.settings)
            return dict(self.settings)
