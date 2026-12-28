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
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from .. import config, roles

Emit = Callable[[dict], None]


class AuthRequired(RuntimeError):
    """AI 尚未登入或登入已過期。GUI 收到 result.auth 時顯示登入引導。"""

ADF_SCRIPT = "adf-project-install/scripts/"
GIT = r"\bgit\s+(?:(?:-C|-c|--git-dir|--work-tree|--namespace)\s+\S+\s+|--?\S+\s+)*"  # git 與全域選項（含 -C <路徑>）
CMD = r"(?:^|[;&|(\n{]\s*|\b(?:xargs|sudo|command|then|do|else)\s+(?:-\S+\s+)*|\s-(?:exec|execdir|ok|okdir)\s+)"  # 指令開頭的位置
ADF_DIR = r"\.adf(?=[/\\\s'\"]|$)"  # .adf 資料夾本身或底下的檔案（不含 .adf-desktop）
DENY = (
    (re.compile(GIT + r"push\b.*(\s-\w*f\w*\b|\s--force|\s--mirror|\s--delete|\s-\w*d\b|\s\+\S|\s:\S)"),
     "不允許強制推送或刪除遠端分支，請工程師處理"),
    (re.compile(r"\brm\s+-\w*[rf]"), "不允許刪除檔案"),
    (re.compile(CMD + r"rm\b[^;&|\n]*\s(-\w*[rRf]\w*|--recursive|--force)\b"), "不允許刪除檔案"),
    (re.compile(CMD + r"(remove-item|ri|del|erase|rd|rmdir)\b[^;&|\n]*\s(-r\w*|-fo\w*|/s|/q)\b", re.I), "不允許刪除檔案"),
    (re.compile(r"\b(rm|mv|cp|tee|truncate|sed\s+(-\S+\s+)*-i\S*|remove-item|del|erase|rd|rmdir|move-item|copy-item|rename-item|"
                r"set-content|add-content|out-file|clear-content)\b.*" + ADF_DIR, re.I),
     "不允許直接改動 .adf/（由 ADF 工具管理）"),
    (re.compile(r">\s*['\"]?[^\s;&|<>]*" + ADF_DIR + r"|\bfind\b.*" + ADF_DIR + r".*\s-(delete|exec|ok|fprint|fls)"),
     "不允許直接改動 .adf/（由 ADF 工具管理）"),
    (re.compile(r"skills-lock\.json"), "不允許修改 skills-lock.json"),
    (re.compile(r"report\.mjs(?!.*--json)"), "報表網頁請使用者在畫面上按「開啟報表」，AI 只能用 --json"),
)
WRITE_PATH_DENY = (".adf/", "skills-lock.json", ".claude/skills/", ".agents/skills/", ".git/",  # .git/：hooks 與設定會在帶 token 的 git 操作中執行
                   ".adf-desktop/packs/",  # 個人 Skill 會帶到每個專案，只由使用者自己改
                   ".adf-desktop/portfolio/", ".adf-desktop/remote/",  # App 產生的彙總與遠端快捷內容的快取
                   ".adf-desktop/empty-hooks/",  # 帶 token 的 git 操作用的空 hooks 資料夾
                   ".claude/settings.json", ".claude/settings.local.json", ".mcp.json")  # 可以讓工具不經授權就執行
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


_QUIET = re.compile(r"\s*(?:2>&1|[12&]?>\s*/dev/null)(?=\s|$|[|;&])")  # 不會寫檔的重導
_SORT_OPT = re.compile(r"-[bdfghiMnRrsuVcCz]*([kt]\S*)?|--(reverse|unique|stable|(numeric|human-numeric|general-numeric|version)-sort|"
                       r"ignore-case|(key|field-separator)(=.*)?)")
_FIND_OPT = re.compile(r"-(i?name|i?path|i?wholename|i?regex|regextype|type|maxdepth|mindepth|size|empty|[acm](time|min)|newer|perm|user|"
                       r"group|not|a|and|o|or|print0?|prune|ls|depth|xdev|mount|follow|[LHP]|\d+\w?)")
_BRANCH_OPT = re.compile(r"-(a|r|v|vv|av|avv|rv)|--(all|remotes|list|verbose|show-current|(sort|format|points-at|contains|no-contains|"
                         r"merged|no-merged)(=.*)?|(no-)?color|no-column)")
_ADF_CALL = re.compile(r"(\./)?\.(claude|agents)/skills/" + ADF_SCRIPT + r"([\w-]+)\.mjs")
_ADF_READONLY = {"report", "module-check", "module-links", "rule-inventory", "test-report", "alm-mapping", "standards-impact"}


