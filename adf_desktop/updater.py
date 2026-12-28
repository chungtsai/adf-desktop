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
from . import project as proj
from .config import app_dir

WATCH = (".claude/skills", ".agents/skills", "skills-lock.json", ".adf")
SCRIPTS = {"posix": "scripts/update.sh", "nt": "scripts/update.ps1"}
SCRIPTS_INSTALL = {"posix": "scripts/install.sh", "nt": "scripts/install.ps1"}
LOG_KEEP = 50


def script_rel(mode: str = "update") -> str:
    return (SCRIPTS_INSTALL if mode == "install" else SCRIPTS)["nt" if os.name == "nt" else "posix"]


def commit_message(tag: str) -> str:
    return f"chore: 更新 ADF 至 {tag}"


def install_commit_message(tag: str) -> str:
    return f"chore: 安裝 ADF {tag}"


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


def runner_cmd(script: Path | str, project: str, tag: str, mode: str = "update") -> list[str]:
    install = mode == "install"  # 安裝一律 claude-code ＋ copy（Windows 不一定能建符號連結）
    if os.name == "nt":
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Project", project, "-Version", tag,
                *(["-Agent", "claude-code", "-Copy"] if install else []), "-Yes"]
    return ["bash", str(script), "--project", project, "--version", tag,
            *(["--agent", "claude-code", "--copy"] if install else []), "--yes"]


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


STATE_TEXT = {
    "installed": "這個專案已經安裝 ADF，請改用「更新」",
    "partial": "這個專案有安裝到一半的 ADF 檔案，請先請工程師還原（例如 git 還原或刪除 Skill 目錄）後再安裝",
    "legacy": "這個專案有舊版 ADF 痕跡，無法一鍵安裝，請依升級 SOP 處理",
}


def node_major() -> int | None:
    try:
        p = subprocess.run(["node", "-v"], capture_output=True, text=True, timeout=20, **gitops.NO_WINDOW)
        return int(re.match(r"v(\d+)", p.stdout.strip())[1])
    except (OSError, subprocess.TimeoutExpired, TypeError, ValueError):
        return None


def precheck_install(info: dict, tag: str, busy: bool) -> list[dict]:
    """安裝的前置檢查（空＝可以安裝）。能不能安裝由官方 install 腳本判斷，這裡只擋明顯不行的情況。"""
    st = info.get("state")
    if st != "not_installed":
        return [{"code": "state", "text": STATE_TEXT.get(st, "找不到專案資料夾" if st == "missing" else "專案狀態不明")}]
    if not versions.parse(tag):
        return [{"code": "bad_tag", "text": f"版本格式不正確：{tag}"}]
    reasons: list[dict] = []
    if busy:
        reasons.append({"code": "busy", "text": "AI 正在處理這個專案的訊息，請等它完成或按「停止」後再安裝"})
    need = [("node", "找不到 Node.js（需要 18 以上）"), ("npx", "找不到 npx（隨 Node.js 安裝）"), ("git", "找不到 Git")]
    need += ([("powershell", "找不到 powershell")] if os.name == "nt" else
             [("bash", "找不到 bash"), ("curl", "找不到 curl"), ("tar", "找不到 tar")])
    for exe, why in need:
        if not shutil.which(exe):
            reasons.append({"code": "missing_tool", "text": why})
    if shutil.which("node"):
        major = node_major()
        if major is None or major < 18:
            reasons.append({"code": "missing_tool", "text": "Node.js 版本太舊或無法判斷（需要 18 以上）"})
    if not shutil.which("git"):
        pass  # 上面已列出「找不到 Git」，無法判斷是不是 git 專案
    elif not gitops.is_repo(info["path"]):
        reasons.append({"code": "not_git", "text": "這個資料夾還不是 git 專案，請先建立 git 專案（安裝後才能還原或提交）"})
    else:
        try:
            p = gitops._git(["status", "--porcelain=v1", "--untracked-files=all", "--", "."],
                           cwd=info["path"])  # 專案在較大的 git 工作區內時只看專案資料夾
            if p.returncode != 0:
                raise RuntimeError(p.stderr.strip() or "git status 失敗")
            dirty = [ln[3:] for ln in p.stdout.splitlines() if ln.strip()]
        except Exception as e:  # noqa: BLE001
            dirty, reasons = [], reasons + [{"code": "git_error", "text": f"無法讀取 git 狀態：{e}"}]
        if dirty:
            reasons.append({"code": "dirty", "text": "專案有還沒提交的檔案。請先提交或請工程師處理，"
                            "避免安裝的檔案和其他修改混在一起",
                            "detail": "\n".join(dirty[:30]) + (f"\n…共 {len(dirty)} 個" if len(dirty) > 30 else "")})
    return reasons


# ---- 下載與執行 ----
_UTF8_BOM = b"\xef\xbb\xbf"


def with_bom(name: str, data: bytes) -> bytes:
    """Windows PowerShell 5.1 把沒有 BOM 的 .ps1 當成系統字碼頁（例如 Big5）讀，含中文的 UTF-8 腳本會語法錯誤；
    .ps1 一律補上 UTF-8 BOM（已有就不重複），其他檔案原樣。"""
    if name.lower().endswith(".ps1") and not data.startswith(_UTF8_BOM):
        return _UTF8_BOM + data
    return data


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


