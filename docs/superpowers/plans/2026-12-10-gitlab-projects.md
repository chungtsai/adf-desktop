# 從 GitLab 取得專案 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** PM、SA 設定一次 GitLab 連線後，可以從「我是成員的專案」清單取得專案（clone 並加入 App），之後拉取更新與推送都不必自己登入 git。

**Architecture:** 新增 `adf_desktop/gitlab.py`，負責位址、CA、token（`keyring`）、REST v4 呼叫與「這個遠端要不要帶 token」的判斷，並產生給 git 用的環境變數。`gitops.py` 只接收選用的 `env`，不認識 GitLab。`app.py` 把兩者接起來，提供給畫面使用的 API。畫面新增「從 GitLab 取得」對話框（未連線時內含連線設定），以及 GitLab 專案的「推送到 GitLab」確認對話框。

**Tech Stack:** Python 3.12 標準函式庫（`urllib.request`、`ssl`、`subprocess`）、`keyring`、pywebview、原生 JS。測試用 `unittest`，以本機假 GitLab（`http.server`）模擬。

**Spec:** `docs/design.md` 13.10（以及它引用的 13.6、13.7.2、12.11）

## Global Constraints

- GitLab 位址的來源依序為：環境參數 `ADF_DESKTOP_GITLAB_URL` ＞ `settings.json` 的 `gitlab_url`。只接受 `https://`，不可含帳密，去掉結尾的 `/`，可以含路徑。
- CA 檔由環境參數 `ADF_DESKTOP_CA_FILE` 指定（PEM）。有指定時，API 與 git（`GIT_SSL_CAINFO`）都使用它。
- token 權限必須含 `api`，以 `GET /personal_access_tokens/self` 檢查。內網 GitLab 是 19.5.8，**不做舊版的備用路線**。
- token 只存 `keyring`：服務名稱 `adf-desktop`，帳號是 GitLab 位址。不寫進 `settings.json`、記錄、錯誤訊息、命令列參數、`.git/config`，也不交給 AI；不改動 App 本身的 `os.environ`。
- git 帶 token 的方式：`GIT_CONFIG_COUNT`／`GIT_CONFIG_KEY_n`／`GIT_CONFIG_VALUE_n`。設定 `http.<GitLab 位址>/.extraHeader = Authorization: Basic base64("adf-desktop:<token>")`，同時設 `credential.helper` 為空值。git 版本低於 2.31 時停用這些 GitLab 功能，並顯示「需要 git 2.31 以上，請 IT 更新 git」。
- 只有遠端是 `https://`、而且以 GitLab 位址為前綴時才帶 token。
- 收到 401 後停止所有 GitLab 動作，顯示「GitLab token 已失效或被撤銷，請重新設定」，不重試；到期前 14 天要提醒。
- 推送只做一般推送：`git push`，沒有 upstream 時用 `git push -u origin <分支>`。不提供強制推送、不推 tag、不推其他分支；detached HEAD 時不推。
- clone 時間上限 15 分鐘；token 建立頁網址：`<位址>/-/user_settings/personal_access_tokens?name=ADF+Desktop&scopes=api`。
- 畫面文字一律用繁體中文白話。

## Review Focus

1. **token 出現在錯誤訊息裡**：git 或 HTTP 的錯誤可能把 header 或網址帶回來。所有對外的錯誤字串都要先遮掉 token。測試在 Task 2 的 `test_redact_in_git_error`。
2. **GitLab 位址含路徑，或大小寫不同**：例如 `https://Host/gitlab`。判斷要不要帶 token 時，主機大小寫不分，路徑以 `/` 為界，`https://host/gitlab2/...` 不算。測試在 Task 2 的 `test_auth_env_prefix_boundary`。
3. **取得中途按取消，或 clone 失敗**：只刪除這次新建的資料夾，不能動到使用者原本的資料夾。測試在 Task 4 的 `test_cancel_removes_only_new_dir`。
4. **在 GitLab 網頁刪掉 token 後按拉取更新**：git 的 401 也要讓 App 進入「token 失效」狀態，而不是只顯示 git 的原始錯誤。測試在 Task 5 的 `test_git_401_marks_invalid`。
5. **專案名稱與本機資料夾衝突**：資料夾已存在、`origin` 指向同一個專案時，提供「直接加入」；指向不同專案時不覆蓋。測試在 Task 4 的 `test_existing_folder_same_and_other`。

---

## File Structure

| 檔案 | 責任 |
|---|---|
| `adf_desktop/gitlab.py`（新） | 位址與 CA、token 存取、REST 呼叫與錯誤分類、連線狀態、專案清單、遠端判斷、git 環境變數、遮掉 token |
| `adf_desktop/gitops.py` | `_git` 加 `env`；`git_version_ok`；`normalize_remote`；`clone_start`／`clone_cancel`（可取消）；`fetch`／`pull` 接受 `env`；`push_preview`／`push` |
| `adf_desktop/app.py` | `gitlab_*` 與 `git_push*` API；`git_fetch`／`git_pull` 帶 env；401 處理 |
| `adf_desktop/config.py` | `DEFAULT_SETTINGS["gitlab_url"] = ""` |
| `adf_desktop/prompts.py` | GitLab 專案：要推送時請使用者按「推送到GitLab」 |
| `adf_desktop/ui/index.html`、`app.js`、`style.css` | 新增專案按鈕、GitLab 對話框、推送確認對話框、提醒列按鈕 |
| `tests/fake_gitlab.py`（新） | 假 GitLab：REST v4 子集，以及記錄 git `info/refs` 請求的 `Authorization` |
| `tests/test_gitlab.py`（新） | 本功能的單元測試 |
| `requirements.txt`、`packaging/build_mac.sh` | 加 `keyring`；啟動器讀 `ADF_DESKTOP_GITLAB_URL`、`ADF_DESKTOP_CA_FILE` |
| `adf_desktop/selftest.py` | 畫面自測 `gitlab` |
| `docs/design.md` | 13.10 實作狀態 |