def _expands(cmd: str) -> bool:
    """shell 會不會改寫這個指令（變數、大括號、子指令）：改寫後可能出現沒檢查到的參數。引號不成對時也當作會。"""
    quote, rest = None, []  # rest：引號外的字元；雙引號內只留 $（單引號內不展開）
    for i, c in enumerate(cmd):
        nxt = cmd[i + 1:i + 2]
        if c == "\\" and nxt and nxt in "'\"":  # bash 與 PowerShell 的解讀不同
            return True
        if c == "$" and quote != "'" and (re.match(r"[\w{(@*#?!$-]", nxt) or (nxt and nxt in "'\"" and not quote)):
            return True
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        else:
            rest.append(c)
    return quote is not None or bool(re.search(r"[(){}]", re.sub(r"@\{(\d+|u|upstream|push)\}", "", "".join(rest))))


def _safe_git(args: list[str]) -> bool:
    if args[:1] == ["--no-pager"]:
        args = args[1:]
    if not args or args[0] not in SAFE_GIT:
        return False
    sub, rest = args[0], args[1:]
    if any(a.startswith(("--ou", "--ext-diff")) for a in rest):  # --output 會寫檔（git 接受縮寫）
        return False
    if sub == "branch":  # 只能列出；branch <名稱> 會建立分支
        names = [a for a in rest if not a.startswith("-")]
        listing = any(re.match(r"--(list|contains|no-contains|merged|no-merged|points-at)\b", a) for a in rest)
        return all(_BRANCH_OPT.fullmatch(a) for a in rest if a.startswith("-")) and (listing or not names)
    if sub == "remote":
        return rest in ([], ["-v"], ["--verbose"]) or rest[0] == "get-url"
    return True


def _safe_node(args: list[str]) -> bool:
    """只有專案安裝的 ADF 腳本、而且是不寫檔也不執行 Hook 的用法。"""
    m = _ADF_CALL.fullmatch(args[0].replace("\\", "/")) if args else None
    if not m:
        return False
    name, rest = m.group(3), args[1:]
    if any(a.startswith(("--write", "--out", "--xlsx", "--yes")) for a in rest):
        return False
    if name == "project":
        return rest[:1] in (["CHECK"], ["PLAN"], ["VERIFY"])
    if name == "hooks":
        return rest[:1] == ["list"]
    if name == "module-check" and "--gate" in rest:  # 沒有 --no-rerun-hooks 會執行專案的 Hook
        return "--no-rerun-hooks" in rest
    if name == "report":
        return "--json" in rest and not {"snapshot", "serve", "stop", "prune"} & set(rest)
    return name in _ADF_READONLY


def _safe_segment(words: list[str]) -> bool:
    name, args = words[0], [re.sub(r"[\"']", "", w) for w in words[1:]]
    if name == "node":
        return _safe_node(args)
    args = [a.replace("\\", "") for a in args]  # bash 會去掉反斜線：\-o 就是 -o
    if name == "git":
        return _safe_git(args)
    opts = [a for a in args if a.startswith("-") and a != "-"]
    if name == "sort":
        return all(_SORT_OPT.fullmatch(a) for a in opts) and not any(re.match(r"/o", a, re.I) and "/" not in a[1:] for a in args)
    if name == "find":
        return all(_FIND_OPT.fullmatch(a) for a in opts)
    if name == "rg":
        return not any(a.startswith(("--pre", "--hostname-bin")) for a in opts)
    if name == "tree":  # -o、-R 會寫檔
        return not any(re.match(r"-\w*[oR]|--output", a) for a in opts)
    if name == "uniq":  # 第二個檔名是輸出檔
        return len(args) - len(opts) <= 1
    return name in SAFE_CMDS


