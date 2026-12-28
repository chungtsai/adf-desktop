"""快捷內容遠端更新（設計 13.6）：從指定的 https 網址取得快捷按鈕、常用文字、角色說明與議題單表單。

  python -m adf_desktop.remote_quick check <檔案>    發布前檢查格式

只接受文字資料；整份通過檢查才採用，不合格時沿用上一份。快取在 ~/.adf-desktop/remote/：
quick.json（原始內容）與 meta.json（{url, version, sha256, fetched_at, etag}）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, gitlab, quick, tickets
from .config import ROLES, app_dir, load_json, save_json

FORMAT = 1
MAX_BYTES = 512 * 1024
TIMEOUT = 10
GUIDE_MAX = 300
KINDS = {"quick": "快捷按鈕", "snippets": "常用文字", "role_guide": "角色說明", "ticket_forms": "議題單表單"}
_KEYS = {"format", "version", "min_app", "disabled", *KINDS}
_VERSION = re.compile(r"\d+(\.\d+){0,3}")
_DISABLED = re.compile(r"(quick|snippets):[a-z0-9][a-z0-9_-]{0,63}")
CERT_MSG = ("無法驗證網站的憑證。若公司使用自簽或內部 CA，請設定環境變數 ADF_DESKTOP_CA_FILE 指向 CA 憑證檔（.pem）後"
            "重新啟動，或請 IT 協助設定。")
_lock = threading.Lock()


class RemoteError(Exception):
    """無法採用；args[0] 是給使用者看的原因。"""


# ---- 位址 ----
def validate_url(url: str) -> str:
    u = (url or "").strip()
    try:
        p = urllib.parse.urlsplit(u)
        host, _ = p.hostname, p.port
    except ValueError:
        raise RemoteError("網址格式不正確") from None
    loopback = gitlab.ALLOW_HTTP_LOOPBACK and p.scheme == "http" and host in ("127.0.0.1", "localhost")  # 只給測試用
    if p.scheme != "https" and not loopback:
        raise RemoteError("網址必須以 https:// 開頭")
    if not host or re.search(r"[\s\x00-\x1f]", u):
        raise RemoteError("網址格式不正確")
    if "@" in p.netloc:
        raise RemoteError("網址不可以包含帳號或密碼")
    return u


def source(settings: dict) -> tuple[str, str]:
    """(網址, 來源 env|settings|"")；環境參數優先，不檢查格式。"""
    env = (os.environ.get("ADF_DESKTOP_QUICK_URL") or "").strip()
    if env:
        return env, "env"
    s = str(settings.get("quick_url") or "").strip()
    return (s, "settings") if s else ("", "")


# ---- 檢查 ----
def _ver(v: str) -> tuple:
    n = [int(x) for x in v.split(".")]
    return tuple(n + [0] * (4 - len(n)))


def check(raw: bytes) -> dict:
    """檢查整份內容並回傳乾淨的資料；不合格拋 RemoteError（指出第一個錯誤位置）。未知的 key 記在 ignored。"""
    if len(raw) > MAX_BYTES:
        raise RemoteError("內容超過 512 KB")
    try:
        d = json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise RemoteError("內容不是 UTF-8 文字") from None
    except json.JSONDecodeError as e:
        raise RemoteError(f"不是正確的 JSON（第 {e.lineno} 行第 {e.colno} 字）") from None
    except (ValueError, RecursionError):
        raise RemoteError("不是正確的 JSON") from None
    if not isinstance(d, dict):
        raise RemoteError("最外層要是物件")
    if isinstance(d.get("format"), bool) or d.get("format") != FORMAT:
        raise RemoteError(f"format 要是 {FORMAT}")
    version, min_app = d.get("version"), d.get("min_app", "")
    if not isinstance(version, str) or not version.strip() or len(version) > 40:
        raise RemoteError("version 必填，最多 40 字")
    if min_app and (not isinstance(min_app, str) or not _VERSION.fullmatch(min_app)):
        raise RemoteError("min_app 要像 0.3.0")
    if min_app and _ver(min_app) > _ver(__version__):
        raise RemoteError(f"快捷內容需要較新的 App（{min_app} 以上，目前是 {__version__}）")
    try:
        out = {"version": quick.strip_control(version).strip(), "min_app": min_app,
               "quick": quick.check_items("quick", d.get("quick", []), "quick"),
               "snippets": quick.check_items("snippets", d.get("snippets", []), "snippets"),
               "ticket_forms": _forms(d.get("ticket_forms", {}))}
    except ValueError as e:
        raise RemoteError(str(e)) from None
    for x in out["quick"]:
        x["send"] = False
    for x in out["snippets"]:
        x["pinned"] = False
    guide = d.get("role_guide", {})
    if not isinstance(guide, dict) or any(k not in ROLES or not isinstance(v, str) for k, v in guide.items()):
        raise RemoteError(f"role_guide 要是「角色: 文字」，角色只能是 {'、'.join(ROLES)}")
    for k, v in guide.items():
        if len(v) > GUIDE_MAX:
            raise RemoteError(f"role_guide.{k} 最多 {GUIDE_MAX} 字")
    out["role_guide"] = {k: v for k, v in guide.items() if v.strip()}
    off = d.get("disabled", [])
    if not isinstance(off, list) or any(not isinstance(x, str) or not _DISABLED.fullmatch(x) for x in off):
        raise RemoteError("disabled 要是「quick:<id>」或「snippets:<id>」的清單")
    out["disabled"] = list(dict.fromkeys(off))
    out["ignored"] = sorted(str(k)[:40] for k in d if k not in _KEYS)[:20]
    return out


def _forms(forms) -> dict:
    """只留已知欄位；文字去掉控制標籤。"""
    tickets.check_forms(forms)
    text = lambda s: quick.strip_control(s).strip()  # noqa: E731
    pair = lambda x: {"id": x["id"], "label": text(x["label"])}  # noqa: E731
    out = {kind: {"subtypes": [pair(s) for s in f["subtypes"]],
                  "fields": [{**pair(x), "type": x["type"], "required": x.get("required", False),
                              **({"options": [pair(o) for o in x["options"]]} if x["type"] == "select" else {})}
                             for x in f.get("fields", [])]} for kind, f in forms.items()}
    return tickets.check_forms(out)  # 去掉標籤後 label 可能變成空白


# ---- 取得 ----
class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """轉址的目標也要符合同樣的規則。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url: str, etag: str = "") -> tuple[bytes | None, str]:
    """(內容, ETag)；沒有變更（304）時內容是 None。"""
    try:
        handlers: list = [urllib.request.HTTPSHandler(context=gitlab._ssl_context()), _HttpsOnly()]
    except OSError:
        raise RemoteError("讀不到 ADF_DESKTOP_CA_FILE 指定的憑證檔，請確認路徑") from None
    if urllib.parse.urlsplit(url).hostname in ("127.0.0.1", "localhost"):
        handlers.append(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "adf-desktop",
                                               **({"If-None-Match": etag} if etag else {})})
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=TIMEOUT) as r:
            return r.read(MAX_BYTES + 1), r.headers.get("ETag") or ""
    except urllib.error.HTTPError as e:
        e.close()
        if e.code == 304 and etag:
            return None, etag
        raise RemoteError(f"網站回應錯誤（HTTP {e.code}）") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError):
            raise RemoteError(CERT_MSG) from None
        if isinstance(e.reason, TimeoutError):
            raise RemoteError("連線逾時，請確認網路或 VPN") from None
        raise RemoteError("無法連線，請確認網址、網路或 VPN") from None
    except TimeoutError:
        raise RemoteError("連線逾時，請確認網路或 VPN") from None
    except RemoteError:
        raise
    except Exception as e:  # noqa: BLE001  連線中斷等
        raise RemoteError(f"取得失敗（{type(e).__name__}）") from None