測試指令（Windows）：`.venv/Scripts/python.exe -m unittest tests.test_gitlab -v`；全部：`.venv/Scripts/python.exe -m unittest discover -s tests -v`。

---

### Task 1: 假 GitLab、位址與 token 連線（`gitlab.py` 前半）

**Files:**
- Create: `adf_desktop/gitlab.py`, `tests/fake_gitlab.py`, `tests/test_gitlab.py`
- Modify: `requirements.txt`（加 `keyring>=25`）, `adf_desktop/config.py:152-163`（`"gitlab_url": ""`）

**Interfaces:**
- Produces（`gitlab.py`）：
  - `class GitLabError(Exception)`：屬性 `kind: str`（`"unauthorized"|"forbidden"|"not_found"|"cert"|"network"|"config"|"scope"|"http"`）、`message: str`（白話、已遮掉 token）
  - `ALLOW_HTTP_LOOPBACK: bool = False`：只給測試用；為 True 時接受 `http://127.0.0.1`／`localhost`
  - `base_url(settings: dict) -> tuple[str, str]`：回傳 `(url, source)`，`source` 是 `"env"|"settings"|""`，沒有設定時 url 為 `""`。格式不合時拋出 `GitLabError(kind="config")`
  - `validate_url(url: str) -> str`：正規化後回傳；不合格時拋出 `GitLabError("config")`
  - `token_page_url(base: str) -> str`
  - `get_token(base: str) -> str | None`、`set_token(base: str, token: str) -> None`、`delete_token(base: str) -> None`：以 `keyring` 存取
  - `api(base: str, token: str, method: str, path: str, params: dict | None = None, body: dict | None = None, timeout: float = 20) -> tuple[object, dict]`：回傳 `(json, headers)`，headers 的 key 一律小寫
  - `connect(settings: dict, token: str) -> dict`：檢查 `/personal_access_tokens/self`（必須含 `api`、`active`）與 `/user`，存進 keyring，回傳 `{"ok": True, "user": {"username", "name"}, "expires_at": str|None, "scopes": [...]}`
  - `status(settings: dict) -> dict`：`{"url", "source", "connected": bool, "invalid": bool, "user"?, "expires_at"?, "expires_soon": bool, "git_ok": bool}`；只讀快取，不連網
  - `disconnect(settings: dict) -> None`
  - `test_connection(settings: dict) -> list[dict]`：逐項回傳 `[{"step": "host"|"cert"|"token"|"scope", "ok": bool, "detail": str}]`
  - `mark_invalid(base: str) -> None`；模組層級的 `_invalid: set[str]`，`connect` 成功時清除

- [ ] **Step 1: 寫假 GitLab**

`tests/fake_gitlab.py`：`class FakeGitLab`。用 `ThreadingHTTPServer` 監聽 `127.0.0.1:0`，提供 `.url`、`.start()`、`.stop()`，並可設定以下屬性：
- `token`：預設 `"glpat-good"`
- `scopes`：預設 `["api"]`
- `expires_at`：預設 `"2027-03-01"`
- `projects`：預設 120 筆 `{"id", "name", "path", "path_with_namespace", "name_with_namespace", "description", "last_activity_at", "http_url_to_repo": f"{url}/g/p{i}.git", "ssh_url_to_repo": f"git@127.0.0.1:g/p{i}.git"}`
- `requests`：記錄每次請求的 `(method, path, query, PRIVATE-TOKEN, Authorization)`

路由：
- `GET /api/v4/personal_access_tokens/self` 和 `/api/v4/user`：token 不符回 401。
- `GET /api/v4/projects`：支援 `page`、`per_page`、`search`（`name` 包含），回傳 `x-next-page` header。
- 任何 `GET /<...>.git/info/refs`：記錄 `Authorization` 後回 401，讓 git 失敗並留下請求紀錄。

`tests/test_gitlab.py` 的 `setUp`：用 `keyring.set_keyring(MemoryKeyring())`（測試檔內自訂的 `keyring.backend.KeyringBackend` 子類，`priority = 1`），並把 `gitlab.ALLOW_HTTP_LOOPBACK` 設為 True。

- [ ] **Step 2: 寫會失敗的測試**

