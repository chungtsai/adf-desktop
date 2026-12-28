"""對話與文件中的連結：解析、讀取、以系統程式開啟、編輯 md（設計 12.6）。

- 網址只接受 http、https、mailto，交給系統預設瀏覽器；App 視窗本身不導覽。
- 檔案一律限制在專案資料夾內（先以字面檢查、再以 realpath 比對，拒絕 ..、UNC 與 symlink 逃逸）。
- 用系統程式開啟只接受允許清單（圖片、PDF、Office 等）；可執行檔與捷徑一律不開，資料夾改為在 Finder／檔案總管中顯示。
- 使用者編輯只限專案內的 .md：保留編碼、BOM 與換行，以暫存檔再取代的方式寫入，儲存前先備份；
  檔案在開啟後被外部修改時回傳衝突，不直接覆蓋。唯讀路徑與 AI 的 WRITE_PATH_DENY 共用同一份清單。
"""
from __future__ import annotations

import base64
import codecs
import difflib
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path
from urllib.parse import unquote, urlparse

from .agents.runner import WRITE_PATH_DENY

URL_SCHEMES = ("http", "https", "mailto")
MD_EXT = {".md", ".markdown"}
TEXT_EXT = {
    ".txt", ".yaml", ".yml", ".json", ".jsonl", ".java", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".py",
    ".sql", ".jsp", ".jspf", ".xml", ".html", ".htm", ".css", ".scss", ".properties", ".sh", ".ps1", ".bat",
    ".cmd", ".gradle", ".kt", ".go", ".rb", ".cs", ".vue", ".csv", ".tsv", ".ini", ".toml", ".cfg", ".conf",
    ".log", ".mmd", ".puml", ".tld", ".gitignore", ".editorconfig", ".env",
}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".svg": "image/svg+xml", ".webp": "image/webp"}
# 可以交給系統預設程式開啟的類型（允許清單）。不在清單內的一律不開：避免點一下連結就執行程式。
# 不含 .svg／.html／.js 等：它們的預設程式可能是瀏覽器或指令碼主機。
SYSTEM_OPEN_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".pdf",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf", ".vsdx",
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".log", ".json", ".yaml", ".yml",
}
# 可執行檔、指令碼、捷徑與安裝檔：畫面說明原因，不提供開啟。
EXEC_EXT = {
    ".app", ".exe", ".com", ".bat", ".cmd", ".command", ".sh", ".bash", ".zsh", ".csh", ".ps1", ".psm1", ".psd1",
    ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".msi", ".msp", ".msc", ".scr", ".pif", ".cpl", ".jar",
    ".py", ".pyw", ".rb", ".pl", ".php", ".lnk", ".url", ".webloc", ".desktop", ".inetloc", ".fileloc", ".reg",
    ".appref-ms", ".application", ".gadget", ".workflow", ".action", ".scpt", ".applescript", ".terminal",
    ".tool", ".dmg", ".pkg", ".mpkg", ".run", ".deb", ".rpm", ".appimage", ".apk", ".dll", ".so", ".dylib",
    ".scf", ".settingcontent-ms", ".library-ms", ".xll", ".xlam", ".docm", ".xlsm", ".pptm",
}
MAX_TEXT = 2 * 1024 * 1024
MAX_IMAGE = 5 * 1024 * 1024
BACKUP_KEEP = 20

REASON_EXEC = "這是可執行檔、指令碼或捷徑，為了安全，App 不會開啟它。需要時請在 Finder／檔案總管中確認來源後自行處理。"
REASON_TYPE = "這種檔案類型不會從 App 用系統程式開啟，可以在 Finder／檔案總管中顯示它的位置。"

_LINE = re.compile(r"^(?P<path>.+?):(?P<line>\d+)(?:[-:]\d+)?$")
_FRAG_LINE = re.compile(r"^L(?P<line>\d+)(?:-L?\d+)?$")
_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_WIN_DRIVE = re.compile(r"^[a-zA-Z]:[\\/]")


def _inside(root: Path | str, target: Path | str) -> bool:
    try:
        return os.path.commonpath([str(root), str(target)]) == str(root)
    except ValueError:  # 不同磁碟
        return False


def _is_unc(s: str) -> bool:
    """`\\\\host\\share`、`//host/share`、`\\\\?\\`：在 Windows 一碰檔案系統就會連網路（可能送出 NTLM 認證）。"""
    s = str(s).strip()
    return s[:2] in ("\\\\", "//", "\\/", "/\\")


