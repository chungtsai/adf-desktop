# 議題單第一段與工程師安裝 ADF Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 App 對專案提出需求（文字＋附件）建立帶 `adf::` 標籤的 GitLab Issue、依 `adf-status::` 分欄的唯讀看板，以及工程師對未安裝 ADF 的專案一鍵安裝。

**Architecture:** GitLab 端沿用 13.10 的 `gitlab.py`（token 在鑰匙圈、`api()` 不跟隨轉址），新增 multipart 上傳與「從 origin 推得專案路徑」；議題單的規則（標籤、分欄、說明格式）集中在新模組 `tickets.py`（純函式＋以 `base, token, pid` 呼叫 API），`app.py` 只負責串接、錯誤分類與遮蔽。安裝沿用 `updater.py` 的下載／執行／記錄，以 `mode` 參數區分更新與安裝。

**Tech Stack:** Python 3.12 標準函式庫、pywebview、`keyring`；畫面為原生 JS（`adf_desktop/ui/app.js`）；測試 `unittest` + `tests/fake_gitlab.py`（本機假 GitLab）+ `tests/test_update.py` 的假 framework repo 方式。

**Spec:** `docs/design.md` 13.11（以 13.7、13.10、5.1、5.2、12.8.3 為基礎）。

## Global Constraints

- 只改 App，不改 ADF；不抄 ADF 規則（安裝能不能開始由官方腳本判斷）。
- token 只在鑰匙圈；不經命令列、不寫 settings.json、不進記錄、不給 AI。所有寫入 GitLab 的動作只由使用者按鈕觸發。錯誤訊息一律經 `Api._redact_obj`。
- GitLab 來的文字（標題、說明、留言、作者名）在畫面上一律 `textContent`，或先跳脫再轉 markdown；不執行任何 HTML。
- 401 → `gitlab.mark_invalid(base)` 並回 `gitlab.INVALID_MSG`（kind `unauthorized`）；403 →「你在這個 GitLab 專案沒有需要的權限」；404 →「GitLab 上找不到這個專案，或你不是成員」。
- 議題單只處理帶 `adf::ticket` 的 Issue；不從 Open 欄、不依 GitLab 看板設定分欄。
- 標籤：`adf::ticket`、`adf-type::feature|bug|other`、`adf-status::new|need-info|confirmed|in-progress|waiting|done|closed|rejected`、`adf-from::pm|sa|qa|dev`（角色 `other` 不加 `adf-from`）。
- 類型中文：feature 需求、bug 問題、other 其他。欄位中文與順序：狀態不明、待確認 new、退回補充 need-info、已確認 confirmed、處理中 in-progress、等待 waiting、待驗收 done、已結案 closed、不處理 rejected。
- 附件：每檔 ≤ 10 MB（10 × 1024 × 1024 bytes）、最多 10 個；任一上傳失敗就不建立 Issue。
- 結構區塊放在說明最後一行：`<!-- adf-desktop:ticket {"format":1,"type":"<type>","from":"<role>","app":"<App 版本>"} -->`。
- 看板：開啟中的全部＋最近 90 天更新的已關閉，`per_page=100`、合計最多 500 張（超過標示 truncated）。
- 安裝：一律 `--agent claude-code --copy`（PowerShell `-Agent claude-code -Copy`）＋ `--project <dir> --version <tag> --yes`；只有角色 `dev`；建議提交訊息 `chore: 安裝 ADF <tag>`。
- 所有畫面文字為繁體中文、白話（使用者是不懂 git 的 PM、SA）。
- 新分頁名稱「議題單」（`data-tab="tickets"`），不要和既有的「待確認」（`data-tab="issues"`，ADF 待確認事項）混淆。
- 測試不連真的 GitLab、不動系統鑰匙圈（用 `tests/test_gitlab.py` 的 `MemoryKeyring`／`GitLabBase`）；不執行 `tests/test_update.py::test_check_project`（需要網路）。`tests.test_core` 既有 6 個 ERROR 是基準。

