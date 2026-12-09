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

## 12. 第二輪基礎功能設計（2026-12-09，DRAFT）

六項功能：ADF 版本檢查與更新、個人對話策略、從對話擷取補充詞、進度的最後異動（git）、Module 卡片的節點查詢、對話連結開啟與 md 預覽／編輯。原則沿用前面各節：

- 讀資料不經 AI、不耗額度；資料來源一律是專案自己安裝的 ADF 工具與 git，不另抄 ADF 規則。
- 會寫入專案的動作（「更新 ADF」與使用者編輯 md）要先確認，失敗由官方腳本自動還原；App 仍不 commit、不 push。
- 個人偏好存在 `~/.adf-desktop/`（不進 git），團隊共用的內容才放 `<專案>/.adf-desktop/`。

### 12.1 查詢 ADF 版本，有差異時提供更新按鈕

**目前版本**：`project.detect()` 已取得 `skills-lock.json` 的 `ref`（例：`v5.9.0-beta.6`）與 `release.json` 的 `version`，照用。

**最新版本**：`git ls-remote --tags --refs https://github.com/chungtsai/adf-framework`（不需登入、不下載內容）。

- 只接受 `vX.Y.Z`、`vX.Y.Z-beta.N`、`vX.Y.Z-rc.N`（與 `update.*` 的 `--version` 同一個格式），依語意版本排序：正式版 > `rc` > `beta`。
- 結果快取在 `~/.adf-desktop/cache/versions.json`，6 小時內不重查；「重新檢查」按鈕強制查。連不上時顯示「無法連線，以下為 <時間> 的結果」。
- 設定「顯示測試版」（預設關）。目前已經是測試版的專案，一律把同版號較新的測試版與正式版列入比較。

**比較結果與按鈕**：

| 情況 | 例 | 畫面 |
|---|---|---|
| 相同 | `v5.9.0` = 最新 `v5.9.0` | ✅ 已是最新 |
| 有較新正式版 | `v5.8.0` → `v5.9.0` | 「更新到 v5.9.0」按鈕＋版本說明連結 |
| 測試版，同版號正式版已發布 | `v5.9.0-beta.6` → `v5.9.0` | 「改用正式版 v5.9.0」按鈕 |
| 測試版，正式版較舊 | `v5.9.0-beta.6`，最新正式 `v5.8.0` | 「目前是測試版，比最新正式版新」；**絕不提示降版** |
| 新版不接受專案格式 | 目標 `resources.json.compatible_tool_versions` 不含 `.adf/project.yaml` 的 `tool_version` | 「這次升級需要依升級 SOP，請工程師處理」＋ SOP 連結，**不給按鈕** |
| 不是已安裝狀態 | `legacy`／`not_installed` | 不顯示更新，維持既有說明 |

相容性判斷：只抓目標 tag 的 `skills/adf-project-install/references/resources.json`（`raw.githubusercontent.com/.../<tag>/...`，單一小檔），規則與 `update.sh` 第 116 行一致；腳本本身仍會再檢查一次，App 的判斷只用來決定要不要顯示按鈕。

**更新流程**（按下按鈕後）：

1. 前置檢查，不通過就說明原因、不執行：
   - 這個專案的 AI 沒有在處理中（`JobRunner` 專案鎖；更新期間停用送出）。
   - `git status` 中 `.claude/skills/`、`.agents/skills/`、`skills-lock.json`、`.adf/` 沒有未提交修改（避免和更新混在一起，也避免覆蓋別人的工作）。
   - 先跑 `project.mjs VERIFY`；失敗（常見是 Skill 被手動改過）時不提供 `--force`，請工程師處理。
2. 確認對話框：「目前 vX → 更新到 vY」、會改的範圍（Skill 目錄與 `skills-lock.json`）、版本說明連結（`docs/releases/<版本>.md`，該版有這個檔案時）、「更新後要提交到 git，團隊拉取後才會一致」。只有工程師會看到這個對話框（見下方「已決定」）。
3. 下載**目標 tag** 的 `scripts/update.sh`／`update.ps1` 到 `~/.adf-desktop/cache/<tag>/`（不從 `main`、不 `curl | bash`），執行：
   - macOS／Linux：`bash update.sh --project <dir> --version <tag> --yes`
   - Windows：`powershell -NoProfile -ExecutionPolicy Bypass -File update.ps1 -Project <dir> -Version <tag> -Yes`（`CREATE_NO_WINDOW`）
4. 輸出即時顯示在對話框的記錄區（新事件 `job`：`start`／`line`／`end`）。結束碼非 0 時顯示「更新失敗，官方腳本已自動還原」並保留完整記錄到 `~/.adf-desktop/logs/`。
5. 成功後：重新偵測專案、清掉詞彙快取（`adf-tech` 網站副本可能改了）、關閉這個專案的 AI 連線（Skill 已變，下一則訊息開新對話並提示使用者）、Git 分頁顯示變更檔案數與建議的提交訊息 `chore: 更新 ADF 至 <tag>`（可複製，App 不代為提交）。

**畫面位置**：進度分頁最上方一列「ADF 目前 v5.9.0-beta.6 → 更新到 v5.9.0［改用正式版］［重新檢查］」；左側專案清單在有新版時加一個小點。

**已決定（2026-12-09，取代 12.9 第 1、3 點的預設）**：

1. **只有工程師可以執行更新**（設定中角色為「工程師」，`role = dev`）。所有角色都看得到版本資訊與有新版的小點；不是工程師時不提供更新按鈕，改顯示「🔒 需要由工程師執行更新」。後端 `adf_update_check`／`adf_update` 也檢查角色，不是工程師時回傳原因 `role` 並拒絕，不只靠畫面隱藏。（角色是使用者自己在 App 中選的，這是流程上的分工提示，不是權限控管。）
2. **畫面清楚列出目前版本與更新版本**：版本列與確認對話框都寫「目前 vX → 更新到 vY」；該版有 `docs/releases/<主.次>.md` 時附上「vY 版本說明」連結（App 讀目標 tag 時一併確認檔案存在）。不能更新時也列出兩個版本與原因：新版不接受專案設定時「目前 vX → 新版 vY（不能一鍵更新）」＋原因與升級 SOP 連結；測試版比最新正式版新時「目前 vX・最新正式版 vY」＋「目前是測試版，比最新正式版 vY 新」；已是最新時只顯示目前版本。
3. **版本來源固定用 GitHub**（`https://github.com/chungtsai/adf-framework`），不提供鏡像設定。環境變數 `ADF_FRAMEWORK_REPO` 只保留給測試（指向 `file://` 的假 repo），不是使用者功能。

**新增 API**：`adf_version(path, refresh=False)`、`adf_update(path, tag)`（串流 `job` 事件）。程式放 `adf_desktop/versions.py`、`adf_desktop/updater.py`。

### 12.2 自訂對話策略（個人）