```python
class GitLabConnectTest(unittest.TestCase):
    def test_base_url_priority(self):
        with mock.patch.dict(os.environ, {"ADF_DESKTOP_GITLAB_URL": "https://a.example.com/"}):
            self.assertEqual(gitlab.base_url({"gitlab_url": "https://b.example.com"}), ("https://a.example.com", "env"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ADF_DESKTOP_GITLAB_URL", None)
            self.assertEqual(gitlab.base_url({"gitlab_url": "https://b.example.com/gl/"}), ("https://b.example.com/gl", "settings"))
            self.assertEqual(gitlab.base_url({"gitlab_url": ""}), ("", ""))

    def test_reject_bad_urls(self):
        gitlab.ALLOW_HTTP_LOOPBACK = False
        for u in ("http://gitlab.example.com", "https://u:p@gitlab.example.com", "C:\\x", "gitlab.example.com"):
            with self.assertRaises(gitlab.GitLabError) as c: gitlab.validate_url(u)
            self.assertEqual(c.exception.kind, "config")

    def test_token_page_url(self):
        self.assertEqual(gitlab.token_page_url("https://g.example.com/gl"),
                         "https://g.example.com/gl/-/user_settings/personal_access_tokens?name=ADF+Desktop&scopes=api")

    def test_connect_ok_stores_in_keyring_only(self):
        r = gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        self.assertEqual(r["user"]["username"], "wang.xm")
        self.assertEqual(gitlab.get_token(self.fake.url), "glpat-good")
        self.assertNotIn("glpat-good", json.dumps(self.store.settings))   # settings 沒有 token

    def test_connect_rejects_without_api_scope(self):
        self.fake.scopes = ["read_api"]
        with self.assertRaises(gitlab.GitLabError) as c: gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        self.assertEqual(c.exception.kind, "scope")
        self.assertIsNone(gitlab.get_token(self.fake.url))

    def test_connect_bad_token(self):
        with self.assertRaises(gitlab.GitLabError) as c: gitlab.connect({"gitlab_url": self.fake.url}, "glpat-bad")
        self.assertEqual(c.exception.kind, "unauthorized")
        self.assertNotIn("glpat-bad", c.exception.message)

    def test_status_expires_soon_and_invalid(self):
        self.fake.expires_at = (date.today() + timedelta(days=10)).isoformat()
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        st = gitlab.status({"gitlab_url": self.fake.url})
        self.assertTrue(st["connected"]); self.assertTrue(st["expires_soon"])
        gitlab.mark_invalid(self.fake.url)
        self.assertTrue(gitlab.status({"gitlab_url": self.fake.url})["invalid"])

    def test_disconnect_deletes_token(self):
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        gitlab.disconnect({"gitlab_url": self.fake.url})
        self.assertIsNone(gitlab.get_token(self.fake.url))

    def test_test_connection_steps(self):
        gitlab.connect({"gitlab_url": self.fake.url}, "glpat-good")
        steps = gitlab.test_connection({"gitlab_url": self.fake.url})
        self.assertEqual([s["step"] for s in steps], ["host", "cert", "token", "scope"])
        self.assertTrue(all(s["ok"] for s in steps))
        self.fake.token = "rotated"
        self.assertFalse(next(s for s in gitlab.test_connection({"gitlab_url": self.fake.url}) if s["step"] == "token")["ok"])

    def test_cert_error_message_mentions_ca_env(self):
        e = gitlab._classify_url_error(urllib.error.URLError(ssl.SSLCertVerificationError("x")))
        self.assertEqual(e.kind, "cert"); self.assertIn("ADF_DESKTOP_CA_FILE", e.message)
```

（`self.store` 是暫存目錄的 `config.Store`，在 `setUp` 中把 `ADF_DESKTOP_HOME` 指到暫存資料夾。）

- [ ] **Step 3: 執行，確認失敗**

Run: `.venv/Scripts/python.exe -m pip install "keyring>=25"`，接著執行 `.venv/Scripts/python.exe -m unittest tests.test_gitlab -v`
Expected: 失敗，原因是 `ModuleNotFoundError: adf_desktop.gitlab`。

- [ ] **Step 4: 實作 Interfaces 中的函式**

- SSL：用 `ssl.create_default_context(cafile=os.environ.get("ADF_DESKTOP_CA_FILE") or None)`。代理使用 `urllib` 預設的 `ProxyHandler`（讀 `HTTPS_PROXY`／`NO_PROXY`）。
- `status` 需要的使用者資訊與到期日，在 `connect` 時存進 `~/.adf-desktop/gitlab.json`（只存 `url`、`user`、`expires_at`、`scopes`，不存 token）。
- `expires_soon`：到期日距今 14 天以內。
- `git_ok`：呼叫 Task 2 的 `gitops.git_version_ok()`。這個函式先在 Task 1 回傳 True，Task 2 再補上實作。

- [ ] **Step 5: 執行，確認通過**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab -v`
Expected: 全部 PASS。

- [ ] **Step 6: Commit**

```bash
git add adf_desktop/gitlab.py adf_desktop/config.py requirements.txt tests/fake_gitlab.py tests/test_gitlab.py
git commit -m "GitLab 連線：位址、CA、token 存鑰匙圈、權限與到期檢查（設計 13.10.1）"
```

---

### Task 2: git 帶 token（遠端判斷、環境變數、遮掉 token）

**Files:**
- Modify: `adf_desktop/gitlab.py`, `adf_desktop/gitops.py:13-25,107-125`
- Test: `tests/test_gitlab.py`

**Interfaces:**
- Consumes: Task 1 的 `base_url`、`get_token`
- Produces:
  - `gitops._git(args, cwd=None, timeout=120, env: dict | None = None)`：`env` 疊在 `{**os.environ, **_ENV}` 之上。`_git_bytes` 同樣處理。
  - `gitops.git_version_ok() -> bool`：檢查 `git --version` 是否 ≥ 2.31，結果快取。
  - `gitops.normalize_remote(url: str) -> str`：https 與 `git@host:path`／`ssh://` 都轉成 `host/path`，小寫，去掉 `.git` 與結尾 `/`，去掉帳密與連接埠。
  - `gitops.remote_url(path: str) -> str`：`origin` 的網址，沒有時回 `""`。
  - `gitops.fetch(path, env=None)`、`gitops.pull(path, env=None)`
  - `gitlab.matches(base: str, remote: str) -> bool`：remote 是 https（測試時也接受 loopback http），主機不分大小寫，且路徑以 base 的路徑加 `/` 為前綴。
  - `gitlab.git_env(settings: dict, remote: str) -> dict | None`：符合條件、有 token、沒有標成失效、git 版本足夠時，回傳環境變數 dict，否則回傳 None。
  - `gitlab.redact(text: str, settings: dict) -> str`：把 token 和它的 base64 形式換成 `***`。

