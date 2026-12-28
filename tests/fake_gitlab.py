"""測試用假 GitLab：token 驗證、專案清單、會回 401 的 git info/refs，以及議題單用的
labels／uploads／issues／notes／boards（狀態在記憶體）。"""
from __future__ import annotations

import itertools
import json
import re
import threading
from typing import NamedTuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse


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
        # 議題單用的狀態
        self.labels: list[dict] = []        # {id, name, color}
        self.issues: list[dict] = []        # iid、title、description、labels(list)、state、author、assignees、web_url、created_at、updated_at、closed_at
        self.notes: dict[int, list[dict]] = {}  # iid -> [{id, body, system, author, created_at}]
        self.label_events: dict[int, list[dict]] = {}  # iid -> resource_label_events（建立、PUT 改標籤時記錄）
        self.events_forbidden = False       # True 時讀 resource_label_events 回 403
        self.per_project = False            # True 時專案的 Issue 清單只列 project_id（預設 1）相同的單，並帶 project_id（跨專案看板）
        self.uploads: list[dict] = []       # {filename, data, markdown}
        self.boards: list[dict] = []        # {id, name, lists:[{id, label, position}]}
        self.forbid: set[str] = set()       # 其中的動作 POST 時回 403："labels"、"boards"、"lists"、"issues"、"uploads"；"update" 表示 PUT 議題時回 403
        self.board_post_status: int | None = None  # 設定後建立看板的 POST 回此 HTTP 狀態（如 404／405）
        self.upload_fail: dict[str, int] = {}  # 檔名 -> 回應的 HTTP 狀態（302 帶 Location）
        self.now = "2026-12-10T00:00:00Z"   # 新建 Issue 的 created_at／updated_at
        self.puts: list[dict] = []          # 收到的 PUT issues/:iid 本文（含 iid）
        self.todos: list[dict] = []         # GitLab 待辦：{id, iid, action_name, state}（目標是 g/p1 的議題 iid）
        self.note_fail = False              # True 時 POST notes 回 500
        self.note_unauthorized = False      # True 時 POST notes 回 401
        self.members: list[dict] = [        # members/all 的成員
            {"id": 1, "username": "wang.xm", "name": "王小明", "state": "active"},
            {"id": 7, "username": "lee.dh", "name": "李大華", "state": "active"},
            {"id": 8, "username": "chen.zz", "name": "陳小章", "state": "blocked"}]
        self._tick = itertools.count(1)     # PUT 後 updated_at 遞增用
        self._ids = itertools.count(1)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""
        self.slow_url = ""  # /slow.git：info/refs 延遲 30 秒才回應（stop() 時提前放行）
        self._release = threading.Event()

    def label_event(self, iid: int, name: str, action: str, created_at: str | None = None) -> None:
        """記一筆 label event（時間預設遞增，晚記的就是晚發生的）。"""
        n = next(self._ids)
        lab = next((x for x in self.labels if x["name"] == name), None)
        self.label_events.setdefault(iid, []).append({
            "id": n, "action": action, "resource_type": "Issue", "resource_id": 1000 + iid,
            "created_at": created_at or f"2026-12-12T{n // 3600 % 24:02d}:{n // 60 % 60:02d}:{n % 60:02d}Z",
            "user": {"username": "wang.xm", "name": "王小明"},
            "label": {"id": lab["id"] if lab else 0, "name": name}})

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

            def _paged(self, items, q, headers=None):
                page = int((q.get("page") or ["1"])[0])
                per = int((q.get("per_page") or ["20"])[0])
                nxt = str(page + 1) if page * per < len(items) else ""
                h = dict(headers or {})
                h["x-next-page"] = nxt
                return self._send(200, items[(page - 1) * per: page * per], h)

            def _project(self, ident):
                for p in fake.projects:
                    if p["path_with_namespace"] == ident or str(p["id"]) == ident:
                        return p
                return None

            def _project_api(self, method, u, q, body, tok):
                """/api/v4/projects/:id[/...]；回傳 True 表示已處理。"""
                parts = u.path[len("/api/v4/projects/"):].split("/")
                proj = self._project(unquote(parts[0]))
                if proj is None:
                    self._send(404, {"message": "404 Project Not Found"})
                    return True
                rest = parts[1:]
                if method == "POST" and rest and rest[0] in fake.forbid:
                    self._send(403, {"message": "403 Forbidden"})
                    return True
                if not rest:
                    return self._send(200, proj) or True
                res = rest[0]
                if res == "labels" and len(rest) == 1:
                    if method == "GET":
                        return self._paged(fake.labels, q) or True
                    name = (body or {}).get("name")
                    if any(x["name"] == name for x in fake.labels):
                        return self._send(409, {"message": "Label already exists"}) or True
                    lab = {"id": next(fake._ids), "name": name, "color": (body or {}).get("color")}
                    fake.labels.append(lab)
                    return self._send(201, lab) or True
                if res == "members" and rest[1:] == ["all"] and method == "GET":
                    qs = (q.get("query") or [""])[0].lower()
                    items = [m for m in fake.members if qs in m["name"].lower() or qs in m["username"].lower()]
                    return self._paged(items, q) or True
                if res == "issues":
                    if len(rest) == 2 and rest[1].isdigit() and method == "PUT":
                        if "update" in fake.forbid:
                            return self._send(403, {"message": "403 Forbidden"}) or True
                        issue = next((i for i in fake.issues if i["iid"] == int(rest[1])), None)
                        if issue is None:
                            return self._send(404, {"message": "404 Not found"}) or True
                        b = body or {}
                        fake.puts.append({"iid": issue["iid"], **b})
                        labels = list(issue["labels"])
                        for n in [x for x in (b.get("remove_labels") or "").split(",") if x]:
                            if n in labels:
                                fake.label_event(issue["iid"], n, "remove")
                            labels = [x for x in labels if x != n]
                        for n in [x for x in (b.get("add_labels") or "").split(",") if x]:
                            if n not in labels:
                                labels.append(n)
                                fake.label_event(issue["iid"], n, "add")
                        issue["labels"] = labels
                        if b.get("state_event") == "close":
                            issue["state"] = "closed"
                        elif b.get("state_event") == "reopen":
                            issue["state"] = "opened"
                        for k in ("description", "title", "discussion_locked", "confidential"):
                            if k in b:
                                issue[k] = b[k]
                        if "assignee_ids" in b:
                            issue["assignees"] = [m for m in fake.members if m["id"] in b["assignee_ids"]]
                        n = next(fake._tick)
                        issue["updated_at"] = f"2026-12-11T{n // 3600:02d}:{n // 60 % 60:02d}:{n % 60:02d}Z"
                        if b.get("state_event") == "close":
                            issue["closed_at"] = issue["updated_at"]
                        elif b.get("state_event") == "reopen":
                            issue["closed_at"] = None
                        return self._send(200, issue) or True
                    if len(rest) == 3 and rest[1].isdigit() and rest[2] == "notes" and method == "POST":
                        iid = int(rest[1])
                        if not any(i["iid"] == iid for i in fake.issues):
                            return self._send(404, {"message": "404 Not found"}) or True
                        if fake.note_unauthorized:
                            return self._send(401, {"message": "401 Unauthorized"}) or True
                        if fake.note_fail:
                            return self._send(500, {"message": "500 boom"}) or True
                        note = {"id": next(fake._ids), "body": (body or {}).get("body", ""), "system": False,
                                "author": {"username": "wang.xm", "name": "王小明"}, "created_at": fake.now}
                        fake.notes.setdefault(iid, []).append(note)
                        issue = next(i for i in fake.issues if i["iid"] == iid)  # 真 GitLab：新留言會更新 Issue 的 updated_at
                        n = next(fake._tick)
                        issue["updated_at"] = f"2026-12-11T{n // 3600:02d}:{n // 60 % 60:02d}:{n % 60:02d}Z"
                        return self._send(201, note) or True
                    if len(rest) == 1 and method == "GET":
                        items = list(fake.issues)
                        if fake.per_project:
                            items = [{**i, "project_id": i.get("project_id", 1)} for i in items if i.get("project_id", 1) == proj["id"]]
                        st = (q.get("state") or ["all"])[0]
                        if st == "opened":
                            items = [i for i in items if i["state"] == "opened"]
                        elif st == "closed":
                            items = [i for i in items if i["state"] == "closed"]
                        want = [x for x in (q.get("labels") or [""])[0].split(",") if x]
                        items = [i for i in items if all(w in i["labels"] for w in want)]
                        if (q.get("assignee_id") or [""])[0] == "None":
                            items = [i for i in items if not i.get("assignees")]
                        ua = (q.get("updated_after") or [""])[0]
                        if ua:
                            items = [i for i in items if i["updated_at"] > ua]
                        key = "created_at" if (q.get("order_by") or [""])[0] == "created_at" else "updated_at"
                        items.sort(key=lambda i: (i[key], i["iid"]), reverse=(q.get("sort") or ["desc"])[0] != "asc")
                        return self._paged(items, q) or True
                    if len(rest) == 1 and method == "POST":
                        labels = (body or {}).get("labels") or []
                        if isinstance(labels, str):
                            labels = [x for x in labels.split(",") if x]
                        iid = len(fake.issues) + 1
                        issue = {"id": 1000 + iid, "iid": iid, "title": (body or {}).get("title", ""),
                                 "description": (body or {}).get("description", ""), "labels": labels,
                                 "state": "opened", "author": {"username": "wang.xm", "name": "王小明"},
                                 "assignees": [], "created_at": fake.now, "updated_at": fake.now,
                                 "confidential": bool((body or {}).get("confidential")),
                                 "web_url": f"{fake.url}/{proj['path_with_namespace']}/-/issues/{iid}"}
                        fake.issues.append(issue)
                        for n in labels:
                            fake.label_event(iid, n, "add")
                        return self._send(201, issue) or True
                    if len(rest) >= 2 and rest[1].isdigit() and method == "GET":
                        iid = int(rest[1])
                        issue = next((i for i in fake.issues if i["iid"] == iid), None)
                        if issue is None:
                            return self._send(404, {"message": "404 Not found"}) or True
                        if len(rest) == 2:
                            return self._send(200, issue) or True
                        if len(rest) == 3 and rest[2] == "resource_label_events":
                            if fake.events_forbidden:
                                return self._send(403, {"message": "403 Forbidden"}) or True
                            return self._paged(list(fake.label_events.get(iid, [])), q) or True
                        if len(rest) == 3 and rest[2] == "notes":
                            notes = list(fake.notes.get(iid, []))
                            if (q.get("sort") or ["desc"])[0] == "desc":
                                notes.reverse()
                            return self._paged(notes, q) or True
                if res == "boards":
                    if len(rest) == 1 and method == "GET":
                        return self._paged(fake.boards, q) or True
                    if len(rest) == 1 and method == "POST":
                        if fake.board_post_status:
                            return self._send(fake.board_post_status, {"message": "unsupported"}) or True
                        b = {"id": next(fake._ids), "name": (body or {}).get("name", ""), "lists": []}
                        fake.boards.append(b)
                        return self._send(201, b) or True
                    if len(rest) == 3 and rest[2] == "lists" and method == "POST":
                        b = next((x for x in fake.boards if str(x["id"]) == rest[1]), None)
                        lab = next((x for x in fake.labels if x["id"] == (body or {}).get("label_id")), None)
                        if b is None or lab is None:
                            return self._send(404, {"message": "404 Not found"}) or True
                        lst = {"id": next(fake._ids), "label": lab, "position": len(b["lists"])}
                        b["lists"].append(lst)
                        return self._send(201, lst) or True
                if res == "uploads" and len(rest) == 1 and method == "POST":
                    return self._upload(proj)
                self._send(404, {"message": "404 Not Found"})
                return True

            def _upload(self, proj):
                raw = self._raw
                ctype = self.headers.get("Content-Type") or ""
                m = re.search(r"boundary=(\S+)", ctype)
                part = raw.split(b"--" + m.group(1).encode())[1] if m else b""
                head, _, data = part.partition(b"\r\n\r\n")
                data = data[:-2] if data.endswith(b"\r\n") else data
                fm = re.search(r'filename="((?:\\.|[^"\\])*)"', head.decode("utf-8", "replace"))
                name = re.sub(r"\\(.)", r"\1", fm.group(1)) if fm else ""
                st = fake.upload_fail.get(name)
                if st:
                    return self._send(st, {"message": f"{st}"}, {"Location": "http://127.0.0.1:9/x"} if st == 302 else None) or True
                md = f"![{name}](/uploads/{next(fake._ids):032x}/{name})"
                fake.uploads.append({"filename": name, "data": data, "markdown": md})
                self._send(201, {"alt": name, "url": f"/uploads/x/{name}", "full_path": f"/{proj['path_with_namespace']}/uploads/x/{name}",
                                 "markdown": md})
                return True

            def do_POST(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                tok = self.headers.get("PRIVATE-TOKEN")
                fake.requests.append(Request("POST", u.path, u.query, tok, self.headers.get("Authorization")))
                self._raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))  # 先讀完本文再回應，避免連線被重設
                if tok != fake.token:
                    return self._send(401, {"message": "401 Unauthorized"})
                if not u.path.startswith("/api/v4/projects/"):
                    return self._send(404, {"message": "404 Not Found"})
                if u.path.endswith("/uploads"):
                    self._project_api("POST", u, q, None, tok)  # 上傳自己解析 multipart 本文
                    return
                try:
                    body = json.loads(self._raw or b"{}")
                except ValueError:
                    body = {}
                self._project_api("POST", u, q, body, tok)

            def do_PUT(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                tok = self.headers.get("PRIVATE-TOKEN")
                fake.requests.append(Request("PUT", u.path, u.query, tok, self.headers.get("Authorization")))
                self._raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))  # 先讀完本文再回應
                if tok != fake.token:
                    return self._send(401, {"message": "401 Unauthorized"})
                try:
                    body = json.loads(self._raw or b"{}")
                except ValueError:
                    body = {}
                if u.path == "/api/v4/fake/now":  # 真的 GitLab 沒有：另一個行程的畫面自測用來設定留言時間，回原本的值
                    old, fake.now = fake.now, body.get("now") or fake.now
                    return self._send(200, {"now": old})
                if not u.path.startswith("/api/v4/projects/"):
                    return self._send(404, {"message": "404 Not Found"})
                self._project_api("PUT", u, q, body, tok)

            def do_DELETE(self):
                u = urlparse(self.path)
                tok = self.headers.get("PRIVATE-TOKEN")
                fake.requests.append(Request("DELETE", u.path, u.query, tok, self.headers.get("Authorization")))
                if tok != fake.token:
                    return self._send(401, {"message": "401 Unauthorized"})
                m = re.fullmatch(r"/api/v4/projects/([^/]+)/issues/(\d+)/notes/(\d+)", u.path)
                if not m:
                    return self._send(404, {"message": "404 Not Found"})
                notes = fake.notes.get(int(m.group(2)), [])
                for n in notes:
                    if n["id"] == int(m.group(3)):
                        notes.remove(n)
                        return self._send(204, None)
                return self._send(404, {"message": "404 Not found"})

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
                if u.path == "/api/v4/todos":  # 目前使用者的 GitLab 待辦（只支援 type=Issue、state）
                    st = (q.get("state") or ["pending"])[0]
                    out = []
                    for t in fake.todos:
                        issue = next((i for i in fake.issues if i["iid"] == t["iid"]), None)
                        if issue is None or (st != "all" and t.get("state", "pending") != st):
                            continue
                        pid = issue.get("project_id", 1)
                        out.append({"id": t["id"], "action_name": t["action_name"], "target_type": "Issue", "state": t.get("state", "pending"),
                                    "project": {"id": pid, "path_with_namespace": f"g/p{pid}"},
                                    "target": {**issue, "project_id": pid, "references": {"full": f"g/p{pid}#{issue['iid']}"}}})
                    return self._paged(out, q)
                if u.path == "/api/v4/issues":  # 全站、指派給目前 token 使用者（wang.xm）或由他建立的議題；project_id 預設 1（g/p1）
                    scope = (q.get("scope") or [""])[0]
                    if scope not in ("assigned_to_me", "created_by_me"):
                        return self._send(200, [])
                    want = [x for x in (q.get("labels") or [""])[0].split(",") if x]
                    st = (q.get("state") or ["all"])[0]
                    out = []
                    for i in fake.issues:
                        if scope == "assigned_to_me" and not any(a.get("username") == "wang.xm" for a in i.get("assignees") or []):
                            continue
                        if scope == "created_by_me" and (i.get("author") or {}).get("username") != "wang.xm":
                            continue
                        if st in ("opened", "closed") and i["state"] != st:
                            continue
                        if not all(w in i["labels"] for w in want):
                            continue
                        pid = i.get("project_id", 1)
                        out.append({**i, "project_id": pid, "references": {"full": f"g/p{pid}#{i['iid']}"}})
                    out.sort(key=lambda i: i["updated_at"], reverse=True)
                    return self._paged(out, q)
                if u.path == "/api/v4/user":
                    return self._send(200, {"id": 1, "username": "wang.xm", "name": "王小明"})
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
                if u.path.startswith("/api/v4/projects/"):
                    self._project_api("GET", u, q, None, tok)
                    return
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


