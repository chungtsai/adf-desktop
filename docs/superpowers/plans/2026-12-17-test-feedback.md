# 測試回饋（13.14）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 依 2026-12-16 實測回饋，做出可更新的報表、可放大的右側面板、Git／檔案帶入對話、我的待辦與推送後的議題單後續、對話中呼叫 ADF Skill。

**Architecture:** 後端只在 `project.py`（報表 open、Skill 清單）、`gitops.py`（推送的提交訊息）、`tickets.py`／`gitlab.py`（指派給我）與 `app.py` 的 Api 加方法；其餘是 `ui/app.js`、`index.html`、`style.css` 的畫面。沿用既有的議題單詳細視窗與 `actions_for`。

**Tech Stack:** Python 3.11/3.12 stdlib、pywebview、plain JS、GitLab REST v4、ADF `report.mjs`。

**Spec:** `docs/design.md` 13.14。

## Global Constraints

- 畫面文字、提交訊息用繁體中文；提交訊息結尾空一行加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- GitLab 只在使用者按下按鈕時寫入；token 只在鑰匙圈，不出現在畫面、記錄、回傳值或 AI；AI 不拿 token。App 不代為提交程式碼；不改 ADF。
- 帶入對話、選 Skill 都**不自動送出**，只改輸入框。畫面文字一律 `textContent`（或既有的 `esc`）。
- 報表：`node report.mjs <project> open --no-open --idle 30`；網址比對 `http://127.0.0.1:<埠>/?t=<token>`（可帶 `#m/...`）；App 不結束報表伺服器；失敗或 30 秒沒有網址時退回離線單檔，提示「這個版本的報表只能檢視；更新資料請在對話中呼叫 adf-report，或更新 ADF」。
- 我的待辦：全站 `GET /issues?scope=assigned_to_me&state=opened&labels=adf::ticket&per_page=100`；啟動、每 5 分鐘、重新取得焦點（距上次超過 1 分鐘）各查一次；失敗保留上次數字並顯示灰色；0 不顯示；沒有 GitLab 設定不顯示。
- 推送後：只看這次推送的提交（`push_preview` 範圍，最多 50 個）的完整提交訊息中的 `Refs #<n>`（不分大小寫，`refs #12`、`REFS #12` 都算；同一單號只列一次；`group/proj#n` 不處理）；建議按鈕沿用 `tickets.actions_for`；不建議結案（`done`）；預設留言「已推送 <分支> 的 <n> 個提交：<短 hash 清單>」可修改或刪除。
- 右側面板：寬度 320px～（視窗寬 − 240 − 360）；記在 `settings.json` 的 `panel_width`；視窗小於 1100px 不顯示拖曳線；展開蓋住對話區，Esc 或「⤡ 還原」回原寬度。
- 帶入格式：`請協助處理下列檔案（目前的修改見 git diff）：` 加每行 `- @<相對路徑>（修改|新增|刪除）`；檔案檢視選取文字：`@<路徑>` 第 n～m 行＋引用區塊，選取超過 4,000 字只帶行號。
- Skill 清單：`.claude/skills/adf-*/SKILL.md` 與 `.agents/skills/adf-*/SKILL.md` 的 frontmatter `name`、`description`；只收 `adf-` 開頭；輸入框開頭 `/` 或「Skill」按鈕開啟；選定後輸入框為 `/<name> `。
- 測試不連使用者真正的 GitLab；這台機器慢、記憶體少：一次只跑一個測試指令，不要跑整組 `tests.test_gitlab`（約 40 分鐘），只跑新增或相關的測試類別。
- 不動、不提交 `docs/` 下的 `.pptx`／`.docx`／`~$` 檔，以及工作目錄中未提交的 `packaging/adf-desktop.iss`、`packaging/languages/`。依檔名 stage。不 push、不 merge。

## Review Focus

1. 報表伺服器已由對話中的 Skill 開啟 → App 沿用同一個網址，不另開、不結束它。→ Task 1 `test_open_reuses_output_url`（假 report.mjs 回報「沿用」仍取得網址）。
2. 提交訊息在第二行以後才有 `Refs #12`、同時有 `refs #12` 與 `Refs #12`、有 `group/p#3` → 只列 #12 一次。→ Task 4 `test_refs_in_pushed_messages`。
3. token 失效時查待辦 → 回傳 `unauthorized`、標記失效，不丟例外、不洩漏 token。→ Task 4 `test_my_todos_unauthorized`。
4. SKILL.md 沒有 frontmatter、description 多行、名稱不是 adf- 開頭 → 略過或正確讀取，不讓整個清單失敗。→ Task 2 `test_skills_frontmatter_variants`。
5. 帶入對話的路徑含空白或中文 → 原樣以專案相對路徑帶入，不帶專案外路徑。→ Task 3 畫面自測步驟。

