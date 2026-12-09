"""對話與文件中的連結：解析、讀取、以系統程式開啟（設計 12.6）。

- 網址只接受 http、https、mailto，交給系統預設瀏覽器；App 視窗本身不導覽。
- 檔案一律限制在專案資料夾內（realpath 比對，拒絕 .. 與 symlink 逃逸）。
- 這一步只讀不寫；編輯（save_file）在後續步驟加入。
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import unquote, urlparse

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
MAX_TEXT = 2 * 1024 * 1024
MAX_IMAGE = 5 * 1024 * 1024

_LINE = re.compile(r"^(?P<path>.+?):(?P<line>\d+)(?:[-:]\d+)?$")
_FRAG_LINE = re.compile(r"^L(?P<line>\d+)(?:-L?\d+)?$")
_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_WIN_DRIVE = re.compile(r"^[a-zA-Z]:[\\/]")


def _inside(root: Path, target: Path) -> bool:
    try:
        return os.path.commonpath([str(root), str(target)]) == str(root)
    except ValueError:  # 不同磁碟
        return False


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


def viewer_for(path: Path) -> str:
    """md＝App 內預覽；text＝App 內唯讀顯示；system＝用系統預設程式開啟；dir＝資料夾。"""
    if path.is_dir():
        return "dir"
    ext = path.suffix.lower() or path.name.lower()
    if ext in MD_EXT:
        return "md"
    if ext in TEXT_EXT:
        return "text"
    if ext in IMAGE_TYPES:
        return "system"
    try:
        with path.open("rb") as f:
            head = f.read(8192)
    except OSError:
        return "system"
    if b"\0" in head:
        return "system"
    try:
        head.decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "system"


def resolve(project: str, text: str, base: str | None = None, module_root: str | None = None) -> dict:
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
        return {**out, "kind": "invalid"}
    t = parse_target(raw)
    if not t["path"]:
        return out
    root = Path(os.path.realpath(project))
    p = Path(os.path.expanduser(t["path"]))
    bases = [p] if p.is_absolute() else [Path(project) / b / p for b in dict.fromkeys(
        [x for x in (base, ".", module_root) if x])]
    outside = False
    for cand in bases:
        if not os.path.lexists(cand):
            continue
        real = Path(os.path.realpath(cand))
        if not _inside(root, real):
            outside = True
            continue
        if not real.exists():
            continue
        rel = real.relative_to(root).as_posix() if real != root else "."
        return {**out, "kind": "file", "rel": rel, "line": t["line"], "anchor": t["anchor"],
                "viewer": viewer_for(real), "ext": real.suffix.lower()}
    return {**out, "kind": "outside" if outside else "missing"}


def resolve_many(project: str, texts: list[str], base: str | None = None, module_root: str | None = None) -> dict:
    return {t: resolve(project, t, base, module_root) for t in list(dict.fromkeys(texts or []))[:500]}


def _checked(project: str, rel: str) -> Path:
    root = Path(os.path.realpath(project))
    real = Path(os.path.realpath(root / rel))
    if not _inside(root, real) or not real.exists():
        raise FileNotFoundError(f"找不到專案內的檔案：{rel}")
    return real


def module_of(rel: str, module_root: str | None) -> str | None:
    pre = (Path(module_root or ".") / "modules").as_posix().split("/")
    parts = rel.split("/")
    return parts[len(pre)] if parts[:len(pre)] == pre and len(parts) > len(pre) + 1 else None


def read_file(project: str, rel: str, module_root: str | None = None) -> dict:
    try:
        path = _checked(project, rel)
    except FileNotFoundError as e:
        return {"error": str(e)}
    size = path.stat().st_size
    viewer = viewer_for(path)
    info = {"rel": rel, "name": path.name, "size": size, "viewer": viewer, "ext": path.suffix.lower(),
            "module": module_of(rel, module_root), "mtime": path.stat().st_mtime}
    if viewer not in ("md", "text"):
        return info
    if size > MAX_TEXT:
        return {**info, "too_large": True}
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return {**info, "viewer": "system"}
    try:
        text = data.decode("utf-8-sig")
        info["encoding_issue"] = False
    except UnicodeDecodeError:
        text = data.decode("utf-8", "replace")
        info["encoding_issue"] = True
    info["text"] = text.replace("\r\n", "\n")
    return info


def read_image(project: str, text: str, base: str | None = None, module_root: str | None = None) -> dict:
    """md 預覽中的本機圖片轉成 data URL（App 頁面不直接讀本機檔案）。"""
    r = resolve(project, text, base, module_root)
    if r["kind"] == "url" and r["url"].startswith("https://"):
        return {"src": r["url"]}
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


def open_with_system(project: str, rel: str) -> dict:
    try:
        path = _checked(project, rel)
    except FileNotFoundError as e:
        return {"ok": False, "error": str(e)}
    _system_open(str(path))
    return {"ok": True}
