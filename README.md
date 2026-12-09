# ADF Desktop

給 SA、PM 等**不熟悉 ADF 框架的團隊成員**使用的桌面助手：用對話了解專案狀況、看進度、處理待確認事項，AI 可以自由切換。設計見 [docs/design.md](docs/design.md)。

## 功能

| 區塊 | 內容 | 經過 AI？ |
|---|---|---|
| 專案 | 「Clone 專案」輸入 repository 網址下載；「加入資料夾」加入電腦上已有的專案 | 否 |
| 進度 | 執行專案自己的 `report.mjs --json`：整體完成度、每個 Module 的階段、結案預檢結論、建議下一步；「開啟完整報表」以 `--out` 匯出離線報表網頁（不建立快照、不修改專案） | 否 |
| 待確認 | 結案預檢未通過的 Gate、ERROR／WARN、Blocker、未回答的審查問題。每項可「請 AI 白話解釋」或「我要回應」 | 解釋時才用 |
| 回應紀錄 | 以名字與角色記錄在專案的 `.adf-desktop/responses.jsonl`（只新增），提交到 git 後多方都看得到。這是討論紀錄，**不是** ADF 的核准 | 否 |
| Git | 遠端、分支、與遠端差多少、本機修改、最近提交；檢查更新、拉取（只做快轉）。不提供 push | 否 |
| 詞彙 | 讀專案安裝的 `adf-tech` 網站副本中的術語表（與官方操作台同一份資料）；對話中的 ADF 術語自動加虛線，滑過看解釋 | 否 |
| 對話 | 依使用者角色（PM／SA／測試／工程師）調整說法；把日常說法對應成 ADF 說法（Work Type、Intent、Module、Skill）；說明下一步由誰做 | 是 |

AI 預設**唯讀**：只能讀檔與執行 ADF 唯讀工具；寫檔要先開「允許修改檔案」且每次仍會詢問。`git push`、刪除檔案、改 `.adf/`、`skills-lock.json` 一律拒絕；AI 不能把任何 Review／Stage 改成 `APPROVED`。

## 可切換的 AI

| AI | 接法 | 需要 |
|---|---|---|
| Claude Code | Claude Agent SDK | `claude` 已登入（訂閱或 `ANTHROPIC_API_KEY`） |
| Codex | ACP：`npx -y @zed-industries/codex-acp` | Codex CLI 已登入 |
| Antigravity（agy） | ACP：`agy acp` | agy 已登入；唯讀時切到 plan 模式 |
| Gemini CLI | ACP：`gemini --acp` | Google 帳號仍可使用 Gemini CLI |
| Grok | ACP：`grok --acp` | 支援 ACP 的 Grok CLI（指令依實際安裝調整） |
| 模擬 | 不連 AI | 練習與自動化測試用 |

找不到執行檔的 AI 會顯示「未安裝」。要改啟動指令或加入其他 ACP agent，建立 `~/.adf-desktop/agents.json`：

```json
[
  {"id": "grok", "cmd": ["grok-acp"], "check": "grok-acp"},
  {"id": "my-agent", "label": "公司內部 Agent", "kind": "acp", "cmd": ["my-agent", "--acp"]}
]
```

非 Claude 的 AI 可能不會自動載入 ADF Skill，App 會在第一則訊息告訴它 Skill 的位置（`.claude/skills/<skill>/SKILL.md`），讓它直接讀取。

## 安裝與啟動

需要 Python 3.11+、Node.js 18+、Git。

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m adf_desktop ../ADF-sample-
```

參數中的資料夾會加入專案清單（之後記在 `~/.adf-desktop/projects.json`，下次不用再給）；`--agent mock` 以模擬 AI 啟動。Windows 改用 `.venv\Scripts\python`。

## 測試

```bash
.venv/bin/python -m unittest discover -s tests -v
```

需要 `../ADF-sample-`（或以 `ADF_SAMPLE` 指定已安裝 ADF 的專案）；clone、回應紀錄等寫入動作都在暫存的 clone 副本上做，不會改動 sample。ACP 流程以 `tests/fake_acp_agent.py` 離線驗證（權限拒絕 `git push`、自動允許唯讀指令、唯讀時拒絕編輯並切 plan 模式、提問轉按鈕）。

畫面自動化測試（模擬 AI 跑完一輪，結果寫入 JSON）：

```bash
ADF_DESKTOP_SELFTEST=selftest.json .venv/bin/python -m adf_desktop <專案目錄> --agent mock
```

## 資料位置

| 位置 | 內容 | 提交 git |
|---|---|---|
| `~/.adf-desktop/`（`ADF_DESKTOP_HOME` 可改） | 專案清單、設定、`agents.json`、匯出的報表 | — |
| `<專案>/.adf-desktop/responses.jsonl` | 待確認事項的回應紀錄 | 是（團隊共用） |
| `<專案>/.adf-desktop/discussions/` | 「匯出對話」的 Markdown | 依團隊決定 |

PoC 程式保留在 `poc/`。