- [ ] **Step 1: 寫會失敗的測試**

```python
class GitAuthEnvTest(GitLabBase):
    def test_auth_env_prefix_boundary(self):
        b = "https://g.example.com/gl"
        self.assertTrue(gitlab.matches(b, "https://G.EXAMPLE.com/gl/grp/p.git"))
        self.assertFalse(gitlab.matches(b, "https://g.example.com/gl2/grp/p.git"))
        self.assertFalse(gitlab.matches(b, "git@g.example.com:gl/grp/p.git"))
        self.assertFalse(gitlab.matches(b, "https://github.com/x/y.git"))

    def test_env_shape(self):
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        self.assertEqual(env["GIT_CONFIG_COUNT"], "2")
        keys = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(2)}
        self.assertEqual(keys["credential.helper"], "")
        self.assertEqual(keys[f"http.{self.fake.url}/.extraHeader"],
                         "Authorization: Basic " + base64.b64encode(b"adf-desktop:glpat-good").decode())
        self.assertIsNone(gitlab.git_env(self.settings, "https://github.com/x/y.git"))

    def test_header_reaches_gitlab_only(self):
        before = dict(os.environ)
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        gitops._git(["ls-remote", f"{self.fake.url}/g/p1.git"], env=env)
        auth = [r for r in self.fake.requests if r.path.endswith("/info/refs")][-1].authorization
        self.assertTrue(auth.startswith("Basic "))
        self.assertEqual(dict(os.environ), before)                 # App 的環境沒被改

    def test_redact_in_git_error(self):
        env = gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git")
        p = gitops._git(["ls-remote", f"{self.fake.url}/g/p1.git"], env=env)
        out = gitlab.redact(p.stderr + " glpat-good " + env["GIT_CONFIG_VALUE_0"] + env.get("GIT_CONFIG_VALUE_1", ""), self.settings)
        self.assertNotIn("glpat-good", out)
        self.assertNotIn(base64.b64encode(b"adf-desktop:glpat-good").decode(), out)

    def test_normalize_remote(self):
        for u in ("https://G.example.com/grp/P.git", "git@g.example.com:grp/p.git",
                  "ssh://git@g.example.com:2222/grp/p", "https://user@g.example.com/grp/p/"):
            self.assertEqual(gitops.normalize_remote(u), "g.example.com/grp/p")

    def test_invalid_token_gives_no_env(self):
        gitlab.mark_invalid(self.fake.url)
        self.assertIsNone(gitlab.git_env(self.settings, f"{self.fake.url}/g/p1.git"))
```

- [ ] **Step 2: 執行，確認失敗**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab.GitAuthEnvTest -v`
Expected: 失敗，原因是 `AttributeError`（`matches` 等尚未定義）。

- [ ] **Step 3: 實作**

- `git_env` 的順序：`KEY_0 = http.<base>/.extraHeader`、`KEY_1 = credential.helper`。有 `ADF_DESKTOP_CA_FILE` 時加上 `GIT_SSL_CAINFO`。
- `extraHeader` 的 key 用 base 加 `/`，這是 git 的 URL 比對規則。

- [ ] **Step 4: 執行，確認通過**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab -v`，接著執行 `.venv/Scripts/python.exe -m unittest tests.test_core -v`
Expected: 全部 PASS，`test_core` 沒有退步。

- [ ] **Step 5: Commit**

```bash
git add adf_desktop/gitlab.py adf_desktop/gitops.py tests/test_gitlab.py
git commit -m "git 連 GitLab 時以環境變數帶 token，只對 GitLab 位址生效並遮掉錯誤中的 token（設計 13.10.3）"
```

---

### Task 3: 專案清單與「已加入」比對

**Files:**
- Modify: `adf_desktop/gitlab.py`
- Test: `tests/test_gitlab.py`

**Interfaces:**
- Consumes: Task 1 的 `api`、Task 2 的 `gitops.normalize_remote`
- Produces: `gitlab.projects(settings: dict, search: str = "", page: int = 1, local: dict[str, str] | None = None) -> dict`，回傳：
  - `items: [{"id", "name", "path", "namespace", "description", "last_activity_at", "http_url", "local_path": str|None}]`
  - `next_page: int|None`

  `local` 是 `{normalize_remote(origin): 本機路徑}`，由 App 提供。查詢參數固定為 `membership=true&archived=false&simple=true&order_by=last_activity_at&sort=desc&per_page=50`，有 `search` 時加上。

- [ ] **Step 1: 寫會失敗的測試**