def parse_target(text: str) -> dict:
    """把 `path:12`、`path#L12`、`path#標題` 拆成路徑、行號與錨點。"""
    s = str(text).strip().strip("<>").strip()
    anchor, line = None, None
    if "#" in s:
        s, frag = s.split("#", 1)
        m = _FRAG_LINE.match(frag)
        if m:
            line = int(m["line"])
        elif frag:
            anchor = unquote(frag)
    drive = s[:2] if _WIN_DRIVE.match(s) else ""
    m = _LINE.match(s[len(drive):])
    if m:
        s, line = drive + m["path"], int(m["line"])
    return {"path": unquote(s), "line": line, "anchor": anchor}


def _ext(path: Path) -> str:
    return path.suffix.lower() or path.name.lower()


def viewer_for(path: Path) -> str:
    """md＝App 內預覽與編輯；text＝App 內唯讀顯示；system＝允許用系統預設程式開啟；
    dir＝資料夾（在 Finder／檔案總管中顯示）；blocked＝不開啟（可執行檔或不在允許清單）。"""
    ext = _ext(path)
    if ext in EXEC_EXT and ext not in TEXT_EXT:
        return "blocked"  # .app 是資料夾、.exe 是二進位：都不開
    if path.is_dir():
        return "dir"
    if ext in MD_EXT:
        return "md"
    if ext in TEXT_EXT:
        return "text"
    if ext in SYSTEM_OPEN_EXT:
        return "system"
    try:
        with path.open("rb") as f:
            head = f.read(8192)
    except OSError:
        return "blocked"
    if b"\0" in head:
        return "blocked"
    try:
        head.decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "blocked"


def system_open_reason(path: Path) -> str | None:
    """不能用系統程式開啟的原因；None＝可以。"""
    ext = _ext(path)
    if ext in EXEC_EXT:
        return REASON_EXEC
    if path.is_dir() or ext not in SYSTEM_OPEN_EXT:
        return REASON_TYPE
    return None


def _project_roots(project: str) -> tuple[Path, list[str]]:
    """realpath 的專案根目錄，以及字面比對用的根目錄（abspath 與 realpath 兩種寫法）。"""
    real = Path(os.path.realpath(project))
    return real, list(dict.fromkeys([os.path.normpath(os.path.abspath(project)), str(real)]))


def resolve(project: str, text: str, base: str | None = None, module_root: str | None = None,
            index: dict | None = None) -> dict:
    """解析一個連結。依序找：base（文件所在資料夾或 Module 資料夾）、專案根目錄、Module 根目錄。"""
    raw = str(text or "").strip()
    out = {"text": raw, "kind": "missing"}
    if not raw:
        return out
    sm = _SCHEME.match(raw)
    if sm and not _WIN_DRIVE.match(raw):
        scheme = sm.group(1).lower()
        if scheme in URL_SCHEMES and (scheme == "mailto" or urlparse(raw).netloc):
            return {**out, "kind": "url", "url": raw}
        if scheme != "file":
            return {**out, "kind": "invalid"}
        u = urlparse(raw)  # AI 常寫 file:///絕對路徑：當成一般路徑，仍限制在專案內
        if u.netloc not in ("", "localhost"):
            return {**out, "kind": "outside"}
        raw = unquote(u.path) + (f"#{u.fragment}" if u.fragment else "")
    t = parse_target(raw)
    if not t["path"]:
        return {**out, "kind": "anchor", "anchor": t["anchor"]} if t["anchor"] else out
    if _is_unc(t["path"]):
        return {**out, "kind": "outside"}
    root, lit_roots = _project_roots(project)
    p = Path(os.path.expanduser(t["path"]))
    bases = [p] if p.is_absolute() else [Path(project) / b / p for b in dict.fromkeys(
        [x for x in (base, ".", module_root) if x and not _is_unc(x) and not Path(x).is_absolute()])]
    outside = False
    for cand in bases:
        # 先以字面確認在專案內（不碰檔案系統），才做 lexists／realpath
        lit = os.path.normpath(os.path.abspath(cand))
        if not any(_inside(r, lit) for r in lit_roots):
            outside = True
            continue
        if not os.path.lexists(cand):
            continue
        real = Path(os.path.realpath(cand))
        if not _inside(root, real):
            outside = True
            continue
        if not real.exists():
            continue
        rel = real.relative_to(root).as_posix() if real != root else "."
        viewer = viewer_for(real)
        r = {**out, "kind": "file", "rel": rel, "line": t["line"], "anchor": t["anchor"],
             "viewer": viewer, "ext": real.suffix.lower()}
        if viewer == "blocked":
            r["reason"] = system_open_reason(real) or REASON_TYPE
        return r
    if outside or p.is_absolute():
        return {**out, "kind": "outside" if outside else "missing"}
    # 找不到時：AI 常只寫檔名或部分路徑（例如 design.md、src/UserService.java），在專案檔案清單中比對結尾
    hit = _guess(project, t["path"], index)
    if hit:
        r = resolve(project, hit["rel"], None, None)
        if r.get("kind") == "file":
            r.update(text=raw, line=t["line"], anchor=t["anchor"], guessed=True, alts=hit["alts"])
            return r
    gone = _deleted(t["path"], index)
    if gone:  # 本次異動中刪除的檔案：可以看差異（刪掉了什麼）
        return {**out, "kind": "deleted", "rel": gone}
    return out