---

### Task 1: 可更新的報表（report.mjs open）

**Files:**
- Modify: `adf_desktop/project.py`（新增 `open_report_server`）、`adf_desktop/app.py`（`open_report`）、`adf_desktop/ui/app.js`（提示文字）
- Test: `tests/test_core.py`（新增 `ReportServerTest`；若 test_core 不合適可放 `tests/test_report.py`）

**Interfaces:**
- Produces: `project.open_report_server(info: dict, timeout: float = 30) -> str`：執行 `node <report.mjs> <root> open --no-open --idle 30`（cwd 專案、`gitops.NO_WINDOW`、UTF-8），回傳第一個符合的網址；結束碼非 0、逾時、沒有網址時 `raise RuntimeError(<stderr 最後 800 字或說明>)`。`Api.open_report(path, external=False)` 先試它，成功時開視窗或系統瀏覽器並回傳 `{ok: True, url, live: True}`；失敗時退回現在的離線單檔並回傳 `{ok: True, file, live: False, notice: <Global 的提示文字>, detail: <錯誤>}`。

- [ ] **Step 1: 寫失敗的測試**：以 `tests/fake_framework.py` 的做法放一個假的 `report.mjs`（Node 腳本，依環境變數決定行為）：
  - `test_open_url_parsed`：輸出 `ADF 進度報表：http://127.0.0.1:51234/?t=abc#m/M1` 等多行 → 回傳 `http://127.0.0.1:51234/?t=abc#m/M1`。
  - `test_open_reuses_output_url`：先輸出「沿用已在執行的報表伺服器。」再輸出網址 → 取得網址。
  - `test_open_failure_raises`：輸出 `無法執行：…` 並結束碼 1 → RuntimeError 含「無法執行」。
  - `test_open_timeout`：不輸出網址且不結束（timeout=1）→ RuntimeError，且子行程已被結束。
  - `test_api_falls_back_to_offline`：`open_report_server` 失敗時 `Api.open_report` 回傳 `live: False` 與提示文字（patch `webview.create_window`）。
- [ ] **Step 2: 跑測試確認失敗**（只跑新類別）。
- [ ] **Step 3: 實作**（逐行讀輸出，找到網址就回傳，不等 `open` 結束也可；逾時要結束自己啟動的 `open` 行程）。
- [ ] **Step 4: 畫面**：「開啟完整報表」「用瀏覽器開啟」結果 `live: False` 時以 `notice` 顯示提示與 `detail`；`live: True` 時按鈕旁註明「報表中的『更新資料』會在專案的 .adf/reports/snapshots/ 建立快照」。
- [ ] **Step 5: 測試通過**；`node --check adf_desktop/ui/app.js`。
- [ ] **Step 6: 手動驗證**：以 `ADF-sample-`（`C:\Users\6407\Documents\wokrspace\sample\ADF-sample-`，v5.11.0）用 `.venv` 的 python 呼叫 `project.open_report_server(project.detect(<路徑>))` 取得網址，用 `urllib` 讀 `/api/info?t=<token>`（或依 report.mjs 的 token 傳法）確認回應 200；在報告記下網址形式（不記 token）。不結束該伺服器（它會閒置自行結束）。
- [ ] **Step 7: Commit**：`報表改用 report.mjs open：報表中的「更新資料」可以使用，舊版退回離線檔`

### Task 2: 對話中呼叫 ADF Skill

**Files:**
- Modify: `adf_desktop/project.py`（`list_skills`）、`adf_desktop/app.py`（`Api.skills`）、`adf_desktop/ui/app.js`、`index.html`、`style.css`
- Test: `tests/test_core.py`（`SkillListTest`）

**Interfaces:**
- Produces: `project.list_skills(info: dict) -> list[dict]`：`[{name, description}]`，依 name 排序，去重（`.claude` 優先）；`Api.skills(path) -> {skills: [...]}`，沒有 ADF 時 `{skills: []}`。

