"""App 自用的 Git／Node.js 工具管理（Windows）。

偵測缺少的工具、從官方網站下載固定版本（核對 SHA256）、安全解壓到 App 私有的工具資料夾，
並只對 App 自己設定 PATH 與環境變數（不改系統 PATH、不影響電腦上原本裝的工具）。
"""

import hashlib
import importlib.util
import os
import shutil
import ssl
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Callable

# 版本、網址、SHA256 固定寫在這裡，以官方發佈頁為準：
#   Git：https://github.com/git-for-windows/git/releases/tag/v2.56.1.windows.2（發佈頁的 SHA-256 表）
#   Node.js（LTS）：https://nodejs.org/dist/v26.15.0/SHASUMS256.txt
TOOLS: dict[str, dict] = {
    "git": {
        "version": "2.56.1.2",
        "url": "https://github.com/git-for-windows/git/releases/download/"
               "v2.56.1.windows.2/Git-2.56.1.2-64-bit.tar.bz2",
        "sha256": "72af905d9b890c0d3f9d5107dad790cc9a6218d9fd66514556cb790e5ea91875",
        "size": 207515373,
        "kind": "tar.bz2",
        "bin": ["cmd", "bin"],
    },
    "node": {
        "version": "26.15.0",
        "url": "https://nodejs.org/dist/v26.15.0/node-v26.15.0-win-x64.zip",
        "sha256": "879421a4c4fc4c77a55c8e12ac1e1dadb3c4d4a52292d89d86a853468ba97f53",
        "size": 41178511,
        "kind": "zip",
        "bin": ["node-v26.15.0-win-x64"],
    },
}

BUNDLED_MARKER = "adf-desktop.bundled"
_CHUNK = 256 * 1024