```python
class ProjectsTest(GitLabBase):
    def test_paging_and_params(self):
        r = gitlab.projects(self.settings)
        self.assertEqual(len(r["items"]), 50); self.assertEqual(r["next_page"], 2)
        q = self.fake.requests[-1].query
        for k, v in {"membership": "true", "archived": "false", "simple": "true",
                     "order_by": "last_activity_at", "sort": "desc", "per_page": "50"}.items():
            self.assertEqual(q[k], v)
        self.assertIsNone(gitlab.projects(self.settings, page=3)["next_page"])

    def test_search_passed_to_server(self):
        r = gitlab.projects(self.settings, search="p11")
        self.assertEqual(self.fake.requests[-1].query["search"], "p11")
        self.assertTrue(all("p11" in x["name"] for x in r["items"]))

    def test_local_match(self):
        local = {gitops.normalize_remote(f"git@127.0.0.1:g/p3.git"): "C:/w/p3"}
        items = gitlab.projects(self.settings, local=local)["items"]
        self.assertEqual(next(x for x in items if x["name"] == "p3")["local_path"], "C:/w/p3")

    def test_401_marks_invalid(self):
        self.fake.token = "rotated"
        with self.assertRaises(gitlab.GitLabError) as c: gitlab.projects(self.settings)
        self.assertEqual(c.exception.kind, "unauthorized")
        self.assertIn("GitLab token 已失效或被撤銷，請重新設定", c.exception.message)
        self.assertTrue(gitlab.status(self.settings)["invalid"])
```

- [ ] **Step 2: 執行，確認失敗**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab.ProjectsTest -v`
Expected: 失敗，原因是 `AttributeError: projects`。

- [ ] **Step 3: 實作 `projects`**

`api()` 收到 401 時一律呼叫 `mark_invalid(base)`，並使用上面那句固定的錯誤訊息。比對 `local` 時，`http_url_to_repo` 和 `ssh_url_to_repo` 兩種網址都要比。

- [ ] **Step 4: 執行，確認通過**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add adf_desktop/gitlab.py tests/test_gitlab.py
git commit -m "列出我是成員的 GitLab 專案：分頁、搜尋、標示已加入"
```

---

### Task 4: 可取消的 clone 與資料夾已存在的處理

**Files:**
- Modify: `adf_desktop/gitops.py:61-82`
- Test: `tests/test_gitlab.py`

**Interfaces:**
- Produces:
  - `gitops.clone_target(parent: str, name: str, url: str) -> dict`：回傳以下其中一種：
    - `{"ok": True, "target": str}`：可以 clone
    - `{"exists": "same", "path": str}`：同一個專案已在這裡（`normalize_remote` 相同）
    - `{"exists": "other", "path": str}`
    - `{"ok": False, "error": str}`：名稱不合格
  - `gitops.clone_start(job_id: str, url: str, target: str, env: dict | None = None) -> None`：在背景執行緒以 `Popen` 執行，完成後把結果存進 `gitops._clone_jobs[job_id] = {"done": bool, "ok": bool, "error": str|None, "path": str}`
  - `gitops.clone_job(job_id: str) -> dict`、`gitops.clone_cancel(job_id: str) -> None`：取消時結束程序。只要是 clone 自己建立的目錄，無論取消或失敗都刪除；目錄在 clone 之前就存在時不刪。
  - 原本的 `gitops.clone(url, parent, name)` 保留給「從網址 Clone」使用，內部改呼叫 `clone_target`，再同步等待 `clone_start` 完成。行為不變，`test_core` 照樣要通過。

- [ ] **Step 1: 寫會失敗的測試**

以 `tests/test_core.py` 的方式在暫存資料夾建立 `bare.git`（`git init --bare` 後推一個提交），以 `file://` 網址 clone。

```python
class CloneTest(unittest.TestCase):
    def test_existing_folder_same_and_other(self):
        gitops.clone(self.bare_url, self.tmp, "a")
        self.assertEqual(gitops.clone_target(self.tmp, "a", self.bare_url)["exists"], "same")
        self.assertEqual(gitops.clone_target(self.tmp, "a", "https://other/x.git")["exists"], "other")
        (Path(self.tmp) / "plain").mkdir()
        self.assertEqual(gitops.clone_target(self.tmp, "plain", self.bare_url)["exists"], "other")

    def test_cancel_removes_only_new_dir(self):
        t = gitops.clone_target(self.tmp, "c", self.slow_url)["target"]   # slow_url：假伺服器延遲回應的網址
        gitops.clone_start("j1", self.slow_url, t); time.sleep(0.5); gitops.clone_cancel("j1")
        self._wait_done("j1")
        self.assertFalse(Path(t).exists())
        self.assertTrue(Path(self.tmp).exists())

    def test_failed_clone_cleans_up(self):
        t = gitops.clone_target(self.tmp, "d", "file:///nonexistent/x.git")["target"]
        gitops.clone_start("j2", "file:///nonexistent/x.git", t); job = self._wait_done("j2")
        self.assertFalse(job["ok"]); self.assertFalse(Path(t).exists())
```

`slow_url` 由 `FakeGitLab` 的 `delay_path` 提供：對 `/slow.git/info/refs` 延遲 30 秒後才回應。

- [ ] **Step 2: 執行，確認失敗**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab.CloneTest -v`
Expected: 失敗，原因是 `AttributeError: clone_target`。

- [ ] **Step 3: 實作**

- 用 `subprocess.Popen`，並帶上 `NO_WINDOW`。
- 15 分鐘逾時視同取消，錯誤訊息為「clone 超過 15 分鐘，已停止」。
- Windows 上程序結束後檔案可能還被鎖住，用 `shutil.rmtree` 重試 3 次、每次間隔 0.5 秒。

- [ ] **Step 4: 執行，確認通過**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab tests.test_core -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add adf_desktop/gitops.py tests/test_gitlab.py tests/fake_gitlab.py
git commit -m "clone 可取消並只清除自己建立的資料夾；資料夾已存在時分辨是否同一專案"
```

---

### Task 5: 推送（`push_preview`／`push`）

**Files:**
- Modify: `adf_desktop/gitops.py`（開頭說明改為「GitLab 專案在使用者確認後推送，見設計 13.10.4」）
- Test: `tests/test_gitlab.py`

