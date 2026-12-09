"""ADF Desktop：pywebview 視窗與 JS API。

  python -m adf_desktop [<專案目錄> ...] [--agent mock]

js_api 物件的公開屬性會被遞迴展開給 JS，內部物件一律用 _ 開頭。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import webview

from . import auth, clips, files, gitops, project as proj, prompts, responses
from .agents import AgentRunner, make_agent
from .config import ROLES, Store, agents

UI = Path(__file__).parent / "ui" / "index.html"


class Api:
    def __init__(self, store: Store):
        self._store = store
        self._window: webview.Window | None = None
        self._runner = AgentRunner(self._emit)
        self._agents: dict[tuple[str, str, str], object] = {}
        self._glossary: dict[str, dict] = {}
        self._info: dict[str, dict] = {}
        self._events: list[dict] = []
        self._lock = threading.Lock()
        self._auth: dict[str, dict] = {}
        self._reports: dict[str, dict] = {}
        self._git_cache: dict[tuple, dict] = {}

    def _emit(self, event: dict) -> None:
        self._events.append(event)
        if self._window:
            self._window.evaluate_js(f"window.onAgentEvent({json.dumps(event, ensure_ascii=False)})")

    def _project(self, path: str) -> dict:
        info = proj.detect(path)
        self._info[path] = info
        return info

    def _gloss(self, path: str) -> dict:
        if path not in self._glossary:
            self._glossary[path] = proj.glossary(self._info.get(path) or self._project(path))
        return self._glossary[path]

    # ---- 啟動資料與設定 ----
    def init_state(self) -> dict:
        return {
            "projects": [self._project(p["path"]) for p in self._store.projects],
            "settings": self._store.settings,
            "agents": [{k: a.get(k) for k in ("id", "label", "kind", "available", "hint", "models")} for a in agents()],
            "roles": ROLES,
            "decisions": responses.DECISIONS,
            "quick": prompts.QUICK,
            "styles": {"fields": {k: {"label": v[0], "options": [[o[0], o[1]] for o in v[1]], "default": v[2]}
                                  for k, v in prompts.STYLE_FIELDS.items()},
                       "presets": prompts.STYLE_PRESETS, "role_default": prompts.ROLE_STYLE,
                       "extra_max": prompts.EXTRA_MAX},
            "env": {"node": bool(shutil.which("node")), "git": bool(shutil.which("git")),
                    "billing": "API 金鑰" if os.environ.get("ANTHROPIC_API_KEY") else "Claude 訂閱登入"},
        }

    def save_settings(self, changes: dict) -> dict:
        return self._store.update_settings(changes)

    # ---- 個人對話策略 ----
    def style_preview(self, style: dict | None = None) -> str:
        """實際送給 AI 的「對話方式」說明。style 為 None 時用目前設定。"""
        s = dict(self._store.settings)
        if style is not None:
            s["chat_style"], s["chat_styles"] = "__preview", [{**style, "id": "__preview"}]
        return prompts.style_section(s)

    def save_chat_style(self, style: dict) -> dict:
        """新增或更新自訂策略並設為目前使用；內建範本不能覆寫（以它為基礎另存）。"""
        name = str(style.get("name") or "").strip()[:30]
        if not name:
            return {"error": "請為這個對話方式取個名字"}
        customs = [c for c in self._store.settings.get("chat_styles") or [] if isinstance(c, dict)]
        if any(c.get("name") == name and c.get("id") != style.get("id") for c in customs) or \
                any(p["name"] == name for p in prompts.STYLE_PRESETS):
            return {"error": f"已經有叫「{name}」的對話方式，請換個名字"}
        sid = style.get("id") if any(c.get("id") == style.get("id") for c in customs) else None
        if not sid:
            n = 1 + max([int(c["id"].split("-")[1]) for c in customs
                         if str(c.get("id", "")).startswith("custom-") and c["id"].split("-")[1].isdigit()] or [0])
            sid = f"custom-{n}"
        rec = {"id": sid, "name": name, **prompts.normalize_style(style)}
        customs = [rec if c.get("id") == sid else c for c in customs] + ([] if any(c.get("id") == sid for c in customs) else [rec])
        return {"ok": True, "style": rec,
                "settings": self._store.update_settings({"chat_styles": customs, "chat_style": sid})}

    def delete_chat_style(self, style_id: str) -> dict:
        s = self._store.settings
        customs = [c for c in s.get("chat_styles") or [] if isinstance(c, dict) and c.get("id") != style_id]
        changes = {"chat_styles": customs}
        if s.get("chat_style") == style_id:
            changes["chat_style"] = ""
        return {"ok": True, "settings": self._store.update_settings(changes)}

    # ---- 專案 ----
    def choose_folder(self) -> str | None:
        r = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        return r[0] if r else None

    def add_project(self, path: str | None = None) -> dict:
        path = path or self.choose_folder()
        if not path:
            return {"cancelled": True}
        if not Path(path).is_dir():
            return {"error": f"找不到資料夾：{path}"}
        entry = self._store.add_project(path)
        return self._project(entry["path"])

    def remove_project(self, path: str) -> bool:
        self._store.remove_project(path)
        return True

    def clone_project(self, url: str, parent: str, name: str = "") -> dict:
        r = gitops.clone(url, parent or self._store.settings["workspace"], name)
        if r.get("ok"):
            self._store.update_settings({"workspace": str(Path(r["path"]).parent)})
            self._store.add_project(r["path"])
            r["project"] = self._project(r["path"])
        return r

    def project_status(self, path: str) -> dict:
        info = self._project(path)
        try:
            data = proj.raw_report(info)
        except Exception as e:  # noqa: BLE001
            return {"info": info, "error": str(e)}
        self._reports[path] = summary = proj.friendly(proj.summarize(data), info)
        items = proj.issues(data, info.get("module_root"))
        history = responses.latest_by_issue(path)
        for it in items:
            it["responses"] = history.get(it["key"], [])
        return {"info": info, "report": summary, "issues": items}

    def _cached(self, path: str, name: str, compute):
        """以 HEAD＋git status 為鍵快取 git 查詢結果；工作區一變就重算。"""
        key = (path, name, gitops.state_key(path))
        if key[2] is None or key not in self._git_cache:
            value = compute()
            if key[2] is None:
                return value
            self._git_cache = {k: v for k, v in self._git_cache.items() if k[:2] != key[:2]}
            self._git_cache[key] = value
        return self._git_cache[key]

    def module_activity(self, path: str) -> dict:
        """專案與每個 Module 的最後異動（git 提交時間、帳號）與本機未提交數。"""
        info = self._info.get(path) or self._project(path)
        try:
            return self._cached(path, "activity", lambda: gitops.module_activity(
                path, info.get("module_root"), info.get("modules") or []))
        except Exception as e:  # noqa: BLE001
            return {"git": True, "error": str(e)}

    def module_timeline(self, path: str, module_id: str) -> dict:
        """Module 每個節點的狀態與完成（進入目前狀態）的時間、帳號。"""
        info = self._info.get(path) or self._project(path)
        module = next((m for m in (self._reports.get(path) or {}).get("modules", []) if m["id"] == module_id), None)
        if not module:
            return {"error": "請先重新整理進度"}
        try:
            return self._cached(path, f"timeline:{module_id}:{json.dumps(module['stages'], sort_keys=True)}",
                                lambda: proj.module_timeline(info, module))
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}

    def open_report(self, path: str, external: bool = False) -> dict:
        info = self._project(path)
        out = self._store.dir / "cache" / f"report-{hashlib.sha1(path.encode()).hexdigest()[:12]}.html"
        try:
            proj.export_report(info, out)
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}
        if external:
            opener = "open" if sys.platform == "darwin" else ("xdg-open" if sys.platform.startswith("linux") else None)
            if opener:
                subprocess.Popen([opener, str(out)])
            else:
                os.startfile(str(out))  # type: ignore[attr-defined]  # Windows
        else:
            webview.create_window(f"進度報表－{info['name']}", url=out.as_uri(), width=1280, height=860)
        return {"ok": True, "file": str(out)}

    def glossary(self, path: str) -> dict:
        return self._gloss(path)

    # ---- 連結與文件 ----
    def resolve_links(self, path: str, texts: list[str], base: str | None = None) -> dict:
        info = self._info.get(path) or self._project(path)
        return files.resolve_many(path, texts, base, info.get("module_root"))

    def read_file(self, path: str, rel: str) -> dict:
        info = self._info.get(path) or self._project(path)
        data = files.read_file(path, rel, info.get("module_root"))
        mods = (self._reports.get(path) or {}).get("modules") or []
        data["review_status"] = next((m.get("review") for m in mods if m.get("id") == data.get("module")), None)
        return data

    def diff_file(self, path: str, rel: str, text: str) -> dict:
        info = self._info.get(path) or self._project(path)
        return files.diff_file(path, rel, text, info.get("module_root"))

    def save_file(self, path: str, rel: str, text: str, base_sha: str, force: bool = False) -> dict:
        """使用者本人編輯 md（與「允許 AI 修改檔案」無關）。App 不代為提交。"""
        info = self._info.get(path) or self._project(path)
        try:
            return files.save_file(path, rel, text, base_sha, bool(force), info.get("module_root"))
        except OSError as e:
            return {"error": f"儲存失敗：{e}"}

    def restore_backup(self, path: str, rel: str, base_sha: str, force: bool = False) -> dict:
        info = self._info.get(path) or self._project(path)
        try:
            return files.restore_backup(path, rel, base_sha, bool(force), info.get("module_root"))
        except OSError as e:
            return {"error": f"復原失敗：{e}"}

    def reveal_in_folder(self, path: str, rel: str) -> dict:
        return files.reveal_in_folder(path, rel)

    def read_image(self, path: str, src: str, base: str | None = None) -> dict:
        info = self._info.get(path) or self._project(path)
        try:
            return files.read_image(path, src, base, info.get("module_root"))
        except OSError as e:
            return {"error": str(e)}

    def open_external(self, url: str) -> dict:
        return files.open_external(url)

    def open_with_system(self, path: str, rel: str) -> dict:
        return files.open_with_system(path, rel)

    # ---- Git ----
    def git_status(self, path: str) -> dict:
        return gitops.status(path)

    def git_fetch(self, path: str) -> dict:
        return gitops.fetch(path)

    def git_pull(self, path: str) -> dict:
        return gitops.pull(path)

    # ---- 補充詞（個人，設計 12.3）----
    def _modules(self, path: str) -> list[str]:
        return (self._info.get(path) or self._project(path)).get("modules") or []

    def clips_list(self, path: str) -> list[dict]:
        return clips.list_clips(path)

    def clips_add(self, path: str, clip: dict) -> dict:
        clip = dict(clip or {})
        clip.setdefault("agent", self._store.settings.get("agent", ""))
        try:
            return {"ok": True, "clip": clips.add(path, clip, self._modules(path))}
        except ValueError as e:
            return {"error": str(e)}

    def clips_update(self, path: str, clip_id: str, changes: dict) -> dict:
        try:
            return {"ok": True, "clip": clips.update(path, clip_id, changes or {}, self._modules(path))}
        except ValueError as e:
            return {"error": str(e)}

    def clips_remove(self, path: str, clip_id: str) -> dict:
        return {"ok": clips.remove(path, clip_id)}

    # ---- 待確認事項的回應 ----
    def save_response(self, path: str, issue: dict, decision: str, note: str, quotes: list | None = None) -> dict:
        s = self._store.settings
        try:
            rec = responses.add(path, issue, decision, note, s.get("user_name", ""), s.get("role", ""), quotes)
        except ValueError as e:
            return {"error": str(e)}
        return {"ok": True, "record": rec,
                "followup": prompts.response_prompt(issue, responses.DECISIONS[decision], note)}

    def save_discussion(self, path: str, markdown: str) -> dict:
        return {"file": responses.save_discussion(path, markdown, self._store.settings.get("user_name", ""))}

    def issue_prompt(self, issue: dict) -> str:
        return prompts.issue_prompt(issue, self._store.settings.get("role", "pm"))

    def module_prompt(self, module_id: str) -> str:
        return prompts.module_prompt(module_id)

    # ---- AI 登入 ----
    def agent_status(self, agent_id: str, refresh: bool = False) -> dict:
        """登入狀態（不耗額度）與登入引導資料。refresh=False 時用快取。"""
        defn = next((a for a in agents() if a["id"] == agent_id), None)
        if not defn:
            return {"id": agent_id, "status": "error", "detail": "未知的 AI"}
        if refresh or agent_id not in self._auth:
            before = (self._auth.get(agent_id) or {}).get("status")
            self._auth[agent_id] = auth.check(defn)
            if before and before != "ok" and self._auth[agent_id]["status"] == "ok":
                self._drop_agents(agent_id)  # 剛完成登入：丟掉登入前啟動失敗的連線
        return {"id": agent_id, "label": defn["label"], **self._auth[agent_id],
                "login_command": auth.login_command(defn), "login_steps": defn.get("login_steps", []),
                "alt": defn.get("alt", ""), "hint": defn.get("hint", "")}

    def open_login(self, agent_id: str) -> dict:
        defn = next((a for a in agents() if a["id"] == agent_id), None)
        return auth.open_terminal(defn) if defn else {"ok": False, "error": "未知的 AI"}

    def _drop_agents(self, agent_id: str) -> None:
        with self._lock:
            for key in [k for k in self._agents if k[1] == agent_id and not self._runner.busy.get(k[0])]:
                self._runner.close(self._agents.pop(key))

    # ---- AI 對話 ----
    def _agent(self, path: str):
        s = self._store.settings
        defn = next((a for a in agents() if a["id"] == s.get("agent")), None)
        if not defn:
            raise RuntimeError("請先選擇 AI")
        if not defn["available"]:
            raise RuntimeError(f"{defn['label']} 尚未安裝或無法使用。{defn.get('hint', '')}")
        model = (s.get("models") or {}).get(defn["id"]) or None
        key = (path, defn["id"], model or "")
        with self._lock:
            if key not in self._agents:
                info = self._info.get(path) or self._project(path)
                ctx = lambda settings, _i=info, _p=path, _k=defn["kind"]: prompts.context(  # noqa: E731
                    _i, settings, self._gloss(_p), _k)
                self._agents[key] = make_agent(defn, path, model, ctx)
        return self._agents[key]

    def send(self, path: str, text: str) -> dict:
        agent_id = self._store.settings.get("agent")
        if (self._auth.get(agent_id) or {}).get("status") == "logged_out":
            return {"error": "目前選的 AI 尚未登入", "auth": agent_id}
        try:
            agent = self._agent(path)
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}
        if not self._runner.send(agent, text, dict(self._store.settings)):
            return {"error": "AI 還在處理上一則訊息"}
        return {"ok": True}

    def answer(self, req_id: str, value) -> None:
        self._runner.answer(req_id, value)

    def stop(self, path: str) -> None:
        for (p, _, _), agent in self._agents.items():
            if p == path:
                self._runner.cancel(agent)

    def new_conversation(self, path: str) -> None:
        with self._lock:
            for key in [k for k in self._agents if k[0] == path]:
                self._runner.close(self._agents.pop(key))

    def _shutdown(self) -> None:
        for agent in list(self._agents.values()):
            self._runner.close(agent)


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    store = Store()
    if "--agent" in args:
        i = args.index("--agent")
        store.update_settings({"agent": args[i + 1]})
        del args[i:i + 2]
    for a in args:
        if not a.startswith("--"):
            store.add_project(a)
    api = Api(store)
    api._window = webview.create_window("ADF Desktop", str(UI), js_api=api, width=1360, height=860,
                                        min_size=(1040, 640))
    api._window.events.closing += api._shutdown
    selftest = os.environ.get("ADF_DESKTOP_SELFTEST")
    if selftest:
        from .selftest import run as run_selftest
        webview.start(run_selftest, (api, selftest))
    else:
        webview.start()


if __name__ == "__main__":
    main()