class ToolError(Exception):
    """kind：network、sha_mismatch、bad_archive、io。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


def tools_root() -> Path:
    override = os.environ.get("ADF_DESKTOP_TOOLS_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "ADF Desktop" / "tools"


def own_paths() -> list[str]:
    """已安裝的 App 自用工具的 bin 路徑（Git 在前、Node 在後）。"""
    root = tools_root()
    out = []
    for name, spec in TOOLS.items():
        base = root / name
        if not base.is_dir():
            continue
        for sub in spec["bin"]:
            p = base / sub
            if p.is_dir():
                out.append(str(p))
    return out


def is_bundled() -> bool:
    if sys.platform != "win32":
        return False
    prefix = Path(sys.prefix)
    return (prefix / "pythonw.exe").exists() and (prefix.parent / BUNDLED_MARKER).exists()


def _sdk_bundled_dir() -> str | None:
    try:
        spec = importlib.util.find_spec("claude_agent_sdk")
    except (ImportError, ValueError):
        return None
    if not spec or not spec.submodule_search_locations:
        return None
    for loc in spec.submodule_search_locations:
        d = Path(loc) / "_bundled"
        if d.is_dir():
            return str(d)
    return None


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def apply_env(environ=None) -> None:
    if environ is None:
        environ = os.environ
    front = own_paths()
    if is_bundled():
        d = _sdk_bundled_dir()
        if d:
            front.append(d)

    path_key = next((k for k in environ if k.upper() == "PATH"), "PATH")
    parts = [p for p in environ.get(path_key, "").split(os.pathsep) if p]
    if front:
        wanted = {_norm(p) for p in front}
        rest = [p for p in parts if _norm(p) not in wanted]
        environ[path_key] = os.pathsep.join(front + rest)

    bash = tools_root() / "git" / "bin" / "bash.exe"
    if bash.is_file():
        environ["CLAUDE_CODE_GIT_BASH_PATH"] = str(bash)
        try:
            count = int(environ.get("GIT_CONFIG_COUNT") or 0)
        except ValueError:
            count = 0
        already = any(environ.get(f"GIT_CONFIG_KEY_{i}") == "http.sslBackend" for i in range(count))
        if not already:
            environ[f"GIT_CONFIG_KEY_{count}"] = "http.sslBackend"
            environ[f"GIT_CONFIG_VALUE_{count}"] = "schannel"
            environ["GIT_CONFIG_COUNT"] = str(count + 1)


def missing() -> list[str]:
    return [n for n in ("git", "node") if not shutil.which(n)]


# ---------- 下載 ----------

def _download(name: str, spec: dict, dest: Path, progress: Callable[[str, int, int], None]) -> None:
    url = spec["url"]
    ctx = ssl.create_default_context()  # Windows 會載入系統憑證存放區
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
    sha = hashlib.sha256()
    try:
        with opener.open(url, timeout=30) as resp, open(dest, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0) or int(spec.get("size") or 0)
            done = 0
            progress("download", 0, total)
            while True:
                chunk = resp.read(_CHUNK)
                if not chunk:
                    break
                f.write(chunk)
                sha.update(chunk)
                done += len(chunk)
                progress("download", done, total)
    except urllib.error.HTTPError as e:
        raise ToolError("network", f"無法下載 {url}（伺服器回應 {e.code}）") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        reason = getattr(e, "reason", e)
        raise ToolError("network", f"無法下載 {url}（{reason}）") from None
    except ssl.SSLError as e:
        raise ToolError("network", f"無法下載 {url}（{e}）") from None
    except OSError as e:
        raise ToolError("io", f"無法寫入暫存檔：{e}") from None
    except Exception as e:  # http.client.HTTPException（連線中斷等）
        raise ToolError("network", f"無法下載 {url}（{e}）") from None
    if sha.hexdigest().lower() != spec["sha256"].lower():
        raise ToolError("sha_mismatch", f"下載內容的 SHA256 與預期不符，已丟棄（{name}）")


# ---------- 解壓 ----------

def _safe_rel(name: str) -> PurePosixPath:
    n = name.replace("\\", "/")
    if not n or n.startswith("/") or (len(n) > 1 and n[1] == ":"):
        raise ToolError("bad_archive", f"壓縮檔含不安全的路徑：{name}")
    p = PurePosixPath(n)
    if any(part == ".." for part in p.parts):
        raise ToolError("bad_archive", f"壓縮檔含不安全的路徑：{name}")
    return p


def _inside(dest: Path, rel: PurePosixPath) -> Path:
    target = (dest / Path(*rel.parts)).resolve()
    root = dest.resolve()
    if target != root and root not in target.parents:
        raise ToolError("bad_archive", f"壓縮檔含不安全的路徑：{rel}")
    return target


def _extract_zip(archive: Path, dest: Path, progress) -> None:
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        plan = []
        for info in infos:
            rel = _safe_rel(info.filename)
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and (stat.S_ISLNK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode)
                         or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
                raise ToolError("bad_archive", f"壓縮檔含連結或特殊檔案：{info.filename}")
            plan.append((info, _inside(dest, rel)))
        total = len(plan)
        for i, (info, target) in enumerate(plan, 1):
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, _CHUNK)
            progress("extract", i, total)


# Git for Windows 完整可攜版內的 MSYS 虛擬路徑符號連結（指向 /proc，由 MSYS 執行環境自行提供）：
# 只略過這幾個名稱與目標完全相符的連結，其他符號連結一律拒絕
_SKIP_SYMLINKS = {
    "dev/fd": "/proc/self/fd",
    "dev/stdin": "/proc/self/fd/0",
    "dev/stdout": "/proc/self/fd/1",
    "dev/stderr": "/proc/self/fd/2",
    "etc/mtab": "/proc/mounts",
}


def _extract_tar(archive: Path, dest: Path, progress) -> None:
    with tarfile.open(archive, "r:bz2") as tf:
        progress("extract", 0, 0)  # 驗證階段要讀完整個 bz2，先通知畫面
        members = tf.getmembers()
        plan = []
        files: dict = {}  # 已出現的一般檔：正規化路徑 -> 目標路徑
        for m in members:
            if m.issym() and _SKIP_SYMLINKS.get(m.name.lstrip("./")) == m.linkname:
                continue
            rel = _safe_rel(m.name)
            target = _inside(dest, rel)
            link = None
            if m.islnk():
                lrel = _safe_rel(m.linkname)
                _inside(dest, lrel)
                link = files.get(lrel)
                if link is None:
                    raise ToolError("bad_archive", f"壓縮檔含不安全的連結：{m.name}")
                files[rel] = target
            elif m.isfile():
                files[rel] = target
            elif not m.isdir():
                raise ToolError("bad_archive", f"壓縮檔含連結或特殊檔案：{m.name}")
            plan.append((m, target, link))
        total = len(plan)
        for i, (m, target, link) in enumerate(plan, 1):
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif link is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(link, target)
                except OSError:
                    shutil.copyfile(link, target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    raise ToolError("bad_archive", f"無法讀取：{m.name}")
                with src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, _CHUNK)
            progress("extract", i, total)


def _extract(spec: dict, archive: Path, dest: Path, progress) -> None:
    try:
        dest.mkdir(parents=True)
        if spec["kind"] == "zip":
            _extract_zip(archive, dest, progress)
        else:
            _extract_tar(archive, dest, progress)
    except ToolError:
        raise
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error, ValueError) as e:
        raise ToolError("bad_archive", f"壓縮檔損毀或格式不正確：{e}") from None
    except OSError as e:
        if e.errno is None:  # bz2 等解壓縮資料錯誤沒有 errno
            raise ToolError("bad_archive", f"壓縮檔損毀或格式不正確：{e}") from None
        raise ToolError("io", f"無法寫入工具資料夾：{e}") from None


def _rmtree(p: Path) -> None:
    def onerr(func, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass
    shutil.rmtree(p, onexc=onerr) if sys.version_info >= (3, 12) else shutil.rmtree(p, onerror=onerr)


def _rename(src: Path, dst: Path, wait: float = 30.0) -> None:
    """改名資料夾。剛解壓的檔案常被防毒或索引服務短暫開著，Windows 會回「存取被拒」：重試到 wait 秒。"""
    delay, end = 0.25, time.monotonic() + wait
    while True:
        try:
            src.rename(dst)
            return
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 2.0)


def _cleanup_leftovers(name: str, root: Path) -> None:
    """清掉上次安裝中途被關閉而留下的下載暫存檔（.dl-）與舊版資料夾（.old-）。"""
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for p in entries:
        try:
            if p.name.startswith(f".dl-{name}-") and p.is_file():
                p.unlink()
            elif p.name.startswith(f".old-{name}-") and p.is_dir():
                _rmtree(p)
        except OSError:
            pass


def install(name: str, progress: Callable[[str, int, int], None]) -> None:
    spec = TOOLS[name]
    root = tools_root()
    _cleanup_leftovers(name, root)
    try:
        root.mkdir(parents=True, exist_ok=True)
        fd, dl_name = tempfile.mkstemp(prefix=f".dl-{name}-", dir=root)
        os.close(fd)
    except OSError as e:
        raise ToolError("io", f"無法建立工具資料夾：{e}") from None
    dl = Path(dl_name)
    tmp = root / f".tmp-{name}"
    old = None
    try:
        _download(name, spec, dl, progress)
        if tmp.exists():
            _rmtree(tmp)
        _extract(spec, dl, tmp, progress)
        final = root / name
        try:
            if final.exists():
                old = root / f".old-{name}-{uuid.uuid4().hex[:8]}"
                _rename(final, old)
            try:
                _rename(tmp, final)
            except OSError:
                if old is not None and not final.exists():
                    _rename(old, final)
                    old = None
                raise
        except OSError as e:
            raise ToolError("io", f"無法安裝到工具資料夾：{e}") from None
    finally:
        try:
            dl.unlink()
        except OSError:
            pass
        if tmp.exists():
            _rmtree(tmp)
        if old is not None and old.exists():
            _rmtree(old)
    apply_env()
