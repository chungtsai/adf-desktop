# ADF Desktop — 設計與可行性分析

> 狀態：DRAFT（MVP 實作中，程式在 `adf_desktop/`，見第 11 節）
> 對象框架：ADF v5.8.0（`chungtsai/adf-framework`，35 支 Skill）
> 日期：2026-12-08

## 1. 目標

以 Python 啟動一個桌面程式，內含一個有形象（機器人頭像）的 ADF 助手：

1. 管理多個使用 ADF 的專案，選擇專案後可**安裝／更新 ADF**、安裝起始規範。
2. 選擇專案後與機器人對話，對話範圍**限定在該專案的 ADF 行為**（Module 進度、下一步、規格、Review Gate 等）。
3. 每個專案有一份**規則表**，可客製化該專案的需求與機器人行為。
4. 常用操作做成**按鈕／表單工具**，減少使用者直接對 Agent 下提示詞。

非目標：不取代 ADF Skill 本身、不代替 Human 核准（`APPROVED` 永遠由人按下）、不做雲端多人協作伺服器。

## 2. 可行性結論

| 需求 | 可行性 | 依據 |
|---|---|---|
| Python 桌面程式 | ✅ 高 | 環境有 Python 3.11、Node 22；Windows 11 內建 WebView2 |
| 機器人圖像與對話介面 | ✅ 高 | 以 HTML/CSS/SVG 畫頭像與聊天泡泡，比原生元件容易做出好看的畫面 |
| 安裝／更新 ADF | ✅ 高 | 直接呼叫官方 `install.ps1`／`update.ps1`（已支援 `-Project`、`-Version`、`-Yes`，且失敗會自動還原） |
| 查看進度（不經 AI） | ✅ 高 | `report.mjs <project> --json`、`module-check.mjs <module> --gate --json` 已提供機器可讀輸出 |
| AI 對話並實際執行 ADF Skill | ✅ 可行，需 PoC | ADF Skill 是 Claude Code 專案 Skill；用 **Claude Agent SDK（Python）** 以專案目錄為 `cwd` 載入 `.claude/skills/`，即可讓機器人使用同一套 Skill |
| 限定對話範圍 | ⚠️ 中 | 以系統提示詞 + 工具白名單 + 權限回呼限制；無法 100% 阻止閒聊，但可阻止越權操作 |
| Evidence-Guided Q&A 變按鈕 | ⚠️ 中，需 PoC | ADF 問答固定提供 2～3 個選項，適合轉成按鈕；需確認 SDK 能攔截 `AskUserQuestion` 或改用自訂 MCP 工具回傳選項 |
| 專案規則表 | ✅ 高 | 存成專案內 YAML，於每次對話注入系統提示詞 |

**總結：可行。** 最大的技術風險只有「Agent SDK 的互動攔截細節」與「認證／費用」，建議先做 2～3 天的 PoC（第 9 節）。

## 3. 技術選型

### 3.1 介面框架（推薦：pywebview）

| 方案 | 優點 | 缺點 | 結論 |
|---|---|---|---|
| **pywebview + 本機 HTML/JS** | 介面用網頁技術，頭像動畫、Markdown 渲染、程式碼高亮都容易；可沿用 ADF 操作台與 `report.mjs` 畫面的風格；打包小 | 需要 JS↔Python 橋接 | **採用** |
| PySide6（Qt Widgets） | 原生、成熟 | 聊天泡泡、Markdown 要自己刻；授權 LGPL | 備案 |
| CustomTkinter | 最輕 | 富文本與動畫能力弱 | 不採用 |
| Flet | Python 寫 UI | 社群較小，打包較重 | 不採用 |

打包：PyInstaller 產出單一 `.exe`；Node.js 與 Claude Code CLI 列為前置需求（啟動時檢查）。

### 3.2 AI 引擎（推薦：Claude Agent SDK）