每個人習慣不同，策略是**個人設定**，存在 `~/.adf-desktop/settings.json` 的 `chat_styles`，不進專案、不影響其他成員。與專案規則表（5.6）的優先順序：

> ADF 不變條件與「不可以做的事」 ＞ 專案規則表 ＞ 個人對話策略

**策略內容**（表單，不用寫提示詞）：

| 欄位 | 選項 | 預設 |
|---|---|---|
| 詳細程度 | 簡短（5 行內）／標準／詳細教學 | 標準 |
| 呈現方式 | 條列／表格優先／段落 | 條列 |
| 開頭 | 先給結論／先說背景再結論 | 先給結論 |
| 用詞 | 白話優先（術語加解釋）／保留 ADF 術語／工程用語 | 依角色 |
| 互動 | 一次問一題逐步引導／一次列出全部選項 | 一次列出 |
| 附「📘 對應的 ADF 說法」 | 每次／需要時／不要 | 需要時 |
| 結尾 | 建議下一步與負責人／不用 | 建議 |
| 補充指示（自由文字，500 字內） | 例：「金額一律用千分位」「回答先列出風險」 | 空白 |

- 內建四個範本，選了再微調：**精簡結論**（PM 預設）、**表格整理**（SA、測試預設）、**逐步引導**（第一次用 ADF 的人預設）、**工程細節**（工程師預設）。可另存多個自訂策略並命名。
- 工具列加「對話方式」下拉，隨時切換；切換在下一則訊息生效，對話中顯示一行提示「之後改用：表格整理」。
- 設定對話框下方顯示「實際送給 AI 的說明」預覽，讓使用者知道會送出什麼。

**注入方式**：`prompts.context()` 在「不可以做的事」之後加「## 對話方式（使用者個人偏好）」一節，由欄位組成固定句子，並註明「若與上方任何限制或 ADF 規則衝突，以上方為準」；補充指示放在這一節最後，去掉 `<adf-desktop-*>` 控制標籤、限 500 字。原本「回答方式」中固定的「先給結論」「附 ADF 說法」「說明下一步由誰做」改由策略決定，「回答方式」只保留語言、依詞彙表解釋術語、選項與 `REVIEW_REQUIRED` 等不隨個人改變的規則。

- Claude SDK：每次 `run()` 都重算 `context(settings)`，切換即生效。
- ACP：情境只在第一則訊息送出（`sent_context`）。改為記錄已送出策略的雜湊；策略改變時，在下一則 prompt 前加 `<adf-desktop-style>…</adf-desktop-style>`，不用重開對話。

角色欄位維持原意（決定 AI 怎麼看待你的身分與職責），策略只管「怎麼回答」；兩者分開，同一個 PM 可以今天要表格、明天要精簡。

### 12.3 從對話擷取內容當回應補充詞

目的：AI 的解釋或建議常常就是要回覆給團隊的內容；讓使用者把片段存起來，回應待確認事項或下次繼續工作時直接帶入，不用重打或重問。

**擷取**：

| 方式 | 操作 |
|---|---|
| 選取文字 | 在 AI 訊息中選取一段文字，旁邊浮出「＋ 存成補充詞」 |
| 整則訊息 | 每則 AI 訊息滑過時出現「存成補充詞」 |
| 建議項目 | AI 訊息中的「📘 對應的 ADF 說法」區塊、提問卡片的推薦選項，旁邊直接有「存」的小按鈕 |

存下時自動帶入：來源 AI、時間、前一則使用者提問（摘要）、偵測到的 Module ID（比對專案的 `modules` 清單）；使用者可補一個短標題與釘選。

**使用**：

- 右側面板新增「補充詞」分頁：依 Module 分組、可搜尋、釘選置頂；每筆有「插入對話」「用這段繼續問」「刪除」。
- 「回應待確認事項」對話框：補充說明欄上方列出補充詞（同 Module 優先），點一下插入補充說明，並在文字後標註「（摘自 AI 回覆，12/09 10:31）」。
- 對話輸入框：「插入對話」以引用格式 `> ...` 放進輸入框；「用這段繼續問」放入引用並接一句「請依這段內容，…」讓使用者補完。
- 按「新對話」時，可勾選「帶入已釘選的補充詞作為背景」，讓 AI 從上次的結論接著做（持續作業）。

**存放**：`~/.adf-desktop/clips/<專案路徑雜湊>.json`，個人工作區、不進 git；沒釘選的最多保留 200 筆，超過刪最舊的。補充詞被用在回應時，內容才隨回應寫入共用的 `responses.jsonl`。

**回應紀錄擴充**（向下相容，舊紀錄沒有此欄）：`responses.jsonl` 新增選填欄位 `quotes: [{"source": "ai", "agent": "claude", "time": "..."}]`，讓團隊看得出這段文字是 AI 產生、經某人採用，不會被當成人親自寫的判斷。

**新增 API**：`clips_list(path)`、`clips_add(path, clip)`、`clips_update(path, id, changes)`、`clips_remove(path, id)`；程式放 `adf_desktop/clips.py`。

**實作補充**（與上面不同或補充的地方）：

- 一筆補充詞：`{id, text, title, pinned, module, agent, source, question, time}`。`source` 是 `selection`／`message`／`adf_terms`／`option`；內容上限 8000 字、標題 40 字、提問摘要 120 字（單行）；存下時去掉 `<adf-desktop-*>` 控制標籤。`clips_update` 只改標題、釘選與 Module，不改內容。
- Module 偵測：在內容、再在前一則提問中找專案 `modules` 清單的 ID（整個詞相符，`admin` 不會比對到 `admin-auth`），取第一段文字中最早出現的；存檔對話框先顯示偵測結果（前端用同一條規則），可改選或不指定，後端仍會檢查 Module 存在。
- 來源 AI 記錄**產生那則訊息時**選用的 AI（訊息上的 `data-agent`），不是存檔當下的設定。
- 提問卡片的「存」按鈕放在標籤含「推薦／建議／recommend」的選項旁，沒有標示時放在第一個選項旁；選項送出後仍可存。
- 選取文字：只在 AI 訊息內有效（歡迎訊息除外）。WebKit 選取跨表格儲存格時 `Selection.toString()` 可能是空字串，改從 Range 的畫面文字取（保留儲存格之間的 Tab），才能偵測到表格中的 Module ID。
- 「補充詞」分頁：依 Module 分組（有釘選的組排前面、「未指定 Module」最後），組內釘選在前、再依時間新到舊；每筆另有「編輯」（標題、Module、釘選，沿用存檔對話框）與 📌 切換釘選。內容中的檔案路徑與網址沿用 12.6 的連結處理。
- 回應對話框：補充詞依「同 Module → 釘選 → 新到舊」排序並可搜尋；插入時文字後加「（摘自 AI 回覆，MM/DD HH:mm）」，時間是補充詞存下的時間。送出時只記錄**仍留在補充說明中**的摘錄（使用者刪掉的不算）；補充說明是空的就不寫 `quotes`。待確認分頁的回應以紫色「含 AI 摘錄」標示，滑過顯示 AI 與時間。
- 新對話：只有在有釘選補充詞時才跳出確認框（預設勾選帶入）。背景**不另開通道**，而是附在下一則訊息前面（最多 6000 字，以分隔線和使用者的訊息分開），對話中顯示「下一則訊息會附上 N 則…」並可「不要帶入」；使用者訊息下方標示「＋ 背景：N 則釘選補充詞」，匯出對話時包含背景全文。訊息因未登入等原因沒送出時保留背景，送出成功後才清除。

