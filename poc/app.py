"""PoC 1：pywebview 桌面視窗。

  .venv/Scripts/python poc/app.py <project-dir> [<project-dir> ...] [--mock] [--model claude-sonnet-5-5]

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
    return {"path": str(project), "name": project.name, "state": state, "skills_dir": skills,
            "version": version, "module_root": module_root}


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
    def __init__(self, projects: list[Path], mock: bool, model: str | None):
        self._projects = {str(p): detect(p) for p in projects}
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
    def list_projects(self) -> list[dict]:
        return list(self._projects.values())

    def env_info(self) -> dict:
        return {
            "node": shutil.which("node") is not None,
            "billing": "API 金鑰" if os.environ.get("ANTHROPIC_API_KEY") else "Claude 訂閱登入",
            "agent": "模擬（不耗額度）" if self._mock else f"Claude Agent SDK{f'（{self._model}）' if self._model else ''}",
        }

    def project_status(self, path: str) -> dict:
        info = self._projects[path]
        if info["state"] != "installed":
            return {"error": f"專案狀態：{info['state']}"}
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
    first = api.list_projects()[0]["path"]
    for _ in range(60):
        time.sleep(0.5)
        if w.evaluate_js("document.querySelectorAll('.proj').length"):
            break
    else:
        print("UI 未載入專案：", w.evaluate_js("document.body.innerText"))
        w.destroy()
        return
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
    out.write_text(json.dumps({"project": first, "events": api._events, "ui": json.loads(state)},
                              ensure_ascii=False, indent=2), "utf-8")
    try:
        from PIL import ImageGrab  # 選用：有 Pillow 才截圖
        x, y, ww, hh = w.x, w.y, w.width, w.height
        ImageGrab.grab(bbox=(x, y, x + ww, y + hh)).save(out.with_suffix(".png"))
    except Exception:  # noqa: BLE001
        pass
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