def _deleted(target: str, index: dict | None) -> str | None:
    if not index or "deleted" not in index:
        return None
    want = re.sub(r"^(\.\.?/)+", "", target.replace("\\", "/")).lower()
    return next((f for f in index["deleted"] if f.lower() == want or f.lower().endswith("/" + want)), None)


_GUESS_MIN = 3


def _guess(project: str, target: str, index: dict | None) -> dict | None:
    """在專案檔案中找路徑結尾相符的檔案。有多個時優先未提交的變更，再來路徑最短的；其他列在 alts（最多 10 個）。"""
    want = re.sub(r"^(\.\.?/)+", "", target.replace("\\", "/"))
    if len(want) < _GUESS_MIN or want.endswith("/") or index is None:
        return None
    if "files" not in index:
        from . import gitops
        index["files"] = gitops.project_files(project)
        changes = gitops.changed_files(project) or []
        index["changed"] = {c["rel"] for c in changes}
        index["deleted"] = [c["rel"] for c in changes if c["code"] == "D"]
    low = want.lower()
    cands = [f for f in index["files"] if f.lower() == low or f.lower().endswith("/" + low)]
    if not cands:
        return None
    cands.sort(key=lambda f: (f not in index["changed"], f.count("/"), len(f), f))
    return {"rel": cands[0], "alts": cands[1:11], "count": len(cands)}


def resolve_many(project: str, texts: list[str], base: str | None = None, module_root: str | None = None) -> dict:
    index: dict = {}  # 檔案清單只在需要猜測時讀一次
    return {t: resolve(project, t, base, module_root, index) for t in list(dict.fromkeys(texts or []))[:500]}


def _checked(project: str, rel: str) -> Path:
    """rel 必須是專案內的相對路徑；字面檢查通過後才碰檔案系統。"""
    rel = str(rel or "")
    if not rel or _is_unc(rel) or Path(rel).is_absolute() or _WIN_DRIVE.match(rel):
        raise FileNotFoundError(f"找不到專案內的檔案：{rel}")
    root, lit_roots = _project_roots(project)
    lit = os.path.normpath(os.path.join(lit_roots[0], rel))
    if not _inside(lit_roots[0], lit):
        raise FileNotFoundError(f"找不到專案內的檔案：{rel}")
    real = Path(os.path.realpath(lit))
    if not _inside(root, real) or not real.exists():
        raise FileNotFoundError(f"找不到專案內的檔案：{rel}")
    return real


def _canon_rel(project: str, real: Path) -> str:
    root = Path(os.path.realpath(project))
    return real.relative_to(root).as_posix()


def module_of(rel: str, module_root: str | None) -> str | None:
    pre = (Path(module_root or ".") / "modules").as_posix().split("/")
    pre = [x for x in pre if x != "."]
    parts = rel.split("/")
    return parts[len(pre)] if parts[:len(pre)] == pre and len(parts) > len(pre) + 1 else None


def readonly_reason(rel: str) -> str | None:
    """專案內由 ADF 工具管理的路徑（與 AI 的 WRITE_PATH_DENY 同一份清單）。不分大小寫，避免 .ADF/ 繞過。"""
    r = "/" + rel.replace("\\", "/").lower()
    for p in WRITE_PATH_DENY:
        p = p.lower()
        if (p.endswith("/") and "/" + p in r + "/") or (not p.endswith("/") and (r.endswith("/" + p) or ("/" + p + "/") in r)):
            return f"{p.rstrip('/')} 由 ADF 工具管理，App 內不提供編輯"
    return None


# ---- 編碼、BOM 與換行 ----
_BOMS = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))
ENCODING_LABEL = {"utf-8": "UTF-8", "utf-16-le": "UTF-16 LE", "utf-16-be": "UTF-16 BE", "cp950": "Big5（cp950）"}