### 12.4 進度：最後異動時間與帳號（來自 git）

`report.mjs` 以 `--no-git` 執行（較快、不受 git 影響），git 資訊由 App 另外取得並合併到卡片。

| 層級 | 來源 | 顯示 |
|---|---|---|
| 專案 | `git log -1 --format=%H%x1f%aN%x1f%aE%x1f%aI%x1f%s` | 進度摘要下方：「最後異動 2026-12-03 23:08・andytsai」 |
| Module | 同一格式加 `-- <module_root>/modules/<id>` | 卡片：「最後異動 12/03 23:08・andytsai」；滑過顯示提交訊息、短 hash、email |
| 本機未提交 | `git status --porcelain -- <module_root>/modules/<id>` | 卡片標記「本機有 N 個檔案未提交」（別人還看不到這些修改） |

- 帳號用 `%aN`／`%aE`（會套用 `.mailmap`），時間用作者時間並轉成本機時區。
- 效能：在背景執行緒平行查（每個 Module 一次 `git log -1`），以「HEAD hash＋status 摘要」為快取鍵；進度先顯示，git 資訊回來再補上，不拖慢進度面板。
- 淺層 clone（`git rev-parse --is-shallow-repository`）時提示；最後提交若是淺層 clone 的起點（邊界提交，看起來「新增了所有檔案」），不顯示作者，改顯示「無法確定」。不在 git 工作區時不顯示這一列；專案可以是 repo 的子資料夾或 worktree。
- 卡片可依「最後異動」排序，方便看最近誰動了哪個 Module。

**新增 API**：`module_activity(path)` → `{git, project: <commit>, modules: {<id>: {last: <commit>, local_changes}}, shallow}`，`<commit>` ＝ `{hash, short, author, email, time, subject, boundary}`（`boundary`＝淺層 clone 的起點）；程式放 `gitops.py`。

### 12.5 Module 卡片：查詢目前節點與完成節點

「節點」就是 `report.mjs` 回傳的 `progress.stages`（分析、規格、規範適用性、畫面原型、設計、後端開發……驗收），各 Module 依 Work Type 不同而有不同節點。目前卡片只有一排小色塊，看不出名稱與時間。

**進度分頁上方的查詢列**：

- 搜尋框：比對 Module ID、名稱、Work Item 標題。
- 「目前節點」下拉：列出所有 Module 出現過的節點，例如選「設計」，只顯示目前卡在設計的 Module。
- 「已完成節點」下拉：例如選「規格」，顯示規格已完成的 Module。
- 結論篩選（可結案／待人確認／被阻擋）與排序（完成度、最後異動）。
- 篩選條件記在畫面狀態，重新整理後保留。

**卡片展開「節點」**（每張卡片一個「查看節點」按鈕）：

```
✅ 分析         12/03 23:08  andytsai   docs(admin-auth): add legacy…
✅ 規格         12/04 10:12  amy        spec(admin-auth): BR-001~010
▶ 設計（目前）  建議：adf-development-design・由工程師執行
○ 後端開發
○ 前端開發
—  安全驗證（不適用）
```

- 狀態文字沿用 `report.mjs` 的 `state`，不自行判斷。
- 完成時間與帳號：讀 `manifest.yaml` 的 git 歷史（`git log --format=... -- <module>/manifest.yaml`，再 `git show <hash>:<path>`），以專案安裝的 `module-check.mjs` 匯出的 `parseYaml` 解析；對每個已完成節點，找出**它的原始值（`raw`）最近一次變成目前值的提交**。只比對 `raw` 是否相同，不需要把 `raw` 轉成 `state`，避免抄 ADF 的對應規則。
- 節點已完成但只在本機、還沒提交時，顯示「本機已完成，尚未提交」。
- 歷史只在展開卡片時才查（manifest 提交通常不多），結果與 12.4 共用同一個快取鍵。
- 目前節點列出 `next.skill` 與 `next.reason`，並有「問 AI 這個節點要做什麼」按鈕（帶入 Module 與節點名稱）。

**新增 API**：`module_timeline(path, module_id)` → `{git, stages: [{key, label, state, raw, skill, since: <commit>|null, local_only}], commits, shallow}`（`<commit>` 同 12.4）；解析腳本放 `adf_desktop/scripts/timeline.mjs`，由 Python 以 `node` 執行並傳入專案的 `module-check.mjs` 路徑。

### 12.6 對話中的連結可開啟，md 檔可切換預覽與編輯

目前 `md.js` 刻意不產生可點擊的連結（避免 App 視窗被導走），連結只顯示成 `文字 (網址)`。AI 回答常常會附上檔案路徑與行號（「回答時附上依據的檔案路徑」），能直接點開才方便核對與修改。

**可點擊的內容與開啟方式**：

| 內容 | 辨識方式 | 點下後 |
|---|---|---|
| 網址 | `[文字](https://…)`、裸露的 `https://…` | 以系統預設瀏覽器開啟（只接受 `http`、`https`、`mailto`）；滑過顯示完整網址 |
| 專案內的 `.md` 檔 | Markdown 連結、行內程式碼或文字中的相對路徑，例 `modules/admin-auth/specification.md`、`spec/business-rules.md:42` | 在 App 內「文件檢視器」開啟，可切換**預覽／編輯** |
| 專案內其他文字檔 | `.yaml`、`.json`、`.java`、`.sql`、`.jsp` 等 | 文件檢視器唯讀顯示，捲到指定行並標示；另有「用預設程式開啟」 |
| 圖片、PDF、Office 等 | 副檔名（允許清單） | 以系統預設程式開啟；可執行檔、指令碼與捷徑一律不開，資料夾改為在 Finder／檔案總管中顯示 |
| 找不到或在專案外 | 解析後不存在，或 realpath 不在專案目錄內 | 不做成連結，維持一般文字（滑過說明「找不到檔案」） |