def decode_line(raw: bytes) -> str:
    """更新腳本一行輸出轉成文字：官方 update.ps1 與 npx 輸出 UTF-8，但 Windows PowerShell 本身的錯誤訊息用主控台字碼頁
    （OEM，例如 950）；先試 UTF-8，不合法才用 OEM。去掉終端機控制碼（顏色、游標），轉圈動畫的 \r 只留最後一段。"""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("oem" if os.name == "nt" else "utf-8", errors="replace")
    text = re.sub(r"\x1b\[1?G", "\r", text.rstrip("\r\n"))  # 游標回行首＝覆寫同一行
    text = _ANSI.sub("", text)
    return text.rsplit("\r", 1)[-1]


def download_script(tag: str, repo: str | None = None, mode: str = "update") -> Path:
    """下載目標 tag 的更新／安裝腳本到 ~/.adf-desktop/cache/<tag>/。每次都重新下載，不沿用舊檔。"""
    if not versions.parse(tag):
        raise ValueError(f"版本格式不正確：{tag}")
    rel = script_rel(mode)
    data = versions.fetch_files(repo or versions.repo_url(), tag, [rel])[rel]
    if not data.strip():
        raise RuntimeError(f"{tag} 的 {rel} 是空的")
    d = app_dir() / "cache" / tag
    d.mkdir(parents=True, exist_ok=True)
    out = d / Path(rel).name
    out.write_bytes(with_bom(out.name, data))
    return out


def log_path(project: str, tag: str, mode: str = "update") -> Path:
    d = app_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    logs = sorted(d.glob(f"adf-{mode}-*.log"))
    for old in logs[:max(0, len(logs) - LOG_KEEP + 1)]:
        old.unlink(missing_ok=True)
    name = re.sub(r"[^\w.-]+", "_", Path(project).name)[:40] or "project"
    return d / f"adf-{mode}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{name}-{tag}.log"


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


def install_outcome(code: int, path: str) -> str:
    """安裝結果：ok／partial（可能留下檔案，需要還原）／refused（腳本拒絕，確定沒有留下東西）。

    結束碼 0 但重新偵測不是已安裝，也不算成功（partial）。結束碼非 0 時，只有重新偵測仍是
    not_installed 且 git 狀態乾淨（安裝前已要求乾淨）才算 refused；其餘（含只留下 .adf 的 legacy、
    寫完檔案才失敗的 installed、git 讀不到）一律 partial。"""
    state = proj.detect(path).get("state")
    if code == 0:
        return "ok" if state == "installed" else "partial"
    if state != "not_installed":
        return "partial"
    try:
        p = gitops._git(["status", "--porcelain=v1", "--untracked-files=all", "--", "."], cwd=path)
        if p.returncode == 0 and not p.stdout.strip():
            return "refused"
    except Exception:  # noqa: BLE001
        pass
    return "partial"


def run(info: dict, tag: str, emit: Callable[[dict], None], job: str | None = None,
        repo: str | None = None, mode: str = "update") -> dict:
    """執行更新或安裝（mode="install"）（呼叫端負責專案鎖，並在後續處理完成後送出 phase=end）。

    回傳 {ok, code, outcome, log, lines}；start 與每行輸出以 job 事件送出。
    """
    job = job or uuid.uuid4().hex[:8]
    project = info["path"]
    base = {"type": "job", "job": job, "kind": f"adf_{mode}", "project": project}
    install = mode == "install"
    log = log_path(project, tag, mode)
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

        f.write(f"# ADF Desktop {'安裝' if install else '更新'}記錄\n# 專案：{project}\n"
                f"# {'' if install else '目前：' + str(info.get('ref')) + '　'}目標：{tag}\n"
                f"# 來源：{repo or versions.repo_url()}\n# 開始：{started}\n\n")
        code = -1
        try:
            script = download_script(tag, repo, mode)
            cmd = runner_cmd(script, project, tag, mode)
            line(f"[ADF Desktop] 已下載 {tag} 的 {Path(script_rel(mode)).name}：{script}")
            line("[ADF Desktop] 執行：" + " ".join(cmd))
            env = {**os.environ, "ADF_YES": "1", "GIT_TERMINAL_PROMPT": "0"}
            for k in ("ADF_VERSION", "ADF_AGENT", "ADF_SOURCE_DIR"):  # 不讓 App 的環境變數改變官方腳本的行為
                env.pop(k, None)
            if os.name != "nt" and not env.get("LC_ALL"):
                # Python 會把 LC_CTYPE 設成 C.UTF-8，macOS 的 bash 不認得而退回 C，中文訊息與變數名稱會被誤判
                env["LC_CTYPE"] = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
            with subprocess.Popen(cmd, cwd=project, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, env=env, **gitops.NO_WINDOW) as p:
                assert p.stdout is not None
                for ln in p.stdout:
                    line(decode_line(ln))
                code = p.wait()
        except Exception as e:  # noqa: BLE001 — 下載或啟動失敗：還沒有寫入專案
            line(f"[ADF Desktop] 無法執行{'安裝' if install else '更新'}：{e}")
            code = -1
        if code == -1:
            res = "not_started"
        else:
            res = install_outcome(code, project) if install else outcome(code, lines)
        f.write(f"\n# 結束碼：{code}（{res}）　結束：{datetime.now().isoformat(timespec='seconds')}\n")
    return {"ok": code == 0 and (res == "ok" or not install), "code": code, "outcome": res, "log": str(log), "lines": lines}


def open_logs_dir() -> None:
    d = app_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(d)])
    elif os.name == "nt":
        os.startfile(str(d))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(d)])