def decode(data: bytes) -> dict:
    """回傳 {text（換行統一成 \\n）, encoding, bom, eol, mixed_eol, exact}；exact＝可以原樣寫回。"""
    bom, enc = False, None
    for b, e in _BOMS:
        if data.startswith(b):
            bom, enc, body = True, e, data[len(b):]
            break
    else:
        body = data
    text, exact = None, False
    for e in ([enc] if enc else ["utf-8", "cp950"]):
        try:
            text = body.decode(e)
            exact = text.encode(e) == body
            enc = e
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        enc, text, exact = "utf-8", body.decode("utf-8", "replace"), False
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    return {"text": text.replace("\r\n", "\n"), "encoding": enc, "bom": bom, "exact": exact,
            "eol": "crlf" if crlf > lf else "lf", "mixed_eol": bool(crlf and lf)}


def encode(text: str, encoding: str, bom: bool, eol: str) -> bytes:
    t = str(text).replace("\r\n", "\n")
    if eol == "crlf":
        t = t.replace("\n", "\r\n")
    data = t.encode(encoding)  # 字元無法用原編碼表示時丟 UnicodeEncodeError
    if bom:
        data = dict((e, b) for b, e in _BOMS)[encoding] + data
    return data


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(project: str, rel: str, module_root: str | None = None) -> dict:
    try:
        path = _checked(project, rel)
    except FileNotFoundError as e:
        return {"error": str(e)}
    rel = _canon_rel(project, path)
    st = path.stat()
    viewer = viewer_for(path)
    info = {"rel": rel, "name": path.name, "size": st.st_size, "viewer": viewer, "ext": path.suffix.lower(),
            "module": module_of(rel, module_root), "mtime": st.st_mtime, "editable": False}
    if viewer == "blocked":
        info["reason"] = system_open_reason(path) or REASON_TYPE
    info["can_system_open"] = system_open_reason(path) is None
    if viewer not in ("md", "text"):
        return info
    if st.st_size > MAX_TEXT:
        return {**info, "too_large": True}
    data = path.read_bytes()
    if b"\0" in data[:8192] and not data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return {**info, "viewer": "blocked", "reason": REASON_TYPE}
    d = decode(data)
    info.update(text=d["text"], sha=sha(data), encoding=d["encoding"], bom=d["bom"], eol=d["eol"],
                mixed_eol=d["mixed_eol"], encoding_label=ENCODING_LABEL.get(d["encoding"], d["encoding"]),
                encoding_issue=not d["exact"])
    reason = None
    if viewer != "md":
        reason = "App 內只能編輯 .md 文件"
    elif not d["exact"]:
        reason = "無法判斷檔案編碼，為避免損壞內容，不提供編輯"
    else:
        reason = readonly_reason(rel)
    info["editable"], info["readonly_reason"] = reason is None, reason
    return info


# ---- 儲存、差異、備份與復原 ----
def backup_dir(project: str, rel: str, home: Path | None = None) -> Path:
    from .config import app_dir
    base = (home or app_dir()) / "backups"
    proj = Path(os.path.realpath(project))
    ph = hashlib.sha1(str(proj).encode()).hexdigest()[:12]
    rh = hashlib.sha1(rel.encode()).hexdigest()[:16]
    d = base / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', proj.name)[:40]}-{ph}" / rh
    d.mkdir(parents=True, exist_ok=True)
    (d / "path.txt").write_text(f"{proj}\n{rel}\n", "utf-8")
    return d


def list_backups(project: str, rel: str, home: Path | None = None) -> list[Path]:
    d = backup_dir(project, rel, home)
    return sorted((p for p in d.iterdir() if p.name != "path.txt"), key=lambda p: p.name, reverse=True)


def _backup(project: str, rel: str, data: bytes, home: Path | None = None) -> Path:
    d = backup_dir(project, rel, home)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
    out = d / f"{stamp}{Path(rel).suffix or '.bak'}"
    out.write_bytes(data)
    for old in list_backups(project, rel, home)[BACKUP_KEEP:]:
        old.unlink(missing_ok=True)
    return out


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".adf-desktop.tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def unified(old: str, new: str, rel: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                        f"a/{rel}", f"b/{rel}", n=3))


def _editable_path(project: str, rel: str, module_root: str | None) -> tuple[Path, dict]:
    path = _checked(project, rel)
    info = read_file(project, _canon_rel(project, path), module_root)
    if info.get("error"):
        raise FileNotFoundError(info["error"])
    if not info.get("editable"):
        raise PermissionError(info.get("readonly_reason") or "這個檔案不能在 App 內編輯")
    return path, info


def diff_file(project: str, rel: str, text: str, module_root: str | None = None) -> dict:
    """目前磁碟上的內容與 text 的差異（儲存前預覽、衝突時比較）。"""
    try:
        path = _checked(project, rel)
    except FileNotFoundError as e:
        return {"error": str(e)}
    d = decode(path.read_bytes())
    return {"diff": unified(d["text"], str(text).replace("\r\n", "\n"), _canon_rel(project, path))}