- 路徑解析：先以專案根目錄、再以 Module 根目錄（`info.module_root`）解析；支援 `檔案:行號`、`檔案#L42` 與 md 內的 `#標題` 錨點。拒絕 `..` 跳出專案與 symlink 逃逸（與 `project.mjs` 的原則一致）。
- 偵測只做在畫面上已渲染的文字，存在與否由 Python 一次批次確認（`resolve_links`），不在每次串流更新時查檔。
- `md.js` 改為輸出 `<a data-href>`（不放 `href`），所有點擊由 App 攔截處理；`javascript:`、`file:` 等其他 scheme 一律不處理。頁面以全域點擊攔截（`a[href]` 一律 `preventDefault`）確保 App 頁面不會被換掉；pywebview 視窗層級沒有另外攔截導覽。
- 同一套連結處理也套用到「待確認」的 finding 位置（`file:line`）、文件檢視器內的連結，以及補充詞（12.3）。

**文件檢視器**：

- 位置：右側面板上方滑出的抽屜，可「放大」蓋住對話區閱讀長文件；可同時開多份，以頁籤切換。
- 預覽：沿用 `md.js` 並補上 frontmatter（顯示成摘要表）、md 內相對連結、錨點、本機圖片（由 Python 讀成 data URL）；ADF 術語一樣加虛線提示；可選取文字存成補充詞。
- 編輯：純文字編輯區（不引入外部套件），可切「編輯／預覽／左右並排」；Ctrl／Cmd＋S 儲存；有未儲存修改時，關閉頁籤或切換專案會先詢問。

**編輯的安全規則**（這是使用者本人編輯，與「允許 AI 修改檔案」開關無關）：

1. 只能編輯專案內的 `.md`；`.adf/`、`.claude/skills/`、`.agents/skills/`、`skills-lock.json` 以及規則表的 `deny_paths` 一律唯讀（與 AI 的 `WRITE_PATH_DENY` 共用同一份清單）。
2. 檔案屬於 Review 狀態為 `APPROVED` 的 Module 時，編輯前顯示「這是已核准的文件，修改後通常需要重新審查」，需勾選確認才進入編輯。
3. 儲存前顯示差異（diff）。開啟時記下檔案雜湊，儲存時若檔案已被 AI、`git pull` 或其他程式改過，不直接覆蓋：提供「重新載入」「比較差異」「仍要覆蓋」。
4. 這個專案的 AI 正在處理且已允許寫檔時，儲存前提醒可能互相覆蓋。
5. 保留原本的編碼、BOM 與換行（LF／CRLF），以暫存檔再取代的方式寫入；儲存前的版本另存到 `~/.adf-desktop/backups/`（保留最近 20 份），提供「復原上一版」，不使用 `git checkout` 這類會丟失修改的指令。
6. 儲存後：Git 分頁與卡片的「本機未提交」數字更新（12.4），進度重新整理；提供「請 AI 檢查這次修改」（把 diff 帶進對話）。App 不代為提交。

**新增 API**（程式放 `adf_desktop/files.py`）：

- `resolve_links(path, candidates)` → 每個候選回傳 `{kind: url|file|anchor|missing|outside|invalid, rel, line, anchor, viewer, ext, reason}`；`viewer` 是 `md|text|system|dir|blocked`
- `open_external(url)`、`open_with_system(path, rel)`（只開允許清單，否則回 `{ok: false, blocked, error}`）、`reveal_in_folder(path, rel)`
- `read_file(path, rel)` → `{text, sha, encoding, encoding_label, bom, eol, mixed_eol, editable, readonly_reason, can_system_open, module, review_status}`（預覽上限 2 MB，超過只提供用預設程式開啟）
- `diff_file(path, rel, text)` → `{diff}`（目前檔案與 text 的 unified diff，儲存前預覽與衝突時比較用）
- `save_file(path, rel, text, base_sha, force=False)` → `{ok, backup, sha, diff}` 或 `{conflict, current_text, current_sha}` 或 `{error}`
- `restore_backup(path, rel, base_sha, force=False)` → `{ok, sha, diff}`（「復原上一版」，同樣檢查外部修改）

### 12.7 實作順序與測試

| 順序 | 功能 | 理由 |
|---|---|---|
| 1 | 12.4 最後異動、12.5 節點查詢 | 唯讀、只用 git 與既有報表，風險最低；兩者共用快取 |
| 2 | 12.2 對話策略 | 只動設定與提示詞，ACP 補一個送出時機 |
| 3 | 12.6 連結開啟與 md 預覽 | 先做開啟與唯讀預覽（不寫檔）；補充詞與待確認的檔案位置都會用到 |
| 4 | 12.3 補充詞 | 新增前端互動較多，回應紀錄格式要向下相容 |
| 5 | 12.6 md 編輯 | 使用者寫入專案檔案，衝突偵測、備份與已核准提醒要完整 |
| 6 | 12.1 版本更新 | 寫入範圍最大（整個 Skill 目錄），前置檢查與失敗處理要最完整 |

測試（沿用 `tests/test_core.py` 的暫存 clone 方式，不動 sample）：

- 版本：tag 排序與格式過濾（含 beta／rc）、測試版不提示降版、`compatible_tool_versions` 不相容時不給按鈕；更新以假的 `update.sh`（成功／失敗兩種）驗證事件串流、專案鎖與失敗訊息，不連網。
- 對話策略：各欄位組出的提示詞、補充指示放在限制之後、ACP 在策略改變後下一則 prompt 帶 `<adf-desktop-style>`。
- 補充詞：新增、釘選、超過 200 筆的刪除規則、Module 偵測；`responses.jsonl` 新舊格式都能讀。
- 最後異動：在暫存 repo 以指定作者與時間建立提交，檢查每個 Module 的作者、時間與未提交數；非 git 與淺層 clone 的顯示。
- 節點：在暫存 repo 依序提交 manifest 狀態變化（含退回再完成），檢查完成時間取「最近一次變成目前值」；未提交時標示本機。
- 連結與檔案：路徑解析（根目錄／Module 根目錄、`:行號`、`#L`、錨點）、`..` 與 symlink 逃逸被拒、不允許的 scheme 不處理；唯讀路徑不可編輯；儲存時保留編碼與換行；檔案被外部修改時回傳衝突不覆蓋；備份與復原。
- 畫面：模擬 AI 自測補上「點擊回覆中的 md 路徑 → 預覽 → 編輯 → 儲存」，以及「選取文字 → 存成補充詞 → 插入回應」與「篩選目前節點」兩個流程。

### 12.8 實作狀態

