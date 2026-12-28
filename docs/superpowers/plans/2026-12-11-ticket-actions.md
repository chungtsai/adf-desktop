# 議題單第二段（在 App 處理議題單）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在議題單詳細視窗依目前狀態顯示下一步按鈕（確認、退回補充、不處理、開始處理、等待、完成、驗收結案、重新開啟、修正狀態…），並能指派與留言，全部直接寫回 GitLab。

**Architecture:** 規則與 GitLab 呼叫放在 `adf_desktop/tickets.py`（純函式 `actions_for` ＋ `act`／`members`／`assign`／`comment`），`app.py` 以既有 `_ticket` 包成 `ticket_*` API，UI 只改詳細視窗。寫入一律「重讀 → 檢查 → 一次 PUT → 可選留言」。

**Tech Stack:** Python 3.12 stdlib、pywebview、keyring；plain JS UI；測試用 `unittest` ＋ `tests/fake_gitlab.py`。

**Spec:** `docs/design.md` 13.12（建立在 13.11、13.7.2、13.10 之上）。

## Global Constraints

- 一律繁體中文的畫面文字與提交訊息；提交訊息結尾空一行加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- token 只在鑰匙圈；不進命令列、settings.json、記錄、回傳值、例外文字、畫面、AI。所有 `ticket_*` 回傳經 `_redact_obj`；錯誤為 `{error, kind}`。
- GitLab 寫入只由使用者按鈕觸發；AI 不能呼叫這些動作。
- GitLab 來的文字（標題、留言、成員名稱、原因）一律 `textContent` 或跳脫後的 markdown，不以 innerHTML 直接插入。
- 只處理帶 `adf::ticket` 的 Issue；看板只顯示 ADF 議題單，不讀不改其他 GitLab 看板。
- 一個動作 = 一次 `PUT /projects/:id/issues/:iid`（`add_labels`、`remove_labels`、`state_event`、`assignee_ids`），之後可選 `POST .../notes`。`remove_labels` 必須包含這張單目前所有其他 `adf-status::*`。
- 錯誤文字：401 →`gitlab.INVALID_MSG`（並 `mark_invalid`）；403 →「你在這個 GitLab 專案沒有需要的權限」；詳細與動作的 404 →「找不到這張議題單，可能已被刪除」；衝突 →「這張單剛被別人改過，已重新載入，請再確認一次」（kind `conflict`）；部分成功 →「狀態已改，留言沒有送出」。
- 留言上限 10,000 字；必填留言不可為空白。
- 測試不連真的 GitLab。不動、不提交 `docs/` 下的 `.pptx`／`.docx`／`~$` 檔。這台機器記憶體少、測試慢：測試一次只跑一個指令；`tests.test_gitlab` 只跑 `ApiGitLabTest`。
- 不 push、不 merge。

## Review Focus

1. 同時有兩個 `adf-status::` 的單（網頁上手動加的）→ 任何動作後只剩一個狀態標籤。→ Task 1 `test_act_removes_all_old_status`。
2. 兩人同時處理同一張單 → 後按的人不覆蓋，看到「剛被改過」。→ Task 1 `test_act_conflict_no_write`。
3. 畫面停留太久、別人已把單關掉 → 舊按鈕送出時被拒（`invalid_action`），不寫入。→ Task 1 `test_act_invalid_after_reread`。
4. 狀態改好但留言失敗 → 不重做狀態、保留留言文字。→ Task 1 `test_act_note_fails_partial`、Task 3 UI。
5. 非議題單的 iid（手動輸入或舊連結）→ 不顯示、不寫入。→ Task 1 `test_not_ticket`。

---

### Task 1: tickets 模組：可用動作、執行動作、成員、指派、留言

**Files:**
- Modify: `adf_desktop/tickets.py`
- Modify: `tests/fake_gitlab.py`
- Test: `tests/test_tickets.py`