- [ ] **Step 1: 寫失敗的測試**：`test_skills_listed`（兩個 adf- 與一個非 adf- → 只回兩個，排序）、`test_skills_frontmatter_variants`（沒有 frontmatter → 略過；description 用 `>` 或 `|` 多行 → 合成一行；name 缺少 → 用資料夾名稱；檔案讀取錯誤 → 略過該項）、`test_skills_both_dirs_dedup`。frontmatter 以簡單的行解析（`key: value`、`>`／`|` 區塊），不引入 YAML 套件。
- [ ] **Step 2: 跑測試確認失敗。**
- [ ] **Step 3: 實作。**
- [ ] **Step 4: 畫面**：選專案時讀 `skills`；輸入框內容以 `/` 開頭且還沒有空白時顯示清單（過濾 name 與 description，最多顯示 12 項），上下鍵選、Enter 或點選選定、Esc 關閉；輸入框旁加「Skill」按鈕開同一清單。選定後輸入框為 `/<name> `、游標在最後、不送出。清單為空時「Skill」按鈕停用並提示「這個專案沒有 ADF Skill」。
- [ ] **Step 5: 送出確認**：在報告說明 Claude 代理收到 `/<name> <說明>` 時的實際行為。以 `ADF-sample-` 與真的 Claude 代理（若這台已登入）送一次 `/adf-report 說明目前進度`，觀察回應是否呼叫了 Skill；無法實測（未登入、額度）時在報告註明「未實測」。若確認不會呼叫，改成送出 `請使用 ADF Skill \`<name>\`：<說明>`（只在送出時轉換，輸入框顯示仍是 `/<name>`）。ACP 代理一律送轉換後的文字。
- [ ] **Step 6: 測試通過**；`node --check`。
- [ ] **Step 7: Commit**：`對話中呼叫 ADF Skill：輸入 / 或按 Skill 選擇專案的 ADF Skill`

### Task 3: 右側面板放大、Git／檔案帶入對話

**Files:**
- Modify: `adf_desktop/ui/app.js`、`index.html`、`style.css`、`adf_desktop/app.py`（`save_settings` 允許 `panel_width` 時才改）、`adf_desktop/selftest.py`
- Test: 畫面自測新步驟 `steps.panel`、`steps.bring_to_chat`

**Interfaces:**
- Consumes: 既有 `git_changes`（檔案清單與狀態）、檔案檢視 `#doc` 目前檔案的 `rel` 與文字。

- [ ] **Step 1: 面板寬度**：`section#panel` 與 `#doc` 改用 CSS 變數 `--panel-w`（預設 390px）；面板左緣拖曳線（`pointerdown/move/up`），限制在 Global 的範圍；放開時 `save_settings({panel_width})`；啟動時套用；視窗 resize 時重新限制；小於 1100px 隱藏拖曳線。
- [ ] **Step 2: 展開**：面板標題列「⤢ 展開」／「⤡ 還原」；展開時 body 加 class，面板佔據對話區＋右欄（左側專案列保留）；Esc 還原（不影響其他對話框的 Esc）。`#doc` 跟隨。
- [ ] **Step 3: Git 帶入對話**：Git 分頁檔案清單每列加勾選框；上方「帶入對話」（未勾選時文字為「全部帶入」）；依 Global 的格式組文字放進輸入框（輸入框原有文字時接在後面、空一行），聚焦輸入框，不送出。
- [ ] **Step 4: 檔案檢視帶入**：`#doc` 工具列「帶入對話」：無選取帶 `@<rel>`；有選取時計算行號（以選取起點、終點在全文中的位置換算）並加引用區塊（每行前加 `> `），超過 4,000 字只帶行號。刪除的檔案註明「（已刪除）」。
- [ ] **Step 5: 自測**：`selftest.py` 新增 `steps.panel`（拖曳後寬度改變且在範圍內、重新整理後套用、展開後面板寬度≥視窗寬−240−10、Esc 還原）與 `steps.bring_to_chat`（含空白與中文檔名的變更檔，帶入後輸入框內容符合格式、未送出）。依 README 的自測說明以 `--agent mock` 執行，回報 `console_errors`、`dialogs`。
- [ ] **Step 6:** `node --check`；跑 `tests.test_core`（確認 settings 沒壞）。
- [ ] **Step 7: Commit**：`右側面板可拖曳寬度與展開；Git 變更與檔案可帶入對話`