| 功能 | 狀態 | 程式 | 驗證 |
|---|---|---|---|
| 12.4 最後異動 | ✅ 已實作 | `gitops.module_activity`、`Api.module_activity`（以 HEAD＋`git status` 快取） | 暫存 repo 指定作者與時間的單元測試；sample 3 個 Module 約 0.06 秒 |
| 12.5 節點查詢 | ✅ 已實作 | `adf_desktop/scripts/timeline.mjs`、`project.timeline`／`module_timeline`、進度分頁查詢列與「查看節點」 | 純邏輯測試（退回再完成、無法解析的版本、未提交）、暫存 repo 測試、畫面自測 |
| 12.2 對話策略 | ✅ 已實作 | `prompts.STYLE_FIELDS`／`STYLE_PRESETS`／`style_section`、`Api.save_chat_style`／`delete_chat_style`／`style_preview`、ACP 以 `style_key` 判斷補送；工具列「對話方式」與設定對話框 | 單元測試（角色預設、欄位驗證、補充指示清理、偏好在限制之後、存取刪除、ACP 只在策略或角色改變時補送）；畫面自測（模擬 AI 回覆顯示目前策略） |
| 12.6 連結開啟與唯讀預覽 | ✅ 已實作 | `adf_desktop/files.py`（`resolve`／`read_file`／`read_image`／`open_external`／`open_with_system`）、`md.js` 輸出 `data-href`／`data-src`、`app.js` 的 `linkify` 與文件檢視器 | 單元測試（網址 scheme、行號／`#L`／錨點、Module 根目錄與 Module 資料夾相對路徑、`..`／symlink／專案外、二進位與 2 MB 上限、BOM 與換行、md 不輸出 `href`／`src`）；畫面自測（對話中的檔案與網址連結、原始內容第 12 行標示、預覽、多頁籤） |
| 12.6 md 編輯 | ✅ 已實作 | `files.read_file`（`sha`、編碼、BOM、換行、`editable`）、`diff_file`／`save_file`／`restore_backup`／`reveal_in_folder`、`Api.read_file` 補 `review_status`；文件檢視器「預覽／編輯／並排／原始內容」、差異對話框（`#diffDlg`） | 單元測試（唯讀路徑、UTF-8 BOM＋CRLF 與 Big5 保留、無法表示的字拒存、外部修改回傳衝突與仍要覆蓋、備份與復原、保留 20 份、系統開啟允許清單、UNC、遠端圖片、同頁錨點、括號網址）；畫面自測（見 12.8.2） |
| 12.3 補充詞 | ✅ 已實作 | `adf_desktop/clips.py`（`list_clips`／`add`／`update`／`remove`／`detect_module`）、`Api.clips_*`、`responses.add(..., quotes)`；`app.js` 的選取浮動按鈕、訊息與 ADF 說法、推薦選項的「存」、「補充詞」分頁、回應對話框的補充詞清單、新對話帶入釘選 | 單元測試（新增與清理、釘選、超過 200 筆刪最舊未釘選、Module 整詞偵測與提問後援、API、`responses.jsonl` 舊紀錄與壞行照常讀取、`quotes` 只留 AI 來源且只新增不改寫）；畫面自測（選取表格列 → 存成補充詞並偵測 Module → 插入對話與「用這段繼續問」→ 回應對話框插入並寫入 `quotes` → 待確認標示 → 新對話帶入釘選）；1360／1040 寬度各分頁與回應對話框沒有橫向捲動、沒有 console error |
| 12.1 版本更新 | ✅ 已實作（見 12.8.3） | `adf_desktop/versions.py`（tag、排序、快取、相容性、比較）、`adf_desktop/updater.py`（前置檢查、下載目標 tag 的腳本、執行與記錄）、`Api.adf_version`／`adf_update_check`／`adf_update`／`open_update_logs`；進度分頁版本列、`#updDlg`、專案清單小點、Git 分頁建議提交訊息 | `tests/test_update.py`（20 項，假 repo `file://`＋假專案＋假腳本，不連網）；畫面自測（`ADF_DESKTOP_SELFTEST_UPDATE=1`）；另以真實 GitHub 唯讀查詢與真實 `update.sh`（暫存 clone，已是最新、不寫入）確認 |

實作補充：
- `report.mjs` 的 Stage `state` 實際只有 `done`／`review`／`failed`／`na`／`pending`；卡片色塊補上 `failed`、`na` 與目前節點外框。
- 未開始（`pending`）的節點不顯示時間，只有完成、送審、失敗、不適用顯示「進入此狀態」的提交。
- 「目前節點」篩選多一個「全部完成」選項（`progress.current` 為空）。
- 連結：文件檢視器這一步提供「預覽／原始內容」兩種唯讀模式；帶行號開啟時直接顯示原始內容並標示該行。App 頁面中沒有可點擊的 `href`，另以全域點擊攔截確保視窗不會被導走（沒有另外攔截 pywebview 視窗的導覽）。md 圖片只載入專案內的檔案（轉成 data URL），網路圖片改成「［網路圖片：…］」連結、點了才用瀏覽器開啟；`index.html` 有 CSP（見 12.8.2），頁面不會從外部載入資源。`md.js` 同時補上引用區塊（`>`），並讓粗體可以跨過行內程式碼。
- 待確認事項的檔案位置以該 Module 資料夾為基準解析；sample 專案的 finding 指向的檔案（缺少的測試報告等）本來就不存在，所以不會變成連結。
- 對話策略：工具列下拉的預設項目是「依角色（範本名稱）」，改角色時跟著變；以內建範本為基礎修改時一律另存成「我的」策略。補送的說明也包含目前角色，所以對話中改角色同樣會在下一則生效。

### 12.8.1 檢查與驗收後的修正（`3dbb9ec`）

程式碼檢查與功能驗收（兩個唯讀 session）發現的問題，除了屬於文件檢視器的部分（交給第 5 步），已修正：

| 問題 | 修正 |
|---|---|
| 同時從兩處儲存 `settings.json`，設定會靜默存不進去 | 暫存檔名不重複、寫入加鎖（`config.save_json`、`Store.update_settings`） |
| `module_root` 不是「.」時，待確認事項的檔案連結全部失效 | `issues()` 的 `base` 改成相對於專案（`<module_root>/<Module path>`） |
| 「最後異動」排序以字串比較帶時區的時間 | 改用 `Date.parse` 比時間點 |
| 淺層 clone 時卡片顯示起點提交的作者 | 邊界提交標示 `boundary`，畫面改顯示「無法確定」 |
| 專案在 repo 子資料夾或 worktree 時 git 功能全關 | 以 `git rev-parse` 判斷（`gitops.repo_info`），`git status` 的路徑扣掉 prefix，`cat-file` 用 `<hash>:./<path>` |
| 工作區更名（第二欄 `R`）時未提交數少算 | 兩欄都檢查 `R`／`C` |
| 建議下一步直接顯示 Skill ID 與英文狀態值；節點清單沒寫由誰處理 | `project.friendly`：下一步用節點名稱或「結案」，狀態值與 Stage 換成中文，加上「由誰處理」（依結案預檢結論與目前節點狀態）；Skill ID 改放在第二行當參考 |
| 補充指示可以偽造控制標籤或 `##` 段落 | `prompts.clean_extra`：角括號換全形、換行改「；」、去掉行首 `#`／`-`；中途補送的說明改寫為「對話開頭的限制仍然有效且優先」 |
| 自訂對話方式可以重名 | 與其他自訂或範本同名時拒絕 |
| Windows 上子程序會閃主控台視窗 | `subprocess` 加 `CREATE_NO_WINDOW`（git、node、登入狀態檢查） |
| 節點完成數與百分比不一致 | 完成數改用 `report.mjs` 的 `done`／`total`（不適用的節點不算） |