| 方案 | 說明 | 結論 |
|---|---|---|
| **Claude Agent SDK（`claude-agent-sdk`）** | 以專案為 `cwd`、`setting_sources=["project"]` 載入專案的 ADF Skill 與 `CLAUDE.md`；Python 內直接寫權限回呼（`can_use_tool`）、內嵌 MCP 工具（如 `ask_user`）、附加系統提示詞、續接 session | **採用**：機器人做的事與使用者在 Claude Code 裡做的一致，Skill 不用重寫 |
| `claude -p` 子行程（`--output-format stream-json`） | 與 SDK 同一個引擎（SDK 底層就是驅動 Claude Code CLI）；要自己解析 JSON 事件，權限確認需另外跑一支 MCP server 搭配 `--permission-prompt-tool` | **備案**：PoC 發現 SDK 有問題時改用，畫面與工具層不用改 |
| Anthropic Messages API + 自訂工具 | 完全自控 | 要自己重做讀檔、執行 Skill 的流程，等於重寫 Agent；且只能用 API 金鑰計費 | 不採用 |
| 只做 MCP server，在 Claude Desktop／Claude Code 對話 | 不用做對話引擎 | 沒有自己的對話畫面、機器人頭像、Q&A 按鈕與權限卡片；MCP 只是「提供工具」的協定，不是對話引擎 | **作為附加出口**（見 3.3） |

> ADF 同時支援 Codex（`.agents/skills/`）。第一版只做 Claude Code；Agent 介面抽象成 `AgentBackend`，之後可加 Codex 實作。

### 3.3 MCP 的定位：同一套工具，兩個出口

決定性工具（安裝、更新、規範、進度、Module 檢查、規則表讀取）寫成一個 Python 核心函式庫 `adf_desktop.core`，提供兩個出口：

1. **桌面 App 的按鈕**（主要）。
2. **`adf-desktop-mcp`**（選做）：同一批函式包成 MCP server。習慣在 Claude Desktop 或 Claude Code 對話的人，也能呼叫「列出專案」「Module 進度」「讀規則表」；寫入類工具（安裝、更新）在 MCP 出口預設不開放。

App 內的 Agent 也透過 SDK 內嵌 MCP 使用同一批唯讀工具，例如機器人回答前先呼叫 `project_status` 取得進度數字，不必自己讀檔推算。

### 3.4 計費與認證

依 Anthropic 目前公告（2026-06 起，Agent SDK 計費變更暫緩）：

| 認證方式 | 費用 | 適用 |
|---|---|---|
| **使用者自己以 `claude` 登入 Claude 訂閱（Pro／Max／Team）** | **不需額外 API 費用**；Agent SDK 與 `claude -p` 都算在訂閱的用量額度內 | 個人或團隊內部使用（建議預設） |
| `ANTHROPIC_API_KEY` | 依 token 計費；Max／Ultra／Team 方案附的每月 API 額度可抵扣（需是連結的 Console 組織金鑰） | 自動化、CI、額度不夠時 |

限制與設計約束：
- App **不收集、不儲存、不轉手**任何 Claude 帳號憑證；登入一律由使用者在 Claude Code 自己的流程完成（`claude` → `/login`），App 只檢查是否已登入。
- 每位使用者用自己的帳號或金鑰；App 不代付、不共用一組金鑰給多人。
- 環境變數有 `ANTHROPIC_API_KEY` 時會**優先使用金鑰計費**；設定頁顯示目前實際使用哪一種，並提供「強制使用訂閱登入」選項（啟動 Agent 時移除該變數）。
- 若日後要對外發布給公司以外的人使用，需重新確認 Anthropic 對第三方產品使用訂閱登入的規定。
- 訂閱有用量上限：進度、檢查、安裝等走決定性工具不耗用額度；對話畫面顯示每段對話的用量。

### 3.5 Agent 切換（Claude Code／agy／其他）

Agent 層抽象成 `AgentBackend`，事件格式固定（文字、工具呼叫、權限請求、提問、結果），GUI 不需要知道背後是哪個 agent。兩種實作：