## Review Focus

1. **標籤部分存在**：專案已有 `adf::ticket` 但沒有 `adf-from::qa`，且使用者沒有建立標籤的權限 → 建立需求要停止並說明（不要建立缺標籤的 Issue），表單內容保留。（Task 3 `test_create_missing_label_forbidden`）
2. **附件檔名含中文、空白、引號**：multipart 的 `filename` 必須正確編碼，GitLab 回來的 `markdown` 原樣附在說明。（Task 2 `test_upload_unicode_filename`）
3. **同一張單有兩個 `adf-status::` 或沒有**：放「狀態不明」欄並寫原因，不能讓整個看板失敗。（Task 3 `test_columns_unknown_status`）
4. **ssh 與子群組的 origin**：`git@host:g/sub/p.git`、`ssh://git@host:2222/g/p.git`、`https://host/gitlab/g/p.git`（位址含路徑）、結尾 `/`、沒有 `.git`。（Task 2 `test_project_path_variants`）
5. **說明裡偽造結構區塊或 HTML**：使用者或他人在說明寫 `<!-- adf-desktop:ticket ... -->` 或 `<img onerror>` → 詳細視窗不執行 HTML、只以最後一個 App 產生的區塊為準並從顯示中移除。（Task 3 `test_detail_strips_block`、Task 6 自測檢查無 dialogs／console error）

---

### Task 1: 安裝 ADF（後端）

**Files:**
- Modify: `adf_desktop/project.py`（`detect` 加 `partial`）
- Modify: `adf_desktop/updater.py`（`mode` 參數：腳本、命令、前置檢查、結果、記錄檔名）
- Modify: `adf_desktop/versions.py`（`check` 對 `not_installed` 回安裝目標）
- Modify: `adf_desktop/app.py`（`adf_version` 加 `can_install`；新增 `adf_install_check`、`adf_install`）
- Test: `tests/test_update.py`（新增 `InstallTest`，沿用 `HomeMixin` 與假 framework repo；假 repo 加 `scripts/install.sh`／`install.ps1` 假腳本）

**Interfaces:**
- Produces: `project.detect(path)["state"]` 新增 `"partial"`；`updater.SCRIPTS_INSTALL = {"posix": "scripts/install.sh", "nt": "scripts/install.ps1"}`；`updater.install_commit_message(tag) -> str`；`updater.precheck_install(info, tag, busy) -> list[dict]`；`updater.run(info, tag, emit, job=None, repo=None, mode="update"|"install") -> dict`（install 的 `outcome` 為 `ok`／`not_started`／`partial`／`refused`）；`versions.check(...)` 在 `not_installed` 時回 `install_target: str | None`（最新正式版；`show_pre` 時最新版）與 `checked_at`／`offline`；`Api.adf_version` 回 `can_install`；`Api.adf_install_check(path, tag) -> {ok, reasons, commit_message}`；`Api.adf_install(path, tag) -> {ok, job} | {ok: False, reasons}`，job 事件 `kind: "adf_install"`，結束事件帶 `outcome` 與重新偵測後的 `state`。

