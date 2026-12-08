# ADF Desktop PoC

驗證設計文件（`docs/design.md` 第 9 節）的三項高風險技術。PoC 程式只做驗證，不是正式架構。

## 準備

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install pywebview claude-agent-sdk pillow
```

需要 Node.js 18+，以及一個已安裝 ADF 的專案（有 `.adf/migration.json` 與 `.claude/skills/adf-*`）。
Agent SDK 內附 Claude Code CLI，沿用 `claude` 的登入；沒有設定 `ANTHROPIC_API_KEY` 時使用 Claude 訂閱額度。

## 執行

桌面程式（模擬 Agent，不耗額度）：

```powershell
.venv\Scripts\python poc\app.py --mock
```

在左側按「＋ 新增專案」選擇專案資料夾。清單與上次選的專案記在 `%APPDATA%\adf-desktop\projects.json`（環境變數 `ADF_DESKTOP_HOME` 可改位置）。滑過專案按「×」只從清單移除，不刪除檔案。命令列給的專案目錄也會加入清單。

桌面程式（真的 Claude Agent SDK）：

```powershell
.venv\Scripts\python poc\app.py <專案目錄> --model claude-sonnet-5-5
```

只驗證 SDK（不開視窗）：

```powershell
$env:PYTHONIOENCODING='utf-8'; .venv\Scripts\python poc\agent_probe.py <專案目錄> ask
```

`ask`：觸發 adf-ask；`perm`：要求寫檔（應被權限回呼攔下）；`question`：要求以 AskUserQuestion 提問（驗證能否由程式回答）。

以 ACP 驅動 agy（Antigravity CLI，需專案有 `.agents/skills/adf-*`）：

```powershell
$env:PYTHONIOENCODING='utf-8'; .venv\Scripts\python poc\acp_probe.py <專案目錄> ask --model claude-sonnet-5-5-low --cmd "agy acp --app-data-dir adf-desktop-poc"
```

模式：`ask`、`perm`（指令寫檔）、`perm_edit`（編輯工具寫檔）、`question`；`--mode plan` 切唯讀、`--fs` 宣告客戶端代讀寫檔、`--raw` 印出原始事件。

自動化測試（模擬模式自動跑完「新增／重複新增／無效路徑／移除專案」與一輪對話，結果寫到 JSON 的 `checks`）：

```powershell
$env:ADF_DESKTOP_HOME="$env:TEMP\adf-desktop-test"; $env:ADF_POC_ADD='<另一個專案目錄>'; $env:ADF_POC_SELFTEST='1'; $env:ADF_POC_OUT='selftest.json'; .venv\Scripts\python poc\app.py <專案目錄> --mock
```

## 檔案

| 檔案 | 內容 |
|---|---|
| `app.py` | pywebview 視窗、JS API、專案偵測、`report.mjs --json` 進度面板 |
| `agent_service.py` | Agent 執行緒、權限閘門 `gate()`（禁止清單、ADF 工具自動允許、其餘交 GUI）、`SdkAgent`、`MockAgent` |
| `agent_probe.py` | 無介面的 SDK 驗證腳本 |
| `acp_probe.py` | 無介面的 ACP 客戶端（權限請求、提問、模式與模型切換） |
| `ui/index.html` | 介面：專案清單、機器人頭像（5 種狀態）、對話、權限卡片、Q&A 按鈕、進度面板 |