| 後端 | 接法 | 可接的 agent |
|---|---|---|
| `ClaudeSdkBackend` | Claude Agent SDK（Python，同一行程內回呼） | Claude Code |
| `AcpBackend` | [Agent Client Protocol](https://agentclientprotocol.com)（JSON-RPC over stdio） | `agy acp`（Antigravity CLI，已實測）、Gemini CLI、Claude Code／Codex 的 ACP adapter |

ACP 是開放協定，新增 agent 通常只要設定啟動指令，所以**長期以 ACP 為主要出口**，Claude SDK 保留給需要細緻權限控制（逐一攔截寫檔）的情況。

切換 agent 時要注意的差異（2026-12-08 以 agy 1.5.26 實測）：

| 項目 | Claude Code（SDK） | agy（ACP） | 對 App 的影響 |
|---|---|---|---|
| Skill 位置 | `.claude/skills/` | `.agents/skills/` | ADF 兩個位置都支援（`install.ps1 -Agent codex` 安裝到 `.agents/skills`，兩處內容一致即可並存）。App 偵測專案缺哪一處時提示安裝 |
| 執行指令的確認 | `can_use_tool` 回呼 | `session/request_permission`（`allow_once`／`reject_once`） | 都能做成權限卡片 ✅ |
| 寫檔的確認 | `can_use_tool` 可逐檔攔截 | **工作區內編輯檔案不會詢問**；`ask: ["write_file(*)"]` 規則與客戶端 `fs/write_text_file` 都無效 | 見下方對策 |
| 唯讀模式 | `permission_mode="plan"` | `session/set_mode` → `plan` ✅（實測不會寫檔） | 討論預設用 `plan` |
| 提問 | `AskUserQuestion`（回呼可帶答案） | `ask_question` 工具：`rawInput.questions[].options` 是結構化資料，但回合會結束，答案要當下一則訊息送出 | 兩者都能做成按鈕；ACP 要把按鈕選擇轉成下一個 prompt |
| 模型 | Claude | Gemini、Claude、GPT（`session/set_model`） | 設定頁可選模型 |
| 計費 | Claude 訂閱 | Google 帳號的 agy 額度（Gemini 與 Claude／GPT 分開計） | Claude 額度用完時可切到 agy 繼續 |
| 獨立設定 | — | `agy acp --app-data-dir <名稱>` 使用獨立的 settings.json，登入沿用使用者的 Google 帳號 | App 用自己的權限規則，不改使用者的 agy 設定 |

**agy 寫檔不詢問的對策**（MVP 必做）：
1. 對話預設 `plan` 模式（唯讀）。使用者按「允許 AI 修改檔案」後才切到 `default`，畫面上一直顯示目前模式。
2. 切到可寫入前先記錄 git 狀態；每回合結束後列出這回合改了哪些檔案與 diff，提供「保留」或「還原」。專案不是 git repo 時，只允許 `plan` 模式。
3. 指令類一律經 `session/request_permission`，套用 App 的禁止清單（`git push`、刪除 `.adf/` 等）。

## 4. 系統架構

```
┌──────────────────────── ADF Desktop（pywebview 視窗）────────────────────────┐
│  前端 ui/（HTML/CSS/JS）                                                      │
│  ┌ 專案清單 ┐ ┌──────── 對話區 ────────┐ ┌──── 工具面板 ────┐               │
│  │ ● proj-A │ │ 🤖 頭像（狀態動畫）    │ │ 安裝／更新 ADF   │               │
│  │ ○ proj-B │ │ 聊天泡泡、Q&A 按鈕     │ │ 起始規範勾選     │               │
│  │ ＋ 新增   │ │ 輸入框 + 快捷指令      │ │ Module 進度      │               │
│  └──────────┘ └────────────────────────┘ │ 規則表編輯       │               │
│                                            └──────────────────┘               │
└───────────────────────────────▲──────────────────────────────────────────────┘
                                │ js_api（pywebview 橋接，事件串流）
┌───────────────────────────────┴──────────────────────────────────────────────┐
│  後端 adf_desktop/（Python）                                                   │
│  ProjectRegistry   專案登錄（SQLite）                                         │
│  AdfTools          決定性工具：install/update/standards/report/module-check   │
│  RuleBook          專案規則表讀寫、轉成系統提示詞                             │
│  AgentService      Claude Agent SDK：session、串流、權限回呼、Q&A 攔截        │
│  JobRunner         子行程執行、即時輸出、取消、逾時；每專案一次一個寫入工作   │
└──────────┬───────────────────────────┬──────────────────────────┬────────────┘
           │ subprocess                 │ SDK                      │ 檔案
   powershell install/update.ps1   Claude Code（cwd=專案）     <專案>/.adf-desktop/
   node report.mjs / module-check     ↳ .claude/skills/adf-*     %APPDATA%/adf-desktop/
```

兩條路徑分開是本設計的核心：

- **決定性工具（不經 AI）**：安裝、更新、規範安裝、進度數字、Module 檢查。結果可預期、不花 token、不會「理解錯」。
- **AI 對話**：解讀進度、討論需求、執行 ADF Skill（分析、規格、設計、開發）。AI 需要寫檔或執行指令時，必須經過 GUI 的確認。

## 5. 功能設計

### 5.1 專案管理

- 新增專案：選資料夾 → 自動偵測狀態：

| 偵測結果 | 判斷依據 | 可用動作 |
|---|---|---|
| 未安裝 | 沒有 `.adf/`、`modules/`、`standards/` | 安裝 ADF |
| 已安裝 | 有 `.adf/migration.json` 與 `.claude/skills/adf-project-install` | 更新、規範、對話 |
| 舊版痕跡 | 有 `.adf`／`modules` 但沒有 `migration.json` | 只顯示 SOP 連結，不提供一鍵動作 |

- 顯示：目前版本（`skills-lock.json` 的 `ref`）、最新版本（`git ls-remote --tags` 取 tag）、Module 數、阻擋中的 Module 數。
- 專案登錄存在 `%APPDATA%/adf-desktop/app.db`（只存路徑與顯示名稱，不複製專案內容）。

### 5.2 安裝與更新（工具面板）

流程（以更新為例）：

1. 使用者選版本（下拉：正式版在前，`-beta`／`-rc` 需勾「顯示測試版」）。
2. App 先跑一次唯讀檢查：`node <skills>/adf-project-install/scripts/project.mjs VERIFY <project>`。
3. 顯示確認對話框：目前版本 → 目標版本、會改的範圍（「只更新 Skill 與 skills-lock.json」）、該版 release notes 連結。
4. 使用者按「確定」後才以 `-Yes` 執行：
   `powershell -NoProfile -ExecutionPolicy Bypass -File <快取的 update.ps1> -Project <dir> -Version vX.Y.Z -Yes`
5. 即時顯示輸出；結束碼非 0 時標示「已自動還原」並保留完整記錄。

腳本來源：下載**對應 tag** 的 `scripts/install.ps1`／`update.ps1` 到 `%APPDATA%/adf-desktop/cache/<tag>/`（不用 `irm | iex` 直接執行、不從 `main` 取），也可在設定指定本機 `adf-framework` 目錄（開發者模式）。

起始規範：讀 `standard-packs.json` 產生勾選清單（建議項目預設勾選、選填項目預設不勾），先以 `standards.ps1 -Select ... -List`／`project.mjs STANDARDS --dry-run` 預覽，確認後才寫入。

### 5.3 進度面板（不經 AI）

- 「重新整理」執行 `report.mjs <project> --json`，顯示每個 Module 的 Stage、百分比、Blocker、`G-01～G-13`。
- 點 Module → `module-check.mjs modules/<id> --gate --json` 顯示發現清單。
- 「開啟報表網頁」按鈕：由使用者按下才執行 `report.mjs <project>`（符合 `adf-report` 只能由使用者觸發的規定）。
- 每個 Module 卡片有「問機器人」按鈕，會帶入該 Module 的 JSON 摘要開始對話。

### 5.4 對話機器人

**機器人形象**：原創的扁平風格機器人（圓角方頭、單根天線、兩個圓眼、胸前 ADF 字樣），SVG 製作，五種狀態：

| 狀態 | 表情／動畫 | 觸發 |
|---|---|---|
| idle | 眨眼 | 等待輸入 |
| thinking | 天線燈閃爍、眼睛轉動 | AI 產生回覆中 |
| working | 齒輪轉動 | 正在執行工具或指令 |
| asking | 頭上問號、身體前傾 | 等待使用者確認或回答 Q&A |
| error | 眼睛變 ×、紅燈 | 工具失敗或連線錯誤 |

**對話與 session**：
- 每個專案可有多段對話；session ID 與摘要存在 SQLite，可續接（SDK `resume`）。
- 切換專案 = 切換 `cwd` 與規則表；不同專案的對話不共用上下文。

**範圍限定**（三層）：
1. 系統提示詞（附加在 Claude Code 預設提示詞之後）：只處理此專案的 ADF 工作；非 ADF 問題簡短回絕並引導到相關 Skill。
2. 工具白名單：預設只允許讀檔（Read/Glob/Grep）、`Skill`、以及白名單內的 `node .../adf-project-install/scripts/*.mjs`；`Write`/`Edit`/其他 Bash 一律走權限回呼。
3. 權限回呼（`can_use_tool`）：在 GUI 顯示「機器人想要做什麼」卡片（檔案路徑、指令、diff 預覽），使用者按允許才執行。禁止清單直接拒絕：`git push`、刪除 `.adf/`、修改 `skills-lock.json`、把 Review 狀態改成 `APPROVED`。

**Evidence-Guided Q&A 轉按鈕**：ADF 問答固定是「Evidence + 2～3 個候選 + 推薦 + 自訂 + `REVIEW_REQUIRED`」。在 GUI 中：
- 顯示 Evidence 摺疊區、候選答案按鈕（推薦項標星）、「自訂回答」輸入框、「保留 REVIEW_REQUIRED」按鈕。
- `HIGH` risk 一次只顯示一題；`LOW` risk 可顯示「全部接受建議」。
- 「是否確認此階段完成？」用明確的「我確認核准」按鈕，不允許 Enter 送出，避免誤核准。

### 5.5 快捷工具（減少直接下提示詞）

工具列把常見意圖做成按鈕或表單，按下後由 App 組好提示詞送給機器人（使用者仍可在送出前修改）：

| 按鈕 | 送出內容（範例） | 對應 Skill |
|---|---|---|
| 下一步是什麼？ | `請用 adf-ask 判斷 <module> 的下一步` | adf-ask |
| 新功能 | 表單：Module ID、需求描述、附件 → 啟動 NEW | adf-develop |
| 修改既有功能 | 表單：Module、Intent（FEATURE/BUGFIX/…）、說明 | adf-develop / CHANGE |
| Legacy 移轉 | 表單：Legacy 位置、Target 位置 | adf-migrate |
| 新增專案規範 | 表單：ID 前綴（DEV/MIG）、規範內容 | adf-standard-authoring |
| 規範影響分析 | 選規範 ID | standards-impact.mjs（直接執行） |
| 結案預檢 | 選 Module | module-check --gate（直接執行） |
| 產生驗收清單 | 選 Module | adf-acceptance-checklist |

提示詞範本放在 `adf_desktop/prompts/*.yaml`，可對照官方操作台的 `prompts`／`pbTypes` 同步；版本升級時一起檢查。

### 5.6 專案規則表

**用途區分**（避免與 ADF 規範混淆）：

| | ADF `standards/`（DEV-*／MIG-*） | ADF Desktop 規則表 |
|---|---|---|
| 對象 | 產出的程式與文件 | 機器人在此專案的行為與偏好 |
| 誰執行 | ADF Skill、`module-check` | ADF Desktop 注入系統提示詞、工具面板預設值 |
| 核准 | Human Gate、`APPROVED` | 專案成員自行編輯 |
| 例 | 「日期區間查詢必須……」 | 「預設 Work Type 用 CHANGE」「回答附上檔案路徑」「禁止修改 legacy/ 目錄」 |

規則表若內容其實是產出規範，GUI 提供「轉成 ADF 規範」按鈕，改由 `adf-standard-authoring` 建立 `DRAFT` 規範。規則表**不能覆蓋** ADF 不變條件（Human Gate、只能人核准等）；衝突時以 ADF 為準並在畫面提示。

**存放**：`<專案>/.adf-desktop/rules.yaml`（可提交到 git，團隊共用；不放在 `.adf/`，避免與 ADF 工具管理的目錄混在一起）。

```yaml
version: 1
project:
  name: 訂單系統
  description: Java 8 + Oracle，Struts 移轉到 Spring Boot
agent:
  language: zh-TW
  default_work_type: CHANGE
  auto_allow:            # 不用每次確認的操作
    - read
    - module-check
  deny_paths:            # 機器人不可寫入
    - legacy/**
    - db/prod/**
rules:                   # 表格形式編輯，逐條注入提示詞
  - id: R-001
    category: 回答方式
    text: 回答時附上依據的檔案路徑與行號
    enabled: true
  - id: R-002
    category: 範圍
    text: 本專案不處理前端，前端問題請提醒找前端組
    enabled: true
quick_actions:           # 專案自訂快捷按鈕
  - label: 查訂單模組進度
    prompt: 請用 adf-ask 看 modules/order 的 blockers
```

GUI 以表格編輯 `rules`（新增、停用、排序、分類），其他欄位用表單；儲存前驗證 YAML schema。提供範本：「新專案」「Legacy 移轉」「既有系統導入」。

## 6. 資料與檔案

| 位置 | 內容 | 提交 git |
|---|---|---|
| `%APPDATA%/adf-desktop/app.db` | 專案登錄、對話 session 索引、設定 | — |
| `%APPDATA%/adf-desktop/cache/<tag>/` | 下載的官方腳本 | — |
| `%APPDATA%/adf-desktop/logs/` | 工具執行記錄 | — |
| `<專案>/.adf-desktop/rules.yaml` | 專案規則表 | 是 |

API 金鑰不存在 App：沿用 Claude Code 自己的登入（`claude` 登入或 `ANTHROPIC_API_KEY` 環境變數）。

## 7. 程式結構（預計）

```
adf-desktop/
  pyproject.toml
  adf_desktop/
    __main__.py            # python -m adf_desktop
    app.py                 # pywebview 視窗、js_api
    registry.py            # 專案登錄（SQLite）
    detect.py              # 專案狀態偵測
    tools/
      runner.py            # 子行程、串流輸出、取消
      install.py           # install/update/standards
      report.py            # report.mjs / module-check.mjs --json
      versions.py          # git ls-remote 取 tag
    agent/
      backend.py           # AgentBackend 介面
      claude_sdk.py        # Claude Agent SDK 實作
      permissions.py       # can_use_tool、禁止清單
      qa.py                # Evidence-Guided Q&A 解析
    rules/
      schema.py            # rules.yaml 驗證
      prompt.py            # 規則 → 系統提示詞
    prompts/*.yaml         # 快捷工具提示詞範本
  ui/
    index.html  app.js  style.css
    robot.svg              # 頭像與狀態動畫
  tests/
  docs/design.md
```

## 8. 風險與對策

| 風險 | 影響 | 對策 |
|---|---|---|
| SDK 無法攔截 `AskUserQuestion` | Q&A 無法變按鈕 | 改提供自訂 MCP 工具 `ask_user(options)` 並在系統提示詞要求使用；再不行就解析文字中的選項 |
| AI 自行越權寫檔／核准 | 破壞 Human Gate | 寫入一律走權限回呼；禁止清單；核准按鈕只在 GUI |
| 費用／速率限制 | 使用成本 | 進度、檢查、安裝都走決定性工具不經 AI；顯示每段對話用量 |
| 使用者未安裝 Node／Claude Code | 無法運作 | 啟動時檢查並給安裝指引；工具面板在沒有 Claude Code 時仍可用 |
| ADF 升版改變腳本參數或 JSON 格式 | 工具失效 | 以 `resources.json.version` 判斷相容範圍；`report` JSON 只讀需要的欄位並容錯；每次 ADF 升版跑一次整合測試 |
| PowerShell 執行原則 | 腳本被擋 | 以 `-ExecutionPolicy Bypass -File` 只執行 App 快取且已比對 hash 的腳本 |
| 同一專案同時兩個寫入工作 | 檔案衝突 | `JobRunner` 每專案一把鎖；更新進行中停用對話寫入 |
| 頭像與「ADF」既有品牌 | 授權 | 頭像自行設計；不使用第三方角色 |

## 9. 階段規劃

**PoC（2～3 天）**——只驗證風險最高的三件事：
1. pywebview 視窗 + Python 串流訊息到前端。
2. Agent SDK 以某個已安裝 ADF 的專案為 `cwd`，能觸發 `adf-ask` 並串流回覆。
3. 權限回呼能在 GUI 顯示並允許／拒絕；確認 `AskUserQuestion` 攔截可行與否。

**PoC 結果（2026-12-08，程式在 `poc/`）**

| 項目 | 結果 | 說明 |
|---|---|---|
| 1. pywebview 視窗、Python→前端串流 | ✅ 通過 | WebView2 正常；`evaluate_js` 推送事件、JS 呼叫 `js_api`。注意：`js_api` 物件的公開屬性會被遞迴展開給 JS，`window`、執行緒等內部物件必須用 `_` 開頭 |
| 頭像狀態、權限卡片、Q&A 按鈕 | ✅ 通過（模擬 Agent） | 自動化測試跑完「Skill → 自動允許 ADF 工具 → Q&A 選項 → 寫檔權限卡片 → 完成」整輪，事件順序與畫面正確 |
| 進度面板（不經 AI） | ✅ 通過 | `report.mjs --json` 取得 verdict、目前 Stage、建議 Skill |
| 2. SDK 以專案為 cwd 載入 ADF Skill | ✅ 部分通過 | SDK 0.2.190 內附 Claude Code 2.1.337；`apiKeySource=none`（走訂閱登入）、35 支 `adf-*` Skill 全部載入 |
| 2. 實際觸發 adf-ask 回覆 | ⏳ 未完成 | 測試帳號的每週用量已達上限（所有模型都一樣），額度重置後再測 |
| 3. 權限回呼／AskUserQuestion 攔截 | ⏳ 未完成 | 程式已寫好（`agent_service.py` 的 `gate()`），等額度重置後以 `agent_probe.py perm`／`question` 驗證 |
| 4. agy（ACP）觸發 adf-ask | ✅ 通過 | `poc/acp_probe.py`，模型 claude-sonnet-5-5-low：35 支 Skill 自 `.agents/skills` 載入，執行 `module-check.mjs --gate --json` 並正確回答「下一步 adf-business-rule」，約 77 秒 |
| 4. agy 指令權限 | ✅ 通過 | 每個指令都送出 `session/request_permission`，拒絕後指令不執行 |
| 4. agy 寫檔權限 | ❌ 不可攔截 | 編輯工具直接寫入；`plan` 模式可阻止。對策見 3.5 |
| 4. agy 提問 | ✅ 可行 | `ask_question` 的 `rawInput` 有結構化題目與選項，可做成按鈕 |

PoC 期間的發現：
- 用量達上限時，SDK 不會丟出例外，而是回一則一般文字訊息，`ResultMessage.subtype` 仍是 `success`。App 要檢查 `AssistantMessage.error` 才能顯示正確的錯誤狀態並停止重試。
- `allowed_tools` 中整個允許的工具（如 `Read`）不會經過 `can_use_tool`；要全面攔截須改用 `PreToolUse` hook 或縮小允許範圍。
- 真實專案（PFTZ_a_AP2，ADF 5.9.0，22 個 Module）的 `modules/`、`standards/` 放在子目錄 `adf/`，Skill 與 `.adf/` 在專案根目錄。工具要分開記錄「Skill 目錄」與「Module 根目錄」：PoC 自動偵測 `.` 或 `adf/`，MVP 應在專案設定中可手動指定。
- ADF 版本會比 App 開發時看到的新（框架 repo 為 5.8.0，專案已是 5.9.0）：App 讀 JSON 必須容錯，並以專案自己安裝的工具為準。
- MVP 需補：Markdown 渲染（目前顯示原始 `**`）、用量／額度狀態顯示。

**MVP（約 2 週）**：專案登錄與偵測、安裝／更新／規範（決定性工具）、進度面板、對話（含權限卡片）、規則表編輯、機器人頭像五種狀態。

**第二階段**：Q&A 按鈕化、快捷表單、對話續接與搜尋、PyInstaller 打包、ADF 版本相容性檢查。

**第三階段（選做）**：更多 ACP agent（Gemini CLI、Codex adapter）、多專案總覽儀表板、通知（Module 被阻擋、有新版 ADF）。

## 10. 待決事項

1. ~~AI 認證方式~~：預設使用者自己的 Claude 訂閱登入（不需額外 API 費用），API 金鑰為選項（見 3.4）。
2. 是否需要支援 Codex（`.agents/skills/`）？
3. 規則表是否要提交到 git 供團隊共用（本設計預設要）？
4. 腳本來源：一律從 GitHub tag 下載，或公司內網需指定鏡像／本機 `adf-framework`？

## 11. 實作狀態（2026-12-09，`adf_desktop/`）

目標使用者調整為**不熟悉 ADF 的 SA、PM 等非工程角色**，多方參與同一專案。本輪實作：

| 項目 | 實作 | 驗證 |
|---|---|---|
| Git | Clone（網址＋存放位置，`GIT_TERMINAL_PROMPT=0` 不卡帳密）、狀態、最近提交、fetch、`pull --ff-only`；不提供 push | 單元測試（clone sample 副本） |
| 進度 | `report.mjs --json --no-git` 摘要；完整報表以 `--out --no-open` 匯出離線單檔（不建立快照，測試確認 sample `git status` 不變） | 單元測試、畫面自動化 |
| 待確認與回應 | Gate HUMAN／BLOCKED、ERROR／WARN、Blocker、未回答問題；回應以名字＋角色寫入 `<專案>/.adf-desktop/responses.jsonl`（只新增），可接著請 AI 依回應建議處理方式。不是 ADF 核准 | 單元測試 |
| 詞彙 | 執行期讀專案 `adf-tech/assets/site/index.html` 的 `terms`（不另抄）；對話與面板中的術語加虛線提示；同一份詞彙注入 AI 情境 | 單元測試、畫面 |
| 角色與說法 | 情境說明依角色調整；要求「術語（白話）」、「📘 對應的 ADF 說法」、說明下一步由誰做 | Claude、agy 實測 |
| AI 切換 | Claude SDK、ACP（Codex adapter、agy、Gemini、Grok，可在 `~/.adf-desktop/agents.json` 覆寫指令或新增）、模擬 | 假 ACP agent 單元測試；Claude（haiku）25 秒、agy 57 秒實測 |
| 權限 | 預設唯讀：Claude 寫入工具直接拒絕、ACP 切 plan 並拒絕編輯；唯讀指令（ls、cat、git log、ADF scripts）自動允許；`git push`、`rm -r`、改 `.adf/`、`skills-lock.json`、`report.mjs` 非 `--json` 拒絕 | 單元測試 |

實測發現：
- agy 會把過長的工具輸出存檔再用 `node -e` 解析；被拒絕後整回合沒有文字。對策：情境說明要求用讀檔工具、不寫臨時腳本；回合沒有文字時畫面提示。
- Gemini CLI 個人帳號已停止支援（`session/new` 回錯誤，要求改用 Antigravity），錯誤訊息直接顯示給使用者。
- 第一次啟動 WebKit 可能超過 pywebview 預設的 20 秒等待。
- 尚未做：安裝／更新 ADF 按鈕、規則表、對話續接、打包。

**登入引導（2026-12-09 追加，`auth.py`）**：啟動、切換 AI、送出前（快取狀態）與執行中（`AuthRequired`／Claude 的 auth 錯誤）四個時機偵測未登入，畫面提供四個方案（終端機登入＋自動重新檢查與重送、改用已登入的 AI、先用不經 AI 的功能、複製求助訊息給 IT）。檢查不耗額度；登入由使用者在自己的終端機完成，App 不經手帳密。實測：agy 登出時 `agy usage` 結束碼 1；Gemini 個人帳號回「不再支援」歸類為「無法使用」。ACP agent 結束時部分 CLI 的子程序會繼續握著輸出管道，`close()` 每一步都要有時限並直接關閉管道。