- [ ] **Step 1: 寫失敗的測試**（`InstallTest`）
  - `test_detect_partial`：空資料夾＝`not_installed`；放 `.claude/skills/adf-ask/SKILL.md` ＝ `partial`；只放 `skills-lock.json` 且 `skills` 有 `adf-` 開頭的 key ＝ `partial`；`installed` 判斷不變。
  - `test_version_offers_install_target`：`not_installed` 專案 → `status == "not_installed"`、`install_target` 為假 repo 最新正式版；`show_pre=True` 時為最新測試版；`button` 仍為 None。
  - `test_install_role`：角色非 `dev` → `adf_install_check`／`adf_install` 回 `reasons[0]["code"] == "role"`，沒有事件、沒有寫入；`adf_version["can_install"]` 為 False。
  - `test_install_precheck`：不是 git repo → `not_git`；有未提交檔案 → `dirty`；狀態 `installed`／`partial`／`legacy` → `state`（文字依狀態：已安裝請用更新／安裝未完成請先還原／舊版請走 SOP）；tag 不是畫面提供的 → 拒絕（沿用 `_offered`）。
  - `test_install_cmd`：`runner_cmd(..., mode="install")` 在 posix 為 `["bash", script, "--project", p, "--version", tag, "--agent", "claude-code", "--copy", "--yes"]`，nt 為 `["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, "-Project", p, "-Version", tag, "-Agent", "claude-code", "-Copy", "-Yes"]`。
  - `test_install_run_success`／`test_install_run_partial`：假 `install.sh` 依環境變數決定建立完整安裝（`.adf/migration.json` + `.claude/skills/adf-project-install/scripts/project.mjs`）或只建 `adf-*` 後 `exit 1` → outcome `ok`／`partial`；下載的是 tag 不是 main；記錄檔名 `adf-install-…log`。
- [ ] **Step 2: 跑測試確認失敗**：`.venv/Scripts/python.exe -m unittest tests.test_update.InstallTest -v` → FAIL/ERROR。
- [ ] **Step 3: 實作**
  - `detect`：在 `installed` 之後、`legacy` 之前判斷 `partial`：任一 `SKILL_DIRS` 底下有名稱以 `adf-` 開頭的資料夾，或 `skills-lock.json` 的 `skills` 有 `adf-` 開頭的 key。
  - `precheck_install`：依序收集原因（不中途 return，除了狀態與 tag）：`busy`、工具（`node` 且 `node -v` 主版本 ≥ 18、`npx`、`git`；posix 另 `bash`、`curl`、`tar`；nt 為 `powershell`）、`not_git`、`dirty`（整個工作區 `git status --porcelain`，含未追蹤）。
  - `run(mode="install")`：腳本用 `SCRIPTS_INSTALL`、記錄標題「ADF Desktop 安裝記錄」、job `kind` 為 `adf_install`；結果：`code == 0` → `ok`；下載／啟動失敗 → `not_started`；其他 → 重新 `detect`，`partial` 則 `partial`，否則 `refused`。
  - `Api.adf_install*`：比照 `adf_update_check`／`adf_update`（同一把 `self._lock`、`self._updating`、送出鎖）；結束後重新偵測、清詞彙與進度快取、事件帶 `state`。
- [ ] **Step 4: 跑測試確認通過**：同上指令 → OK；再跑 `tests.test_update` 除 `test_check_project` 外全部（`-k` 或逐類別）→ OK。
- [ ] **Step 5: Commit**：`git commit -m "安裝 ADF：未安裝專案由工程師一鍵安裝、偵測安裝未完成"`

### Task 2: GitLab 專案路徑與附件上傳

**Files:**
- Modify: `adf_desktop/gitlab.py`
- Modify: `tests/fake_gitlab.py`（新增 `do_POST`；議題單需要的 GET；狀態存在 `fake.labels`、`fake.issues`、`fake.uploads`、`fake.boards`、`fake.notes`；`fake.forbid` 集合控制回 403 的動作，如 `"labels"`、`"boards"`）
- Test: `tests/test_tickets.py`（新檔，沿用 `tests.test_gitlab.GitLabBase`）

**Interfaces:**
- Produces: `gitlab.project_path(base: str, remote: str) -> str | None`；`gitlab.upload(base, token, project_path: str, filename: str, data: bytes, timeout: float = 60) -> dict`（回 GitLab JSON，至少 `markdown`）；`gitlab.connected(settings) -> tuple[str, str]`（回 `(base, token)`，未連線或已失效 raise `GitLabError("config"|"unauthorized", …)`）。假 GitLab 端點：`GET/POST /projects/:id/labels`、`POST /projects/:id/uploads`、`GET/POST /projects/:id/issues`、`GET /projects/:id/issues/:iid`、`GET /projects/:id/issues/:iid/notes`、`GET/POST /projects/:id/boards`、`POST /projects/:id/boards/:bid/lists`、`GET /projects/:id`（`:id` 為 URL 編碼的 `path_with_namespace`）。

