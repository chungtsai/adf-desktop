"""PoC 1：pywebview 桌面視窗。

  .venv/Scripts/python poc/app.py [<project-dir> ...] [--mock] [--model claude-sonnet-5-5]

專案清單存在 %APPDATA%/adf-desktop/projects.json（可用 ADF_DESKTOP_HOME 改位置）；
命令列給的專案會加入清單，也可在畫面上以「＋ 新增專案」選資料夾。

--mock 使用不耗額度的 MockAgent；否則使用 Claude Agent SDK（依 Claude Code 的登入計費）。
ADF_POC_SELFTEST=1 時自動跑一輪模擬對話、截取畫面狀態後關閉（自動化驗證用）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import webview

sys.path.insert(0, str(Path(__file__).parent))
from agent_service import AgentRunner, MockAgent, SdkAgent  # noqa: E402

UI = Path(__file__).parent / "ui" / "index.html"
HOME = Path(os.environ.get("ADF_DESKTOP_HOME") or Path(os.environ.get("APPDATA", Path.home())) / "adf-desktop")
STORE = HOME / "projects.json"


class ProjectStore:
    """專案登錄：只記路徑與最後選擇的專案，不複製專案內容。"""

    def __init__(self, path: Path = STORE):
        self.path = path
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        self.paths: list[str] = [p for p in data.get("projects", []) if isinstance(p, str)]
        self.last: str | None = data.get("last")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"projects": self.paths, "last": self.last}, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(self.path)

    def add(self, path: str) -> str:
        p = Path(path).expanduser().resolve()
        if not p.is_dir():
            raise ValueError(f"資料夾不存在：{p}")
        if p == Path.home().resolve() or p.parent == p:
            raise ValueError("不可選擇使用者家目錄或磁碟根目錄，請選專案根目錄")
        key = str(p)
        if not any(Path(x) == p for x in self.paths):
            self.paths.append(key)
            self.save()
        return key

    def remove(self, path: str) -> None:
        self.paths = [x for x in self.paths if x != path]
        if self.last == path:
            self.last = None
        self.save()

    def select(self, path: str) -> None:
        self.last = path
        self.save()


def detect(project: Path) -> dict:
    """依 ADF 規則判斷專案狀態（與 install.ps1／update.ps1 的判斷一致）。"""
    skills = next((d for d in (".claude/skills", ".agents/skills")
                   if (project / d / "adf-project-install/scripts/project.mjs").exists()), None)
    if (project / ".adf/migration.json").exists() and skills:
        state = "installed"
    elif any((project / p).exists() for p in (".adf", "modules", "standards")):
        state = "legacy"
    else:
        state = "not_installed"
    version = None
    if skills:
        try:
            version = json.loads((project / skills / "adf-project-install/references/release.json").read_text("utf-8"))["version"]
        except Exception:  # noqa: BLE001
            pass
    # Module 根目錄：預設專案根；有些專案把 modules/、standards/ 放在子目錄（例如 adf/）
    module_root = next((d for d in (".", "adf") if (project / d / "modules").is_dir()), None)
    # 各 agent 讀得到 ADF Skill 的位置：Claude Code 讀 .claude/skills，agy／Codex 讀 .agents/skills
    agents = [name for name, d in (("Claude Code", ".claude/skills"), ("agy", ".agents/skills"))
              if (project / d / "adf-ask/SKILL.md").exists()]
    return {"path": str(project), "name": project.name, "state": state, "skills_dir": skills,
            "version": version, "module_root": module_root, "agents": agents,
            "exists": project.is_dir()}


def run_report(project: Path, skills_dir: str, module_root: str | None) -> dict:
    if not module_root:
        return {"error": "找不到 modules/ 目錄"}
    script = project / skills_dir / "adf-project-install/scripts/report.mjs"
    p = subprocess.run(["node", str(script), str((project / module_root).resolve()), "--json", "--no-git"], capture_output=True,
                       text=True, encoding="utf-8", timeout=120)
    if p.returncode not in (0, 1):
        return {"error": (p.stderr or p.stdout)[-800:]}
    data = json.loads(p.stdout)
    return {
        "totals": data.get("totals", {}),
        "modules": [{
            "id": m.get("id"),
            "percent": (m.get("progress") or {}).get("percent"),
            "current": (m.get("progress") or {}).get("current"),
            "verdict": (m.get("gate") or {}).get("verdict"),
            "next": (m.get("next") or {}).get("skill"),
        } for m in data.get("modules", [])],
    }


class Api:
    def __init__(self, projects: list[Path], mock: bool, model: str | None, store: ProjectStore | None = None):
        self._store = store or ProjectStore()
        for p in projects:
            try:
                self._store.add(str(p))
            except ValueError as e:
                print(f"[略過] {e}")
        self._projects: dict[str, dict] = {}
        self._mock, self._model = mock, model
        self._window: webview.Window | None = None
        self._runner = AgentRunner(self._emit)
        self._agents: dict[str, object] = {}
        self._events: list[dict] = []

    def _emit(self, event: dict) -> None:
        self._events.append(event)
        if self._window:
            self._window.evaluate_js(f"window.onAgentEvent({json.dumps(event, ensure_ascii=False)})")

    # ---- JS 可呼叫的 API ----
    def list_projects(self) -> dict:
        """每次重新偵測，反映專案在 App 外被安裝或更新的狀態。"""
        self._projects = {p: detect(Path(p)) for p in self._store.paths}
        return {"projects": list(self._projects.values()), "last": self._store.last}

    def choose_folder(self) -> dict:
        """開啟資料夾對話框；取消時回傳 {"cancelled": True}。"""
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"cancelled": True}
        return self.add_project(result[0])

    def add_project(self, path: str) -> dict:
        try:
            key = self._store.add(path)
        except ValueError as e:
            return {"error": str(e)}
        self._store.select(key)
        return {"path": key, **self.list_projects()}

    def remove_project(self, path: str) -> dict:
        """只從清單移除，不刪除任何專案檔案。"""
        self._store.remove(path)
        self._agents.pop(path, None)
        return self.list_projects()

    def select_project(self, path: str) -> None:
        self._store.select(path)

    def env_info(self) -> dict:
        return {
            "node": shutil.which("node") is not None,
            "billing": "API 金鑰" if os.environ.get("ANTHROPIC_API_KEY") else "Claude 訂閱登入",
            "agent": "模擬（不耗額度）" if self._mock else f"Claude Agent SDK{f'（{self._model}）' if self._model else ''}",
        }

    def project_status(self, path: str) -> dict:
        info = self._projects.get(path) or detect(Path(path))
        if not info["exists"]:
            return {"error": "找不到這個資料夾，可能已移動或刪除。"}
        if info["state"] == "not_installed":
            return {"error": "此專案尚未安裝 ADF。"}
        if info["state"] == "legacy":
            return {"error": "此專案有舊版 ADF 痕跡（缺 .adf/migration.json），請依 adf-framework docs/upgrades 的 SOP 移轉。"}
        return run_report(Path(path), info["skills_dir"], info["module_root"])

    def send(self, path: str, text: str) -> None:
        if path not in self._agents:
            self._agents[path] = MockAgent(path) if self._mock else SdkAgent(path, self._model)
        self._runner.send(self._agents[path], text)

    def answer(self, req_id: str, value) -> None:
        self._runner.answer(req_id, value)


def selftest(api: Api) -> None:
    """自動化驗證：模擬使用者操作整個流程，最後輸出畫面狀態。"""
    w = api._window
    first = api.list_projects()["projects"][0]["path"]
    checks: dict[str, object] = {}
    for _ in range(60):
        time.sleep(0.5)
        if w.evaluate_js("document.querySelectorAll('.proj').length"):
            break
    else:
        print("UI 未載入專案：", w.evaluate_js("document.body.innerText"))
        w.destroy()
        return
    count = lambda: w.evaluate_js("document.querySelectorAll('.proj').length")  # noqa: E731
    checks["initial"] = count()
    # 選擇專案：新增（模擬資料夾對話框選好的路徑）、重複新增、無效路徑、移除
    extra = os.environ.get("ADF_POC_ADD")
    if extra:
        add_js = "pywebview.api.add_project(%s).then(r => { if (!r.error) renderProjects(r, r.path); window.__r = r; })"
        w.evaluate_js(add_js % json.dumps(extra))
        time.sleep(1.5)
        checks["after_add"] = count()
        checks["selected_after_add"] = w.evaluate_js("document.getElementById('title').innerText")
        checks["chat_after_add"] = w.evaluate_js("document.getElementById('chat').innerText")
        w.evaluate_js(add_js % json.dumps(extra))
        time.sleep(1)
        checks["after_duplicate_add"] = count()
        w.evaluate_js(add_js % json.dumps(extra + "-not-exist"))
        time.sleep(1)
        checks["invalid_add_error"] = w.evaluate_js("window.__r.error || ''")
        w.evaluate_js("pywebview.api.remove_project(%s).then(r => renderProjects(r))" % json.dumps(str(Path(extra).resolve())))
        time.sleep(1.5)
        checks["after_remove"] = count()
    w.evaluate_js("document.querySelector('.proj').click()")
    for _ in range(60):
        time.sleep(0.5)
        if w.evaluate_js("document.querySelectorAll('.mod').length"):
            break
    w.evaluate_js("document.querySelector('[data-quick]').click()")
    for _ in range(100):
        time.sleep(0.2)
        btn = w.evaluate_js("(document.querySelector('.card:not(.done) button')||{}).textContent||''")
        if btn:
            w.evaluate_js("document.querySelector('.card:not(.done) button').click()")
        if api._events and api._events[-1].get("type") == "state" and api._events[-1]["state"] == "idle":
            break
    time.sleep(0.5)
    state = w.evaluate_js("JSON.stringify({robot: document.getElementById('robot').className.baseVal,"
                          " status: document.getElementById('status').innerText,"
                          " chat: document.getElementById('chat').innerText})")
    out = Path(os.environ.get("ADF_POC_OUT", "poc-selftest.json"))
    out.write_text(json.dumps({"project": first, "events": api._events, "ui": json.loads(state), "checks": checks, "store": json.loads(api._store.path.read_text("utf-8"))},
                              ensure_ascii=False, indent=2), "utf-8")
    print(f"[selftest] 結果已寫入 {out}", flush=True)
    # WebView2 關閉時偶爾不會結束行程；測試模式下 5 秒後強制結束
    threading.Timer(5, os._exit, (0,)).start()
    w.destroy()


def main() -> None:
    args = sys.argv[1:]
    mock = "--mock" in args
    model = args[args.index("--model") + 1] if "--model" in args else None
    projects = [Path(a).resolve() for a in args if not a.startswith("--") and a != model]
    api = Api(projects, mock, model)
    api._window = webview.create_window("ADF Desktop（PoC）", str(UI), js_api=api, width=1180, height=760,
                                       min_size=(900, 600))
    test = os.environ.get("ADF_POC_SELFTEST") == "1"
    webview.start(selftest if test else None, api if test else None)


if __name__ == "__main__":
    main()
