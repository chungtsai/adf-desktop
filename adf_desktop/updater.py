"""一鍵更新 ADF（設計 12.1）：前置檢查 → 下載目標 tag 的官方更新腳本 → 執行並串流輸出 → 保存記錄。

更新的判斷、備份、比對、VERIFY 與失敗還原全部由官方 update.sh／update.ps1 負責；App 不另抄規則，只做：
- 前置檢查（不通過就不執行）：AI 沒有在處理、Skill 目錄／skills-lock.json／.adf/ 沒有未提交修改、
  目前安裝通過 project.mjs VERIFY（失敗時不提供 --force，請工程師處理）。
- 腳本一律下載目標 tag 的版本到 ~/.adf-desktop/cache/<tag>/（不從 main、不 curl | bash）。
- 輸出以 job 事件（start／line／end）即時送給畫面，完整記錄存在 ~/.adf-desktop/logs/。
App 不 commit、不 push；成功後只提供建議的提交訊息。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import gitops, versions
from .config import app_dir

WATCH = (".claude/skills", ".agents/skills", "skills-lock.json", ".adf")
SCRIPTS = {"posix": "scripts/update.sh", "nt": "scripts/update.ps1"}
LOG_KEEP = 50


def script_rel() -> str:
    return SCRIPTS["nt" if os.name == "nt" else "posix"]


def commit_message(tag: str) -> str:
    return f"chore: 更新 ADF 至 {tag}"


# ---- 前置檢查 ----
def dirty_files(project: str | Path) -> list[str] | None:
    """WATCH 範圍內未提交的修改（含未追蹤）；不是 git 專案回傳 None。"""
    if not gitops.is_repo(project):
        return None
    p = gitops._git(["status", "--porcelain=v1", "--untracked-files=all", "--", *WATCH], cwd=project)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or "git status 失敗")
    return [ln[3:] for ln in p.stdout.splitlines() if ln.strip()]


def verify(info: dict) -> tuple[bool, str]:
    tool = Path(info["path"]) / info["skills_dir"] / "adf-project-install/scripts/project.mjs"
    try:
        p = subprocess.run(["node", str(tool), "VERIFY", info["path"]], cwd=info["path"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=180, **gitops.NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return p.returncode == 0, (p.stderr or p.stdout).strip()[-1500:]


def runner_cmd(script: Path, project: str, tag: str) -> list[str]:
    if os.name == "nt":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Project", project, "-Version", tag, "-Yes"]
    return ["bash", str(script), "--project", project, "--version", tag, "--yes"]


def precheck(info: dict, tag: str, busy: bool) -> list[dict]:
    """不通過的原因清單（空＝可以更新）。每項 {code, text, detail?}；依序全部檢查，一次說明。"""
    reasons: list[dict] = []
    if info.get("state") != "installed":
        return [{"code": "not_installed", "text": "這個專案不是已安裝 ADF 的狀態，無法一鍵更新"}]
    if not versions.parse(tag):
        return [{"code": "bad_tag", "text": f"版本格式不正確：{tag}"}]
    if busy:
        reasons.append({"code": "busy", "text": "AI 正在處理這個專案的訊息，請等它完成或按「停止」後再更新"})
    runner = "powershell" if os.name == "nt" else "bash"
    for exe, why in (("node", "找不到 Node.js（需要 18 以上）"), ("git", "找不到 Git"), (runner, f"找不到 {runner}")):
        if not shutil.which(exe):
            reasons.append({"code": "missing_tool", "text": why})
    try:
        dirty = dirty_files(info["path"])
    except Exception as e:  # noqa: BLE001
        dirty, reasons = None, reasons + [{"code": "git_error", "text": f"無法讀取 git 狀態：{e}"}]
    if dirty:
        reasons.append({"code": "dirty", "text": "Skill 目錄、skills-lock.json 或 .adf/ 有還沒提交的修改。"
                        "請先提交或請工程師處理，避免和更新混在一起，也避免覆蓋別人的工作",
                        "detail": "\n".join(dirty[:30]) + (f"\n…共 {len(dirty)} 個" if len(dirty) > 30 else "")})
    if shutil.which("node"):
        ok, out = verify(info)
        if not ok:
            reasons.append({"code": "verify", "text": "目前的安裝沒有通過 VERIFY（常見原因：Skill 被手動修改過）。"
                            "App 不提供強制更新，請工程師處理", "detail": out})
    return reasons


# ---- 下載與執行 ----
def download_script(tag: str, repo: str | None = None) -> Path:
    """下載目標 tag 的更新腳本到 ~/.adf-desktop/cache/<tag>/。每次都重新下載，不沿用舊檔。"""
    if not versions.parse(tag):
        raise ValueError(f"版本格式不正確：{tag}")
    rel = script_rel()
    data = versions.fetch_files(repo or versions.repo_url(), tag, [rel])[rel]
    if not data.strip():
        raise RuntimeError(f"{tag} 的 {rel} 是空的")
    d = app_dir() / "cache" / tag
    d.mkdir(parents=True, exist_ok=True)
    out = d / Path(rel).name
    out.write_bytes(data)
    return out


def log_path(project: str, tag: str) -> Path:
    d = app_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    logs = sorted(d.glob("adf-update-*.log"))
    for old in logs[:max(0, len(logs) - LOG_KEEP + 1)]:
        old.unlink(missing_ok=True)
    name = re.sub(r"[^\w.-]+", "_", Path(project).name)[:40] or "project"
    return d / f"adf-update-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{name}-{tag}.log"


RESTORED = ("已還原為",)
RESTORE_FAILED = ("自動還原未完成",)


def outcome(code: int, lines: list[str]) -> str:
    """ok／restored／restore_failed／failed（官方腳本的訊息只用來選畫面說明，判斷仍以結束碼為準）。"""
    if code == 0:
        return "ok"
    text = "\n".join(lines[-80:])
    if any(s in text for s in RESTORE_FAILED):
        return "restore_failed"
    if any(s in text for s in RESTORED):
        return "restored"
    return "failed"


def run(info: dict, tag: str, emit: Callable[[dict], None], job: str | None = None,
        repo: str | None = None) -> dict:
    """執行更新（呼叫端負責專案鎖，並在後續處理完成後送出 phase=end）。

    回傳 {ok, code, outcome, log, lines}；start 與每行輸出以 job 事件送出。
    """
    job = job or uuid.uuid4().hex[:8]
    project = info["path"]
    base = {"type": "job", "job": job, "kind": "adf_update", "project": project}
    log = log_path(project, tag)
    lines: list[str] = []
    started = datetime.now().isoformat(timespec="seconds")
    emit({**base, "phase": "start", "tag": tag, "from": info.get("ref"), "log": str(log)})
    with open(log, "w", encoding="utf-8") as f:
        def line(text: str) -> None:
            text = text.rstrip("\r\n")
            lines.append(text)
            f.write(text + "\n")
            f.flush()
            emit({**base, "phase": "line", "text": text})

        f.write(f"# ADF Desktop 更新記錄\n# 專案：{project}\n# 目前：{info.get('ref')}　目標：{tag}\n"
                f"# 來源：{repo or versions.repo_url()}\n# 開始：{started}\n\n")
        code = -1
        try:
            script = download_script(tag, repo)
            cmd = runner_cmd(script, project, tag)
            line(f"[ADF Desktop] 已下載 {tag} 的 {Path(script_rel()).name}：{script}")
            line("[ADF Desktop] 執行：" + " ".join(cmd))
            env = {**os.environ, "ADF_YES": "1", "GIT_TERMINAL_PROMPT": "0"}
            for k in ("ADF_VERSION", "ADF_AGENT", "ADF_SOURCE_DIR"):  # 不讓 App 的環境變數改變官方腳本的行為
                env.pop(k, None)
            if os.name != "nt" and not env.get("LC_ALL"):
                # Python 會把 LC_CTYPE 設成 C.UTF-8，macOS 的 bash 不認得而退回 C，中文訊息與變數名稱會被誤判
                env["LC_CTYPE"] = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
            with subprocess.Popen(cmd, cwd=project, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                  bufsize=1, env=env, **gitops.NO_WINDOW) as p:
                assert p.stdout is not None
                for ln in p.stdout:
                    line(ln)
                code = p.wait()
        except Exception as e:  # noqa: BLE001 — 下載或啟動失敗：還沒有寫入專案
            line(f"[ADF Desktop] 無法執行更新：{e}")
            code = -1
        res = outcome(code, lines) if code != -1 else "not_started"
        f.write(f"\n# 結束碼：{code}（{res}）　結束：{datetime.now().isoformat(timespec='seconds')}\n")
    return {"ok": code == 0, "code": code, "outcome": res, "log": str(log), "lines": lines}


def open_logs_dir() -> None:
    d = app_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(d)])
    elif os.name == "nt":
        os.startfile(str(d))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(d)])