### Task 4: 我的待辦與推送後的議題單後續

**Files:**
- Modify: `adf_desktop/tickets.py`（`my_todos`、`refs_in`）、`adf_desktop/gitops.py`（`push` 回傳提交訊息）、`adf_desktop/app.py`（`Api.my_todos`、`Api.push_followups`；`ticket_detail`／`ticket_act` 可用 GitLab project id 開不在清單中的單）、`tests/fake_gitlab.py`、`adf_desktop/ui/app.js`、`index.html`、`style.css`
- Test: `tests/test_tickets.py`（`MyTodosTest`、`PushFollowupTest`）

**Interfaces:**
- Produces:
  - `gitops.push(...)` 成功時多回傳 `pushed: [{hash, short, message}]`（推送前以 `push_preview` 的範圍取 `git log -n50 --format=%H%x1f%B%x1e`）。
  - `tickets.refs_in(messages: list[str]) -> list[int]`（依出現順序、去重）。
  - `tickets.my_todos(base, token) -> list[{project_id, project_path, iid, title, status, status_text, updated_at, web_url}]`（依 updated_at 由新到舊）。
  - `Api.my_todos() -> {configured: bool, items: [...], count} | {error, unauthorized?}`。
  - `Api.push_followups(path, iids: list[int]) -> {items: [{iid, title, status, status_text, actions}]}`（讀單的目前狀態，`actions` 為 `actions_for` 的結果去掉 `done`）。
  - 議題單詳細視窗可用 `{project_id, iid}` 開啟（不在 App 專案清單的單）；「在對話中討論」等需要本機專案的功能此時停用並說明。

- [ ] **Step 1: 假 GitLab**：`tests/fake_gitlab.py` 支援 `GET /issues?scope=assigned_to_me&state=opened&labels=adf::ticket`（回傳指派給目前 token 使用者的未關閉單，含 `project_id`、`references.full` 或 `web_url`），token 錯誤回 401。
- [ ] **Step 2: 寫失敗的測試**：`test_my_todos_count_and_order`、`test_my_todos_unauthorized`（回 `unauthorized`、呼叫 `gitlab.mark_invalid`、回傳值不含 token）、`test_my_todos_not_configured`、`test_refs_in_pushed_messages`（第二行的 Refs、大小寫、重複、`group/p#3` 不算、`#12abc` 不算）、`test_push_returns_messages`（本機裸庫推送，`pushed` 含完整訊息）、`test_push_followups_actions`（狀態「處理中」→ 含「完成，請驗收」對應的 action，不含 `done`）。
- [ ] **Step 3: 跑測試確認失敗**（只跑新類別）。
- [ ] **Step 4: 實作後端。**
- [ ] **Step 5: 畫面——我的待辦**：左側專案列上方「我的待辦 <數字>」；查詢時機依 Global；點開清單（專案、#iid、標題、狀態中文、更新時間），點一列開既有的詳細視窗；在 App 內處理單後立即重查。
- [ ] **Step 6: 畫面——推送後**：推送成功結果下方，有 `Refs #` 時呼叫 `push_followups`，列出每張單與建議按鈕；按下開啟既有的處理流程（沿用 13.12 的確認與留言框），預設留言依 Global，可修改或刪除。
- [ ] **Step 7: 自測**：`selftest.py` 的 GitLab 流程（假 GitLab）加 `steps.my_todos`（數字、清單、開詳細視窗）與 `steps.push_followup`（推送含 `Refs #<n>` 的提交後出現該單與建議按鈕）。
- [ ] **Step 8:** 跑新增的測試類別與 `tests.test_tickets`；`node --check`。
- [ ] **Step 9: Commit**：`我的待辦：指派給我的議題單數字與清單；推送後依 Refs # 建議議題單下一步`

### Task 5: 文件與實作狀態

**Files:**
- Modify: `README.md`、`docs/design.md`（13.14 加「13.14.8 實作狀態」）

- [ ] **Step 1:** README：報表「更新資料」與快照位置、面板拖曳與展開、帶入對話、`/` 呼叫 Skill、我的待辦、推送後的議題單建議。
- [ ] **Step 2:** design 13.14.8：已實作、各測試數、手動驗證結果（報表更新資料、Skill 呼叫的實測結果）、沒有驗證的項目。
- [ ] **Step 3: Commit**：`文件：13.14 測試回饋的使用說明與實作狀態`
