"""測試用假 GitLab：只實作 token 驗證、專案清單與會回 401 的 git info/refs。"""
from __future__ import annotations

import json
import threading
from typing import NamedTuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class Request(NamedTuple):
    method: str
    path: str
    query: str
    private_token: str | None
    authorization: str | None


class FakeGitLab:
    def __init__(self):
        self.token = "glpat-good"
        self.scopes = ["api"]
        self.expires_at = "2027-03-01"
        self.requests: list[Request] = []  # (method, path, query, PRIVATE-TOKEN, Authorization)
        self.projects: list[dict] = []
        self.redirect_to: str | None = None  # 設定後 /api/v4/user 回 302 到此網址
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""
        self.slow_url = ""  # /slow.git：info/refs 延遲 30 秒才回應（stop() 時提前放行）
        self._release = threading.Event()

    def _make_projects(self) -> list[dict]:
        return [{
            "id": i, "name": f"p{i}", "path": f"p{i}",
            "path_with_namespace": f"g/p{i}", "name_with_namespace": f"G / p{i}",
            "description": f"專案 {i}", "last_activity_at": "2026-12-01T00:00:00Z",
            "http_url_to_repo": f"{self.url}/g/p{i}.git",
            "ssh_url_to_repo": f"git@127.0.0.1:g/p{i}.git",
        } for i in range(1, 121)]

    def start(self) -> "FakeGitLab":
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None, headers=None):
                body = json.dumps(obj if obj is not None else {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                tok = self.headers.get("PRIVATE-TOKEN")
                fake.requests.append(Request("GET", u.path, u.query, tok, self.headers.get("Authorization")))
                if u.path == "/slow.git/info/refs":
                    fake._release.wait(30)
                if u.path.endswith(".git/info/refs"):
                    return self._send(401, {"message": "401 Unauthorized"}, {"WWW-Authenticate": 'Basic realm="GitLab"'})
                if not u.path.startswith("/api/v4/"):
                    return self._send(404, {"message": "404 Not Found"})
                if fake.redirect_to and u.path == "/api/v4/user":
                    return self._send(302, {}, {"Location": fake.redirect_to})
                if tok != fake.token:
                    return self._send(401, {"message": "401 Unauthorized"})
                if u.path == "/api/v4/personal_access_tokens/self":
                    return self._send(200, {"name": "ADF Desktop", "scopes": fake.scopes,
                                            "expires_at": fake.expires_at, "active": True})
                if u.path == "/api/v4/user":
                    return self._send(200, {"username": "wang.xm", "name": "王小明"})
                if u.path == "/api/v4/projects":
                    items = fake.projects
                    s = (q.get("search") or [""])[0]
                    if s:
                        items = [p for p in items if s in p["name"]]
                    page = int((q.get("page") or ["1"])[0])
                    per = int((q.get("per_page") or ["20"])[0])
                    chunk = items[(page - 1) * per: page * per]
                    nxt = str(page + 1) if page * per < len(items) else ""
                    return self._send(200, chunk, {"x-next-page": nxt})
                return self._send(404, {"message": "404 Not Found"})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self.slow_url = f"{self.url}/slow.git"
        self.projects = self._make_projects()
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._release.set()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


if __name__ == "__main__":  # 單獨啟動給畫面自測或手動檢查用：印出網址（token 為 glpat-good），Ctrl+C 結束
    import time
    srv = FakeGitLab().start()
    print(srv.url, flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()