**Interfaces:**
- Produces:
  - `gitops.push_preview(path: str, env: dict | None = None) -> dict`：先 `fetch`，再回傳 `{"ok": True, "branch", "upstream": str|None, "first_push": bool, "commits": [{"hash","subject","author","time"}]（最多 50 筆）, "more": int, "remote": str, "dirty": bool}`。不能推送時回傳 `{"ok": False, "reason": "detached"|"nothing"|"diverged"|"fetch", "error": str}`。
  - `gitops.push(path: str, env: dict | None = None) -> dict`：重新檢查一次，再執行 `git push`，或 `git push -u origin <branch>`。回傳 `{"ok": True, "count": int}`，或 `{"ok": False, "reason": "diverged"|"protected"|"auth"|"other", "error": str}`。

錯誤分類：
- `pre-receive hook declined`、`protected branch`：`protected`
- `HTTP Basic: Access denied`、`Authentication failed`、`401`：`auth`
- `rejected`、`non-fast-forward`、`fetch first`：`diverged`

白話訊息：
- `protected`：「這個分支只有 Maintainer 能推送，請改用 Merge Request 或請工程師處理」
- `diverged`：「GitLab 上有別人的新提交，和你的提交需要合併，請工程師協助」

- [ ] **Step 1: 寫會失敗的測試**

使用 `file://` bare repo 與兩個 clone（A、B）：

```python
class PushTest(unittest.TestCase):
    def test_normal_push(self):
        self._commit(self.a, "x.md"); pv = gitops.push_preview(self.a)
        self.assertEqual(len(pv["commits"]), 1); self.assertFalse(pv["first_push"])
        self.assertEqual(gitops.push(self.a)["count"], 1)

    def test_first_push_sets_upstream(self):
        gitops._git(["switch", "-c", "feat"], cwd=self.a); self._commit(self.a, "y.md")
        self.assertTrue(gitops.push_preview(self.a)["first_push"])
        self.assertTrue(gitops.push(self.a)["ok"])
        self.assertEqual(gitops.status(self.a)["upstream"], "origin/feat")

    def test_diverged_not_pushed(self):
        self._commit(self.b, "b.md"); gitops.push(self.b); self._commit(self.a, "a.md")
        pv = gitops.push_preview(self.a)
        self.assertEqual(pv["reason"], "diverged"); self.assertIn("請工程師協助", pv["error"])

    def test_detached_and_nothing(self):
        self.assertEqual(gitops.push_preview(self.a)["reason"], "nothing")
        gitops._git(["checkout", "--detach"], cwd=self.a)
        self.assertEqual(gitops.push_preview(self.a)["reason"], "detached")

    def test_dirty_flag_and_no_force(self):
        self._commit(self.a, "x.md"); (Path(self.a) / "w.md").write_text("w")
        self.assertTrue(gitops.push_preview(self.a)["dirty"])
        with mock.patch.object(gitops, "_git", wraps=gitops._git) as g:
            gitops.push(self.a)
        pushes = [c.args[0] for c in g.call_args_list if c.args[0][0] == "push"]
        self.assertTrue(all(not any(a.startswith(("-f", "--force", "+")) or a in ("--tags", "--mirror", "--delete") for a in p) for p in pushes))

    def test_protected_message(self):
        self.assertEqual(gitops._push_error("remote: GitLab: You are not allowed to push code to protected branches\n ! [remote rejected] main -> main (pre-receive hook declined)")["reason"], "protected")
```

- [ ] **Step 2: 執行，確認失敗**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab.PushTest -v`
Expected: 失敗，原因是 `AttributeError: push_preview`。

- [ ] **Step 3: 實作 `push_preview`、`push`、`_push_error(stderr: str) -> dict`**

提交清單：
- 有 upstream 時用 `git log @{u}..HEAD`。
- 沒有 upstream 時，用 `git log HEAD --not --remotes=origin`。

是否分歧：`git rev-list --count HEAD..@{u}` 大於 0，而本機也有提交要推。

- [ ] **Step 4: 執行，確認通過**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add adf_desktop/gitops.py tests/test_gitlab.py
git commit -m "一般推送：推送前 fetch、分歧不推、第一次推送設 upstream、受保護分支白話說明（設計 13.10.4）"
```

---

### Task 6: App API、401 處理、情境說明與啟動器

**Files:**
- Modify: `adf_desktop/app.py:120-140,353-380`, `adf_desktop/prompts.py:119+`, `packaging/build_mac.sh:96-110`
- Test: `tests/test_gitlab.py`