**Interfaces:**
- Consumes: 既有 `gitlab.api`、`gitlab.GitLabError`、`tickets._status_of`、`ensure_labels`、`_strip_block`、`_person`、`LABEL_MSG`。
- Produces:
  - `ACTIONS: dict[str, dict]`，key 為動作 id：`confirm`、`need_info`、`reject`、`resubmit`、`start`、`wait`、`finish`、`resume`、`accept`、`rework`、`reopen`、`reopen_keep`、`close_anomaly`、`close_open`、`fix_status`。每項 `{"name": 畫面文字, "to": 目標狀態 | None, "state_event": "close"|"reopen"|None, "comment": "required"|"optional"}`。名稱：確認、退回補充、不處理、重新送出、開始處理、等待中、完成，請驗收、繼續處理、驗收結案、退回處理、重新開啟、重新開啟（維持狀態）、確認結案、補上關閉、修正狀態。
  - `NOTE_MAX = 10000`、`CONFLICT_MSG`、`NOT_TICKET_MSG = "這不是 ADF 議題單"`、`INVALID_ACTION_MSG = "這張單目前的狀態不能做這個動作，已重新載入"`。
  - `actions_for(status: str | None, state: str, reason: str | None) -> list[str]`：依設計 13.12.1 的表（`reason` 非 None 代表狀態不明 → 只有 `fix_status`）。已關閉的 `done`／`closed`／`rejected` → `["reopen"]`；開著的 `closed`／`rejected` → `["close_open", "reopen"]`；已關閉的其他狀態 → `["reopen_keep", "close_anomaly"]`。
  - `detail(...)` 回傳新增 `state`、`assignee`（`{id, name, username}` 或 None）、`author`、`updated_at`、`anomaly: bool`、`open_closed: bool`（開著的 closed／rejected）、`actions: [{id, name, comment}]`；沒有 `adf::ticket` → `GitLabError("not_ticket", NOT_TICKET_MSG)`。
  - `columns(...)` 卡片新增 `open_closed: bool`（看板加註「Issue 未關閉」用）。
  - `act(base, token, pid, iid: int, action: str, seen_updated_at: str, comment: str = "", assignee_id: int | None = None, to_status: str | None = None) -> dict`：回 `{ok: True}` 或 `{ok: True, note_error: str}`；錯誤以 `GitLabError` 拋出，kind `conflict`／`invalid_action`／`not_ticket`／`comment_required`／`comment_too_long`／`labels`／GitLab 原 kind。
  - `members(base, token, pid, query: str) -> list[dict]`（`{id, name, username}`，只留 `state == "active"`，最多 20）。
  - `assign(base, token, pid, iid: int, assignee_id: int | None) -> dict`（None ＝ 取消指派，送 `assignee_ids: []`）；`comment(base, token, pid, iid: int, body: str) -> dict`。兩者重讀確認是開著的議題單（否則 `not_ticket` 或 `invalid_action`），不做 `updated_at` 檢查。

- [ ] **Step 1: 擴充假 GitLab**：`PUT /projects/:id/issues/:iid`（JSON body：`add_labels`、`remove_labels` 逗號字串、`state_event`、`assignee_ids`；更新 `updated_at` 為一個遞增的時間；`fake.forbid` 含 `"update"` 時回 403）、`GET /user`（`{id: 1, username: "wang.xm", name: "王小明"}`）、`GET /projects/:id/members/all`（`query` 過濾、含一個 `state: "blocked"` 成員）、`POST notes` 在 `fake.note_fail` 為 True 時回 500。記錄收到的 PUT（`fake.puts`）。PUT 前先讀完 body（同 Task 2 前例）。
- [ ] **Step 2: 寫失敗的測試**（`tests/test_tickets.py` 新類別 `ActionTest`，放在 `if __name__ == "__main__"` 之前）：
  - `test_actions_for_table`：逐列對照設計 13.12.1：`("new","opened",None)` → `["confirm","need_info","reject"]`；`("need-info","opened",None)` → `["resubmit","reject"]`；`("confirmed","opened",None)` → `["start","reject"]`；`("in-progress","opened",None)` → `["wait","finish"]`；`("waiting","opened",None)` → `["resume"]`；`("done","opened",None)` → `["accept","rework"]`；`("done","closed",None)` → `["reopen"]`；`("closed","opened",None)` → `["close_open","reopen"]`；`("in-progress","closed",None)` → `["reopen_keep","close_anomaly"]`；`(None,"opened","沒有 adf-status 標籤")` → `["fix_status"]`。
  - `test_detail_fields_and_not_ticket`：回傳含 `state`、`assignee`、`updated_at`、`actions`；一般議題（沒有 `adf::ticket`）→ `GitLabError(kind="not_ticket")`。
  - `test_act_removes_all_old_status`：單上有 `adf-status::new` 與 `adf-status::waiting`，`fix_status` 到 `in-progress` → PUT 的 `add_labels == "adf-status::in-progress"`、`remove_labels` 含兩個舊值；結果只剩一個狀態標籤。
  - `test_act_reject_closes_and_requires_comment`：`reject` 空白留言 → `comment_required`、沒有 PUT；有留言 → `state_event == "close"`、留言寫入。
  - `test_act_conflict_no_write`：`seen_updated_at` 與目前不同 → `conflict`、`fake.puts` 為空。
  - `test_act_invalid_after_reread`：單已改成 `closed` 後送 `finish` → `invalid_action`、沒有 PUT。
  - `test_act_start_assigns_self`：沒有負責人的 `confirmed` 單 `start` → PUT 含 `assignee_ids == [1]`、留言開頭「開始處理」；已有負責人 → PUT 沒有 `assignee_ids`。
  - `test_confirm_keeps_assignee`：`confirm` 不帶 `assignee_id` → PUT 沒有 `assignee_ids`；帶 7 → `[7]`。
  - `test_fix_status_state`：已關閉的狀態不明單修成 `in-progress` → `state_event == "reopen"`；開著的修成 `rejected` → `"close"`。
  - `test_act_note_fails_partial`：`fake.note_fail = True`、`wait` 帶留言 → 回 `{ok: True, note_error: …}`，標籤已改。
  - `test_act_comment_too_long`：10,001 字 → `comment_too_long`。
  - `test_act_forbidden`：`fake.forbid = {"update"}` → `GitLabError(kind="forbidden")`。
  - `test_members_active_only`、`test_assign_and_unassign`（None → `assignee_ids == []`）、`test_comment_on_closed_rejected`（已關閉的單留言 → `invalid_action`）。
  - `test_columns_open_closed_flag`：開著的 `closed` 卡片 `open_closed` 為 True、`anomaly` 為 False。