def is_safe_command(cmd: str) -> bool:
    """唯讀的常見指令（可用 | && ; 或換行串接，每一段都要是唯讀）自動允許；有寫檔的重導、變數或子指令就交給使用者確認。
    只認得明確列出的指令與參數，其他一律當作不是唯讀。"""
    cmd = _QUIET.sub(" ", cmd).strip()
    if re.search(r"[><`]", cmd) or _expands(cmd):
        return False
    segs = [seg.split() for seg in re.split(r"\|\||&&|[|;\n]", cmd)]
    return all(words and "&" not in "".join(words) and _safe_segment(words) for words in segs)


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
                r"pull|am|apply|tag|branch\s+-[dDmMfcC]|filter-branch|filter-repo|update-ref|reflog|gc|worktree|submodule|rm|mv)\b"),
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
    (re.compile(GIT + r"(config\b(?!\s+(?:--(?:global|local|system|show-origin|show-scope)\s+)*(?:--get|-l\b|--list|get\b|list\b))|"
                r"remote\s+(add|set-url|remove|rename|rm|set-head|set-branches|prune|update)\b)"
                r"|\bgit\s+(?:(?:-C\s+\S+|-(?!c\b)\S+)\s+)*(?:-c\s+(?!core\.quotepath|color\.)|--config-env|--exec-path=)|\bGIT_\w+="),
     "改變 Git 的設定（可能讓 Git 執行其他程式）"),
    (re.compile(CMD + r"(remove-item|ri|del|erase|rd|clear-content|clear-item|rimraf|format)\b|\s-(delete|fprint\w*|fls)\b", re.I), "刪除或覆寫資料"),
    (re.compile(r"\s-(exec|execdir|ok|okdir)\s+(?!(grep|cat|ls|wc|head|tail|stat|file|basename|dirname|echo)\s)"), "對找到的檔案執行其他指令"),
    (re.compile(r"\b(py|python[\d.]*|node|deno|bun|perl|ruby)(\.exe)?\s+(?:-(?!m\b)\S*\s+(?:[^-\s]\S*\s+)?)*?(-\w*[ceE]\b|-p\b|--eval|--print|-(\s|$))"
                r"|\bphp(\.exe)?\s+-r\b|\b(bash|sh|zsh|dash)(\.exe)?\s+(-\S+\s+)*-\w*c\b|\b(powershell|pwsh|cmd)(\.exe)?\s+[-/]"
                r"|\b(py|python[\d.]*|node|perl|ruby|bash|sh|zsh)\b[^\n;|]*<<|\bawk\b.*\bsystem\s*\(|(^|[\s;&|(])(iex|invoke-expression|start-process)\b", re.I),
     "執行臨時寫的程式碼"),
    (re.compile(r"\bkeyring\b|\bcmdkey\b|\bvaultcmd\b|\bsecret-tool\b|cred(read|enumerate)|passwordvault|\.git-credentials|"
                r"\bgit\b.*\scredential|/proc/\S*/environ|empty-hooks", re.I), "可能讀取或修改帳號密碼"),
    (re.compile(r"(\.ssh/|\.aws/|\.netrc|\.npmrc|\.pypirc|id_rsa|id_ed25519|\bsecurity\s+find-|\.env\b|keychain)", re.I),
     "可能讀取或修改帳號密碼"),
)
_REDIRECT = re.compile(r"(?<![<>&\d])\d*>>?(?!&)\s*([^\s;&|]+)")
_WRITE_CMD = re.compile(r"(^|[\s;&|(])(tee|touch|mkdir|cp|mv|ln|install|patch|sed\s+(-\S*\s+)*-i|perl\s+-\S*i|copy|move|ren|xcopy|robocopy|"
                        r"mklink|(set|add)-content|out-file|(new|copy|move|rename)-item|unzip|tar\s+-?\w*x)\b"
                        r"|\bsort\b.*\s-\w*o|\s--output\b|\b(curl|wget)\b.*\s(-\w*[oOP]\b|--remote-name)", re.I)
_OUTSIDE = re.compile(r"(^|[\s=>'\"])(~|/(?!dev/null\b)|\\\\|[A-Za-z]:|\$\{?HOME|\$env:|%\w+%)|(^|[\s=>'\"/\\])\.\.([/\\\s'\"]|$)", re.I)
_APPROVED = re.compile(r"\bAPPROVED\b")
_REVIEW_FILE = re.compile(r"(^|[\s/\\'\"=])(modules|standards)[/\\]|manifest\.ya?ml", re.I)
APPROVED_MSG = "核准（APPROVED）只能由人在文件上修改，AI 不能代為核准"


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


def _localize(cmd: str, project: str | None) -> str:
    """接起續行、把專案的絕對路徑換成 .、去掉開頭的 cd 專案，之後只看相對路徑。"""
    cmd = re.sub(r"\\\r?\n", " ", cmd).replace("\r\n", "\n").replace("\r", "\n")
    if project:
        base = str(project).replace("\\", "/").rstrip("/")
        forms = [base] + ([f"/{base[0]}{base[2:]}"] if re.match(r"[A-Za-z]:/", base) else [])  # Git Bash 的 /c/…
        for f in filter(None, forms):
            pat = re.escape(f).replace("/", r"[/\\]+")
            cmd = re.sub(r"(^|(?<=[\s'\"=>]))" + pat + r"(?=[/\\\s'\";&|)]|$)", ".", cmd, flags=re.I if os.name == "nt" else 0)
    return re.sub(r"^\s*cd\s+(['\"]?)\.[/\\]?\1\s*(?:&&|;|\n)\s*", "", cmd)