### 12.8.2 第 5 步：md 編輯與文件檢視器的修正

**與 12.6 設計的差異**：

- 模式是「預覽／編輯／並排／原始內容」四種（原始內容保留給帶行號開啟時標示該行）。
- 唯讀清單直接 import `agents.runner.WRITE_PATH_DENY`（以實際路徑比對、不分大小寫，經 symlink 指進 `.adf/` 也擋）。規則表的 `deny_paths` 還沒有實作，所以沒有納入。
- 編碼：UTF-8（含 BOM）、UTF-16（有 BOM）與 Big5（cp950，解碼後再編碼與原檔逐位元組相同才採用）可以編輯；其他無法確定的編碼只能唯讀。輸入原編碼無法表示的字時拒絕儲存並指出是哪個字。混用 LF／CRLF 的檔案儲存後統一成較多的那種，儲存前的確認會說明。
- 「復原上一版」寫回最近一份與目前內容不同的備份；寫回前也先備份目前內容，所以復原本身也能再復原（連按兩次等於來回切換）。備份放在 `~/.adf-desktop/backups/<專案名>-<雜湊>/<路徑雜湊>/`，資料夾內的 `path.txt` 記錄原檔位置。
- 「AI 正在處理且已允許寫檔」的提醒在儲存前以確認框詢問；有未儲存修改時，切換專案也會詢問，但修改會保留在原專案的文件頁籤中（切回來可以繼續）。關閉 App 視窗時沒有詢問（pywebview 沒有每個視窗的關閉前確認，留待之後）。
- 儲存後在對話中留下「已儲存（尚未提交到 git）」提示，並重新整理進度（含最後異動與未提交數）與 Git 分頁；「請 AI 檢查這次修改」把 diff（超過 8000 字截斷）放進一則訊息，請 AI 只說明、先不修改。

**檢查與驗收問題的修正**：

| 問題 | 修正 |
|---|---|
| 點連結會用系統程式開啟 `.app`、`.exe`、`.lnk`、`.bat`、`.cmd`、`.command` 等 | `files.SYSTEM_OPEN_EXT` 允許清單（圖片、PDF、Office／ODF、rtf、txt、md、csv、json、yaml 等）；`EXEC_EXT` 標為 `blocked` 並在畫面說明原因，可以改「在 Finder／檔案總管中顯示」（只選取不開啟）；資料夾一律改為顯示位置。`.bat`、`.sh` 這類指令碼仍可在 App 內唯讀檢視，但「用預設程式開啟」停用 |
| Windows UNC 路徑（`//host/share`、`\\host\share`）在碰檔案系統前沒有拒絕 | 解析與讀檔前先做字面檢查：UNC 與絕對路徑的 `rel` 直接拒絕，相對路徑先 `normpath` 確認在專案內，才 `lexists`／`realpath` |
| md 會載入遠端圖片；沒有 CSP | `read_image` 不接受網址；`index.html` 加 CSP：`default-src 'self'; img-src 'self' data:; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'`。pywebview 以內建的本機 HTTP 伺服器（`http://127.0.0.1:<port>`）提供畫面，所以 `'self'` 是它；**pywebview 的 JS 橋接（`api.js` 以 `new Function` 建立 API、`evaluate_js` 以 `eval` 執行）需要 `'unsafe-eval'`**，沒有它畫面完全無法啟動（macOS 實測 EvalError）。Windows 用同一份 `api.js`，同樣需要。仍然擋住行內 script、行內事件屬性與所有外部資源 |
| md 內同頁錨點 `[x](#標題)` 顯示「找不到檔案」；錨點以前綴比對可能跳錯 | `resolve` 回傳 `kind: anchor`，文件檢視器內點擊直接捲到該標題；標題 id 與錨點用同一個 GitHub 式規則（小寫、去標點、空白換 `-`），完全相等才算 |
| 文件檢視器蓋住右側分頁列，✕ 會關掉所有文件 | 抽屜放在分頁列下方；點「進度／待確認／Git／詞彙」或「收合」只收合、不關閉，分頁列多一個「文件（N）」可再打開（有未儲存時顯示數量）；「關閉全部」先確認並列出未儲存的文件 |
| 頁籤多時目前頁籤看不到；同名檔案分不出來 | 切換時捲到目前頁籤；同名時逐層加上上層資料夾（`order/manifest.yaml`） |
| 網址含括號（維基百科）被截斷 | `md.js` 的連結與圖片允許一層成對括號；文字中的網址只在括號不成對時去掉結尾的 `)` |
| 失效連結和術語提示樣式一樣 | 失效連結改成灰色刪除線；被擋下的檔案連結顯示 ⊘；mailto 的提示改成「用郵件程式寫信給…」 |
| 自測有時卡住：sample 中未追蹤的 `design.md` 在 clone 裡不存在，`alert` 擋住 `evaluate_js`；沒有分頁時切換模式丟 TypeError | 自測改用專案內實際存在、超過 12 行的 md；`alert`／`confirm` 改為記錄（`dialogs`），並收集 JS 錯誤（`console_errors`）；模式按鈕在沒有分頁時不動作 |

**驗證**：`tests/test_core.py` 新增 `EditAndSafetyTest`（8 項）與括號網址，全部 32 項通過。畫面自測（macOS WebKit、`--agent mock`、暫存 clone、`ADF_DESKTOP_SELFTEST_EDIT=1`）：點回覆中的 md 路徑 → 預覽 → 同頁錨點跳到「第二節 細節」（不是前面的「第二節 細節 附錄」）→ 編輯 → 頁籤顯示未儲存 → 儲存前差異 → 儲存（BOM 與 CRLF 保留）→ 外部修改後再儲存 → 衝突對話框（取消／比較差異／重新載入／仍要覆蓋），檔案沒有被覆蓋 → 重新載入；已核准 Module 的文件要勾選才進入編輯；點右側分頁收合文件。1360 與 1040 寬（一般與放大）都沒有橫向捲動、分頁列沒有被蓋住、沒有 JS 錯誤。**Windows 沒有實測**：CSP 在 WebView2、`explorer /select,`、`os.startfile` 的允許清單與 UNC 拒絕都只有程式與單元測試層級的確認。

### 12.8.3 第 6 步：12.1 版本更新

**與 12.1 設計的差異與補充**：

