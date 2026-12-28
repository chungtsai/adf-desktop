"""ADF Desktop：pywebview 視窗與 JS API。

  python -m adf_desktop [<專案目錄> ...] [--agent mock]

js_api 物件的公開屬性會被遞迴展開給 JS，內部物件一律用 _ 開頭。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import webview

from . import assist, auth, clips, files, gitlab, gitops, inbox, packs, portfolio, project as proj, prompts, quick, remote_quick, responses, roles, stats, ticket_sync, tickets, tools, updater, versions
from .agents import AgentRunner, make_agent, oneshot
from .agents.runner import APPROVAL_MODES, ROLE_APPROVAL
from . import __version__, config
from .config import ROLES, Store, agents

UI = Path(__file__).parent / "ui" / "index.html"
TOOL_LABELS = {"git": "Git", "node": "Node.js"}


def _is_windows() -> bool:
    return os.name == "nt"


APP_VERSION = __version__  # 寫進議題單的結構區塊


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
        self._report_keys: dict[str, tuple] = {}  # 路徑 -> (那份報告, 產生時的專案狀態)；用來看報告是否過期
        self._sync_fetched: dict[str, float] = {}  # 路徑 -> 上次為了回填進度 git fetch 的時間（設計 13.21）
        self._git_cache: dict[tuple, dict] = {}
        self._updating: dict[str, str] = {}  # 專案路徑 → 更新工作 id（更新期間停用送出）
        self._pack_src: str | None = None  # 等待確認覆蓋的補充包來源（設計 13.4）
        self._tools_busy = False  # 正在下載安裝 Git／Node.js（同時只允許一個）
        self._remote = remote_quick.Remote(lambda: self._store.settings if self._store else {})  # 團隊的快捷內容（設計 13.6）
        self._snip_src: list[dict] | None = None  # 等待確認覆蓋的常用文字（設計 13.5）
        self._pf: dict = {"done": True}  # 跨專案總覽的背景工作（同時只有一個）
        self._stats_jobs: dict[str, dict] = {}  # 議題統計的背景工作（設計 13.25）
        self._stats_cache: dict = {}  # 議題統計的 label event：(專案, 單號, updated_at) → event，只在記憶體
        self._assist_jobs: dict[str, dict] = {}  # 整理成 ADF 說法、給外部的回覆的 AI 呼叫（設計 13.26）
        self._ticket_picked: set[str] = set()  # ticket_pick_files 選過的檔案（正規化路徑）；建立成功後清空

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
        # 每個專案都要跑 git 檢查：同時進行，專案多時才不會讓啟動變慢（順序不變）
        with ThreadPoolExecutor(max_workers=8) as pool:
            projects = list(pool.map(self._project, [p["path"] for p in self._store.projects]))
        return {
            "projects": projects,
            "settings": self._store.settings,
            "agents": [{k: a.get(k) for k in ("id", "label", "kind", "available", "hint", "models")} for a in agents()],
            "roles": ROLES,
            "role_skills": roles.DATA["roles"],  # 只有受限的角色（設計 13.3）
            "approval": {"modes": APPROVAL_MODES, "role_map": ROLE_APPROVAL},
            "decisions": responses.DECISIONS,
            "app_version": __version__,
            "styles": {"fields": {k: {"label": v[0], "options": [[o[0], o[1]] for o in v[1]], "default": v[2]}
                                  for k, v in prompts.STYLE_FIELDS.items()},
                       "presets": prompts.STYLE_PRESETS, "role_default": prompts.ROLE_STYLE,
                       "extra_max": prompts.EXTRA_MAX},
            "env": {"node": bool(shutil.which("node")), "git": bool(shutil.which("git")),
                    "billing": "API 金鑰" if os.environ.get("ANTHROPIC_API_KEY") else "Claude 訂閱登入"},
        }

    def save_settings(self, changes: dict) -> dict:
        own = {"quick", "quick_url", "quick_builtin", "packs"}  # 有專用的 API（會檢查內容）
        return self._store.update_settings({k: v for k, v in changes.items() if k not in own})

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
        key = self._report_key(path, info)
        try:
            data = proj.raw_report(info)
        except Exception as e:  # noqa: BLE001
            return {"info": info, "error": str(e)}
        self._reports[path] = summary = proj.friendly(proj.summarize(data), info)
        self._report_keys[path] = (summary, key)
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

    REPORT_FALLBACK_NOTICE = "這個版本的報表只能檢視；更新資料請在對話中呼叫 adf-report，或更新 ADF"

    def _open_target(self, target: str, title: str, external: bool) -> None:
        """target 是網址、檔案 URI（視窗）或檔案路徑（系統開啟）。"""
        if external:
            opener = "open" if sys.platform == "darwin" else ("xdg-open" if sys.platform.startswith("linux") else None)
            if opener:
                subprocess.Popen([opener, target])
            elif target.startswith("http"):
                import webbrowser
                webbrowser.open(target)
            else:
                os.startfile(target)  # type: ignore[attr-defined]  # Windows
        else:
            webview.create_window(title, url=target, width=1280, height=860)

    def open_report(self, path: str, external: bool = False) -> dict:
        info = self._project(path)
        title = f"進度報表－{info['name']}"
        try:
            url = proj.open_report_server(info)
        except Exception as e:  # noqa: BLE001
            detail = str(e)
        else:
            self._open_target(url, title, external)
            return {"ok": True, "live": True}  # 網址含 token，只在 Python 端使用，不回傳給畫面
        out = self._store.dir / "cache" / f"report-{hashlib.sha1(path.encode()).hexdigest()[:12]}.html"
        try:
            proj.export_report(info, out)
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}
        self._open_target(out.as_uri() if not external else str(out), title, external)
        return {"ok": True, "file": str(out), "live": False, "notice": self.REPORT_FALLBACK_NOTICE, "detail": detail}

    def glossary(self, path: str) -> dict:
        return self._gloss(path)

    def skills(self, path: str) -> dict:
        """專案的 ADF Skill 與目前啟用的個人 Skill（給對話框的 / 選單）；沒有時回空清單。"""
        try:
            skills = proj.list_skills(self._project(path))
            personal = [{"name": f"{p['id']}:{s['name']}", "description": s["description"], "personal": True}
                        for p in packs.active(self._store.settings, path) for s in p["skills"]]
            return {"skills": skills, "personal": personal, "unassigned": roles.unassigned(s["name"] for s in skills),
                    "roles_adf_version": roles.DATA["adf_version"]}
        except Exception:  # noqa: BLE001
            return {"skills": [], "personal": [], "unassigned": []}

    # ---- 我的 Skill：個人補充包（設計 13.4）----
    def packs_list(self, path: str | None = None) -> dict:
        """已安裝的補充包、檢查結果與啟用設定；why 是目前的角色／專案不使用的原因。"""
        s, out = self._store.settings, []
        for pack_id in packs.installed():
            info, conf = packs.load(pack_id), packs.config_of(s, pack_id)
            why = "檢查沒有通過，不會載入" if info["problems"] else packs.off_reason(conf, s.get("role"), path)
            out.append({**info, **conf, "why": why})
        return {"packs": out}

    def _pack_dialog(self, kind: str, default_name: str = "") -> str | None:
        """選擇來源或存檔位置（自測時換成固定路徑）。"""
        if not self._window:
            return None
        if kind == "folder":
            r = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        elif kind == "zip":
            r = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("ZIP (*.zip)",))
        else:
            r = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=default_name,
                                                file_types=("ZIP (*.zip)",))
        if isinstance(r, (list, tuple)):
            r = r[0] if r else None
        return r or None

    def _pack_added(self, r: dict) -> dict:
        if r.get("ok") and not r["replaced"]:  # 覆蓋時沿用原本的啟用設定
            conf = {"enabled": True, "roles": r["roles"], "projects": "all"}
            self._store.update_settings({"packs": packs.with_config(self._store.settings, r["id"], conf)})
        return r

    def pack_import(self, kind: str) -> dict:
        """選擇 zip 或資料夾匯入。已有同名的包時回 exists，由 pack_import_replace 確認覆蓋。"""
        src = self._pack_dialog("folder" if kind == "folder" else "zip")
        if not src:
            return {"cancelled": True}
        r = packs.import_from(src)
        self._pack_src = src if r.get("exists") else None
        return self._pack_added(r)

    def pack_import_replace(self) -> dict:
        """覆蓋同名的包：只用剛才選過的來源。"""
        src, self._pack_src = self._pack_src, None
        return self._pack_added(packs.import_from(src, replace=True)) if src else {"error": "請重新選擇要匯入的補充包"}

    def pack_create(self, pack_id: str, description: str, skill: str, skill_desc: str, steps: str) -> dict:
        return self._pack_added(packs.create(pack_id, description, skill, skill_desc, steps))

    def pack_set(self, pack_id: str, changes: dict) -> dict:
        if pack_id not in packs.installed():
            return {"error": "找不到這個補充包"}
        self._store.update_settings({"packs": packs.with_config(self._store.settings, pack_id, changes)})
        return {"ok": True}

    def pack_delete(self, pack_id: str) -> dict:
        r = packs.remove(pack_id)
        if r.get("ok"):
            self._store.update_settings({"packs": packs.with_config(self._store.settings, pack_id, None)})
        return r

    def pack_export(self, pack_id: str) -> dict:
        info = packs.load(pack_id)
        if info["problems"]:
            return {"error": "檢查沒有通過，不能匯出"}
        target = self._pack_dialog("save", f"{pack_id}.zip")
        if not target:
            return {"cancelled": True}
        return packs.export(pack_id, target if target.lower().endswith(".zip") else target + ".zip")

    def pack_reveal(self, pack_id: str) -> dict:
        """在 Finder／檔案總管中顯示這一包（給使用者自己修改 SKILL.md）。"""
        if pack_id not in packs.installed():
            return {"error": "找不到這個補充包"}
        files._reveal(str(packs.packs_dir() / pack_id))
        return {"ok": True}

    # ---- ADF 版本與更新（設計 12.1）----
    # ---- 快捷按鈕與常用文字（設計 13.5、13.6）----
    def quick_state(self, path: str | None = None) -> dict:
        """目前角色與專案的按鈕、常用文字、可代入的變數與遠端來源的狀態。"""
        s, remote = self._store.settings, self._remote.active()
        active = packs.active(s, path or "")
        return {"buttons": quick.buttons(s, active, remote), "snippets": quick.snippets(s, active, remote),
                "vars": {"今天": quick.today(), "我的名字": s.get("user_name") or "", "總覽檔": str(portfolio.latest_file())},
                "portfolio": bool(portfolio.latest()), "remote": self._remote.status()}

    def _quick_save(self, make) -> dict:
        try:
            self._store.update_settings({"quick": make()})
        except ValueError as e:
            return {"error": str(e)}
        return {"ok": True}

    def quick_layout(self, hidden: list, order: list) -> dict:
        return self._quick_save(lambda: quick.save_layout(self._store.settings, hidden, order))

    def quick_custom_save(self, item: dict) -> dict:
        return self._quick_save(lambda: quick.save_custom(self._store.settings, item))

    def quick_custom_delete(self, item_id: str) -> dict:
        return self._quick_save(lambda: quick.remove_custom(self._store.settings, str(item_id)))

    def quick_reset(self) -> dict:
        """恢復角色預設：清掉隱藏、排序與自訂按鈕。"""
        return self._quick_save(dict)

    def quick_remote_refresh(self) -> dict:
        return {**self._remote.refresh(), "status": self._remote.status()}

    def quick_remote_set(self, url: str | None = None, builtin: bool | None = None) -> dict:
        """改網址（環境參數指定時不能改）或「暫時改用內建」。只存設定，取得由 quick_remote_refresh 進行。"""
        changes: dict = {}
        if url is not None:
            if remote_quick.source(self._store.settings)[1] == "env":
                return {"error": "網址由環境參數 ADF_DESKTOP_QUICK_URL 指定，不能在這裡修改"}
            try:
                changes["quick_url"] = remote_quick.validate_url(url) if str(url).strip() else ""
            except remote_quick.RemoteError as e:
                return {"error": e.args[0]}
        if builtin is not None:
            changes["quick_builtin"] = builtin is True
        self._store.update_settings(changes)
        self._remote.load()
        return {"ok": True, "status": self._remote.status()}

    def quick_check_file(self) -> dict:
        """維護者發布前檢查快捷內容檔。"""
        src = self._json_dialog("open")
        return remote_quick.check_file(src) if src else {"cancelled": True}

    def _json_dialog(self, kind: str, default_name: str = "") -> str | None:
        """選擇或儲存 JSON 檔（自測時換成固定路徑）。"""
        if not self._window:
            return None
        if kind == "save":
            r = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=default_name, file_types=("JSON (*.json)",))
        else:
            r = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("JSON (*.json)",))
        if isinstance(r, (list, tuple)):
            r = r[0] if r else None
        return r or None

    def snippet_save(self, item: dict) -> dict:
        try:
            return {"ok": True, "snippet": quick.save_snippet(item)}
        except ValueError as e:
            return {"error": str(e)}

    def snippet_delete(self, item_id: str) -> dict:
        return {"ok": True} if quick.remove_snippet(item_id) else {"error": "找不到這筆常用文字"}

    def snippets_export(self, ids: list) -> dict:
        if not isinstance(ids, list) or not ids:
            return {"error": "請先勾選要匯出的常用文字（只能匯出自己寫的）"}
        target = self._json_dialog("save", "常用文字.json")
        if not target:
            return {"cancelled": True}
        return quick.export_snippets(ids, target if target.lower().endswith(".json") else target + ".json")

    def snippets_import(self) -> dict:
        """選檔匯入。同一筆而內容不同時回 conflicts，由 snippets_import_confirm 決定覆蓋或略過。"""
        self._snip_src = None
        src = self._json_dialog("open")
        if not src:
            return {"cancelled": True}
        try:
            items = quick.read_import(src)
        except ValueError as e:
            return {"error": f"不能匯入：{e}"}
        r = quick.import_snippets(items)
        self._snip_src = items if r.get("conflicts") else None
        return r

    def snippets_import_confirm(self, overwrite: bool) -> dict:
        items, self._snip_src = self._snip_src, None
        return quick.import_snippets(items, overwrite is True) if items else {"error": "請重新選擇要匯入的檔案"}

    # ---- 跨專案總覽（設計 13.5）：背景執行，畫面以 portfolio_poll 查進度 ----
    def portfolio_state(self) -> dict:
        return {"data": portfolio.latest(), "running": not self._pf["done"], "projects": len(self._store.projects)}

    def portfolio_start(self, update: bool = False) -> dict:
        """重新彙總；update=True 時先把可以 fast-forward 的專案更新到最新。"""
        with self._lock:
            if not self._pf["done"]:
                return {"ok": True, "running": True}
            self._pf = st = {"done": False, "phase": "update" if update is True else "collect", "n": 0,
                             "total": len(self._store.projects), "cancel": False, "result": None}
        threading.Thread(target=self._pf_run, args=(st, update is True), daemon=True).start()
        return {"ok": True}

    def _pf_run(self, st: dict, update: bool) -> None:
        projects = [dict(p) for p in self._store.projects]
        prog = lambda n, total: st.update(n=n, total=total)  # noqa: E731
        stop = lambda: st["cancel"]  # noqa: E731
        try:
            updates = None
            if update:
                updates = self._redact_obj(portfolio.update_all(projects, self.git_fetch, self._pf_pull, self._pf_busy, prog, stop))
                st.update(phase="collect", n=0)
            data = None if stop() else portfolio.collect(projects, self.git_fetch, self._pf_tickets, prog, stop, self._redact_obj)
            r = {"ok": True, "data": data, "updates": updates, "cancelled": data is None}
        except Exception as e:  # noqa: BLE001
            r = {"error": self._redact_obj(str(e)) or type(e).__name__}
        st.update(result=r, done=True)

    def _pf_busy(self, path: str) -> str:
        if path in self._updating:
            return "正在安裝或更新 ADF"
        return "AI 正在這個專案工作" if self._runner.busy.get(path) else ""

    def _pf_pull(self, path: str) -> dict:
        """更新期間鎖住這個專案，避免 AI 同時開始工作（與 ADF 更新共用 _updating）。"""
        with self._lock:
            why = self._pf_busy(path)
            if why:
                return {"ok": False, "error": why}
            self._updating[path] = "portfolio"
        try:
            return self.git_pull(path)
        finally:
            self._updating.pop(path, None)

    def _pf_tickets(self) -> dict:
        """各專案未關閉的議題單數與逾期數；沒有連線 GitLab 時只留說明。"""
        r = self.ticket_cross_board()
        if r.get("error"):
            return {"note": "尚未連線 GitLab，沒有議題單數量" if r.get("kind") == "not_connected" else f"讀不到議題單：{r['error']}"}
        counts, by_path = portfolio.ticket_counts(r), {}
        base, _ = gitlab.base_url(self._store.settings)
        for p in self._store.projects:  # 同一個 GitLab 專案可能 clone 了兩份：各自標示
            pid = gitlab.project_path(base, gitops.remote_url(p["path"]))
            if pid and pid.lower() in counts:
                by_path[p["path"]] = counts[pid.lower()]
        return {"by_path": by_path, "note": "；".join([*r.get("errors", []), *r.get("notes", [])])}

    def portfolio_poll(self) -> dict:
        st = self._pf
        if not st["done"]:
            return {"done": False, "phase": st["phase"], "n": st["n"], "total": st["total"]}
        return {"done": True, **(st.get("result") or {})}

    def portfolio_cancel(self) -> dict:
        self._pf["cancel"] = True
        return {"ok": True}

    def adf_version(self, path: str, refresh: bool = False) -> dict:
        """目前版本、可取得的最新版本與要不要顯示更新按鈕。tag 清單快取 6 小時，refresh=True 強制重查。"""
        info = self._project(path)
        try:
            v = versions.check(info, bool(refresh), bool(self._store.settings.get("show_prerelease")))
        except Exception as e:  # noqa: BLE001
            return {"installed": info.get("state") == "installed", "status": "error", "error": str(e),
                    "message": f"無法檢查版本：{e}", "button": None}
        v["updating"] = path in self._updating
        v["can_run"] = self._is_engineer()
        v["can_install"] = bool(v["can_run"] and v.get("install_target"))
        if v.get("button") and not v["can_run"]:
            v["run_note"] = "需要由工程師執行更新：請通知專案的工程師（設定中角色為「工程師」的人）處理。"
        return v

    def _is_engineer(self) -> bool:
        """設計 12.1：只有角色為工程師（dev）的人可以執行更新；其他角色只看得到版本資訊。"""
        return self._store.settings.get("role") == "dev"

    def _role_reason(self, what: str = "更新") -> list[dict]:
        if self._is_engineer():
            return []
        role = ROLES.get(self._store.settings.get("role"), self._store.settings.get("role") or "未設定")
        return [{"code": "role", "text": f"只有工程師可以執行 ADF {what}（你目前的角色是「{role}」），請通知專案的工程師處理"}]

    def _offered(self, path: str, tag: str) -> tuple[dict, dict | None]:
        """只接受畫面目前提供的目標版本（不接受任意 tag，絕不降版）。"""
        info = self._project(path)
        v = versions.check(info, False, bool(self._store.settings.get("show_prerelease")))
        if not v.get("button") or v.get("target") != tag:
            return info, {"code": "not_offered", "text": f"{tag} 目前不能一鍵更新，請按「重新檢查」後再試"}
        return info, None

    def adf_update_check(self, path: str, tag: str) -> dict:
        """按下更新按鈕時先做前置檢查（不寫入），通過才顯示確認對話框。"""
        if path in self._updating:
            return {"ok": False, "reasons": [{"code": "updating", "text": "這個專案正在更新"}]}
        if self._role_reason():
            return {"ok": False, "reasons": self._role_reason()}
        try:
            info, bad = self._offered(path, tag)
            reasons = [bad] if bad else updater.precheck(info, tag, bool(self._runner.busy.get(path)))
        except Exception as e:  # noqa: BLE001
            reasons = [{"code": "error", "text": str(e)}]
        return {"ok": not reasons, "reasons": reasons, "script": updater.script_rel(),
                "commit_message": updater.commit_message(tag)}

    def adf_update(self, path: str, tag: str) -> dict:
        """確認後執行官方更新腳本（背景執行，以 job 事件串流）。執行前再做一次前置檢查。"""
        if self._role_reason():  # 不只靠畫面隱藏按鈕
            return {"ok": False, "reasons": self._role_reason()}
        with self._lock:
            if path in self._updating:
                return {"ok": False, "reasons": [{"code": "updating", "text": "這個專案正在更新"}]}
            self._updating[path] = job = uuid.uuid4().hex[:8]
        started = False
        try:
            info, bad = self._offered(path, tag)
            reasons = [bad] if bad else updater.precheck(info, tag, bool(self._runner.busy.get(path)))
            if reasons:
                return {"ok": False, "reasons": reasons}
            threading.Thread(target=self._do_update, args=(info, tag, job), daemon=True).start()
            started = True
            return {"ok": True, "job": job}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reasons": [{"code": "error", "text": str(e)}]}
        finally:
            if not started:
                self._updating.pop(path, None)

    def _do_update(self, info: dict, tag: str, job: str) -> None:
        path = info["path"]
        extra: dict = {}
        try:
            r = updater.run(info, tag, self._emit, job)
            r.pop("lines", None)
            new = self._project(path)
            if r["ok"]:
                # Skill 已變：清詞彙快取（adf-tech 網站副本可能改了）、關閉這個專案的 AI 連線，下一則訊息開新對話
                self._glossary.pop(path, None)
                self._reports.pop(path, None)
                self.new_conversation(path)
                st = gitops.status(path) if new.get("git") else {}
                extra = {"commit_message": updater.commit_message(tag), "changes": st.get("change_count")}
            extra["info"] = new
        except Exception as e:  # noqa: BLE001
            r = {"ok": False, "code": -1, "outcome": "failed", "error": str(e)}
        finally:
            self._updating.pop(path, None)
        self._emit({"type": "job", "job": job, "kind": "adf_update", "project": path, "phase": "end",
                    "tag": tag, **r, **extra})

    def _offered_install(self, path: str, tag: str) -> tuple[dict, dict | None]:
        """只接受畫面目前提供的安裝版本（最新正式版；顯示測試版時為最新版）。"""
        info = self._project(path)
        if info.get("state") != "not_installed":  # 已安裝／安裝未完成／舊版：直接說明原因，不說「不能安裝」
            return info, updater.precheck_install(info, tag, False)[0]
        v = versions.check(info, False, bool(self._store.settings.get("show_prerelease")))
        if not v.get("install_target") or v["install_target"] != tag:
            return info, {"code": "not_offered", "text": f"{tag} 目前不能一鍵安裝，請按「重新檢查」後再試"}
        return info, None

    def adf_install_check(self, path: str, tag: str) -> dict:
        """按下安裝按鈕時先做前置檢查（不寫入），通過才顯示確認對話框。"""
        if path in self._updating:
            return {"ok": False, "reasons": [{"code": "updating", "text": "這個專案正在更新或安裝"}]}
        if self._role_reason("安裝"):
            return {"ok": False, "reasons": self._role_reason("安裝")}
        try:
            info, bad = self._offered_install(path, tag)
            reasons = [bad] if bad else updater.precheck_install(info, tag, bool(self._runner.busy.get(path)))
        except Exception as e:  # noqa: BLE001
            reasons = [{"code": "error", "text": str(e)}]
        return {"ok": not reasons, "reasons": self._redact_obj(reasons), "script": updater.script_rel("install"),
                "commit_message": updater.install_commit_message(tag)}

    def adf_install(self, path: str, tag: str) -> dict:
        """確認後執行官方安裝腳本（背景執行，以 job 事件串流）。執行前再做一次前置檢查。"""
        if self._role_reason("安裝"):
            return {"ok": False, "reasons": self._role_reason("安裝")}
        with self._lock:
            if path in self._updating:
                return {"ok": False, "reasons": [{"code": "updating", "text": "這個專案正在更新或安裝"}]}
            self._updating[path] = job = uuid.uuid4().hex[:8]
        started = False
        try:
            info, bad = self._offered_install(path, tag)
            reasons = [bad] if bad else updater.precheck_install(info, tag, bool(self._runner.busy.get(path)))
            if reasons:
                return {"ok": False, "reasons": self._redact_obj(reasons)}
            threading.Thread(target=self._do_install, args=(info, tag, job), daemon=True).start()
            started = True
            return {"ok": True, "job": job}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reasons": self._redact_obj([{"code": "error", "text": str(e)}])}
        finally:
            if not started:
                self._updating.pop(path, None)

    def _do_install(self, info: dict, tag: str, job: str) -> None:
        path = info["path"]
        extra: dict = {}
        try:
            r = updater.run(info, tag, self._emit, job, mode="install")
            r.pop("lines", None)
            new = self._project(path)  # 重新偵測：ok → installed、partial → partial
            self._glossary.pop(path, None)  # 安裝（含失敗留下的檔案）會改變 Skill 與進度
            self._reports.pop(path, None)
            if r["ok"]:
                self.new_conversation(path)
                st = gitops.status(path) if new.get("git") else {}
                extra = {"commit_message": updater.install_commit_message(tag), "changes": st.get("change_count")}
            extra["info"] = new
            extra["state"] = new.get("state")
        except Exception as e:  # noqa: BLE001
            r = {"ok": False, "code": -1, "outcome": "failed", "error": self._redact_obj(str(e))}
        finally:
            self._updating.pop(path, None)
        self._emit({"type": "job", "job": job, "kind": "adf_install", "project": path, "phase": "end",
                    "tag": tag, **r, **extra})

    def open_update_logs(self) -> dict:
        updater.open_logs_dir()
        return {"ok": True}

    # ---- Git／Node.js 缺少時的一鍵安裝（只在 Windows） ----
    def _missing_tools(self) -> list[str]:
        return tools.missing() if _is_windows() else []

    def tools_status(self) -> dict:
        miss = self._missing_tools()
        return {"missing": miss, "windows": _is_windows(), "location": str(tools.tools_root()),
                "items": [{"name": n, "label": TOOL_LABELS.get(n, n), "version": tools.TOOLS[n]["version"],
                           "size_mb": round(tools.TOOLS[n]["size"] / 1048576)} for n in miss if n in tools.TOOLS]}

    def tools_install(self, names: list[str]) -> dict:
        """背景逐一安裝；進度以 tools_progress、結束以 tools_end 事件送到畫面。"""
        names = list(names) if isinstance(names, (list, tuple)) else []
        if not names or any(not isinstance(n, str) or n not in tools.TOOLS for n in names):
            return {"error": "不支援的工具名稱", "kind": "invalid"}
        with self._lock:
            if self._tools_busy:
                return {"error": "已經有安裝正在進行", "kind": "busy"}
            self._tools_busy = True
        threading.Thread(target=self._do_tools_install, args=(list(dict.fromkeys(names)),), daemon=True).start()
        return {"ok": True}

    def _do_tools_install(self, names: list[str]) -> None:
        end: dict = {"ok": True}
        try:
            for name in names:
                last = [0.0, ""]

                def progress(phase: str, done: int, total: int, name=name, last=last) -> None:
                    now = time.monotonic()
                    if phase == last[1] and done != total and now - last[0] < 0.15:
                        return
                    last[0], last[1] = now, phase
                    self._emit({"type": "tools_progress", "name": name, "phase": phase, "done": done, "total": total})

                try:
                    tools.install(name, progress)
                except tools.ToolError as e:
                    end = {"ok": False, "error": e.message, "kind": e.kind, "name": name}
                    break
                except Exception as e:  # noqa: BLE001
                    end = {"ok": False, "error": str(e), "kind": "io", "name": name}
                    break
        finally:
            with self._lock:
                self._tools_busy = False
        try:
            miss = self._missing_tools()
        except Exception:  # noqa: BLE001
            miss = []
        self._emit({"type": "tools_end", **end, "missing": miss})

    # ---- 連結與文件 ----
    def resolve_links(self, path: str, texts: list[str], base: str | None = None) -> dict:
        info = self._info.get(path) or self._project(path)
        return files.resolve_many(path, texts, base, info.get("module_root"))

    def read_file(self, path: str, rel: str) -> dict:
        info = self._info.get(path) or self._project(path)
        data = files.read_file(path, rel, info.get("module_root"))
        mods = (self._reports.get(path) or {}).get("modules") or []
        data["review_status"] = next((m.get("review") for m in mods if m.get("id") == data.get("module")), None)
        if not data.get("error") and info.get("git"):
            ch = next((c for c in gitops.changed_files(path) or [] if c["rel"] == data.get("rel")), None)
            data["git_change"] = ch["label"] if ch else None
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

    def git_changes(self, path: str) -> dict:
        """本次異動：未提交的檔案（含未追蹤與刪除）以及還沒推送的提交數。gitlab：推送可由 App 帶 token 處理。"""
        st = gitops.status(path)
        if not st.get("git") or st.get("error"):
            return st
        st["files"] = gitops.changed_files(path) or []
        st["gitlab"] = self._gitlab_push(path)
        return st

    def _gitlab_push(self, path: str, settings: dict | None = None) -> bool:
        """遠端屬於已連線且未失效的 GitLab（不連網）。"""
        s = settings or self._store.settings
        return gitlab.git_env(s, gitops.remote_url(path)) is not None

    def git_diff(self, path: str, rel: str) -> dict:
        """單一檔案與最後一次提交的差異。只接受專案內的檔案或變更清單中的檔案（刪除的檔案已不在磁碟上）。"""
        rel = str(rel or "")
        known = {c["rel"] for c in gitops.changed_files(path) or []}
        if rel not in known:
            try:
                files._checked(path, rel)
            except FileNotFoundError as e:
                return {"error": str(e)}
        return gitops.diff_file(path, rel)

    def _redact_obj(self, obj):
        """遮掉回傳內容中所有字串裡的 token（每次呼叫只查一次鑰匙圈）。"""
        secs = gitlab.secrets(self._store.settings)

        def walk(o):
            if isinstance(o, str):
                return gitlab.redact_with(o, secs)
            if isinstance(o, dict):
                return {k: walk(v) for k, v in o.items()}
            if isinstance(o, list):
                return [walk(v) for v in o]
            return o
        return walk(obj) if secs else obj

    def _gitlab_base_of(self, remote: str) -> str:
        try:
            base, _ = gitlab.base_url(self._store.settings)
        except gitlab.GitLabError:
            return ""
        return base if base and gitlab.matches(base, remote) else ""

    @staticmethod
    def _unauthorized(extra: dict | None = None) -> dict:
        return {"ok": False, **(extra or {}), "error": gitlab.INVALID_MSG, "kind": "unauthorized"}

    def _guard(self, remote: str, r: dict) -> dict:
        """git 結果：遮掉 token；遠端是 GitLab 且為認證失敗時標記失效並回固定訊息。"""
        r = self._redact_obj(r)
        if r.get("ok") is not False:
            return r
        text = f"{r.get('error') or ''}\n{r.get('detail') or ''}"
        if r.get("reason") in (None, "fetch", "other") and gitops.is_cert_error(text) and self._gitlab_base_of(remote):
            return {"ok": False, **({"reason": r["reason"]} if r.get("reason") else {}),
                    "error": gitlab.CERT_MSG, "kind": "cert"}
        if r.get("reason") not in (None, "fetch", "auth"):
            return r
        if r.get("reason") == "auth" or gitops.is_auth_error(text):
            base = self._gitlab_base_of(remote)
            if base:
                gitlab.mark_invalid(base)
                return self._unauthorized({"reason": r["reason"]} if r.get("reason") else None)
        return r

    def _git_call(self, path: str, fn) -> dict:
        remote = gitops.remote_url(path)
        env = gitlab.git_env(self._store.settings, remote)
        if env is None:
            why = self._no_env(remote)
            if why:  # GitLab 專案但帶不了 token：不執行 git，也不把 token 標成失效
                return {"ok": False, **why}
        return self._guard(remote, fn(path, env=env))

    def git_fetch(self, path: str) -> dict:
        return self._git_call(path, gitops.fetch)

    def git_pull(self, path: str) -> dict:
        return self._git_call(path, gitops.pull)

    def _no_env(self, remote: str) -> dict | None:
        """git_env 為 None 的原因（遠端是 GitLab 時）；遠端不是 GitLab 回 None。"""
        base = self._gitlab_base_of(remote)
        if not base:
            return None
        if not gitops.git_version_ok():
            return {"error": "需要 git 2.31 以上，請 IT 更新 git", "kind": "git_version"}
        if base in gitlab._invalid:
            return {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
        return {"error": "尚未連線 GitLab，請先完成 GitLab 連線設定", "kind": "not_connected"}

    def _push_call(self, path: str, fn) -> dict:
        remote = gitops.remote_url(path)
        env = gitlab.git_env(self._store.settings, remote)
        if env is None:
            why = self._no_env(remote)
            if why:
                return {"ok": False, "reason": "auth" if why["kind"] != "git_version" else "git_version", **why}
            return {"ok": False, "reason": "not_gitlab"}
        return self._guard(remote, fn(path, env=env))

    def git_push_preview(self, path: str) -> dict:
        return self._push_call(path, gitops.push_preview)

    def git_push(self, path: str) -> dict:
        r = self._push_call(path, gitops.push)
        self._log_push(path, r)
        if r.get("ok") and isinstance(r.get("pushed"), list):  # 完整訊息只用來找 Refs #；畫面只拿單號與短 hash
            r = {**r, "refs": tickets.refs_in([c.get("message", "") for c in r["pushed"]]),
                 "pushed": [{"hash": c["hash"], "short": c["short"]} for c in r["pushed"]]}
        return r

    def _log_push(self, path: str, r: dict) -> None:
        """每次推送嘗試記一行到 App 記錄（時間、專案、分支、目標、結果），內容已遮掉 token。"""
        try:
            b = gitops._git(["symbolic-ref", "-q", "--short", "HEAD"], cwd=path, timeout=30).stdout.strip() or "(detached)"
            res = f"ok count={r.get('count')}" if r.get("ok") else f"fail reason={r.get('reason') or r.get('kind') or ''} {r.get('error') or ''}"
            line = f"{datetime.now().isoformat(timespec='seconds')}\t{path}\t{b}\torigin/{b}\t{res}"
            line = gitlab.redact(" ".join(line.split("\n")), self._store.settings)[:600]
            d = config.app_dir() / "logs"
            d.mkdir(parents=True, exist_ok=True)
            with open(d / "git-push.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:  # noqa: BLE001  記錄失敗不影響推送結果
            pass

    # ---- 議題單（設計 13.11.2–13.11.3）----
    def _ticket(self, path: str, fn, by_id: bool = False) -> dict:
        """共用流程：已連線 → 由 origin 推得 GitLab 專案路徑 → fn(base, token, pid)。錯誤一律 {error, kind} 並遮掉 token。"""
        try:
            base, token = gitlab.connected(self._store.settings)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                return {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
            return {"error": self._redact_obj(e.message), "kind": "not_connected"}
        except Exception as e:  # noqa: BLE001
            return {"error": self._redact_obj(str(e)) or type(e).__name__, "kind": "error"}
        m = re.fullmatch(r"gitlab:([0-9]+)", path, re.ASCII) if by_id and isinstance(path, str) else None
        # 「gitlab:<project id>」：不在 App 專案清單的單（我的待辦），直接用 GitLab 專案編號
        pid = m.group(1) if m else gitlab.project_path(base, gitops.remote_url(path))
        if not pid:
            return {"error": "這個專案的 origin 不在已設定的 GitLab 上，無法使用議題單", "kind": "not_gitlab"}
        try:
            return self._redact_obj(fn(base, token, pid))
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                gitlab.mark_invalid(base)
                return {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
            if e.kind == "forbidden":
                return {"error": "你在這個 GitLab 專案沒有需要的權限", "kind": "forbidden"}
            if e.kind == "not_found":
                return {"error": "GitLab 上找不到這個專案，或你不是成員", "kind": "not_found"}
            return {"error": self._redact_obj(e.message), "kind": e.kind}  # labels、board_unavailable、network、cert…
        except Exception as e:  # noqa: BLE001  pywebview 不該收到例外
            return {"error": self._redact_obj(str(e)) or type(e).__name__, "kind": "error"}

    def _ticket_role(self) -> str:
        role = self._store.settings.get("role")
        return role if role in tickets.FROM_ROLES else "other"

    def ticket_context(self, path: str) -> dict:
        def run(base, token, pid):
            info, _h = gitlab.api(base, token, "GET", f"/projects/{urllib.parse.quote(pid, safe='')}")
            info = info if isinstance(info, dict) else {}
            try:  # 設定單讀不到（權限、網路）不影響看板：用內建預設並說明原因
                conf = tickets.read_config(base, token, pid)
            except gitlab.GitLabError as e:
                if e.kind == "unauthorized":
                    raise
                conf = {"config": tickets.default_config(), "iid": None, "problem": f"讀不到議題單設定（{e.message}），使用 App 內建預設"}
            return {"ok": True, "project_path": pid, "web_url": info.get("web_url", ""),
                    "role": self._ticket_role(), "types": dict(tickets.TYPES),
                    "forms": tickets.FORMS, "external": dict(tickets.EXTERNAL_FROM),
                    "statuses": [{"key": k, "name": n} for k, n in tickets.STATUSES],
                    "config": conf["config"], "config_problem": conf.get("problem")}
        return self._ticket(path, run)

    def ticket_config(self, path: str) -> dict:
        """議題單設定（設計 13.16）：讀設定用 Issue；沒有時回內建預設與提示。"""
        return self._ticket(path, lambda b, t, p: {"ok": True, **tickets.read_config(b, t, p)})

    def ticket_config_save(self, path: str, values: dict, seen_iid, seen_updated_at: str) -> dict:
        if not isinstance(values, dict) or not isinstance(seen_updated_at, str):
            return self._ticket_bad("參數不正確")
        iid = None if seen_iid is None else self._ticket_iid(seen_iid)
        if seen_iid is not None and iid is None:
            return self._ticket_bad("參數不正確")
        return self._ticket(path, lambda b, t, p: tickets.save_config(b, t, p, values, iid, seen_updated_at))

    def ticket_pick_files(self, path: str) -> dict:
        """開系統檔案選擇視窗（可多選）。只有在這裡選過的路徑，ticket_create 才接受。"""
        if not self._window:
            return {"files": []}
        chosen = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True)
        root = os.path.normcase(os.path.abspath(path or "."))
        out = []
        for f in chosen or []:
            try:
                size = os.path.getsize(f)
            except OSError:
                continue
            full = os.path.normcase(os.path.abspath(f))
            self._ticket_picked.add(full)
            out.append({"path": str(f), "name": os.path.basename(str(f)), "size": size,
                        "too_big": size > tickets.MAX_BYTES,
                        "in_project": full == root or full.startswith(root.rstrip("\\/") + os.sep)})
        return {"files": out}

    def ticket_create(self, path: str, kind: str, title: str, description: str, files: list[str], form=None, adf=None) -> dict:
        """form = {subtype, fields, requester, confidential}（設計 13.23）；代外部提出（requester）只有角色 PM 可以。
        adf：確認過的 ADF 說法（設計 13.26，assist.check_adf 的格式），寫成說明的段落、結構區塊與 Module 標籤。"""
        def bad(msg, k="invalid"):
            return {"error": msg, "kind": k}
        title = (title or "").strip()
        if not title:
            return bad("請填寫標題")
        if len(title) > 255:
            return bad("標題不可超過 255 個字")
        if kind not in tickets.TYPES:
            return bad("請選擇類型")
        role = self._ticket_role()
        if form is not None:
            if not isinstance(form, dict):
                return bad("表單內容不正確")
            try:
                tickets.check_form(kind, form.get("subtype"), form.get("fields") or {}, form.get("requester"), role)
            except ValueError as e:
                return bad(str(e))
        adf_arg = None
        if adf is not None:
            if kind not in assist.ADF_TYPES or role not in assist.ADF_ROLES:
                return bad("只有角色是 PM、SA 的需求或問題單可以加上 ADF 說法")
            try:
                a = assist.check_adf(adf)
            except ValueError as e:
                return bad(str(e))
            adf_arg = a
        files = list(files or [])
        if len(files) > tickets.MAX_FILES:
            return bad(f"附件最多 {tickets.MAX_FILES} 個")
        norm = [os.path.normcase(os.path.abspath(str(f))) for f in files]
        if any(n not in self._ticket_picked for n in norm):
            return bad("附件必須用「選擇檔案」按鈕挑選", "file_not_picked")
        try:
            if any(os.path.getsize(f) > tickets.MAX_BYTES for f in files):
                return bad("附件每個不可超過 10 MB", "file_too_big")
            data = []
            for f in files:
                with open(f, "rb") as fh:
                    data.append((os.path.basename(str(f)), fh.read()))
        except OSError:
            return bad("讀不到選取的附件，請重新選擇", "file_read")
        def run(b, t, p):
            extra = None
            if adf_arg:
                who = self._gl_user_name(b)
                extra = {"section": assist.section(adf_arg, who), "modules": adf_arg["modules"],
                         "meta": assist.adf_meta(adf_arg, who, datetime.now().astimezone().isoformat(timespec="seconds"))}
            return {"ok": True, **tickets.create(b, t, p, kind, title, description or "", data, role, APP_VERSION, form, extra)}
        r = self._ticket(path, run)
        if r.get("ok"):
            self._ticket_picked.clear()
        return r

    def _module_map(self, path: str, base: str, token: str, pid: str, fresh: bool = False) -> tuple[dict | None, str | None]:
        """本機專案的 ADF 報告 → tickets.module_map（設計 13.19）。不是本機專案或沒有安裝 ADF 時 (None, None)；
        報告讀不到時 (None, 原因)。fresh=False 時沿用已算好的報告，專案有變動（換分支、拉取、改檔）才重算。"""
        mods, problem = self._local_modules(path, fresh)
        if mods is None:
            return None, (f"讀不到本機 ADF 報告，無法顯示處理中與排隊中（{problem}）" if problem else None)
        prefix = ""
        if tickets.wi_needs_prefix(mods):
            try:
                prefix = tickets.read_config(base, token, pid)["config"].get("ticket_prefix") or ""
            except gitlab.GitLabError as e:
                if e.kind == "unauthorized":
                    raise
        return tickets.module_map(mods, prefix), None

    @staticmethod
    def _report_key(path: str, info: dict) -> tuple | None:
        """本機報告對應的專案狀態：HEAD、git status，加上各 Module manifest 的修改時間（已有未提交變更的檔案再改一次，
        git status 看不出來）。不是 git 專案或讀不到時 None（照舊沿用快取）。"""
        try:
            state = gitops.state_key(path)
            if state is None:
                return None
            root = Path(path) / (info.get("module_root") or ".") / "modules"
            return state, tuple(sorted((str(f), f.stat().st_mtime_ns) for f in root.glob("*/manifest.yaml")))
        except (OSError, subprocess.SubprocessError):
            return None

    def _local_modules(self, path: str, fresh: bool = False) -> tuple[list | None, str | None]:
        """本機專案 ADF 報告的 Module（project.summarize 的 modules）。不是本機專案或沒有安裝 ADF 時 (None, None)；
        報告讀不到時 (None, 原因)。fresh=False 時沿用已算好的報告，專案有變動（換分支、拉取、改檔）才重算。"""
        if not isinstance(path, str) or path.startswith("gitlab:"):
            return None, None
        summary = None if fresh else self._reports.get(path)
        made, old = self._report_keys.get(path) or (None, None)
        if summary is not None and made is summary and old is not None:
            key = self._report_key(path, self._info.get(path) or {})
            if key is not None and key != old:
                summary = None
        if summary is None:
            info = self._project(path)
            key = self._report_key(path, info)
            if info.get("state") != "installed" or not info.get("module_root"):
                return None, None
            try:
                data = proj.raw_report(info)
            except Exception as e:  # noqa: BLE001  報告讀不到不影響看板
                return None, self._redact_obj(str(e))[:200]
            self._reports[path] = summary = proj.friendly(proj.summarize(data), info)
            self._report_keys[path] = (summary, key)
        return summary.get("modules") or [], None

    def ticket_board(self, path: str, fresh: bool = False) -> dict:
        def run(base, token, pid):
            r = tickets.board(base, token, pid)
            mmap, problem = self._module_map(path, base, token, pid, fresh is True)
            tickets.annotate(r["columns"], mmap)
            r["modules"] = {"ids": sorted(mmap) if mmap is not None else None, "problem": problem}
            return r
        return self._ticket(path, run)

    def _ticket_item(self, path: str, fn) -> dict:
        """單張議題單的操作：404 是「這張單不在了」，不是「專案不存在」。"""
        r = self._ticket(path, fn, by_id=True)
        if r.get("kind") == "not_found":
            r = {**r, "error": "找不到這張議題單，可能已被刪除"}
        return r

    @staticmethod
    def _ticket_iid(iid):
        if isinstance(iid, bool):
            return None
        try:
            return int(iid)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _ticket_bad(msg: str) -> dict:
        return {"error": msg, "kind": "invalid"}

    def ticket_detail(self, path: str, iid: int) -> dict:
        iid = self._ticket_iid(iid)
        if iid is None:
            return self._ticket_bad("議題編號不正確")
        def run(base, token, pid):
            d = tickets.detail(base, token, pid, iid)
            mmap, problem = self._module_map(path, base, token, pid)
            d["flow"] = tickets.flow(d["iid"], d.get("status"), d.get("state"), d.get("modules") or [], mmap,
                                     lambda n: tickets.ticket_open(base, token, pid, n))
            d["local_modules"] = sorted(mmap) if mmap is not None else None
            d["modules_problem"] = problem
            # 開始處理 → 交給 adf-develop（設計 13.20）：本機專案有 ADF 時用新表單；module_map 給表單判斷忙碌與接續
            d["adf_ready"] = self._adf_ready(path, mmap)
            d["module_map"] = mmap
            self._inbox_seen(base, inbox._key(d.get("project_path") or "", pid, d.get("iid")), d.get("updated_at") or "")
            return d
        return self._ticket_item(path, run)

    def ticket_chat_context(self, path: str, iid: int) -> dict:
        """在對話中討論（設計 13.15）：重新讀取單的內容，組成帶進對話的資料區塊；只接受本機專案（不接受 gitlab:<id>）。"""
        if not isinstance(path, str) or path.startswith("gitlab:"):
            return {"error": "這個專案不在 App 的專案清單，無法在對話中討論", "kind": "not_local"}
        iid = self._ticket_iid(iid)
        if iid is None:
            return self._ticket_bad("議題編號不正確")
        def run(base, token, pid):
            d = tickets.detail(base, token, pid, iid)
            return {"ok": True, "iid": d.get("iid"), "title": d.get("title", ""), "text": tickets.chat_block(d, pid)}
        return self._ticket_item(path, run)

    def _adf_ready(self, path: str, mmap: dict | None) -> bool:
        """本機專案已安裝 ADF（或已有本機報告）：「開始處理」可以交給 adf-develop。"""
        if not isinstance(path, str) or path.startswith("gitlab:"):
            return False
        if mmap is not None:
            return True
        try:
            return self._project(path).get("state") == "installed"
        except Exception:  # noqa: BLE001
            return False

    def ticket_start(self, path: str, iid: int, seen_updated_at: str, module, kind, intent, comment: str = "") -> dict:
        """開始處理 → 交給 adf-develop（設計 13.20）：寫回狀態、負責人、Module 標籤與留言，再組成帶進對話的資料區塊
        與給 adf-develop 的說明（App 不送出）。Module 目前的 Work Item 已對應這張單時改為接續。"""
        if not isinstance(path, str) or path.startswith("gitlab:"):
            return {"error": "這個專案不在 App 的專案清單，無法交給 AI", "kind": "not_local"}
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not isinstance(seen_updated_at, str) or not isinstance(comment, str):
            return self._ticket_bad("參數不正確")
        if any(x is not None and not isinstance(x, str) for x in (module, kind, intent)):
            return self._ticket_bad("參數不正確")

        def run(base, token, pid):
            tickets.check_start(module, kind, intent)
            mmap, _problem = self._module_map(path, base, token, pid)
            wi = tickets.continuing(mmap, module, n)
            k, i = (None, None) if wi else (kind, intent)
            r = tickets.act(base, token, pid, n, "start", seen_updated_at, comment,
                            module=module, start_note=tickets.start_note(module, k, i, wi))
            out = {**r, "iid": n, "prompt": tickets.start_prompt(n, module, k, i, wi), "continue": wi}
            try:  # 狀態已寫入：讀不到單的內容時仍回 ok，只是不帶資料區塊
                d = tickets.detail(base, token, pid, n)
            except gitlab.GitLabError as e:
                if e.kind == "unauthorized":
                    raise
                return {**out, "title": "", "text": None, "chat_error": f"已開始處理，但讀不到單的內容（{e.message}），這次不附上議題單"}
            return {**out, "title": d.get("title", ""), "text": tickets.chat_block(d, pid)}
        return self._ticket_item(path, run)

    def ticket_act(self, path: str, iid: int, action: str, seen_updated_at: str, comment: str = "",
                   assignee_id=None, to_status=None) -> dict:
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not isinstance(action, str) or action not in tickets.ACTIONS:
            return self._ticket_bad(tickets.INVALID_ACTION_MSG)
        if not isinstance(seen_updated_at, str) or not isinstance(comment, str):
            return self._ticket_bad("參數不正確")
        if assignee_id is not None and (isinstance(assignee_id, bool) or not isinstance(assignee_id, int)):
            return self._ticket_bad("負責人編號不正確")
        if to_status is not None and not isinstance(to_status, str):
            return self._ticket_bad("參數不正確")
        return self._ticket_item(path, lambda b, t, p: tickets.act(
            b, t, p, n, action, seen_updated_at, comment, assignee_id, to_status))

    def ticket_edit(self, path: str, iid: int, title: str, kind: str, description: str, seen_updated_at: str) -> dict:
        """編輯單的標題、類型、說明（設計 13.17）；只有待確認、退回補充的單可以改。"""
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not all(isinstance(x, str) for x in (title, kind, description, seen_updated_at)):
            return self._ticket_bad("參數不正確")
        return self._ticket_item(path, lambda b, t, p: tickets.edit(b, t, p, n, title, kind, description,
                                                                   seen_updated_at, APP_VERSION))

    def ticket_modules(self, path: str, iid: int, modules, seen_updated_at: str) -> dict:
        """改單的 Module 標籤（設計 13.19）；已結案或不處理的單不能改。"""
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not isinstance(modules, list) or not isinstance(seen_updated_at, str):
            return self._ticket_bad("參數不正確")
        return self._ticket_item(path, lambda b, t, p: tickets.set_modules(b, t, p, n, modules, seen_updated_at))

    def ticket_clean_labels(self, path: str, iid: int, seen_updated_at: str) -> dict:
        """「現在清理」：移除互斥群組多餘的標籤值（設計 13.22）。"""
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not isinstance(seen_updated_at, str):
            return self._ticket_bad("參數不正確")
        return self._ticket_item(path, lambda b, t, p: tickets.clean_labels(b, t, p, n, seen_updated_at))

    # ---- 議題單自動回填進度（設計 13.21）----
    SYNC_FETCH_SECS = 300

    def _sync_file(self) -> Path:
        return config.app_dir() / "ticket-sync.json"

    def _sync_skipped(self, base: str, pid: str) -> list[str]:
        d = config.load_json(self._sync_file(), {})
        v = d.get(f"{base}|{pid}") if isinstance(d, dict) else None
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    def _sync_gate(self, path: str) -> str | None:
        """能不能回填：本機要與 GitLab 同步（目前分支有上游、不落後；fetch 5 分鐘內最多一次）。不能時回原因。"""
        if not gitops.is_repo(path):
            return ticket_sync.NOT_SYNCED_MSG
        last = self._sync_fetched.get(path)
        if last is None or time.monotonic() - last > self.SYNC_FETCH_SECS:
            if not self._git_call(path, gitops.fetch).get("ok"):
                return ticket_sync.NOT_SYNCED_MSG
            self._sync_fetched[path] = time.monotonic()
        st = gitops.status(path)
        if st.get("error") or st.get("detached") or not st.get("upstream") or st.get("behind"):
            return ticket_sync.NOT_SYNCED_MSG
        return None

    def _sync_entries(self, path: str, base: str, token: str, pid: str, fresh: bool) -> tuple[dict, str | None]:
        mods, problem = self._local_modules(path, fresh)
        if not mods:
            return {}, problem
        prefix = ""
        if tickets.wi_needs_prefix(mods):
            try:
                prefix = tickets.read_config(base, token, pid)["config"].get("ticket_prefix") or ""
            except gitlab.GitLabError as e:
                if e.kind == "unauthorized":
                    raise
        return ticket_sync.entries_by_ticket(mods, prefix), None

    @staticmethod
    def _sync_view(p: dict) -> dict:
        return {"iid": p["iid"], "title": p.get("title", ""), "updated_at": p["updated_at"],
                "events": [{"id": e["id"], "kind": e["kind"], "text": e["text"], "note": e["write_note"]} for e in p["events"]],
                "status": ({k: p["status"][k] for k in ("id", "text", "needs")} if p["status"] else None)}

    def ticket_sync_check(self, path: str, fresh: bool = False) -> dict:
        """依本機 ADF 報告算出可回填的進度；模式 preview 回清單，auto 直接寫入（設計 13.21）。"""
        mode = self._store.settings.get("ticket_sync")
        mode = mode if mode in ticket_sync.MODES else ticket_sync.DEFAULT_MODE
        if mode == "off" or not isinstance(path, str) or path.startswith("gitlab:"):
            return {"ok": True, "state": "off", "mode": mode}

        def run(base, token, pid):
            by_iid, problem = self._sync_entries(path, base, token, pid, fresh is True)
            if not by_iid:
                return {"ok": True, "state": "none", "mode": mode, "reason": problem}
            why = self._sync_gate(path)
            if why:
                return {"ok": True, "state": "blocked", "mode": mode, "reason": why}
            skipped = self._sync_skipped(base, pid)
            plans, errors = ticket_sync.collect(base, token, pid, by_iid, APP_VERSION, skipped)
            if mode == "preview" or not plans:
                return {"ok": True, "state": "preview" if plans else "none", "mode": mode,
                        "items": [self._sync_view(p) for p in plans], "errors": errors}
            applied, failed = [], list(errors)
            for p in plans:
                r = ticket_sync.write(base, token, pid, p["iid"], by_iid[p["iid"]], ticket_sync.item_ids(p), p["updated_at"],
                                      APP_VERSION, skipped)
                (applied if r.get("ok") else failed).append(
                    {**self._sync_view(p), "error": r.get("error")} if not r.get("ok") else self._sync_view(p))
            return {"ok": True, "state": "applied", "mode": mode, "items": applied, "errors": [
                {"iid": f["iid"], "error": f.get("error") or "回填失敗"} for f in failed]}
        return self._ticket(path, run)

    def ticket_sync_apply(self, path: str, items) -> dict:
        """items：[{iid, ids, seen_updated_at}]；只寫勾選的事件。"""
        if not isinstance(items, list) or not all(isinstance(i, dict) and self._ticket_iid(i.get("iid")) is not None
                                                  and isinstance(i.get("ids"), list) and isinstance(i.get("seen_updated_at"), str)
                                                  for i in items):
            return self._ticket_bad("參數不正確")

        def run(base, token, pid):
            why = self._sync_gate(path)
            if why:
                return {"error": why, "kind": "not_synced"}
            by_iid, _problem = self._sync_entries(path, base, token, pid, False)
            skipped = self._sync_skipped(base, pid)
            results = []
            for i in items:
                iid = self._ticket_iid(i["iid"])
                if iid not in by_iid:
                    results.append({"iid": iid, "ok": False, "error": "本機已經沒有這張單對應的 Work Item", "written": []})
                    continue
                r = ticket_sync.write(base, token, pid, iid, by_iid[iid], [x for x in i["ids"] if isinstance(x, str)],
                                      i["seen_updated_at"], APP_VERSION, skipped)
                results.append({"iid": iid, **r})
            return {"ok": True, "results": results}
        return self._ticket(path, run)

    def ticket_sync_skip(self, path: str, ids) -> dict:
        """「這次略過」：事件 id 記在本機，之後不再提示（有新的事件才會再出現）。"""
        if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
            return self._ticket_bad("參數不正確")

        def run(base, token, pid):
            f = self._sync_file()
            d = config.load_json(f, {})
            d = d if isinstance(d, dict) else {}
            key = f"{base}|{pid}"
            cur = [x for x in d.get(key, []) if isinstance(x, str)] if isinstance(d.get(key), list) else []
            d[key] = (cur + [x for x in ids if x not in cur])[-500:]
            config.save_json(f, d)
            return {"ok": True}
        return self._ticket(path, run)

    def ticket_members(self, path: str, query: str = "") -> dict:
        if not isinstance(query, str):
            return self._ticket_bad("參數不正確")
        return self._ticket(path, lambda b, t, p: {"members": tickets.members(b, t, p, query)}, by_id=True)

    def ticket_assign(self, path: str, iid: int, assignee_id) -> dict:
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if assignee_id is not None and (isinstance(assignee_id, bool) or not isinstance(assignee_id, int)):
            return self._ticket_bad("負責人編號不正確")
        return self._ticket_item(path, lambda b, t, p: tickets.assign(b, t, p, n, assignee_id))

    def ticket_comment(self, path: str, iid: int, body: str) -> dict:
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not isinstance(body, str):
            return self._ticket_bad("留言內容不正確")
        return self._ticket_item(path, lambda b, t, p: tickets.comment(b, t, p, n, body))

    # ---- 整理成 ADF 說法、給外部的回覆（設計 13.26）----
    def _gl_user_name(self, base: str) -> str:
        """寫進「○○確認」的名字：GitLab 連線時記下的使用者名稱，沒有時用設定的名字。"""
        u = (gitlab._load_cache(base) or {}).get("user") or {}
        return u.get("name") or u.get("username") or self._store.settings.get("user_name") or ""

    def _assist_agent(self) -> tuple[dict, str | None]:
        """目前選的 AI（一次性呼叫用）；未選、未安裝或未登入時拋 RuntimeError。"""
        s = self._store.settings
        defn = next((a for a in agents() if a["id"] == s.get("agent")), None)
        if not defn:
            raise RuntimeError("請先選擇 AI")
        if not defn["available"]:
            raise RuntimeError(f"{defn['label']} 尚未安裝或無法使用。{defn.get('hint', '')}")
        if (self._auth.get(defn["id"]) or {}).get("status") == "logged_out":
            raise RuntimeError(f"目前選的 AI「{defn['label']}」尚未登入")
        return defn, (s.get("models") or {}).get(defn["id"]) or None

    def _assist_start(self, prepare) -> dict:
        """背景執行：prepare() 整理資料（可能讀 GitLab 與本機報告）→ 一次性 AI 呼叫 → finish(文字)。
        prepare 回 {error, kind} 或 {system, prompt, task, mock, finish}。"""
        try:
            defn, model = self._assist_agent()
        except RuntimeError as e:
            return {"error": str(e), "kind": "agent"}
        job = uuid.uuid4().hex
        st = {"done": False, "phase": "prepare", "cancel": False, "cancel_fn": None, "result": None, "agent": defn["label"]}
        with self._lock:
            for k in [k for k, v in self._assist_jobs.items() if v["done"]][:-4]:
                del self._assist_jobs[k]
            self._assist_jobs[job] = st

        def work():
            try:
                p = prepare()
                if p.get("error"):
                    r = p
                elif st["cancel"]:
                    r = {"cancelled": True}
                else:
                    st["phase"] = "ai"
                    text = oneshot.run(defn, model, p["system"], p["prompt"], st, p.get("task", ""), p.get("mock"))
                    r = {"ok": True, **p["finish"](text)}
            except oneshot.OneshotError as e:
                r = {"cancelled": True} if e.kind == "cancelled" else {"error": str(e), "kind": e.kind}
            except Exception as e:  # noqa: BLE001
                r = {"error": str(e) or type(e).__name__, "kind": "error"}
            st.update(result=self._redact_obj(r), done=True)
        threading.Thread(target=work, daemon=True).start()
        return {"job": job, "agent": defn["label"]}

    def ticket_assist_poll(self, job: str) -> dict:
        st = self._assist_jobs.get(job) if isinstance(job, str) else None
        if st is None:
            return {"done": True, "error": "找不到這次 AI 呼叫，請再試一次", "kind": "error"}
        if not st["done"]:
            return {"done": False, "phase": st["phase"]}
        return {"done": True, **(st["result"] or {})}

    def ticket_assist_cancel(self, job: str) -> dict:
        st = self._assist_jobs.get(job) if isinstance(job, str) else None
        if st is not None and not st["done"]:
            st["cancel"] = True
            fn = st.get("cancel_fn")
            if fn:
                fn()
        return {"ok": True}

    def ticket_assist_adf(self, path: str, payload: dict) -> dict:
        """整理成 ADF 說法（第 11 項）。payload = {mode: "form", kind, title, form}（提出需求表單）
        或 {mode: "ticket", iid}（待確認、退回補充的單）。回 {job}；結果以 ticket_assist_poll 取得。"""
        if self._store.settings.get("role") not in assist.ADF_ROLES:
            return self._ticket_bad("「整理成 ADF 說法」給角色是 PM、SA 時使用")
        if not isinstance(payload, dict) or payload.get("mode") not in ("form", "ticket"):
            return self._ticket_bad("參數不正確")
        if not isinstance(path, str) or path.startswith("gitlab:"):
            return {"error": "這個專案不在 App 的專案清單，無法整理成 ADF 說法", "kind": "not_local"}
        if payload["mode"] == "form":
            kind, title = payload.get("kind"), payload.get("title")
            if kind not in assist.ADF_TYPES:
                return self._ticket_bad("只有需求、問題單可以整理成 ADF 說法")
            if not isinstance(title, str):
                return self._ticket_bad("參數不正確")
            try:
                t = assist.adf_input_form(kind, title.strip(), payload.get("form") if isinstance(payload.get("form"), dict) else {})
            except ValueError as e:
                return self._ticket_bad(str(e))
            fetch = lambda: t  # noqa: E731
        else:
            n = self._ticket_iid(payload.get("iid"))
            if n is None:
                return self._ticket_bad("議題編號不正確")

            def fetch():
                r = self._ticket_item(path, lambda b, tk, p: {"ok": True, "d": tickets.detail(b, tk, p, n)})
                if r.get("error"):
                    return r
                d = r["d"]
                if not tickets._editable(d.get("status"), d.get("state")):
                    return {"error": "只有待確認、退回補充的單可以整理成 ADF 說法", "kind": "invalid_action"}
                if d.get("type") not in assist.ADF_TYPES:
                    return {"error": "只有需求、問題單可以整理成 ADF 說法", "kind": "invalid"}
                return assist.adf_input_ticket(d)

        def prepare():
            t = fetch()
            if t.get("error"):
                return t
            mods, problem = self._local_modules(path)
            ids = [m.get("id") for m in mods or [] if isinstance(m.get("id"), str)] if mods is not None else None
            try:
                gloss = self._gloss(path)
            except Exception:  # noqa: BLE001  詞彙表讀不到時不帶
                gloss = {}
            return {"system": assist.ADF_SYSTEM, "prompt": assist.adf_prompt(t, mods, gloss), "task": "adf",
                    "mock": {"modules": ids or [], "title": t.get("title"), "type": t.get("type")},
                    "finish": lambda text: {"result": assist.parse_adf(text, ids), "local_modules": ids, "modules_problem": problem}}
        return self._assist_start(prepare)

    def ticket_adf_apply(self, path: str, iid: int, seen_updated_at: str, adf) -> dict:
        """把確認過的 ADF 說法寫進待確認、退回補充的單（說明段落、結構區塊、Module 標籤，一次 PUT）。"""
        if self._store.settings.get("role") not in assist.ADF_ROLES:
            return self._ticket_bad("「整理成 ADF 說法」給角色是 PM、SA 時使用")
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not isinstance(seen_updated_at, str):
            return self._ticket_bad("參數不正確")
        try:
            a = assist.check_adf(adf)
        except ValueError as e:
            return self._ticket_bad(str(e))

        def run(b, t, p):
            who = self._gl_user_name(b)
            meta = assist.adf_meta(a, who, datetime.now().astimezone().isoformat(timespec="seconds"))
            return tickets.apply_adf(b, t, p, n, assist.put_section, assist.section(a, who), meta, a["modules"],
                                     seen_updated_at, APP_VERSION)
        return self._ticket_item(path, run)

    def ticket_reply_facts(self, path: str, iid: int) -> dict:
        """給外部的回覆（第 13 項）：重新讀取單，回回覆用的資料（只有設計 13.26.3 列的欄位）、預選的回覆類型，
        以及規則檢查用的內部名稱（本機 Module ID、GitLab 主機，不給 AI）。"""
        if self._store.settings.get("role") != "pm":
            return self._ticket_bad("「給外部的回覆」給角色是 PM 時使用")
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")

        def run(b, t, p):
            d = tickets.detail(b, t, p, n)
            mmap, _problem = self._module_map(path, b, t, p)
            try:
                prefix = tickets.read_config(b, t, p)["config"].get("ticket_prefix") or ""
            except gitlab.GitLabError as e:
                if e.kind == "unauthorized":
                    raise
                prefix = ""
            host = urllib.parse.urlsplit(b).hostname or ""
            return {"ok": True, "facts": assist.reply_facts(d, mmap, prefix),
                    "kinds": [{"id": k, "name": v} for k, v in assist.REPLY_KINDS], "default_kind": assist.reply_default(d.get("status")),
                    "tones": [{"id": k, "name": v} for k, v in assist.TONES.items()],
                    "check_words": sorted(set(mmap or {}) | ({host} if host else set()) | set(d.get("modules") or [])),
                    "allow_words": [assist.reply_facts(d, None, prefix)["no"]]}
        return self._ticket_item(path, run)

    def ticket_reply_template(self, facts, kind: str, eta: str, note: str, tone: str) -> dict:
        try:
            return {"ok": True, "text": assist.template(assist.clean_facts(facts), kind, eta, note, tone)}
        except ValueError as e:
            return self._ticket_bad(str(e))

    def ticket_assist_reply(self, facts, kind: str, eta: str, note: str, tone: str, draft: str) -> dict:
        """「用 AI 改寫」：只把回覆用的資料、PM 填的欄位與目前的範本交給 AI。回 {job}。"""
        if self._store.settings.get("role") != "pm":
            return self._ticket_bad("「給外部的回覆」給角色是 PM 時使用")
        if not isinstance(draft, str) or len(draft) > assist.REPLY_TEXT_MAX:
            return self._ticket_bad(f"回覆不可超過 {assist.REPLY_TEXT_MAX} 字")
        f = assist.clean_facts(facts)
        try:
            prompt = assist.reply_prompt(f, kind, eta, note, tone, draft)
        except ValueError as e:
            return self._ticket_bad(str(e))
        return self._assist_start(lambda: {"system": assist.REPLY_SYSTEM, "prompt": prompt, "task": "reply",
                                           "mock": {"draft": draft}, "finish": lambda text: {"text": assist.parse_reply(text)}})

    def ticket_reply_check(self, text: str, words=None, allow=None) -> dict:
        """規則檢查；words 是內部名稱，allow 是這張單的單號（本來就要給外部看）。"""
        if not isinstance(text, str):
            return self._ticket_bad("參數不正確")
        w = [x for x in words if isinstance(x, str)] if isinstance(words, list) else []
        a = [x for x in allow if isinstance(x, str)] if isinstance(allow, list) else []
        return {"ok": True, "marks": assist.external_check(text[:assist.REPLY_TEXT_MAX * 2], w, a)}

    def ticket_reply_log(self, path: str, iid: int, text: str, requester=None) -> dict:
        """在單上留言記錄這次對外回覆（選用）。"""
        n = self._ticket_iid(iid)
        if n is None:
            return self._ticket_bad("議題編號不正確")
        if not isinstance(text, str) or not text.strip():
            return self._ticket_bad("回覆內容是空的")
        body = assist.reply_log(text, requester if isinstance(requester, dict) else None)
        if len(body) > tickets.NOTE_MAX:
            return self._ticket_bad(f"留言不可超過 {tickets.NOTE_MAX} 字")
        return self._ticket_item(path, lambda b, t, p: tickets.comment(b, t, p, n, body))

    # ---- 收件匣（設計 13.18）----
    def _inbox_load(self) -> dict:
        d = config.load_json(self._store.dir / "inbox.json", {})
        return d if isinstance(d, dict) else {}

    def _inbox_save(self, d: dict) -> None:
        try:
            config.save_json(self._store.dir / "inbox.json", d)
        except OSError:  # 已讀位置寫不進去不影響畫面
            pass

    def _inbox_seen(self, base: str, key: str, updated_at: str) -> None:
        d = self._inbox_load()
        cur = d.get(base) if isinstance(d.get(base), dict) else None
        if cur is None:  # 這台 GitLab 還沒查過收件匣：第一次查時會建立基準
            return
        d[base] = inbox.mark_seen(cur, key, updated_at)
        self._inbox_save(d)

    def ticket_cross_board(self) -> dict:
        """跨專案看板（設計 13.24）：加入 App、origin 在這台 GitLab 的專案的未關閉議題單。
        卡片的 target 是開啟用的路徑：本機有這個專案時用本機專案，否則「gitlab:<專案編號>」。"""
        try:
            base, token = gitlab.connected(self._store.settings)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                return {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
            return {"error": self._redact_obj(e.message), "kind": "not_connected"}
        except Exception as e:  # noqa: BLE001
            return {"error": self._redact_obj(str(e)) or type(e).__name__, "kind": "error"}
        pids, local = self._gl_pids(base)
        try:
            r = tickets.cross_board(base, token, pids)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                gitlab.mark_invalid(base)
                return {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
            return {"error": self._redact_obj(e.message), "kind": e.kind}
        except Exception as e:  # noqa: BLE001
            return {"error": self._redact_obj(str(e)) or type(e).__name__, "kind": "error"}
        for col in r["columns"]:
            for k in col["cards"]:
                k["target"] = local.get(k["project_path"].lower()) or (f"gitlab:{int(k['project_id'])}" if k.get("project_id") is not None else "")
        return self._redact_obj({"ok": True, "types": dict(tickets.TYPES), "role": self._ticket_role(), **r})

    def _gl_pids(self, base: str) -> tuple[list[str], dict[str, str]]:
        """加入 App、origin 在這台 GitLab 的專案 → (GitLab 專案路徑, {小寫路徑: 本機路徑})。"""
        local: dict[str, str] = {}
        pids: list[str] = []
        for p in self._store.projects:
            try:
                pid = gitlab.project_path(base, gitops.remote_url(p["path"]))
            except Exception:  # noqa: BLE001  單一專案讀不到 origin 就略過
                pid = None
            if pid:
                pids.append(pid)
                local.setdefault(pid.lower(), p["path"])
        return pids, local

    # ---- 議題統計（設計 13.25）：背景執行，畫面以 ticket_stats_poll 查進度 ----
    def ticket_stats_start(self, days: int = stats.DEFAULT_PERIOD, projects: list | None = None) -> dict:
        """開始統計。projects：要統計的 GitLab 專案路徑（None 表示全部）；回 {job, all_projects}。"""
        try:
            base, token = gitlab.connected(self._store.settings)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                return {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
            return {"error": self._redact_obj(e.message), "kind": "not_connected"}
        except Exception as e:  # noqa: BLE001
            return {"error": self._redact_obj(str(e)) or type(e).__name__, "kind": "error"}
        pids, _local = self._gl_pids(base)
        seen: set = set()
        all_p = [p for p in pids if not (p.lower() in seen or seen.add(p.lower()))]
        want = {x.lower() for x in projects if isinstance(x, str)} if isinstance(projects, list) else None
        chosen = [p for p in all_p if want is None or p.lower() in want]
        days = days if days in stats.PERIODS else stats.DEFAULT_PERIOD
        job = uuid.uuid4().hex
        st = {"done": False, "phase": "issues", "n": 0, "total": 0, "cancel": False, "result": None,
              "all_projects": all_p, "base": base}
        with self._lock:
            for k in [k for k, v in self._stats_jobs.items() if v["done"]][:-4]:  # 只留最近幾次的結果（匯出用）
                del self._stats_jobs[k]
            self._stats_jobs[job] = st
        threading.Thread(target=self._stats_run, args=(st, base, token, chosen, days), daemon=True).start()
        return {"job": job, "all_projects": all_p, "days": days}

    def _stats_run(self, st: dict, base: str, token: str, pids: list[str], days: int) -> None:
        def prog(phase, n, total):
            st.update(phase=phase, n=n, total=total)
        try:
            r = stats.collect(base, token, pids, days, cache=self._stats_cache, progress=prog, cancelled=lambda: st["cancel"])
            r = {"ok": True, "types": dict(tickets.TYPES), **r}
        except stats.Cancelled:
            r = {"cancelled": True}
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                gitlab.mark_invalid(base)
                r = {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
            else:
                r = {"error": e.message, "kind": e.kind}
        except Exception as e:  # noqa: BLE001
            r = {"error": str(e) or type(e).__name__, "kind": "error"}
        st.update(result=r, done=True)

    def ticket_stats_poll(self, job: str) -> dict:
        st = self._stats_jobs.get(job)
        if st is None:
            return {"done": True, "error": "找不到這次統計，請重新統計", "kind": "error"}
        if not st["done"]:
            return {"done": False, "phase": st["phase"], "n": st["n"], "total": st["total"]}
        r = st["result"] or {}
        return self._redact_obj({"done": True, "all_projects": st["all_projects"], **r})

    def ticket_stats_cancel(self, job: str) -> dict:
        st = self._stats_jobs.get(job)
        if st is not None:
            st["cancel"] = True
        return {"ok": True}

    def _stats_save_path(self, default_name: str) -> str | None:
        """存檔視窗（自測時換成固定路徑）。"""
        if not self._window:
            return None
        r = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=default_name,
                                            file_types=("CSV (*.csv)",))
        if isinstance(r, (list, tuple)):
            r = r[0] if r else None
        return r or None

    def ticket_stats_export(self, job: str) -> dict:
        """匯出明細與彙總兩個 CSV（UTF-8 BOM）：明細存到選的位置，彙總存在同一個資料夾、檔名加「_彙總」。"""
        st = self._stats_jobs.get(job)
        r = (st or {}).get("result") or {}
        if not r.get("ok"):
            return {"error": "沒有可以匯出的統計結果，請重新統計"}
        stamp = datetime.now().strftime("%Y%m%d")
        target = self._stats_save_path(f"議題統計_{r['days']}天_{stamp}.csv")
        if not target:
            return {"cancelled": True}
        p = Path(target)
        if p.suffix.lower() != ".csv":
            p = p.with_name(p.name + ".csv")
        summary = p.with_name(p.stem + "_彙總.csv")
        try:
            p.write_text(self._redact_obj(stats.detail_csv(r)), encoding="utf-8", newline="")
            summary.write_text(self._redact_obj(stats.summary_csv(r)), encoding="utf-8", newline="")
        except OSError as e:
            return {"error": f"無法寫入檔案：{e}"}
        return {"ok": True, "files": [str(p), str(summary)]}

    def inbox(self) -> dict:
        """收件匣：依角色的分組與未讀數；沒有 GitLab 設定時 configured=False。"""
        try:
            base, token = gitlab.connected(self._store.settings)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                return {"error": gitlab.INVALID_MSG, "unauthorized": True}
            return {"configured": False, "groups": [], "unread": 0, "count": 0}
        except Exception as e:  # noqa: BLE001
            return {"error": self._redact_obj(str(e)) or type(e).__name__}
        role = self._store.settings.get("role") or ""
        local: dict[str, str] = {}  # GitLab 專案路徑（小寫）→ 本機專案：收件匣的單改用本機專案開啟（設計 13.20）
        pids: list[str] = []
        for p in self._store.projects:
            try:
                pid = gitlab.project_path(base, gitops.remote_url(p["path"]))
            except Exception:  # noqa: BLE001  單一專案讀不到 origin 就略過
                pid = None
            if pid:
                pids.append(pid)
                local.setdefault(pid.lower(), p["path"])
        if not set(inbox.groups_for(role)) - set(inbox.BASE_GROUPS):
            pids = []
        try:
            res = inbox.collect(base, token, role, pids)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                gitlab.mark_invalid(base)
                return {"error": gitlab.INVALID_MSG, "unauthorized": True}
            return {"error": self._redact_obj(e.message)}
        except Exception as e:  # noqa: BLE001  pywebview 不該收到例外
            return {"error": self._redact_obj(str(e)) or type(e).__name__}
        for g in res["groups"]:
            for x in g["items"]:
                x["local_path"] = local.get((x.get("project_path") or "").lower())
        d = self._inbox_load()
        res, d[base] = inbox.mark_unread(res, d.get(base) if isinstance(d.get(base), dict) else None)
        self._inbox_save(d)
        return self._redact_obj({"configured": True, **res})

    def inbox_seen(self, items: list) -> dict:
        """標為已讀：items = [{key, updated_at}]（「全部標為已讀」或點開一列）。"""
        if not isinstance(items, list) or len(items) > inbox.SEEN_MAX:
            return self._ticket_bad("參數不正確")
        try:
            base, _token = gitlab.connected(self._store.settings)
        except Exception:  # noqa: BLE001
            return {"ok": False}
        d = self._inbox_load()
        cur = d.get(base) if isinstance(d.get(base), dict) else {}
        for x in items:
            if isinstance(x, dict):
                cur = inbox.mark_seen(cur, x.get("key"), x.get("updated_at"))
        d[base] = cur
        self._inbox_save(d)
        return {"ok": True}

    def my_todos(self) -> dict:
        """指派給我的未關閉議題單（全站）；沒有 GitLab 設定時 configured=False。"""
        try:
            base, token = gitlab.connected(self._store.settings)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                return {"error": gitlab.INVALID_MSG, "unauthorized": True}
            return {"configured": False, "items": [], "count": 0}
        except Exception as e:  # noqa: BLE001
            return {"error": self._redact_obj(str(e)) or type(e).__name__}
        try:
            items = tickets.my_todos(base, token)
        except gitlab.GitLabError as e:
            if e.kind == "unauthorized":
                gitlab.mark_invalid(base)
                return {"error": gitlab.INVALID_MSG, "unauthorized": True}
            return {"error": self._redact_obj(e.message)}
        except Exception as e:  # noqa: BLE001  pywebview 不該收到例外
            return {"error": self._redact_obj(str(e)) or type(e).__name__}
        return self._redact_obj({"configured": True, "items": items, "count": len(items)})

    def push_followups(self, path: str, iids: list[int]) -> dict:
        if not isinstance(iids, list) or any(self._ticket_iid(x) is None for x in iids):
            return self._ticket_bad("參數不正確")
        ids = list(dict.fromkeys(self._ticket_iid(x) for x in iids))
        return self._ticket(path, lambda b, t, p: tickets.followups(b, t, p, ids), by_id=True)

    def ticket_setup_labels(self, path: str) -> dict:
        return self._ticket(path, lambda b, t, p: {
            "results": tickets.ensure_labels(b, t, p, [x["name"] for x in tickets.all_labels()])})

    def ticket_setup_board(self, path: str) -> dict:
        return self._ticket(path, tickets.create_board)

    # ---- GitLab（設計 13.10）----
    def _gl(self, fn) -> dict:
        try:
            return self._redact_obj(fn())
        except gitlab.GitLabError as e:
            return {"error": self._redact_obj(e.message), "kind": e.kind}

    def gitlab_status(self) -> dict:
        def run():
            st = gitlab.status(self._store.settings)
            st["token_page"] = gitlab.token_page_url(st["url"]) if st.get("url") else ""
            return st
        return self._status_safe(run)

    def _status_safe(self, fn) -> dict:
        try:
            return self._gl(fn)
        except Exception as e:  # noqa: BLE001  pywebview 不該收到例外
            return {"error": self._redact_obj(str(e)) or type(e).__name__, "kind": "error"}

    def gitlab_set_url(self, url: str) -> dict:
        if (os.environ.get("ADF_DESKTOP_GITLAB_URL") or "").strip():
            return {"error": "由環境參數指定，不能修改"}
        try:
            url = gitlab.validate_url(url) if (url or "").strip() else ""
        except gitlab.GitLabError as e:
            return {"error": e.message, "kind": e.kind}
        try:
            old, _ = gitlab.base_url(self._store.settings)
        except gitlab.GitLabError:
            old = ""
        if old and old != url:  # 換位址：舊位址的 token 不再有用，從鑰匙圈移除
            gitlab.disconnect(self._store.settings)
        self._store.update_settings({"gitlab_url": url})
        return {"ok": True, "status": self.gitlab_status()}

    def gitlab_connect(self, token: str) -> dict:
        return self._gl(lambda: gitlab.connect(self._store.settings, token))

    def gitlab_disconnect(self) -> dict:
        def run():
            gitlab.disconnect(self._store.settings)
            return {"ok": True}
        return self._status_safe(run)

    def gitlab_test(self) -> dict:
        return {"steps": self._redact_obj(gitlab.test_connection(self._store.settings))}

    def gitlab_projects(self, search: str = "", page: int = 1) -> dict:
        local = {}
        for p in self._store.projects:
            if not Path(p["path"]).is_dir():  # 資料夾被刪或移走：略過，不讓整個清單失敗
                continue
            r = gitops.remote_url(p["path"])
            if r:
                local[gitops.normalize_remote(r)] = p["path"]
        return self._gl(lambda: gitlab.projects(self._store.settings, search, page, local))

    def gitlab_clone(self, http_url: str, parent: str, name: str = "") -> dict:
        parent = parent or self._store.settings["workspace"]
        t = gitops.clone_target(parent, name, http_url)
        if not t.get("ok"):
            return t
        env = gitlab.git_env(self._store.settings, http_url)
        if env is None:
            why = self._no_env(http_url)
            if why:
                return why
            return {"error": "尚未連線 GitLab，或這個專案不在已設定的 GitLab 上", "kind": "config"}
        job = uuid.uuid4().hex
        gitops.clone_start(job, http_url, t["target"], env=env)
        return {"job": job}

    def _clone_error(self, stderr: str) -> dict:
        text = gitlab.redact(stderr or "", self._store.settings).strip()
        if gitops.is_cert_error(text):
            return {"error": gitlab.CERT_MSG, "kind": "cert"}
        if gitops.is_auth_error(text):
            try:
                base, _ = gitlab.base_url(self._store.settings)
            except gitlab.GitLabError:
                base = ""
            if base:
                gitlab.mark_invalid(base)
            return {"error": gitlab.INVALID_MSG, "kind": "unauthorized"}
        if (re.search(r"error:\s*40[34]\b|HTTP 40[34]\b|repository '.*' not found", text)
                or "could not be found or you don't have permission" in text):
            return {"error": "你沒有這個專案的程式碼讀取權限，請專案的 Maintainer 確認你的成員角色", "kind": "forbidden"}
        return {"error": text[-1500:] or "clone 失敗"}

    def gitlab_clone_poll(self, job: str) -> dict:
        r = gitops.clone_job(job)
        if not r.get("done"):
            return {"done": False}
        if not r.get("ok"):
            return {"done": True, "ok": False, **self._clone_error(r.get("error") or "")}
        path = r["path"]
        self._store.update_settings({"workspace": str(Path(path).parent)})
        self._store.add_project(path)
        return {"done": True, "ok": True, "project": self._project(path)}

    def gitlab_clone_cancel(self, job: str) -> dict:
        gitops.clone_cancel(job)
        return {"ok": True}

    def gitlab_add_existing(self, path: str) -> dict:
        if not path or not Path(path).is_dir() or not gitops.is_repo(path):
            return {"error": f"找不到專案資料夾：{path}"}
        entry = self._store.add_project(path)
        self._store.update_settings({"workspace": str(Path(entry["path"]).parent)})
        return self._project(entry["path"])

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
        return prompts.module_prompt(module_id, self._store.settings.get("role", "pm"))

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
                ctx = lambda settings, _p=path, _k=defn["kind"]: self._context(_p, settings, _k)  # noqa: E731
                self._agents[key] = make_agent(defn, path, model, ctx)
        return self._agents[key]

    def _context(self, path: str, settings: dict, kind: str) -> str:
        info = dict(self._info.get(path) or self._project(path))
        info["gitlab_push"] = self._gitlab_push(path, settings)
        info["gitlab_remote"] = bool(self._gitlab_base_of(gitops.remote_url(path)))
        info["packs"] = packs.active(settings, path)
        role = settings.get("role", "pm")
        info["role_guide"] = ((self._remote.active() or {}).get("role_guide") or {}).get(role)
        pf = portfolio.latest() if role == "pm" else None
        if pf:
            info["portfolio"] = {"file": str(portfolio.latest_file()), "generated_at": pf["generated_at"], "projects": len(pf["projects"])}
        return prompts.context(info, settings, self._gloss(path), kind)

    def send(self, path: str, text: str) -> dict:
        if path in self._updating:
            return {"error": "正在安裝或更新 ADF，完成後才能送出訊息"}
        called = re.match(r"/(adf-[A-Za-z0-9_-]+)(?=\s|$)", text.strip())
        reason = roles.deny_reason(self._store.settings.get("role"), called.group(1)) if called else ""
        if reason:  # 直接輸入 /adf-xxx 不經 Skill 工具的檢查，送出前先說明（設計 13.3）
            return {"error": reason + "如果這是你的工作，請先在左下角「設定」調整「我的角色」。", "kind": "role"}
        mine = re.match(r"/([a-z0-9-]+):([a-z0-9_-]+)(?=\s|$)", text.strip())
        if mine and mine.group(1) in packs.installed():  # 沒有啟用的個人 Skill：AI 不認得，送出前先說明（設計 13.4）
            if not packs.skill_path(packs.active(self._store.settings, path), mine.group(0)[1:]):
                return {"error": f"個人 Skill「{mine.group(0)[1:]}」目前沒有啟用。請到左下角「設定」的「我的 Skill」檢查啟用狀態、適用的角色與專案。", "kind": "role"}
        agent_id = self._store.settings.get("agent")
        if next((a for a in agents() if a["id"] == agent_id), {}).get("kind") == "acp":
            text = prompts.skill_for_acp(text, packs.active(self._store.settings, path))  # ACP 代理不認得 /<name>，改成明確的請求；Claude 代理維持原樣
        if (self._auth.get(agent_id) or {}).get("status") == "logged_out":
            return {"error": "目前選的 AI 尚未登入", "auth": agent_id}
        try:
            agent = self._agent(path)
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}
        with self._lock:  # 與 adf_update 的專案鎖互斥：更新開始後不再送出，送出後更新的前置檢查會看到 busy
            if path in self._updating:
                return {"error": "正在安裝或更新 ADF，完成後才能送出訊息"}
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