- [ ] **Step 3: 跑測試確認失敗**：`.venv/Scripts/python.exe -m unittest tests.test_tickets -v`。
- [ ] **Step 4: 實作**：`act` 的順序固定為：檢查留言（必填、長度）→ `GET` 單 → `not_ticket` → `updated_at` 比對（`conflict`）→ 依重讀的狀態 `actions_for` 檢查（`invalid_action`）→ 有目標狀態時 `ensure_labels([目標])`（有 `forbidden` → `GitLabError("labels", LABEL_MSG)`）→ 一次 PUT（`state_event` 只在 Issue 目前狀態需要改變時才送；`to_status` 只用於 `fix_status`，須在 8 個狀態內，否則 `invalid_action`）→ 有留言時 POST note（失敗回 `note_error`，unauthorized 仍往上拋）。`start` 自動留言「開始處理」，使用者有補充時接在後面換行。
- [ ] **Step 5: 跑測試確認通過**：同 Step 3 → OK。
- [ ] **Step 6: Commit**：`議題單：依狀態的可用動作、執行動作（衝突檢查）、成員、指派、留言`

### Task 2: App 介面（`ticket_act` 等）

**Files:**
- Modify: `adf_desktop/app.py`
- Test: `tests/test_tickets.py`（`ApiTicketTest` 加測試）

**Interfaces:**
- Consumes: Task 1 全部。
- Produces（全部經 `_ticket`，回 dict，錯誤 `{error, kind}`）：
  - `ticket_act(path, iid, action, seen_updated_at, comment="", assignee_id=None, to_status=None) -> {ok, note_error?} | {error, kind}`
  - `ticket_members(path, query="") -> {members: [...]} | {error, kind}`
  - `ticket_assign(path, iid, assignee_id) -> {ok} | {error, kind}`
  - `ticket_comment(path, iid, body) -> {ok} | {error, kind}`
  - `ticket_detail` 已有；404 文字對 `ticket_act`／`ticket_assign`／`ticket_comment` 一樣改為「找不到這張議題單，可能已被刪除」。