def check_command(cmd: str, settings: dict | None = None, project: str | None = None) -> tuple[str, str]:
    """回傳 (allow|deny|ask, 原因)。ask 的原因是給使用者看的提醒（auto 模式下為什麼還要問）。

    這裡只看指令的文字，不是沙箱：允許執行的程式（例如 npm test、python x.py）內容做什麼看不出來。
    """
    cmd = _localize(cmd, project)
    bare = re.sub(r"[\"']", "", cmd)  # r"m" -rf、\rm：去掉引號與反斜線後再比對一次
    forms = {cmd, bare, re.sub(r"\\(?=\w)", "", bare)}
    for pat, reason in DENY:
        if any(pat.search(f) for f in forms):
            return "deny", reason
    safe, writes = is_safe_command(cmd), any(writes_files(f) for f in forms)
    if not safe and writes and _APPROVED.search(bare) and _REVIEW_FILE.search(bare):
        return "deny", APPROVED_MSG
    reason = next(filter(None, map(danger_reason, sorted(forms, key=len, reverse=True))), None)  # 每種模式都先看：例如用 cat 讀 ~/.ssh 也要問
    if reason:
        return "ask", f"危險操作：{reason}"
    if safe:
        return "allow", ""
    if approval_mode(settings) != "auto":
        return "ask", ""
    if not (settings or {}).get("allow_write"):  # 唯讀模式：不是明確唯讀的指令都要問
        return "ask", "目前是唯讀模式，這個指令可能會修改檔案"
    if writes:
        if _APPROVED.search(bare):
            return "ask", "這個指令可能會把審查狀態改成 APPROVED"
        if _OUTSIDE.search(cmd):
            return "ask", "這個指令可能會寫到專案資料夾以外"
        if any(p in cmd.replace("\\", "/").lower() for p in WRITE_PATH_DENY):
            return "ask", "這個指令可能會改到由 ADF 工具管理的路徑"
    return "allow", ""


# ---- 修改檔案的工具（Claude 的 Write／Edit、ACP 的 edit）----
def _inside(path: str, folder: str) -> str | None:
    """path 在 folder 內時回相對路徑（/ 分隔），否則 None。兩者都是 realpath。"""
    try:
        rel = os.path.relpath(os.path.normcase(path), os.path.normcase(folder)).replace("\\", "/")
    except ValueError:  # 不同磁碟機
        return None
    return None if rel == ".." or rel.startswith("../") else rel


def check_write_path(project: str, path: str) -> tuple[str, str]:
    """回傳 (allow|deny|ask, 原因)：受保護的路徑拒絕，專案以外的路徑要問。"""
    real, root = os.path.realpath(os.path.join(project, os.path.expanduser(path))), os.path.realpath(project)
    rel, home = _inside(real, root), os.path.realpath(config.app_dir())
    if any(p in x.lower() for p in WRITE_PATH_DENY for x in (path.replace("\\", "/"), "/" + (rel or ""))):
        return "deny", "這個路徑由 ADF 工具或使用者自己管理，不允許直接修改"
    if _inside(real, home) is not None and _inside(root, home) is None:  # App 的設定（含授權模式）
        return "deny", "這是 ADF Desktop 自己的資料夾，不允許直接修改"
    return ("allow", "") if rel is not None else ("ask", "這個檔案在專案資料夾以外")


_STATUS_APPROVED = re.compile(r"(?:status|狀態)[\"'`*]*\s*[:：]\s*[\"'`*]*APPROVED\b", re.I)


def approves_review(project: str, path: str, edits: list[tuple[str | None, str, bool]]) -> bool:
    """這次修改會不會讓 Module 或規範文件多出「status: APPROVED」。edits＝[(原文或 None 表示整個檔案, 新文字, 全部取代)]。"""
    if not re.search(r"\.(md|ya?ml)$", path, re.I) or not _REVIEW_FILE.search(path):
        return False
    try:
        before = Path(project, path).read_text("utf-8", errors="replace")
    except OSError:
        before = ""
    after = before
    for old, new, every in edits:
        if old is None:
            after = new
        elif old and old in after:
            after = after.replace(old, new, -1 if every else 1)
        elif len(_APPROVED.findall(new)) > len(_APPROVED.findall(old)):  # 對不到原文（例如換行不同）：只看新舊文字
            return True
    return len(_STATUS_APPROVED.findall(after)) > len(_STATUS_APPROVED.findall(before))


def tool_edits(tool: str, data: dict) -> list[tuple[str | None, str, bool]]:
    if tool == "Write":
        return [(None, str(data.get("content") or ""), False)]
    items = data.get("edits") if tool == "MultiEdit" else [data]
    return [(str(e.get("old_string") or ""), str(e.get("new_string") or ""), bool(e.get("replace_all")))
            for e in items or [] if isinstance(e, dict)]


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
            verdict, reason = check_write_path(project, path)
            if verdict == "deny":
                return False, None, reason
            if approves_review(project, path, tool_edits(tool, data)):
                return False, None, APPROVED_MSG
            if verdict == "allow" and approval_mode(settings) == "auto":
                return True, None, ""
            return await self._ask_permission(project, tool, path, reason)
        if tool == "Bash":
            cmd = data.get("command", "")
            verdict, reason = check_command(cmd, settings, project)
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