# ---- 快取 ----
def _dir() -> Path:
    return app_dir() / "remote"


def _cached(url: str) -> tuple[dict | None, dict]:
    """這個網址的快取 (檢查過的內容, meta)。內容被改過、網址不同或不再合格時不用。"""
    meta = load_json(_dir() / "meta.json", {})
    if not isinstance(meta, dict) or not url or meta.get("url") != url:
        return None, {}
    try:
        raw = (_dir() / "quick.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != meta.get("sha256"):
            return None, {}
        return check(raw), meta
    except (OSError, RemoteError):
        return None, {}


def _store(raw: bytes, meta: dict) -> None:
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "quick.json.tmp"
    tmp.write_bytes(raw)
    os.replace(tmp, d / "quick.json")
    save_json(d / "meta.json", meta)


# ---- 差異（畫面上的「新增 2、修改 1、停用 1」）----
def _names(c: dict | None) -> dict[str, tuple]:
    """{類別:id: (名稱, 內容)}，用來比較兩份內容。"""
    out = {}
    for kind in ("quick", "snippets"):
        for x in (c or {}).get(kind) or []:
            out[f"{kind}:{x['id']}"] = (f"{KINDS[kind]}：{x.get('label') or x.get('title')}", x)
    for k, v in ((c or {}).get("role_guide") or {}).items():
        out[f"role_guide:{k}"] = (f"{KINDS['role_guide']}：{ROLES[k]}", v)
    for k, v in ((c or {}).get("ticket_forms") or {}).items():
        out[f"ticket_forms:{k}"] = (f"{KINDS['ticket_forms']}：{tickets.TYPES.get(k, k)}", v)
    return out


def _builtin_names() -> dict[str, str]:
    return {f"{kind}:{x['id']}": f"{KINDS[kind]}：{x.get('label') or x.get('title')}"
            for kind in ("quick", "snippets") for x in quick.BUILTIN[kind]}


def diff(old: dict | None, new: dict) -> dict:
    """{added, changed, removed}：各是名稱清單。和內建同 id 的算修改；移除後恢復成內建的也算修改。"""
    a, b, base = _names(old), _names(new), _builtin_names()
    has_base = lambda k: k in base or k.startswith(("role_guide:", "ticket_forms:"))  # noqa: E731
    off_old, off_new = set((old or {}).get("disabled") or []), set(new["disabled"])
    added = [b[k][0] for k in b if k not in a and not has_base(k)]
    changed = [b[k][0] for k in b if (k in a and a[k][1] != b[k][1]) or (k not in a and has_base(k))]
    changed += [a[k][0] + "（恢復內建）" for k in a if k not in b and has_base(k) and k not in off_new]
    removed = [a[k][0] for k in a if k not in b and not has_base(k)]
    removed += [base[k] for k in new["disabled"] if k in base and k not in off_old and k not in b]
    added += [base[k] + "（恢復）" for k in off_old - off_new if k in base and k not in a and k not in b]
    return {"added": added, "changed": changed, "removed": removed}


class Remote:
    """目前採用的遠端內容。content 為 None 時只用內建。"""

    def __init__(self, settings):
        self._settings = settings  # () -> dict
        self.content: dict | None = None
        self._meta: dict = {}
        self._error = ""
        self._loaded = ""
        self.load()

    def load(self) -> None:
        """依目前設定讀快取（不連網）。換了網址時舊快取不沿用。"""
        with _lock:
            self._load()

    def _load(self) -> None:
        url, _ = source(self._settings())
        self._loaded, self._error = url, ""
        try:
            self.content, self._meta = _cached(validate_url(url)) if url else (None, {})
        except RemoteError as e:
            self.content, self._meta, self._error = None, {}, e.args[0]
        self._apply()

    def _apply(self) -> None:
        tickets.use_forms((self.active() or {}).get("ticket_forms"))

    def active(self) -> dict | None:
        return None if self._settings().get("quick_builtin") else self.content

    def refresh(self) -> dict:
        """連網檢查一次。回傳 {ok, updated, version, diff} 或 {error}；沒有設定網址時 {ok, off}。"""
        with _lock:
            url, _ = source(self._settings())
            if url != self._loaded:
                self._load()
            if not url or self._settings().get("quick_builtin"):
                return {"ok": True, "off": True}
            try:
                url = validate_url(url)
                raw, etag = _download(url, self._meta.get("etag", "") if self.content else "")
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                if raw is None or (self.content and hashlib.sha256(raw).hexdigest() == self._meta.get("sha256")):
                    self._meta = {**self._meta, "etag": etag, "checked_at": now}
                    save_json(_dir() / "meta.json", self._meta)
                    self._error = ""
                    return {"ok": True, "updated": False}
                new = check(raw)
                meta = {"url": url, "version": new["version"], "sha256": hashlib.sha256(raw).hexdigest(),
                        "etag": etag, "fetched_at": now, "checked_at": now}
                _store(raw, meta)
            except RemoteError as e:
                self._error = e.args[0]
                return {"error": self._error}
            except OSError as e:
                self._error = f"無法寫入快取：{e.strerror or e}"
                return {"error": self._error}
            changes = diff(self.content, new)
            self.content, self._meta, self._error = new, meta, ""
            self._apply()
            return {"ok": True, "updated": True, "version": new["version"], "diff": changes}

    def status(self) -> dict:
        """畫面用：來源、版本、時間與狀態說明。"""
        s = self._settings()
        url, src = source(s)
        paused = bool(s.get("quick_builtin"))
        if not url:
            state, text = "builtin", "使用 App 內建內容"
        elif paused:
            state, text = "paused", "暫時改用 App 內建內容"
        elif self._error:
            state = "cached" if self.content else "error"
            text = f"沿用上次取得的內容：{self._error}" if self.content else f"使用 App 內建內容：{self._error}"
        elif self.content:
            state, text = "ok", "最新" if self._meta.get("checked_at") else "已取得"
        else:
            state, text = "pending", "還沒有取得內容"
        return {"url": url, "source": src, "paused": paused, "state": state, "text": text,
                "version": (self.content or {}).get("version", ""), "fetched_at": self._meta.get("fetched_at", ""),
                "checked_at": self._meta.get("checked_at", ""), "ignored": (self.content or {}).get("ignored", [])}


def summary(c: dict) -> str:
    n = [f"{KINDS[k]} {len(c[k])} 筆" for k in KINDS if c[k]] + ([f"停用內建 {len(c['disabled'])} 筆"] if c["disabled"] else [])
    return "、".join(n) or "沒有任何內容"


def check_file(path: str | Path) -> dict:
    """發布前檢查（畫面與指令共用）：{ok, version, summary, ignored} 或 {error}。"""
    try:
        with open(path, "rb") as f:
            c = check(f.read(MAX_BYTES + 1))
    except OSError as e:
        return {"error": f"讀不到檔案：{e.strerror or e}"}
    except RemoteError as e:
        return {"error": e.args[0]}
    unknown = [x for x in c["disabled"] if x not in _builtin_names()]
    return {"ok": True, "version": c["version"], "summary": summary(c), "ignored": c["ignored"], "unknown_disabled": unknown}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "check":
        print("用法：python -m adf_desktop.remote_quick check <檔案>", file=sys.stderr)
        return 2
    r = check_file(argv[1])
    if r.get("error"):
        print(f"不合格：{r['error']}", file=sys.stderr)
        return 1
    print(f"格式正確：版本 {r['version']}，{r['summary']}")
    if r["ignored"]:
        print(f"注意：不認得的項目會被忽略：{'、'.join(r['ignored'])}")
    if r["unknown_disabled"]:
        print(f"注意：disabled 中沒有這些內建項目：{'、'.join(r['unknown_disabled'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
