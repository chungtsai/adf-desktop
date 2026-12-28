"""GitLab 連線：位址、token（存系統鑰匙圈）、權限與到期檢查（設計 13.10.1）。

token 只存在 keyring；settings.json、gitlab.json、日誌與例外訊息都不得出現 token。
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date

import keyring

from . import config, gitops

ALLOW_HTTP_LOOPBACK = os.environ.get("ADF_DESKTOP_TEST_ALLOW_HTTP") == "1"  # 只給測試用：True 時接受 http://127.0.0.1／localhost
INVALID_MSG = "GitLab token 已失效或被撤銷，請重新設定"
_SERVICE = "adf-desktop"  # service 固定，account 為 GitLab 位址
_LOOPBACK = ("127.0.0.1", "localhost")
_invalid: set[str] = set()  # 已確認失效（401）的位址
CERT_MSG = ("無法驗證 GitLab 的憑證。若公司使用自簽或內部 CA，"
            "請設定環境變數 ADF_DESKTOP_CA_FILE 指向 CA 憑證檔（.pem）後重新啟動，或請 IT 協助設定。")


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
        return GitLabError("cert", CERT_MSG)
    if isinstance(r, socket.timeout) or isinstance(r, TimeoutError):
        return GitLabError("network", "連線 GitLab 逾時，請確認網路或 VPN。")
    return GitLabError("network", "無法連線到 GitLab，請確認位址、網路或 VPN。")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟隨轉址，避免 PRIVATE-TOKEN 被送到其他主機。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(base: str) -> urllib.request.OpenerDirector:
    host = urllib.parse.urlsplit(base).hostname
    handlers: list = [urllib.request.HTTPSHandler(context=_ssl_context()), _NoRedirect()]
    if host in _LOOPBACK:
        handlers.append(urllib.request.ProxyHandler({}))
    else:
        handlers.append(urllib.request.ProxyHandler())  # 讀 HTTPS_PROXY／NO_PROXY
    return urllib.request.build_opener(*handlers)


def _http_error(e: urllib.error.HTTPError) -> GitLabError:
    """HTTP 錯誤碼對應成 GitLabError（api() 與 upload() 共用）。"""
    if e.code == 401:
        return GitLabError("unauthorized", "GitLab 不接受這組 token（可能已過期或被撤銷），請重新連線。")
    if e.code == 403:
        return GitLabError("forbidden", "這組 token 沒有權限執行此操作。")
    if e.code == 404:
        return GitLabError("not_found", "GitLab 上找不到指定的資源。")
    if e.code == 413:
        return GitLabError("too_large", "檔案太大，GitLab 不接受。")
    if 300 <= e.code < 400:
        return GitLabError("http", "GitLab 位址發生轉址，為保護 token 已中止，請改填最終的 GitLab 位址。")
    return GitLabError("http", f"GitLab 回應錯誤（HTTP {e.code}）。")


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
        raise _http_error(e) from None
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


def upload(base: str, token: str, project_path: str, filename: str, data: bytes,
           timeout: float = 60) -> dict:
    """POST /projects/:id/uploads（multipart）；回 GitLab 的 JSON（含 markdown）。"""
    boundary = "----adf-desktop-" + os.urandom(12).hex()
    safe = filename.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{safe}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8")
    body = head + data + f"\r\n--{boundary}--\r\n".encode()
    pid = urllib.parse.quote(project_path, safe="")
    req = urllib.request.Request(f"{base}/api/v4/projects/{pid}/uploads", data=body, method="POST")
    req.add_header("PRIVATE-TOKEN", token)
    req.add_header("Accept", "application/json")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    try:
        with _opener(base).open(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise _http_error(e) from None
    except urllib.error.URLError as e:
        raise _classify_url_error(e) from None
    except (socket.timeout, TimeoutError):
        raise GitLabError("network", "連線 GitLab 逾時，請確認網路或 VPN。") from None
    except (OSError, ValueError):
        raise GitLabError("network", "無法連線到 GitLab，請確認位址、網路或 VPN。") from None
    try:
        out = json.loads(raw) if raw else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        raise GitLabError("http", "GitLab 回應的內容無法解析，請確認位址是否正確。")
    return out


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
    try:
        _save_cache({"url": base, "user": user, "expires_at": expires_at, "scopes": scopes})
    except OSError:
        raise GitLabError("config", "無法寫入本機設定資料夾。") from None
    set_token(base, token)
    _invalid.discard(base)
    return {"ok": True, "user": user, "expires_at": expires_at, "scopes": scopes}


def _days_left(expires_at: str | None) -> int | None:
    try:
        return (date.fromisoformat(expires_at) - date.today()).days if expires_at else None
    except ValueError:
        return None


def _expires_soon(expires_at: str | None) -> bool:
    d = _days_left(expires_at)
    return d is not None and d <= 14


def _expired(expires_at: str | None) -> bool:
    d = _days_left(expires_at)
    return d is not None and d < 0


def status(settings: dict) -> dict:
    try:
        base, source = base_url(settings)
    except GitLabError:
        base, source = "", ""
    st = {"url": base, "source": source, "connected": False, "invalid": False,
          "expires_soon": False, "expired": False, "git_ok": gitops.git_version_ok()}
    if not base or not get_token(base):
        return st
    cache = _load_cache(base)
    st["connected"] = True
    st["invalid"] = base in _invalid
    if cache:
        st["user"] = cache.get("user")
        st["expires_at"] = cache.get("expires_at")
        st["expires_soon"] = _expires_soon(cache.get("expires_at"))
        st["expired"] = _expired(cache.get("expires_at"))
    return st


def connected(settings: dict) -> tuple[str, str]:
    """已連線時回 (位址, token)；未連線或 token 已失效時 raise GitLabError。"""
    base, _ = base_url(settings)
    token = get_token(base) if base else None
    if not base or not token:
        raise GitLabError("config", "尚未連線 GitLab，請先設定位址並貼上 token。")
    if base in _invalid:
        raise GitLabError("unauthorized", INVALID_MSG)
    return base, token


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
        add("cert", False, "前一步未通過，略過。")
    else:
        if not base:
            add("host", False, "尚未設定 GitLab 位址。")
            add("cert", False, "前一步未通過，略過。")
    skip = "前一步未通過，略過。"
    if not steps:
        # 以同一個 opener（含代理、CA）送一個不帶 token 的請求，任何 HTTP 回應都代表主機與憑證沒問題
        host = urllib.parse.urlsplit(base).hostname
        err: GitLabError | None = None
        try:
            _opener(base).open(urllib.request.Request(f"{base}/api/v4/version"), timeout=10).close()
        except urllib.error.HTTPError:
            pass
        except urllib.error.URLError as e:
            err = _classify_url_error(e)
        except (OSError, ValueError):
            err = GitLabError("network", "無法連線到 GitLab，請確認位址、網路或 VPN。")
        if err is None:
            add("host", True, f"可連線到 {host}")
            add("cert", True, "憑證驗證通過" if base.startswith("https://") else "非 https（測試環境），略過憑證檢查")
        elif err.kind == "cert":
            add("host", True, f"可連線到 {host}")
            add("cert", False, err.message)
        else:
            add("host", False, err.message)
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


# ── 專案清單 ──────────────────────────────────────────

def projects(settings: dict, search: str = "", page: int = 1,
             local: dict[str, str] | None = None) -> dict:
    """我是成員、未封存的專案（依最近活動排序），並標示已在本機的專案路徑。"""
    base, _ = base_url(settings)
    token = get_token(base) if base else None
    if not base or not token:
        raise GitLabError("config", "尚未連線 GitLab，請先設定位址並貼上 token。")
    params = {"membership": "true", "archived": "false", "simple": "true",
              "order_by": "last_activity_at", "sort": "desc", "per_page": 50, "page": page}
    if search:
        params["search"] = search
    try:
        data, headers = api(base, token, "GET", "/projects", params)
    except GitLabError as e:
        if e.kind == "unauthorized":
            mark_invalid(base)
            raise GitLabError("unauthorized", INVALID_MSG) from None
        raise
    local = local or {}
    items = []
    for p in data if isinstance(data, list) else []:
        full = p.get("name_with_namespace") or ""
        ns = full.rsplit(" / ", 1)[0] if " / " in full else ""
        path = None
        for key in ("http_url_to_repo", "ssh_url_to_repo"):
            if p.get(key):
                path = local.get(gitops.normalize_remote(p[key]))
                if path:
                    break
        items.append({"id": p.get("id"), "name": p.get("name", ""), "path": p.get("path", ""),
                      "namespace": ns, "description": p.get("description") or "",
                      "last_activity_at": p.get("last_activity_at"),
                      "http_url": p.get("http_url_to_repo", ""), "local_path": path})
    nxt = (headers.get("x-next-page") or "").strip()
    return {"items": items, "next_page": int(nxt) if nxt.isdigit() else None}


# ── git 帶 token ──────────────────────────────────────

def matches(base: str, remote: str) -> bool:
    """remote 是否屬於這個 GitLab：https（測試時可為 loopback http）、主機相同、路徑以 base 路徑加 / 為前綴。"""
    try:
        b, r = urllib.parse.urlsplit(base), urllib.parse.urlsplit((remote or "").strip())
        bh, rh = b.hostname, r.hostname
        bp, rp = b.port, r.port
    except ValueError:
        return False
    loopback = ALLOW_HTTP_LOOPBACK and r.scheme == "http" and rh in _LOOPBACK
    if r.scheme != "https" and not loopback:
        return False
    if not bh or not rh or bh.lower() != rh.lower() or bp != rp or r.scheme != b.scheme:
        return False
    prefix = b.path.rstrip("/") + "/"
    return r.path.startswith(prefix)


_SCP = re.compile(r"^(?:[^@/\\:]+@)?([^:/\\]{2,}):(?!//)(.+)$")  # git@host:group/proj.git


def project_path(base: str, remote: str) -> str | None:
    """origin 網址推得 GitLab 的 path_with_namespace；不屬於 base 時回 None（議題單只呼叫 API，不帶 token 給 git）。"""
    remote = (remote or "").strip()
    try:
        b = urllib.parse.urlsplit(base)
        bh = (b.hostname or "").lower()
        if "://" in remote:
            r = urllib.parse.urlsplit(remote)
            rh, rport, scheme, path = (r.hostname or "").lower(), r.port, r.scheme, r.path
        else:
            m = _SCP.match(remote)
            if not m:
                return None
            rh, rport, scheme, path = m.group(1).lower(), None, "ssh", m.group(2)
    except ValueError:
        return None
    if not bh or rh != bh:
        return None
    if scheme == "ssh":
        rel = path
    elif scheme == b.scheme and (scheme == "https" or (ALLOW_HTTP_LOOPBACK and bh in _LOOPBACK)):
        if rport != b.port:
            return None
        prefix = b.path.rstrip("/") + "/"
        if not path.startswith(prefix):
            return None
        rel = path[len(prefix):]
    else:
        return None
    rel = rel.strip("/")
    if rel.endswith(".git"):
        rel = rel[:-4]
    rel = rel.strip("/")
    return rel if rel and "/" in rel else None


def _basic(token: str) -> str:
    return base64.b64encode(f"adf-desktop:{token}".encode()).decode()


def git_env(settings: dict, remote: str) -> dict | None:
    """符合條件時回傳讓 git 帶 token 的環境變數（只對 GitLab 位址生效），否則 None。"""
    try:
        base, _ = base_url(settings)
    except GitLabError:
        return None
    if not base or base in _invalid or not matches(base, remote) or not gitops.git_version_ok():
        return None
    token = get_token(base)
    if not token:
        return None
    # core.hooksPath 指向 App 自己的空資料夾、core.fsmonitor=false：專案內的 hooks／fsmonitor 不會拿到 token
    hooks = config.app_dir() / "empty-hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    if any(hooks.iterdir()):  # 被放了東西：改指向不存在的資料夾，git 一樣不會執行任何 hook
        hooks = config.app_dir() / f"no-hooks-{uuid.uuid4().hex}"
    cfg = [(f"http.{base}/.extraHeader", f"Authorization: Basic {_basic(token)}"),
           ("credential.helper", ""),
           ("core.hooksPath", str(hooks)),
           ("core.fsmonitor", "false"),
           ("http.followRedirects", "false")]
    # 接在既有的 GIT_CONFIG_*（例如自帶 Git 的 http.sslBackend=schannel）之後，不能蓋掉
    try:
        start = max(0, int(os.environ.get("GIT_CONFIG_COUNT") or 0))
    except ValueError:
        start = 0
    env = {"GIT_CONFIG_COUNT": str(start + len(cfg))}
    for i, (k, v) in enumerate(cfg, start):
        env[f"GIT_CONFIG_KEY_{i}"] = k
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    ca = os.environ.get("ADF_DESKTOP_CA_FILE")
    if ca:
        env["GIT_SSL_CAINFO"] = ca
    return env


def secrets(settings: dict) -> tuple[str, ...]:
    """目前需要遮掉的字串（Basic 認證的 base64 形式與 token）；沒有連線時為空。"""
    try:
        base, _ = base_url(settings)
    except GitLabError:
        return ()
    token = get_token(base) if base else None
    return (_basic(token), token) if token else ()


def redact_with(text: str, secs: tuple[str, ...]) -> str:
    for secret in secs:
        text = text.replace(secret, "***")
    return text


def redact(text: str, settings: dict) -> str:
    """把 token 與其 Basic 認證的 base64 形式換成 ***。"""
    return redact_with(text, secrets(settings))