- **相容性來源**：GitHub 先讀 `raw.githubusercontent.com` 的單一檔案；讀不到時（實測：python.org 的 macOS Python 沒有安裝根憑證，`urllib` SSL 驗證失敗）改用 git 對該 tag 淺層 fetch 後讀檔（git 用系統的憑證設定，約 1.5 秒）。測試用的 `file://` 來源一律用 git。目標 tag 的 `resources.json` 內容不變，結果快取在 `versions.json` 不過期；離線且沒有快取時相容性為「無法確認」，**仍顯示按鈕**並註明「更新時官方腳本會再檢查」。
- **更新腳本**：同樣讀目標 tag 的 `scripts/update.sh`（Windows 為 `update.ps1`），每次更新都重新下載到 `~/.adf-desktop/cache/<tag>/`，不沿用舊檔。tag 一律先驗證格式，不接受 `main` 或路徑。
- **前置檢查拆成兩個 API**：按下按鈕時 `adf_update_check`（不寫入）先檢查，通過才顯示確認對話框；確認後 `adf_update` 再檢查一次才執行（對話框開著時狀態可能改變）。兩者都只接受畫面目前提供的目標版本（`versions.check` 的 `target`），所以從 API 也無法降版或指定任意 tag。
- **前置檢查內容**：AI 沒有在處理（`AgentRunner.busy`；設計寫的 `JobRunner` 實際是 `AgentRunner`）、`node`／`git`／`bash`（Windows：`powershell`）存在、`.claude/skills`、`.agents/skills`、`skills-lock.json`、`.adf` 沒有未提交修改（含未追蹤檔；不是 git 專案時無法檢查、不擋）、`project.mjs VERIFY` 通過。不通過的原因一次全部列出。
- **專案鎖**：更新期間 `send` 回錯誤並停用送出鈕，專案清單顯示處理中；`send` 與 `adf_update` 以同一把鎖判斷，不會同時開始。更新中不能按 Esc 關閉對話框，也**沒有「取消」**：中途終止官方腳本會讓它的 `trap` 刪掉專案外的備份，比等它跑完更危險；腳本也沒有逾時（`npx` 以 `-y`、stdin 為空執行，不會等輸入）。
- **環境**：執行時設 `ADF_YES=1`、`GIT_TERMINAL_PROMPT=0`，移除 `ADF_VERSION`／`ADF_AGENT`／`ADF_SOURCE_DIR`（不讓 App 的環境改變腳本行為）。非 Windows 設 `LC_CTYPE`（macOS `en_US.UTF-8`）：Python 會把 `LC_CTYPE` 設為 `C.UTF-8`，macOS 的 bash 不認得而退回 C locale，`$變數` 後面緊接全形字時會被當成變數名稱的一部分（假腳本實測；官方腳本目前都用 `${...}` 沒有這個問題）。
- **結果說明**：判斷以結束碼為準；失敗時依官方腳本的訊息（「已還原為」／「自動還原未完成」）選畫面說明：已自動還原、自動還原未完成（請立刻找工程師，先不要提交）、無法開始（下載或啟動失敗，沒有寫入）、其他（寫入前停止或已還原，請看記錄）。
- **記錄**：`~/.adf-desktop/logs/adf-update-<時間>-<專案>-<tag>.log`（含來源、目前／目標版本與結束碼），保留最近 50 份；對話框可「開啟記錄資料夾」。
- **成功後**：重新偵測專案、清詞彙與進度快取、關閉這個專案的 AI 連線並在對話提示、Git 分頁在還有未提交變更時顯示「ADF 已更新到 …，還沒提交」與可複製的 `chore: 更新 ADF 至 <tag>`。
- **畫面**：版本列放在進度分頁最上方（目前 ref・最新、按鈕、重新檢查、「顯示測試版」勾選、版本說明／升級 SOP 連結、檢查時間或「無法連線，以上為 <時間> 的結果」）。「顯示測試版」是個人設定 `settings.json` 的 `show_prerelease`。左側專案清單的版本改顯示 `skills-lock.json` 的 ref（原本是 `release.json` 的內容版號，測試版看不出來）。版本說明與 SOP 連結只有來源是 GitHub 時才有。
- **角色**：依 12.1「已決定」第 1 點，`Api.adf_version` 回傳 `can_run`（角色為 `dev`）與非工程師的說明 `run_note`；`adf_update_check` 與 `adf_update` 第一步檢查角色。畫面上改角色時版本列立即重畫。
- **版本並列與版本說明**：`versions.check` 回傳 `other`（可以更新時是目標版本；測試版比正式版新時是最新正式版；目前版本比可取得的新時是最新版本）與 `notes`（`other` 的 tag 中有沒有 `docs/releases/<主.次>.md`，與相容性一起讀並快取）；`notes_url` 只有來源是 GitHub 且檔案存在時才有。
- **來源**：固定 GitHub；`ADF_FRAMEWORK_REPO` 只給測試用。官方腳本本身也從 GitHub 下載原始檔（codeload）並以 `npx skills add https://github.com/...` 安裝。

**驗證**：`tests/test_update.py` 20 項（只有工程師可以更新——其他四種角色 `adf_version` 照常回傳版本但 `can_run` 為否、`adf_update_check`／`adf_update` 回傳 `role` 且沒有事件與寫入；版本說明是否存在與 GitHub 連結；排序與格式過濾、`v5.10` 與 `v5.9` 數字比較、測試版規則、不降版、不相容與只接受同版時不給按鈕、快取 6 小時、過期重查、離線沿用快取與時間、不同來源分開快取、目標 tag 的 `resources.json`、raw 失敗改用 git、前置檢查各原因、下載的是 tag 不是 main、拒絕不合格式的 tag、成功與失敗的事件串流（含 stderr）、記錄、`skills-lock.json` 結果、AI 連線關閉、更新中停用送出、API 拒絕未提供的版本、記錄輪替、顯示測試版設定），全部 57 項通過。畫面自測（macOS WebKit、`--agent mock`、暫存 clone、假 repo）：角色為 PM 時版本列「ADF 目前 v5.9.0-beta.6 → 更新到 v5.9.0」＋「🔒 需要由工程師執行更新」、沒有按鈕，直接呼叫 `adf_update` 被拒（`role`）→ 角色改工程師後出現「改用正式版 v5.9.0」與清單小點 → 改 `skills-lock.json` 後按更新被擋並列出檔案 → 確認對話框「目前 v5.9.0-beta.6 → 更新到 v5.9.0」（假 repo 不是 GitHub，所以沒有版本說明連結；連結由單元測試確認）→ 執行中停用送出 → 完成、建議提交訊息 → 版本列「已是最新」、小點消失、Git 分頁提示；結束後 `skills-lock.json` 還原、clone `git status` 乾淨。（sample 已提交的狀態本身不通過 VERIFY——`adf-ask` 與 lock 不一致，工作區有未提交的 `skills-lock.json` 才通過；所以自測前在暫存 clone 中複製 sample 工作區的 `skills-lock.json` 並在 clone 裡提交，sample 本身不動。）1360／1040 寬各分頁、版本列與更新對話框沒有橫向捲動，沒有 console error。另外以真實 GitHub 做唯讀確認：`ls-remote` 取得 37 個 tag（約 3 秒），sample（`v5.9.0-beta.6`）顯示「目前是測試版，比最新正式版 v5.8.0 新」、沒有按鈕；下載 `v5.9.0-beta.6` 的 `update.sh` 與 tag 內容逐位元組相同，並在暫存 clone 執行，官方腳本通過 VERIFY 後回報「已是最新」，沒有寫入。