def save_file(project: str, rel: str, text: str, base_sha: str, force: bool = False,
              module_root: str | None = None, home: Path | None = None) -> dict:
    """使用者本人儲存 md。回傳 {ok, backup, sha, diff} 或 {conflict, current_text, current_sha} 或 {error}。"""
    try:
        path, info = _editable_path(project, rel, module_root)
    except (FileNotFoundError, PermissionError) as e:
        return {"error": str(e)}
    rel = info["rel"]
    current = path.read_bytes()
    cur_sha = sha(current)
    if cur_sha != base_sha and not force:
        return {"conflict": True, "current_text": info["text"], "current_sha": cur_sha}
    try:
        data = encode(text, info["encoding"], info["bom"], info["eol"])
    except UnicodeEncodeError as e:
        bad = str(text)[e.start:e.end]
        return {"error": f"「{bad}」無法用這個檔案原本的編碼（{info['encoding_label']}）儲存，請改用其他字"}
    diff = unified(info["text"], decode(data)["text"], rel)
    if data == current:
        return {"ok": True, "unchanged": True, "sha": cur_sha, "backup": None, "diff": ""}
    backup = _backup(project, rel, current, home)
    _atomic_write(path, data)
    return {"ok": True, "backup": str(backup), "sha": sha(data), "diff": diff, "rel": rel}


def restore_backup(project: str, rel: str, base_sha: str, force: bool = False,
                   module_root: str | None = None, home: Path | None = None) -> dict:
    """「復原上一版」：寫回最近一份與目前內容不同的備份；寫回前先把目前內容也備份（復原本身也能再復原）。"""
    try:
        path, info = _editable_path(project, rel, module_root)
    except (FileNotFoundError, PermissionError) as e:
        return {"error": str(e)}
    rel = info["rel"]
    current = path.read_bytes()
    if sha(current) != base_sha and not force:
        return {"conflict": True, "current_text": info["text"], "current_sha": sha(current)}
    prev = next((b for b in list_backups(project, rel, home) if b.read_bytes() != current), None)
    if not prev:
        return {"error": "沒有可以復原的備份"}
    data = prev.read_bytes()
    _backup(project, rel, current, home)
    _atomic_write(path, data)
    return {"ok": True, "restored": prev.name, "sha": sha(data),
            "text": decode(data)["text"], "diff": unified(info["text"], decode(data)["text"], rel)}


# ---- 圖片與外部開啟 ----
def read_image(project: str, text: str, base: str | None = None, module_root: str | None = None) -> dict:
    """md 預覽中的本機圖片轉成 data URL。網路圖片一律不載入（避免追蹤圖片），由畫面改成可點的網址。"""
    r = resolve(project, text, base, module_root)
    if r["kind"] == "url":
        return {"error": "不載入網路圖片", "url": r["url"]}
    if r["kind"] != "file":
        return {"error": "找不到圖片"}
    path = _checked(project, r["rel"])
    mime = IMAGE_TYPES.get(path.suffix.lower())
    if not mime or path.stat().st_size > MAX_IMAGE:
        return {"error": "不支援的圖片或檔案太大"}
    return {"src": f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"}


def open_external(url: str) -> dict:
    r = resolve(".", url)
    if r["kind"] != "url":
        return {"ok": False, "error": "只能開啟 http、https 或 mailto 連結"}
    return {"ok": bool(webbrowser.open(url))}


def _system_open(target: str) -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", target])
    elif sys.platform.startswith("win"):
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", target])


def _reveal(target: str) -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", target])
    elif sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", target])  # explorer 本身是視窗程式
    else:
        subprocess.Popen(["xdg-open", str(Path(target).parent)])


def open_with_system(project: str, rel: str) -> dict:
    """只開允許清單內的類型；其他回傳原因（畫面可改提供「在 Finder／檔案總管中顯示」）。"""
    try:
        path = _checked(project, rel)
    except FileNotFoundError as e:
        return {"ok": False, "error": str(e)}
    reason = system_open_reason(path)
    if reason:
        return {"ok": False, "error": reason, "blocked": True}
    _system_open(str(path))
    return {"ok": True}


def reveal_in_folder(project: str, rel: str) -> dict:
    """在 Finder／檔案總管中顯示（只選取，不執行或開啟檔案）。"""
    try:
        path = _checked(project, rel)
    except FileNotFoundError as e:
        return {"ok": False, "error": str(e)}
    _reveal(str(path))
    return {"ok": True}