- [ ] **Step 1: 寫失敗的測試**
  - `test_project_path_variants`：base `https://gl.example.com` 時 `https://gl.example.com/g/sub/p.git` → `g/sub/p`；`git@gl.example.com:g/p.git` → `g/p`；`ssh://git@gl.example.com:2222/g/p.git` → `g/p`；`https://GL.example.com/g/p/` → `g/p`；`https://gl.example.com/g/p`（無 .git）→ `g/p`；其他主機、`http://`（非 loopback 測試）→ None。base `https://gl.example.com/gitlab` 時 `https://gl.example.com/gitlab/g/p.git` → `g/p`、`https://gl.example.com/g/p.git` → None、ssh `git@gl.example.com:g/p.git` → `g/p`。
  - `test_upload_unicode_filename`：上傳 `需求 說明 "v2".png` → 假 GitLab 收到的 filename 解碼後相同、回應 `markdown` 原樣回傳；請求帶 `PRIVATE-TOKEN`、不跟隨轉址（假端點回 302 → `GitLabError`）。
  - `test_upload_errors`：413 → `GitLabError("too_large", …)`；401／403 對應 kind 同 `api()`。
- [ ] **Step 2: 跑測試確認失敗**：`.venv/Scripts/python.exe -m unittest tests.test_tickets -v`。
- [ ] **Step 3: 實作**：`project_path` 另寫，不改 `matches`（https 比對 scheme／主機／port／路徑前綴；ssh 只比主機）；`upload` 自組 multipart（`filename*` 不需要，`filename` 用 UTF-8 並跳脫 `"` 與 `\`），與 `api()` 共用 HTTP 錯誤對應（把對應抽成一個內部函式），413 另分類。
- [ ] **Step 4: 跑測試確認通過**：同上 → OK；`tests.test_gitlab` 中非 PushTest／HooksTest 的類別 → OK。
- [ ] **Step 5: Commit**：`git commit -m "GitLab：由 origin 推得專案路徑（https、ssh）、附件上傳"`

### Task 3: tickets 模組（規則與 API 呼叫）

**Files:**
- Create: `adf_desktop/tickets.py`
- Test: `tests/test_tickets.py`

**Interfaces:**
- Consumes: Task 2 的 `gitlab.api`、`gitlab.upload`、假 GitLab 端點。
- Produces:
  - 常數 `TYPES: dict[str, str]`、`STATUSES: list[tuple[str, str]]`（Global Constraints 的順序，不含「狀態不明」）、`FROM_ROLES = ("pm", "sa", "qa", "dev")`、`MAX_FILES = 10`、`MAX_BYTES = 10 * 1024 * 1024`、`LABEL_MSG`（「這個專案還沒有議題單標籤，請專案的 Maintainer 在『議題單』分頁按『建立議題單標籤』」）。
  - `all_labels() -> list[dict]`（`name`、`color`、`description`；`adf-status::` 各值不同色）。
  - `needed_labels(kind: str, role: str) -> list[str]`。
  - `ensure_labels(base, token, pid, names) -> list[dict]`（每項 `{name, result: "exists"|"created"|"forbidden"}`）。
  - `body(description: str, uploads_md: list[str], kind: str, role: str, app_version: str) -> str`。
  - `create(base, token, pid, kind, title, description, files: list[tuple[str, bytes]], role, app_version) -> dict`（`{iid, web_url}`；缺標籤且不能建立 → `GitLabError("labels", LABEL_MSG)`，不呼叫 uploads 與 issues）。
  - `columns(issues: list[dict]) -> list[dict]`（每欄 `{key, name, cards}`；卡片 `{iid, title, type, type_name, author, assignee, updated_at, web_url, anomaly: bool, reason: str | None}`）。
  - `board(base, token, pid, now: datetime | None = None) -> dict`（`{columns, truncated, fetched_at}`）。
  - `detail(base, token, pid, iid) -> dict`（`{iid, title, status, labels, description, web_url, notes: [{author, body, created_at}]}`；`description` 已移除 App 的結構區塊；notes 只留 `system == False`）。
  - `create_board(base, token, pid) -> dict`（`{board_id, added: [label]}`；無法新增看板 → `GitLabError("board_unavailable", "GitLab 不允許在這個專案新增看板（版本限制或權限不足），App 不會改動既有看板")`）。

- [ ] **Step 1: 寫失敗的測試**
  - `test_needed_labels`：`("feature","pm")` → `["adf::ticket","adf-type::feature","adf-status::new","adf-from::pm"]`；`("bug","other")` 沒有 `adf-from`；不合法的 kind → `ValueError`。
  - `test_body_block_last`：說明最後一行是結構區塊且 JSON 可解析；附件小節「附件」每行一個 markdown；空說明也可以。
  - `test_create_flow`：假 GitLab 缺兩個標籤 → 先建立標籤、再依序上傳、再建立 Issue；Issue 的 labels 正確、說明含附件 markdown；回 `iid`。
  - `test_create_missing_label_forbidden`：`fake.forbid={"labels"}` 且缺 `adf-from::qa` → `GitLabError(kind="labels")`，假 GitLab 沒有收到任何 uploads 或 issues 的 POST。
  - `test_create_upload_fail_no_issue`：第二個附件上傳回 500 → raise，沒有建立 Issue。
  - `test_columns_unknown_status`：沒有 `adf-status` 與有兩個的單都在 `unknown` 欄並有 `reason`；已關閉而狀態為 `in-progress` → `closed` 欄、`anomaly=True`；已關閉的 `done` → `closed` 欄、不是 anomaly；欄位順序與名稱符合 Global Constraints；欄內依 `updated_at` 新到舊。
  - `test_board_paging_and_truncate`：假 GitLab 有 620 張開啟中 → `truncated=True`、總卡片 500；已關閉的查詢帶 `updated_after`（now − 90 天）。
  - `test_detail_strips_block`：說明中間有偽造的 `<!-- adf-desktop:ticket {...} -->`、最後有 App 的區塊 → 回傳的 `description` 不含最後一個區塊；系統留言被濾掉。
  - `test_create_board`：沒有「ADF 議題單」看板 → 建立並依序加 8 個 `adf-status::` 清單；已有同名看板且缺 2 個清單 → 只補 2 個；`fake.forbid={"boards"}` → `board_unavailable`，沒有呼叫任何既有看板的 lists。
- [ ] **Step 2: 跑測試確認失敗**：`.venv/Scripts/python.exe -m unittest tests.test_tickets -v`。
- [ ] **Step 3: 實作**：照 Interfaces；`create` 的順序固定為「查標籤 → 補標籤 → 上傳 → 建 Issue」；`board` 分開查 `state=opened` 與 `state=closed&updated_after=…`，各自跟隨 `x-next-page`，合計到 500 停。
- [ ] **Step 4: 跑測試確認通過**：同上 → OK。
- [ ] **Step 5: Commit**：`git commit -m "議題單：標籤、建立（含附件）、依 adf-status 分欄看板、詳細內容、建立 GitLab 看板"`

### Task 4: App 介面（`ticket_*` API）

**Files:**
- Modify: `adf_desktop/app.py`
- Test: `tests/test_tickets.py`（`ApiTicketTest`，比照 `tests.test_gitlab.ApiGitLabTest` 建 Api）

**Interfaces:**
- Consumes: Task 2、3。
- Produces（全部回 dict，錯誤為 `{error, kind}` 並經 `_redact_obj`）：
  - `ticket_context(path) -> {ok: True, project_path, web_url, role, types, statuses} | {error, kind}`，kind：`not_connected`、`unauthorized`、`not_gitlab`（「這個專案的 origin 不在已設定的 GitLab 上，無法使用議題單」）、`not_found`、`forbidden`、`network`…
  - `ticket_pick_files(path) -> {files: [{path, name, size, too_big, in_project}]}`（開系統檔案選擇視窗，可多選；選到的路徑記在 `self._ticket_picked`）。
  - `ticket_create(path, kind, title, description, files: list[str]) -> {ok: True, iid, web_url} | {error, kind}`。
  - `ticket_board(path) -> {columns, truncated, fetched_at} | {error, kind}`。
  - `ticket_detail(path, iid) -> dict | {error, kind}`。
  - `ticket_setup_labels(path) -> {results} | {error, kind}`；`ticket_setup_board(path) -> {board_id, added} | {error, kind}`。

- [ ] **Step 1: 寫失敗的測試**
  - `test_context_kinds`：未連線 → `not_connected`；origin 是 GitHub → `not_gitlab`；ssh origin 指向假 GitLab 主機 → ok（`project_path` 正確）。
  - `test_create_validation`：標題空白或只有空白 → 錯誤、不呼叫 GitLab；標題超過 255 字 → 錯誤；11 個檔 → 錯誤；超過 10 MB → 錯誤；**不是 `ticket_pick_files` 回傳過的路徑 → 拒絕**（`kind: "file_not_picked"`）；成功後 `_ticket_picked` 清空。
  - `test_create_ok_and_role`：角色 `sa` → Issue 標籤含 `adf-from::sa`；`app` 版本寫進結構區塊。
  - `test_401_marks_invalid`：假 GitLab token 改掉 → `kind == "unauthorized"`、`gitlab.status` 的 `invalid` 為 True；403 → 「你在這個 GitLab 專案沒有需要的權限」；404 →「GitLab 上找不到這個專案，或你不是成員」。
  - `test_errors_redacted`：讓假 GitLab 錯誤訊息含 token → 回傳中沒有 token。
  - `test_in_project_flag`：選到專案資料夾內的檔 → `in_project: True`。
- [ ] **Step 2: 跑測試確認失敗**。
- [ ] **Step 3: 實作**：共用一個 `_ticket(path, fn)`：取專案 → `gitlab.connected` → `project_path`（沒有則 `not_gitlab`）→ 呼叫 `fn(base, token, pid)` → `GitLabError` 依上面對應、401 `mark_invalid`、其他例外收成 `{error, kind: "error"}`，全部 `_redact_obj`。`ticket_pick_files` 用 `self._window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True)`；測試以替身取代視窗。
- [ ] **Step 4: 跑測試確認通過**：`tests.test_tickets` → OK；`tests.test_gitlab` 非 Push／Hooks 類別 → OK。
- [ ] **Step 5: Commit**：`git commit -m "App：議題單 API（環境、選檔、建立、看板、詳細、建立標籤與看板）"`

### Task 5: 畫面（安裝、議題單）與自測、文件

**Files:**
- Modify: `adf_desktop/ui/index.html`、`adf_desktop/ui/app.js`、`adf_desktop/ui/style.css`
- Modify: `adf_desktop/selftest.py`、`tests/fake_gitlab.py`（`__main__` 預先放一個專案與幾張不同狀態的單，供自測與手動檢查）
- Modify: `README.md`、`docs/design.md`（13.11 加「實作狀態」小節：已實作、測試數、沒有驗證的項目）

**Interfaces:**
- Consumes: Task 1 的 `adf_version.can_install`／`install_target`、`adf_install_check`、`adf_install`、job 事件；Task 4 的 `ticket_*`。

- [ ] **Step 1: 安裝畫面**：進度分頁版本列：`not_installed` 且 `can_install` → 按鈕「安裝 ADF <tag>」；非工程師 →「這個專案還沒有安裝 ADF，請通知專案的工程師安裝」；`partial` →「ADF 安裝未完成，需要工程師先還原」，工程師看到可複製的 `git status`、`git clean -fd -- .claude/skills .agents/skills`、`git checkout -- skills-lock.json`（以 `copyPlain`）。按鈕 → `adf_install_check`（不通過列出全部原因）→ 確認對話框（目標版本、寫入 `.claude/skills/`、`skills-lock.json`、`.adf/`；不寫 `standards/`、`modules/`、`CLAUDE.md`、`AGENTS.md`；「安裝結果要提交進版控，全團隊共用」）→ 執行中與更新共用輸出畫面（不能 Esc、沒有取消）→ 結果依 `outcome`：ok（提示提交訊息、可以接著安裝起始規範（之後提供））、not_started、partial（還原說明、先不要提交）、refused（顯示腳本最後的輸出）。
- [ ] **Step 2: 議題單分頁**：`data-tab="tickets"`「議題單」。切換到分頁時 `ticket_context` → 錯誤時顯示說明（未連線有「連線設定」按鈕開 13.10 對話框）→ `ticket_board`。上方：「＋ 提出需求」、重新整理、最後讀取時間、類型篩選、文字搜尋（前端過濾）、設定選單（建立議題單標籤、在 GitLab 建立 ADF 看板，結果逐項顯示）。看板橫向分欄（欄可捲動，不讓整頁橫向捲動；1040 寬時欄寬縮小或欄區塊內橫向捲動），空欄也顯示；卡片內容照 Task 3 卡片欄位、`anomaly` 顯示「異常關閉」、`reason` 顯示在卡片。`truncated` 顯示「只顯示最近更新的 500 張」。
- [ ] **Step 3: 提出需求表單**：類型（必選）、標題（必填、255 字）、說明、「加入附件」→ `ticket_pick_files`，清單顯示名稱與大小、可移除；`too_big` 標紅且送出停用；`in_project` 的檔旁邊顯示「這是專案內的檔案（可能是程式碼），確定要附上嗎？」與勾選框，未勾不能送出。送出中停用（防重複，比照 `GL.starting`），失敗保留內容並顯示錯誤；成功關閉表單，顯示「已送出，單號 #<iid>」與「在 GitLab 開啟」，重讀看板。
- [ ] **Step 4: 詳細視窗**：點卡片 → `ticket_detail`；標題、狀態、標籤、說明（跳脫後以現有 markdown 呈現，連結以外部瀏覽器開啟）、留言、「在 GitLab 開啟」。全部 GitLab 文字不以 innerHTML 直接插入。
- [ ] **Step 5: 自測**：`selftest.py` 在 `ADF_DESKTOP_SELFTEST_GITLAB` 流程加入（需要一個 origin 指向假 GitLab 的暫存專案）：開「議題單」→ 看板欄數 9、各欄卡片數符合假資料 → 提出需求（不加附件，自測無法開系統檔案視窗）→ 單號出現且看板多一張 → 開詳細視窗含偽造 `<img src=x onerror=…>` 的說明 → 沒有 dialogs、沒有 console error → 1360／1040 寬沒有整頁橫向捲動。結果寫入 `steps.tickets`。安裝畫面以 `--agent mock` 在暫存未安裝專案確認按鈕與非工程師文字（不實際執行安裝）。
- [ ] **Step 6: 驗證**：`node --check adf_desktop/ui/app.js`；`tests.test_tickets`、`tests.test_update`（除 `test_check_project`）、`tests.test_gitlab` 非 Push／Hooks 類別、`tests.test_core`（6 個既有 ERROR）；執行 gitlab 自測（README 的方式）回報 `steps.gitlab`、`steps.tickets`、`console_errors`。
- [ ] **Step 7: 文件**：README 加議題單與安裝說明；design 13.11 加「實作狀態」：已實作項目、測試數、沒有驗證（內網 GitLab 的標籤／上傳／看板權限（13.11.6 實作前驗證 1–3）、Windows `install.ps1` 參數與實際安裝、真正附件上傳的畫面操作）。
- [ ] **Step 8: Commit**：分「安裝畫面」「議題單畫面與自測」「文件」三個提交。