# 單獨啟動時預先放的議題單資料（專案 g/p1）：畫面自測的「議題單」流程依這份資料檢查各欄張數
SEED_COLUMNS = {"unknown": 2, "new": 2, "need-info": 1, "confirmed": 1, "in-progress": 2,
                "waiting": 1, "done": 1, "closed": 3, "rejected": 0}
SEED_XSS_DESCRIPTION = ('<img src=x onerror="window.__xss=1">\n\n[壞連結](javascript:alert(1)) 與 [說明](https://example.com/a)\n\n'
                        '![截圖](/uploads/abc/shot.png)\n\n<script>window.__xss=2</script>')


def seed_tickets(fake: "FakeGitLab", project: str = "g/p1") -> None:
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)

    def ago(days):
        return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    wang, lee = {"username": "wang.xm", "name": "王小明"}, {"username": "lee.dh", "name": "李大華"}
    rows = [  # (標題, 標籤, 狀態, 負責人, 幾天前更新, 說明)
        ("登入頁面要加驗證碼", ["adf-status::new", "adf-type::feature"], "opened", None, 1, "登入時多一道驗證碼。"),
        ("報表匯出 Excel 錯誤", ["adf-status::new", "adf-type::bug"], "opened", None, 2, "匯出後欄位錯位。"),
        ("請補充報表欄位", ["adf-status::need-info", "adf-type::feature"], "opened", None, 3, ""),
        ("新增權限管理", ["adf-status::confirmed", "adf-type::feature"], "opened", lee, 4, ""),
        ("批次匯入", ["adf-status::in-progress", "adf-type::feature"], "opened", lee, 5, ""),
        ("查詢效能問題", ["adf-status::in-progress", "adf-type::bug"], "opened", lee, 6, ""),
        ("查詢頁面調整", ["adf-status::done", "adf-type::other"], "opened", lee, 7, ""),
        ("舊需求（已驗收）", ["adf-status::done", "adf-type::feature"], "closed", lee, 8, ""),
        ("舊需求（已結案）", ["adf-status::closed", "adf-type::feature"], "closed", lee, 9, ""),
        ("被誤關的議題", ["adf-status::in-progress", "adf-type::bug"], "closed", lee, 10, ""),
        ("沒有狀態標籤", [], "opened", None, 11, ""),
        ("兩個狀態標籤", ["adf-status::new", "adf-status::done"], "opened", None, 12, ""),
        ("<b>含 HTML 的標題</b>", ["adf-status::waiting", "adf-type::feature"], "opened", None, 0, SEED_XSS_DESCRIPTION),
    ]
    for i, (title, labels, state, who, days, desc) in enumerate(rows, 1):
        fake.issues.append({
            "id": 1000 + i, "iid": i, "title": title, "description": desc + ("\n\n" if desc else "") +
            '<!-- adf-desktop:ticket {"format":1,"type":"feature","from":"pm","app":"0.0.0"} -->',
            "labels": ["adf::ticket", *labels], "state": state, "author": wang,
            "assignees": [who] if who else [], "created_at": ago(days + 1), "updated_at": ago(days),
            "closed_at": ago(days) if state == "closed" else None,
            "web_url": f"{fake.url}/{project}/-/issues/{i}"})
    fake.issues.append({"id": 2000, "iid": len(rows) + 1, "title": "不是議題單的一般議題", "description": "", "labels": ["bug"],
                        "state": "opened", "author": wang, "assignees": [], "created_at": ago(2), "updated_at": ago(1),
                        "web_url": f"{fake.url}/{project}/-/issues/{len(rows) + 1}"})
    fake.notes[len(rows)] = [
        {"id": 1, "body": "已確認，<img src=x onerror=\"window.__xss=3\"> 排入下週", "system": False, "author": lee, "created_at": ago(0)},
        {"id": 2, "body": "changed label", "system": True, "author": lee, "created_at": ago(0)}]


if __name__ == "__main__":  # 單獨啟動給畫面自測或手動檢查用：印出網址（token 為 glpat-good），Ctrl+C 結束
    import time
    srv = FakeGitLab().start()
    seed_tickets(srv)
    print(srv.url, flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()