**沒有驗證**：Windows（`update.ps1` 的參數與 `CREATE_NO_WINDOW`、PowerShell 輸出編碼、`os.startfile` 開記錄資料夾）完全沒有實測；真正會寫入的更新（`npx skills add` 下載並覆蓋 Skill）沒有實際跑過，因為目前 GitHub 上沒有比 sample 更新的版本，且不對真實專案執行；公司代理環境沒有測；版本說明連結在畫面上點開 GitHub 的動作沒有實測（單元測試確認網址）。

### 12.10 AI 操作授權（2026-12-09）

使用者回饋：執行指令每次都要按允許太麻煩；除了危險操作，應該可以直接通過，並可依角色給不同的授權。

- 設定 `approval_mode`（個人，`~/.adf-desktop/settings.json`）：`role`（依角色，預設）／`ask`（每次詢問）／`auto`（非危險操作自動通過）。依角色時 `ROLE_APPROVAL` 只有工程師（`dev`）是 `auto`，其他角色是 `ask`。
- 判斷順序（`agents/runner.py` 的 `check_command`，Claude Agent SDK 與 ACP 共用）：
  1. `DENY`：一律拒絕（`git push`、`rm -r/-f`、改 `.adf/`、`skills-lock.json`、`report.mjs` 不帶 `--json`）。
  2. `DANGER`：一律詢問，卡片顯示原因（刪除、改變 Git 紀錄或工作區、安裝或執行外部套件、送資料到網路、管道給 shell 執行、`sudo`、權限、結束程式／系統設定、開啟其他程式或連線、讀取帳密）。**任何模式都先檢查**，所以以前 `cat ~/.ssh/...` 這種唯讀指令自動通過的漏洞也一併補上。
  3. 唯讀的常見指令：自動通過（與之前相同）。
  4. `ask`：其他都詢問。`auto`：會寫檔的指令（重導、`tee`、`cp`、`mv`、`mkdir`、`sed -i` 等）在唯讀模式下仍詢問；寫到專案外（`~`、絕對路徑、`../`）或 ADF 管理的路徑時詢問；其餘自動通過。
- 修改檔案工具（Write／Edit、ACP 的 edit／move）：仍需「允許修改檔案」，ADF 管理的路徑仍拒絕；`auto` 時不再逐次詢問。ACP 的 delete 一律詢問。`auto` 時 WebFetch、子代理（Task／Agent）等也直接通過，其他未知工具仍詢問。
- 角色是使用者自己選的，這是工作方式的預設，不是權限控管（與 12.1 相同）。
- 畫面：左側「我的角色」下方的「AI 操作授權」選單與一行說明；詢問卡片在 `reason` 存在時顯示「⚠ 危險操作：…」。
- 驗證：`tests/test_core.py` 的 `ApprovalModeTest`（各角色的實際模式、一般指令、危險指令、禁止事項、寫檔與唯讀模式、寫到專案外、gate 在各模式是否詢問）；畫面自測 `approval`（選單、說明、卡片原因，結束時還原設定）。

### 12.11 本次異動、差異說明與提交／推送提醒（2026-12-09）

使用者回饋：找不到這次異動產生的檔案、看不到差異；AI 只寫檔名時連結顯示「不支援」或找不到；未提交或未推送時應該提醒，並透過 AI 處理。

- **只寫檔名的連結**（`files.resolve`）：依原本規則找不到時，在專案檔案清單（`git ls-files -co --exclude-standard`；非 git 專案走訪資料夾）中比對路徑結尾，多個同名時優先未提交的變更、再來路徑最短，其他同名檔案列在提示中；`file://` 路徑當成一般路徑（仍限制在專案內）；本次刪除的檔案回傳 `deleted`，點了看刪掉的內容。偵測的副檔名加上常見程式與設定檔。
- **本次異動**：`Api.git_changes`（`gitops.changed_files`，`-z` 解析、更名、相對於專案）與 `Api.git_diff`（`gitops.diff_file`：與 HEAD 比較，未追蹤的檔案視為全部新增，刪除的檔案也可以看；只接受專案內或變更清單中的檔案，最多 400 KB）。Git 分頁列出變更（類型標籤、點檔名開啟、「差異」），「請 AI 說明這些變更」把差異（最多約 12,000 字）帶進對話；文件檢視器多一個「差異」模式，有未提交的變更時出現，並在路徑列標示「本機修改，尚未提交」。
- **提醒**：選專案與每次 AI 回合結束時檢查；有未提交的檔案或未推送的提交（或還沒有遠端分支）時，在輸入框上方顯示提醒列（「查看變更」「請 AI 協助提交」「請 AI 協助推送」「稍後」；狀態改變後才再提醒），Git 分頁也顯示同樣的按鈕。按鈕送出的提示要求 AI 先說明內容與提交訊息、等使用者確認後才執行，不可強制推送。
- **規則變更**：`git push` 從「一律拒絕」改為危險操作（每次詢問，任何授權模式都不會自動通過）；強制推送（`-f`、`--force*`、`+refspec`）、`--mirror`、刪除遠端分支（`--delete`、`:branch`）仍一律拒絕。git 的全域選項（`-C <路徑>`、`-c k=v`）不會繞過這些規則。App 本身仍不提交、不推送。
- 驗證：`ChangesAndGuessTest`（同名優先未提交、新增與刪除的檔案、`file://`、變更清單與差異、API 拒絕專案外路徑）、`CommandGateTest` 與 `ApprovalModeTest` 的推送規則；畫面自測 `changes`（`ADF_DESKTOP_SELFTEST_CHANGES=1`，只對暫存 clone：改一個、刪一個、新增一個後檢查提醒列、變更清單、差異、請 AI 說明、只寫檔名的連結與刪除檔案的差異，結束時還原）。

### 12.9 待決事項

1. ~~「更新 ADF」按鈕誰可以按~~ **已決定（2026-12-09）**：只有角色為工程師可以執行更新，其他角色只看版本資訊與說明；後端也檢查（見 12.1「已決定」）。
2. 補充詞是否要提供「分享到專案」（寫到 `<專案>/.adf-desktop/clips.jsonl` 進 git），或維持只有個人？
3. ~~版本檢查的來源是否需要可設定的鏡像位址~~ **已決定（2026-12-09）**：直接用 GitHub，不提供鏡像設定；`ADF_FRAMEWORK_REPO` 只供測試。
4. 已核准（`APPROVED`）Module 的文件，App 內是否允許編輯（本設計：允許但需勾選確認），或一律唯讀、交給工程師在 ADF 流程中修改？
5. 卡片是否需要顯示提交者 email，或只顯示名稱（email 放在滑過提示）？
