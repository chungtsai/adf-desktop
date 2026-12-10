"""GitLab 連線：位址、token（存系統鑰匙圈）、權限與到期檢查（設計 13.10.1）。

token 只存在 keyring；settings.json、gitlab.json、日誌與例外訊息都不得出現 token。
"""
from __future__ import annotations

import json
import os
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

import keyring

from . import config, gitops

ALLOW_HTTP_LOOPBACK = False  # 只給測試用：True 時接受 http://127.0.0.1／localhost
_SERVICE = "adf-desktop-gitlab"
_LOOPBACK = ("127.0.0.1", "localhost")
_invalid: set[str] = set()  # 已確認失效（401）的位址


class GitLabError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


# ── 位址 ──────────────────────────────────────────────

def validate_url(url: str) -> str:
    u = (url or "").strip()
    try:
        p = urllib.parse.urlsplit(u)
        host, _ = p.hostname, p.port
    except ValueError:
        raise GitLabError("config", "GitLab 位址格式不正確。") from None
    loopback = ALLOW_HTTP_LOOPBACK and p.scheme == "http" and host in _LOOPBACK
    if p.scheme != "https" and not loopback:
        raise GitLabError("config", "GitLab 位址必須以 https:// 開頭。")
    if not host:
        raise GitLabError("config", "GitLab 位址格式不正確。")
    if p.username or p.password or "@" in p.netloc:
        raise GitLabError("config", "GitLab 位址不可包含帳號或密碼。")
    if p.query or p.fragment:
        raise GitLabError("config", "GitLab 位址不可包含查詢參數。")
    return u.rstrip("/")


def base_url(settings: dict) -> tuple[str, str]:
    env = (os.environ.get("ADF_DESKTOP_GITLAB_URL") or "").strip()
    if env:
        return validate_url(env), "env"
    s = (settings.get("gitlab_url") or "").strip()
    if s:
        return validate_url(s), "settings"
    return "", ""


def token_page_url(base: str) -> str:
    return f"{base}/-/user_settings/personal_access_tokens?name=ADF+Desktop&scopes=api"


# ── token（鑰匙圈）────────────────────────────────────

def get_token(base: str) -> str | None:
    try:
        return keyring.get_password(_SERVICE, base)
    except Exception:
        return None


def set_token(base: str, token: str) -> None:
    try:
        keyring.set_password(_SERVICE, base, token)
    except Exception:
        raise GitLabError("config", "無法寫入系統鑰匙圈，請確認系統的憑證管理員可用。") from None


def delete_token(base: str) -> None:
    try:
        keyring.delete_password(_SERVICE, base)
    except Exception:
        pass


# ── HTTP ──────────────────────────────────────────────

def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=os.environ.get("ADF_DESKTOP_CA_FILE") or None)


def _classify_url_error(e: urllib.error.URLError) -> GitLabError:
    r = e.reason
    if isinstance(r, ssl.SSLCertVerificationError) or isinstance(r, ssl.SSLError):
        return GitLabError("cert", "無法驗證 GitLab 的憑證。若公司使用自簽或內部 CA，"
                                   "請設定環境變數 ADF_DESKTOP_CA_FILE 指向 CA 憑證檔（.pem）後重新啟動。")
    if isinstance(r, socket.timeout) or isinstance(r, TimeoutError):
        return GitLabError("network", "連線 GitLab 逾時，請確認網路或 VPN。")
    return GitLabError("network", "無法連線到 GitLab，請確認位址、網路或 VPN。")


def _opener(base: str) -> urllib.request.OpenerDirector:
    host = urllib.parse.urlsplit(base).hostname
    handlers: list = [urllib.request.HTTPSHandler(context=_ssl_context())]
    if host in _LOOPBACK:
        handlers.append(urllib.request.ProxyHandler({}))
    else:
        handlers.append(urllib.request.ProxyHandler())  # 讀 HTTPS_PROXY／NO_PROXY
    return urllib.request.build_opener(*handlers)


def api(base: str, token: str, method: str, path: str, params: dict | None = None,
        body: dict | None = None, timeout: float = 20) -> tuple[object, dict]:
    url = f"{base}/api/v4{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("PRIVATE-TOKEN", token)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _opener(base).open(req, timeout=timeout) as resp:
            raw = resp.read()
            headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise GitLabError("unauthorized", "GitLab 不接受這組 token（可能已過期或被撤銷），請重新連線。") from None
        if e.code == 403:
            raise GitLabError("forbidden", "這組 token 沒有權限執行此操作。") from None
        if e.code == 404:
            raise GitLabError("not_found", "GitLab 上找不到指定的資源。") from None
        raise GitLabError("http", f"GitLab 回應錯誤（HTTP {e.code}）。") from None
    except urllib.error.URLError as e:
        raise _classify_url_error(e) from None
    except (socket.timeout, TimeoutError):
        raise GitLabError("network", "連線 GitLab 逾時，請確認網路或 VPN。") from None
    except (OSError, ValueError):
        raise GitLabError("network", "無法連線到 GitLab，請確認位址、網路或 VPN。") from None
    try:
        return (json.loads(raw) if raw else None), headers
    except ValueError:
        raise GitLabError("http", "GitLab 回應的內容無法解析，請確認位址是否正確。") from None