- [ ] **Step 1: 寫失敗的測試**：`test_act_via_api`（`new` → `confirm` 成功，看板重讀後在 `confirmed` 欄）；`test_act_bad_args`（`iid` 不是數字、`action` 不在 `ACTIONS`、`comment` 不是字串 → `{kind: "invalid"}`，不呼叫 GitLab）；`test_act_conflict_message`（kind `conflict`、文字等於 `CONFLICT_MSG`）；`test_act_404_message`；`test_act_401_marks_invalid`；`test_members_and_assign_via_api`；`test_token_not_in_results`（讓假 GitLab 的錯誤訊息含 token → 回傳中沒有 token）。
- [ ] **Step 2: 跑測試確認失敗**：`.venv/Scripts/python.exe -m unittest tests.test_tickets -v`。
- [ ] **Step 3: 實作**：參數在 `_ticket` 之前驗證型別；`conflict`、`invalid_action`、`not_ticket`、`comment_required`、`comment_too_long` 以 tickets 的訊息原樣傳出（`_ticket` 既有的 `e.kind` 分支已可處理，只需確認）。
- [ ] **Step 4: 跑測試確認通過**：`tests.test_tickets` → OK；`.venv/Scripts/python.exe -m unittest tests.test_gitlab.ApiGitLabTest` → OK。
- [ ] **Step 5: Commit**：`App：議題單處理 API（動作、成員、指派、留言）`

### Task 3: 詳細視窗的處理按鈕、自測、文件

**Files:**
- Modify: `adf_desktop/ui/app.js`、`adf_desktop/ui/style.css`（必要時 `index.html`）
- Modify: `adf_desktop/selftest.py`
- Modify: `README.md`、`docs/design.md`（13.12 加「實作狀態」小節）

**Interfaces:**
- Consumes: Task 2 的 `ticket_*`、`ticket_detail` 的新欄位（`state`、`assignee`、`author`、`updated_at`、`anomaly`、`open_closed`、`actions`）、看板卡片 `open_closed`。

- [ ] **Step 1: 詳細視窗**：頂部顯示狀態、GitLab 開／關、負責人（無則「未指派」）、提出人；`anomaly` 標「異常關閉」、`open_closed` 標「Issue 未關閉」。下方動作列依 `actions` 產生按鈕；角色排序：`pm`／`sa` 把 `confirm`、`need_info`、`reject`、`resubmit`、`accept` 放前面，`dev` 把 `start`、`wait`、`finish`、`resume` 放前面，其他照 `actions` 順序。右側「指派…」「留言…」（Issue 關閉時隱藏）。
- [ ] **Step 2: 留言框**：按下動作按鈕在詳細視窗內展開留言框，標示「必填」或「選填」，`fix_status` 另有 8 個狀態的選單，`confirm` 另有負責人選擇（可留空），必填且空白時「送出」停用，`maxlength=10000`。送出中所有按鈕停用（防連按）。送出帶 `updated_at`。結果：成功 → 收起、重讀詳細與看板；`note_error` → 顯示「狀態已改，留言沒有送出」並保留文字、改為只送留言；`conflict`／`invalid_action` → 顯示訊息並重讀詳細；其他錯誤顯示 `error`、保留文字。
- [ ] **Step 3: 指派**：可搜尋的成員清單（`ticket_members`，輸入停 300ms 再查），選一位或「取消指派」→ `ticket_assign`。
- [ ] **Step 4: 看板**：卡片 `open_closed` 時加註「Issue 未關閉」。
- [ ] **Step 5: 自測**：在 `steps.tickets` 後加 `steps.ticket_actions`：開一張「待確認」→ 退回補充（必填留言空白時送出停用 → 填寫送出）→ 重新送出 → 確認 → 開始處理 → 完成 → 驗收結案，每步確認看板欄位跟著移動；另一張單先讓假 GitLab 改掉 `updated_at` 再送出 → 看到衝突訊息；含 `<img src=x onerror=…>` 的留言送出後不執行；沒有 dialogs、沒有 console error；1360／1040 寬沒有整頁橫向捲動。
- [ ] **Step 6: 驗證**：`node --check adf_desktop/ui/app.js`；`tests.test_tickets`；`tests.test_gitlab.ApiGitLabTest`；執行 gitlab 自測（README 的方式）回報 `steps.tickets`、`steps.ticket_actions`、`console_errors`。一次只跑一個；結束時確認自己啟動的 python／自測行程都已結束。
- [ ] **Step 7: 文件**：README 的議題單段落加「在 App 處理議題單」（按鈕表的簡表、衝突與部分成功的說明）；design 13.12 加「實作狀態」：已實作項目、測試數、沒有驗證的項目（內網 GitLab 的 Reporter 權限：改標籤、指派、關閉／重開別人的 Issue、`members/all`）。
- [ ] **Step 8: Commit**：分「議題單詳細視窗的處理按鈕與自測」「文件」兩個提交。