**Interfaces:**
- Consumes: Task 1–5
- Produces（`Api` 的方法，全部回傳 dict；`GitLabError` 轉成 `{"error": message, "kind": kind}`）：
  - `gitlab_status()`：`gitlab.status`，另加 `token_page`
  - `gitlab_set_url(url)`：只在 `source != "env"` 時寫入 `gitlab_url`
  - `gitlab_connect(token)`、`gitlab_disconnect()`、`gitlab_test()`
  - `gitlab_projects(search="", page=1)`：以 `self._store.projects` 各專案的 `gitops.remote_url` 組出 `local`
  - `gitlab_clone(http_url, parent, name)`：
    - `clone_target` 回傳 `exists` 時直接回傳該結果；
    - 否則 `clone_start(job, url, target, env=gitlab.git_env(...))`，回傳 `{"job": id}`。
  - `gitlab_clone_poll(job)`：完成且成功時，把專案加入、更新 `workspace`，回傳 `{"done": True, "ok": True, "project": ...}`；失敗時回傳 `self._clone_error(stderr)`（`_clone_error(stderr: str) -> dict`），先遮掉 token 再分類：
    - 401 類：`mark_invalid`，`kind = "unauthorized"`
    - 403、404、`not found`：「你沒有這個專案的程式碼讀取權限，請專案的 Maintainer 確認你的成員角色」
  - `gitlab_clone_cancel(job)`
  - `gitlab_add_existing(path)`：加入已存在的同一專案資料夾
  - `git_fetch(path)`、`git_pull(path)`：帶 `gitlab.git_env(settings, gitops.remote_url(path))`。stderr 是 401 類錯誤、且遠端是 GitLab 時，呼叫 `mark_invalid`，並回傳固定的失效訊息。
  - `git_push_preview(path)`、`git_push(path)`：只在 `gitlab.git_env(...)` 不為 None 時執行，否則回傳 `{"ok": False, "reason": "not_gitlab"}`。
  - `git_changes(path)` 回傳值加上 `gitlab: bool`（遠端符合，且目前已連線）。
  - `prompts.context(...)`：當 `info.get("gitlab_push")` 為 True 時（由 App 在建構情境前設定），加入一行：「這個專案的推送由 App 處理：需要推送時，不要執行 git push，請使用者按提醒列的『推送到 GitLab』。」

- [ ] **Step 1: 寫會失敗的測試**

```python
class ApiGitLabTest(GitLabBase):
    def test_git_401_marks_invalid(self):
        proj = self._clone_with_origin(f"{self.fake.url}/g/p1.git")   # 本機 repo，origin 指向假 GitLab
        r = self.api.git_fetch(proj)
        self.assertIn("GitLab token 已失效或被撤銷，請重新設定", r["error"])   # 假伺服器的 info/refs 一律 401
        self.assertTrue(self.api.gitlab_status()["invalid"])
        self.assertNotIn("glpat-good", json.dumps(r))

    def test_clone_403_message(self):
        r = self.api._clone_error("remote: The project you were looking for could not be found or you don't have permission to view it.\nfatal: repository '...' not found")
        self.assertIn("沒有這個專案的程式碼讀取權限", r["error"])

    def test_push_refused_for_non_gitlab(self):
        proj = self._clone_with_origin("https://github.com/x/y.git")
        self.assertEqual(self.api.git_push(proj)["reason"], "not_gitlab")

    def test_set_url_readonly_under_env(self):
        with mock.patch.dict(os.environ, {"ADF_DESKTOP_GITLAB_URL": "https://a.example.com"}):
            self.assertIn("error", self.api.gitlab_set_url("https://b.example.com"))

    def test_prompt_line(self):
        txt = prompts.context({"gitlab_push": True, "modules": []}, {"role": "pm"}, {}, "claude")
        self.assertIn("推送到 GitLab", txt)

    def test_token_not_in_files(self):
        self.api.gitlab_connect("glpat-good")
        for f in Path(os.environ["ADF_DESKTOP_HOME"]).rglob("*"):
            if f.is_file(): self.assertNotIn("glpat-good", f.read_text(errors="ignore"))
```

`self.api` 是 `Api(Store())`，`_window` 為 None。

- [ ] **Step 2: 執行，確認失敗**

Run: `.venv/Scripts/python.exe -m unittest tests.test_gitlab.ApiGitLabTest -v`
Expected: 失敗，原因是 `AttributeError: gitlab_status`。

- [ ] **Step 3: 實作上述 API 與 prompts 一行**

clone 的 job id 用 `uuid4().hex`。

`packaging/build_mac.sh` 啟動器原本讀 `PATH` 的那段，一併讀出 `ADF_DESKTOP_GITLAB_URL`、`ADF_DESKTOP_CA_FILE`、`ADF_DESKTOP_QUICK_URL`。做法與 `__ADF_PATH__=` 相同：多印幾行標記，用 `sed` 取出後，有值才 `export`。打包步驟從 `.venv` 複製套件，`keyring` 和它的相依套件要能被複製進去。

- [ ] **Step 4: 執行，確認通過**

Run: `.venv/Scripts/python.exe -m unittest discover -s tests -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add adf_desktop/app.py adf_desktop/prompts.py packaging/build_mac.sh tests/test_gitlab.py
git commit -m "GitLab API 給畫面使用；拉取與推送帶 token、401 停止；情境說明改請使用者按推送"
```

---

### Task 7: 畫面

**Files:**
- Modify: `adf_desktop/ui/index.html:11-15,123-133`, `adf_desktop/ui/app.js:750-790,1550-1570`, `adf_desktop/ui/style.css`

**Interfaces:**
- Consumes: Task 6 的 `api().gitlab_*`、`git_push_preview`、`git_push`，以及 `git_changes().gitlab`

**畫面規格**（設計 13.10.2、13.10.4）：