# ── 連線狀態 ──────────────────────────────────────────

def _cache_path():
    return config.app_dir() / "gitlab.json"


def _load_cache(base: str) -> dict:
    d = config.load_json(_cache_path(), {})
    return d if isinstance(d, dict) and d.get("url") == base else {}


def _save_cache(info: dict) -> None:
    p = _cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def connect(settings: dict, token: str) -> dict:
    base, _ = base_url(settings)
    if not base:
        raise GitLabError("config", "請先設定 GitLab 位址。")
    token = (token or "").strip()
    if not token:
        raise GitLabError("unauthorized", "請貼上 token。")
    info, _h = api(base, token, "GET", "/personal_access_tokens/self")
    info = info if isinstance(info, dict) else {}
    scopes = list(info.get("scopes") or [])
    if info.get("active") is False:
        raise GitLabError("unauthorized", "這組 token 已失效，請重新建立。")
    if "api" not in scopes:
        raise GitLabError("scope", "這組 token 缺少 api 權限，請依指定連結重新建立（勾選 api）。")
    u, _h = api(base, token, "GET", "/user")
    u = u if isinstance(u, dict) else {}
    user = {"username": u.get("username", ""), "name": u.get("name", "")}
    expires_at = info.get("expires_at")
    set_token(base, token)
    _save_cache({"url": base, "user": user, "expires_at": expires_at, "scopes": scopes})
    _invalid.discard(base)
    return {"ok": True, "user": user, "expires_at": expires_at, "scopes": scopes}


def _expires_soon(expires_at: str | None) -> bool:
    if not expires_at:
        return False
    try:
        return (date.fromisoformat(expires_at) - date.today()).days <= 14
    except ValueError:
        return False


def status(settings: dict) -> dict:
    try:
        base, source = base_url(settings)
    except GitLabError:
        base, source = "", ""
    st = {"url": base, "source": source, "connected": False, "invalid": False,
          "expires_soon": False, "git_ok": gitops.git_version_ok()}
    if not base or not get_token(base):
        return st
    cache = _load_cache(base)
    st["connected"] = True
    st["invalid"] = base in _invalid
    if cache:
        st["user"] = cache.get("user")
        st["expires_at"] = cache.get("expires_at")
        st["expires_soon"] = _expires_soon(cache.get("expires_at"))
    return st


def disconnect(settings: dict) -> None:
    base, _ = base_url(settings)
    if not base:
        return
    delete_token(base)
    _invalid.discard(base)
    if _load_cache(base):
        try:
            _cache_path().unlink()
        except OSError:
            pass


def mark_invalid(base: str) -> None:
    _invalid.add(base)


def test_connection(settings: dict) -> list[dict]:
    steps: list[dict] = []

    def add(step: str, ok: bool, detail: str) -> bool:
        steps.append({"step": step, "ok": ok, "detail": detail})
        return ok

    try:
        base, _ = base_url(settings)
    except GitLabError as e:
        base = ""
        add("host", False, e.message)
    else:
        if not base:
            add("host", False, "尚未設定 GitLab 位址。")
    if not steps:
        p = urllib.parse.urlsplit(base)
        try:
            with socket.create_connection((p.hostname, p.port or (443 if p.scheme == "https" else 80)), timeout=10):
                pass
            add("host", True, f"可連線到 {p.hostname}")
        except OSError:
            add("host", False, f"無法連線到 {p.hostname}，請確認網路或 VPN。")
    skip = "前一步未通過，略過。"
    if steps[0]["ok"] and base.startswith("https://"):
        p = urllib.parse.urlsplit(base)
        try:
            with socket.create_connection((p.hostname, p.port or 443), timeout=10) as s:
                with _ssl_context().wrap_socket(s, server_hostname=p.hostname):
                    pass
            add("cert", True, "憑證驗證通過")
        except ssl.SSLError:
            add("cert", False, _classify_url_error(urllib.error.URLError(ssl.SSLCertVerificationError())).message)
        except OSError:
            add("cert", False, "憑證檢查時連線失敗。")
    elif steps[0]["ok"]:
        add("cert", True, "非 https（測試環境），略過憑證檢查")
    else:
        add("cert", False, skip)
    token = get_token(base) if base else None
    if not steps[1]["ok"]:
        add("token", False, skip)
        add("scope", False, skip)
        return steps
    if not token:
        add("token", False, "尚未連線，請先貼上 token。")
        add("scope", False, skip)
        return steps
    try:
        u, _h = api(base, token, "GET", "/user")
        add("token", True, f"token 有效（{(u or {}).get('username', '')}）")
    except GitLabError as e:
        if e.kind == "unauthorized":
            mark_invalid(base)
        add("token", False, e.message)
        add("scope", False, skip)
        return steps
    try:
        info, _h = api(base, token, "GET", "/personal_access_tokens/self")
        ok = "api" in ((info or {}).get("scopes") or [])
        add("scope", ok, "具備 api 權限" if ok else "token 缺少 api 權限，請重新建立。")
    except GitLabError as e:
        add("scope", False, e.message)
    return steps