- 側欄按鈕改成三個：「＋ 從 GitLab 取得」（`btnGitlab`，放第一個）、「＋ Clone 專案」、「＋ 加入資料夾」。
- `cloneDlg` 的說明改成：「GitLab 的專案請用『從 GitLab 取得』；其他私有 repository 需要先在終端機完成一次 git 登入（或設定 SSH 金鑰）。」
- `gitlabDlg` 有兩個區塊：
  - **連線**：顯示條件為未連線、`invalid`，或按了「連線設定」。內容依序是：
    - GitLab 位址（`source == "env"` 時唯讀，並顯示「由環境參數指定」）
    - 「在 GitLab 建立 token」按鈕：`api().open_external(token_page)`（現有方法）。
    - 三行步驟說明：「1. 在打開的頁面選有效期（建議 90 天內）並按建立　2. 複製產生的 token　3. 貼到下面按『連線』」，再加一行手動步驟：「頁面打不開時：GitLab 頭像 → 編輯個人資料 → Access tokens」
    - token 輸入框（`type=password`）、「連線」、「測試連線」（逐項顯示 ✓／✗ 與說明）、「中斷連線」
  - **清單**：頂端一行「已連線：{name}（{host}）」，加上「重新整理」「連線設定」。下面依序是：
    - 搜尋框：停止輸入 400 毫秒後重新查詢第 1 頁
    - 清單列，每列顯示名稱、`namespace`、相對時間；`description` 放在 title。有 `local_path` 時顯示「✓ 已加入」，按下關閉對話框並切到該專案；否則顯示「取得」。
    - 「載入更多」：有 `next_page` 時才出現
    - 「放在哪個資料夾」，加上「選擇…」
  - **取得中**：該列顯示「取得中… N 秒」與「取消」，每秒輪詢 `gitlab_clone_poll`。
    - 完成後加入專案、`selectProject`，並 `notice`「已從 GitLab 取得〈name〉」。
    - `exists === "same"` 時用 `confirm`：「這個專案已經在 {path}，直接加入 App？」，按確定就呼叫 `gitlab_add_existing`。
    - `"other"` 時顯示「資料夾已存在：{path}，請換資料夾或位置」。
  - **錯誤**：顯示在對話框內。`kind == "unauthorized"` 時自動切到連線區塊。
- 側欄：`expires_soon` 時在 `env` 區顯示「GitLab token 將在 {date} 到期，請重新建立」；`invalid` 時顯示失效訊息與「重新設定」。
- `gitlab_status().git_ok === false` 時，`btnGitlab` 停用，title 為「需要 git 2.31 以上，請 IT 更新 git」。
- `renderGitNag`：`g.gitlab` 為 true 時，「請 AI 協助推送」換成「推送到 GitLab」，開啟 `pushDlg`：
  - 依序顯示分支、遠端、第一次推送的註明、提交清單（還有 N 筆）、`dirty` 時的「未提交的變更不會推送」、「取消」「推送」。
  - `push_preview` 回傳 `ok:false` 時只顯示 `error`，不顯示推送按鈕。
  - 成功後顯示「已推送 N 個提交到 GitLab」並 `refreshGitNag`。

- [ ] **Step 1: 實作 HTML、JS、CSS**
- [ ] **Step 2: 啟動 App 目視檢查**

Run: `.venv/Scripts/python.exe -m adf_desktop --agent mock`，同時在另一個終端機執行 `.venv/Scripts/python.exe tests/fake_gitlab.py`（Task 8 讓它可以單獨啟動並印出網址），並設定 `ADF_DESKTOP_GITLAB_URL` 與 `ADF_DESKTOP_TEST_ALLOW_HTTP=1`。

Expected：
- 未連線時顯示連線區塊
- 貼上 `glpat-good` 後出現清單
- 搜尋、載入更多可用
- 沒有 console error

（`ADF_DESKTOP_TEST_ALLOW_HTTP=1` 只在 `gitlab.py` 啟動時把 `ALLOW_HTTP_LOOPBACK` 設為 True，而且仍然只接受 loopback。）

- [ ] **Step 3: Commit**

```bash
git add adf_desktop/ui adf_desktop/gitlab.py
git commit -m "畫面：從 GitLab 取得專案、GitLab 連線設定、推送到 GitLab 確認對話框"
```

---

### Task 8: 畫面自測與文件

**Files:**
- Modify: `adf_desktop/selftest.py`, `tests/fake_gitlab.py`（加上 `if __name__ == "__main__"`：啟動並印出網址，Ctrl+C 結束）, `docs/design.md`（13.10 加上「實作狀態」）, `README.md`（測試與環境參數）

- [ ] **Step 1: 新增自測步驟 `_gitlab_flow(api, w)`**

只在環境參數 `ADF_DESKTOP_SELFTEST_GITLAB=<假 GitLab 網址>` 存在時執行，依序：
1. 開啟 `gitlabDlg`
2. 確認連線區塊可見
3. 填入 token，按連線
4. 等清單出現 50 列
5. 搜尋 `p11`，確認列數變少
6. 按「載入更多」，確認列數增加
7. 關閉對話框

結果寫進 `result["steps"]["gitlab"]`；結束時 `gitlab_disconnect()`，並刪除測試用的 keyring 項目。

- [ ] **Step 2: 執行自測**

Run: 依 README 的自測方式，加上 `ADF_DESKTOP_SELFTEST_GITLAB` 執行。
Expected: `steps.gitlab` 各項為真，`errs` 為空。

- [ ] **Step 3: 更新文件**

在 `design.md` 13.10 的最後加上 `#### 13.10.7 實作狀態`：列出各項的實作與驗證方式。沒有驗證的部分要照實寫出，例如：內網實測、macOS 打包後的 `keyring`、Windows schannel。

`README.md` 補上：`ADF_DESKTOP_GITLAB_URL`、`ADF_DESKTOP_CA_FILE` 的說明，以及 `tests/test_gitlab.py`。

- [ ] **Step 4: 執行全部測試**

Run: `.venv/Scripts/python.exe -m unittest discover -s tests -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add adf_desktop/selftest.py tests/fake_gitlab.py docs/design.md README.md
git commit -m "GitLab 取得專案的畫面自測與實作狀態"
```
