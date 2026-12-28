# ADF Desktop

給 SA、PM 等**不熟悉 ADF 框架的團隊成員**使用的桌面助手：用對話了解專案狀況、看進度、處理待確認事項，AI 可以自由切換。設計見 [docs/design.md](docs/design.md)。

## 功能

| 區塊 | 內容 | 經過 AI？ |
|---|---|---|
| 專案 | 「Clone 專案」輸入 repository 網址下載；「加入資料夾」加入電腦上已有的專案 | 否 |
| ADF 版本與更新 | 進度分頁最上方顯示目前版本（`skills-lock.json` 的 ref）與可取得的最新版本（`git ls-remote --tags`，只認 `vX.Y.Z`、`-rc.N`、`-beta.N`，快取 6 小時，連不上時沿用上次結果並註明時間）；版本列與確認對話框寫出「目前 vX → 更新到 vY」並附版本說明連結（該版有 `docs/releases/` 時）；有新版時左側專案加小點。**只有角色為工程師的人有「更新到…」／「改用正式版…」按鈕**（其他角色顯示「需要由工程師執行更新」，後端也會拒絕），**絕不提示降版**，新版不接受專案設定（`compatible_tool_versions`）時改請工程師依升級 SOP。「顯示測試版」預設關閉。更新前檢查 AI 沒有在處理、Skill 目錄／`skills-lock.json`／`.adf/` 沒有未提交修改、`project.mjs VERIFY` 通過；確認後下載**目標版本**的官方 `update.sh`／`update.ps1` 執行（備份、比對、VERIFY、失敗自動還原都由官方腳本負責），輸出即時顯示，完整記錄存 `~/.adf-desktop/logs/`。成功後關閉這個專案的 AI 連線並提供建議提交訊息；App 不代為提交 | 否 |
| 安裝 ADF（工程師） | 專案**還沒有安裝 ADF**（狀態 `not_installed`）時，進度分頁的版本列顯示：工程師有「安裝 ADF vX.Y.Z」按鈕（最新正式版；已開啟「顯示測試版」設定（在已安裝專案的版本列勾選）時為最新版），其他角色顯示「這個專案還沒有安裝 ADF，請通知專案的工程師安裝」。按下後先做前置檢查（角色、AI 沒有在處理、node 18 以上、npx、git，macOS 另需 bash／curl／tar，Windows 需要 powershell；專案要是 git repo 且工作區乾淨），不通過時一次列出全部原因；通過後的確認對話框列出目標版本、會寫入 `.claude/skills/`、`skills-lock.json`、`.adf/`（不寫 `standards/`、`modules/`、`CLAUDE.md`、`AGENTS.md`），並提醒「安裝結果要提交進版控，全團隊共用」。執行下載**目標版本**的官方 `install.sh`／`install.ps1`（一律 `--agent claude-code --copy`，只寫 `.claude/skills/` 的實體檔，不建符號連結），與更新共用輸出畫面（不能按 Esc、沒有取消）。結果：成功（顯示建議提交訊息 `chore: 安裝 ADF vX.Y.Z`，可以接著安裝起始規範，之後提供）、無法開始（沒有寫入）、寫入後失敗（`partial`，請先不要提交）、腳本拒絕（顯示腳本最後的輸出）。**安裝腳本不會自動還原**：專案留下 `adf-*` Skill 但沒裝完時狀態為「ADF 安裝未完成」，畫面提示需要工程師先還原，工程師可複製 `git status`、`git clean -fd -- .claude/skills .agents/skills .adf`、`git checkout -- skills-lock.json`（App 不自動清除）。App 不代為提交 | 否 |
| 議題單 | 右側「議題單」分頁：PM、SA 等所有角色都能提出需求，所有人都能依處理狀態看這個專案的議題單，不必進 GitLab 網頁。**只處理帶 `adf::ticket` 標籤的議題，依 `adf-status::` 標籤分成「狀態不明、待確認、退回補充、已確認、處理中、等待、待驗收、已結案、不處理」9 欄；App 只用看板名稱找「ADF 議題單」，不使用也不更動其他看板**（也不從別的看板或 Open 欄抓議題），畫面與文件提到的 GitLab 看板只有 App 選用建立的「ADF 議題單」看板。需要先用「從 GitLab 取得」的連線設定連線，專案的 `origin` 要在這個 GitLab 上（https 或 ssh）；議題單只呼叫 GitLab API，git 不帶 token。「＋ 提出需求」選類型（需求／問題／其他）、填標題（255 字內）與說明、可加附件（每個 10 MB 內、最多 10 個；專案資料夾內的檔案要勾選確認），按「送出」才會寫到 GitLab，成功顯示單號與「在 GitLab 開啟」，附件任一個上傳失敗就不建立議題並指出是哪個檔案；缺少的 `adf::` 標籤會補建，沒有權限時說明請 Maintainer 在設定選單按「建立議題單標籤」。看板唯讀，有類型篩選與文字搜尋（在已讀取的資料中過濾）、最後讀取時間，只顯示開啟中的議題與最近 90 天更新的已關閉議題（最多 500 張）。沒有或有多個 `adf-status` 標籤的議題放在「狀態不明」並註明原因；已關閉但狀態不是待驗收／已結案／不處理的放在「已結案」並標「異常關閉」。點卡片看詳細內容（標題、狀態、標籤、說明、留言，內容先跳脫再轉 markdown，不執行任何 HTML，連結與圖片以外部瀏覽器開啟）。設定選單可建立議題單標籤，以及（選用）在 GitLab 建立名為「ADF 議題單」的看板；建立看板不被允許時停止並說明，不改既有看板。與「待確認」分頁（ADF 的待確認事項）是不同的東西 | 否 |
| 進度 | 執行專案自己的 `report.mjs --json`：整體完成度、每個 Module 的階段、結案預檢結論、建議下一步；「開啟完整報表」執行 `report.mjs <專案> open`，在 App 視窗開啟可更新的報表（網址只聽本機並帶 token）：報表內的「⟳ 更新資料」會在專案的 `.adf/reports/snapshots/` 建立報表快照（會寫入專案，建議與其他變更分開提交）；報表服務由 ADF 管理，閒置 30 分鐘自動結束，App 不會結束它。舊版 ADF 不支援 `open` 或 30 秒內沒有取得網址時，退回離線單檔並提示「這個版本的報表只能檢視；更新資料請在對話中呼叫 adf-report，或更新 ADF」。右側「進度」分頁的「重新整理」仍是只讀（不建立快照） | 否 |
| 最後異動與節點 | 從 git 讀專案與每個 Module 的最後提交時間與帳號、本機未提交的檔案數；可依目前節點、已完成節點、結論搜尋與篩選；「查看節點」列出每個節點的狀態、完成時間與帳號（由 `manifest.yaml` 的 git 歷史推算），以及下一步由誰處理。專案可以是 repo 的子資料夾；淺層 clone 無法確定的時間會標示出來 | 否 |
| 連結與文件 | AI 回覆與待確認事項中的網址、專案內檔案路徑（含 `:行號`、`#L行號`、`#標題`）自動變成連結：網址用系統瀏覽器開啟；md 在右側文件檢視器以「預覽／編輯／並排／原始內容」顯示，其他文字檔唯讀顯示並標示行號；圖片、PDF、Office 文件等允許清單內的類型用預設程式開啟，可執行檔與捷徑一律不開，資料夾改為在 Finder／檔案總管中顯示。只開專案資料夾內的檔案（拒絕 `..`、UNC 與 symlink 指到專案外），md 中的網路圖片不載入。編輯只限專案內的 `.md`（`.adf/`、`.claude/skills/`、`.agents/skills/`、`skills-lock.json` 唯讀）：保留編碼、BOM 與換行，儲存前顯示差異，檔案被 AI 或 git pull 改過時提示衝突而不覆蓋，儲存前的版本備份到 `~/.adf-desktop/backups/`（每個檔案保留 20 份，可復原上一版），已核准 Module 的文件要勾選確認才能編輯；App 不代為提交 | 否 |
| 待確認 | 結案預檢未通過的 Gate、ERROR／WARN、Blocker、未回答的審查問題。每項可「請 AI 白話解釋」或「我要回應」 | 解釋時才用 |
| 回應紀錄 | 以名字與角色記錄在專案的 `.adf-desktop/responses.jsonl`（只新增），提交到 git 後多方都看得到。補充說明中用了 AI 回覆的摘錄時，記錄 `quotes` 並標示「含 AI 摘錄」。這是討論紀錄，**不是** ADF 的核准 | 否 |
| 補充詞 | 從 AI 回覆擷取片段：選取文字後按「＋ 存成補充詞」、滑過訊息「整則存下」、「📘 對應的 ADF 說法」與推薦選項旁的「存」；自動帶入來源 AI、時間、前一則提問與偵測到的 Module，可加標題與釘選。「補充詞」分頁依 Module 分組、搜尋、釘選置頂，可插入對話（引用格式）或「用這段繼續問」；回應待確認事項時一鍵插入並註明「摘自 AI 回覆」；新對話可帶入已釘選的補充詞當背景。只存在自己電腦，沒釘選的保留最近 200 筆 | 否 |
| Git | 遠端、分支、與遠端差多少、本機修改、最近提交；檢查更新、拉取（只做快轉）。不提供 push | 否 |
| 詞彙 | 讀專案安裝的 `adf-tech` 網站副本中的術語表（與官方操作台同一份資料）；對話中的 ADF 術語自動加虛線，滑過看解釋 | 否 |
| 本次異動 | Git 分頁列出尚未提交的檔案（新增、修改、刪除），點檔名看內容、點「差異」看與最後一次提交的比較，可請 AI 白話說明差異。AI 回覆中只寫檔名（例如 `design.md`）或 `file://` 路徑時，也會在專案中找到檔案；刪除的檔案可以看刪掉的內容 | 只有「請 AI 說明」會用 |
| 提交與推送提醒 | 有未提交的檔案或未推送的提交時，在輸入框上方提醒，按「請 AI 協助提交／推送」由 AI 先說明內容、等你確認後再執行（不可強制推送） | 是 |
| 右側面板寬度 | 拖曳面板左緣的細線調整寬度（320px 起，最寬到視窗寬度減 240 再減 360；視窗小於 1100px 不顯示拖曳線），放開後記住（所有專案共用）；「⤢ 展開」讓面板蓋住對話區，按「⤡ 還原」或 Esc 回到原寬度 | 否 |
| 帶入對話 | Git 分頁的變更檔案可勾選，按「帶入對話」（未勾選為「全部帶入」）把 `請協助處理下列檔案（目前的修改見 git diff）：` 加每個檔案的 `@相對路徑（修改／新增／刪除）` 放進輸入框；檔案檢視的「帶入對話」帶目前檔案，有選取文字時帶 `@路徑` 第 n～m 行與引用（選取超過 4,000 字只帶行號；預覽中選取的文字若在檔案中出現不只一次，只引用、不給行號）。只放進輸入框，**不會自動送出**，你可以先修改再送 | 否 |
| 呼叫 ADF Skill | 輸入框開頭打 `/`（或按旁邊的「Skill」按鈕）開出本專案的 ADF Skill 清單（`adf-` 開頭），可輸入過濾、上下鍵與 Enter 選擇、Esc 關閉；PM、SA 只列出自己角色使用的 Skill，輸入其他 Skill 時不送出並說明該由誰負責（分工提示，不是權限；對照在 `adf_desktop/roles.json`）；選定後輸入框為 `/<skill 名稱> `，補上說明再送出（不會自動送出）。用 Skill 開頭的訊息不併入釘選的補充詞，補充詞會留到下一則訊息並提示。報表可用 `/adf-report` 從對話更新 | 是 |
| 我的 Skill（個人補充包） | 左下角「設定」的「🧩 我的 Skill」：把自己常用的工作步驟（例如客戶回覆信、週報）做成 Skill，跨專案使用；存在 `~/.adf-desktop/packs/`，不寫進專案。可以從範本建立、匯入 zip 或資料夾、匯出 zip 給同事，並設定適用的角色與專案。對話中 AI 會自動使用，也可以輸入 `/<補充包>:<Skill>`，使用時顯示 🧩。補充包只能有 `skills/`：帶 hook、MCP、`allowed-tools`、`` !`指令` `` 等會自動執行或放寬授權的內容一律拒絕，每則訊息前重新檢查。非 Claude 的 AI 以讀檔方式使用 | 是 |
| 快捷按鈕 | 依角色顯示不同的按鈕；⚙ 可以隱藏、排序、新增自己的按鈕。團隊可以用 https 網址統一更新按鈕、常用文字、角色說明與議題單表單（環境參數 `ADF_DESKTOP_QUICK_URL`，或在 ⚙ 裡設定；發布前用 `python -m adf_desktop.remote_quick check <檔案>` 檢查格式） | 是 |
| 常用文字 | 自己常打的句子與格式，跨專案使用；輸入框旁的按鈕或 Ctrl／⌘＋; 插入，可以匯出給同事 | 否 |
| 跨專案總覽（PM） | 彙總加入 App 的所有專案：進度、阻擋、等待確認、議題單數與逾期、本機落後多少；「全部更新」只做不需要合併的更新。可以再請 AI 說明或寫週報草稿 | 否（請 AI 說明時才用） |
| 專案清單 | 左側可搜尋專案名稱或上層資料夾（Ctrl／⌘＋K，↑↓ 選擇、Enter 切換）、釘選常用專案在最上面；開啟 App 時回到上次使用的專案；「＋ 新增」加入專案 | 否 |
| 設定 | 左下角：我的名字、我的角色、議題單進度回填、我的 Skill、環境資訊。AI、模型、對話方式、匯出對話在標題列的「設定 ▾」 | 否 |
| 收件匣 | 左側「收件匣 n」（原「我的待辦」）：n 是未讀張數（0 不顯示數字；沒有設定 GitLab 不顯示；查詢失敗保留上次結果並顯示灰色）。點開依分組列出議題單：所有人有「指派給我」（還沒確認的單標「尚未確認」並排在最後）、「提到我」（GitLab 待辦中留言 @ 你、未關閉的單）、「我提出的」（你建立、未關閉的單）；SA 另有「待確認」；PM 另有「待確認」「待分派」（已確認但沒有負責人）「異常關閉」（已關閉但狀態不是待驗收／已結案／不處理，最近 90 天）。後三組只查加入 App 的專案（最多 30 個）。單在上次看過之後有更新（新留言、改狀態、改內容）就標「● 新」；開啟詳細視窗就算看過，也可以按「全部標為已讀」。第一次使用時現有的單都當成已讀。視窗有焦點時每 3 分鐘、沒有焦點時每 10 分鐘更新，切回 App、連線後與處理議題單後也會更新。點一列開詳細視窗處理，專案不在 App 清單中也能開。「提到我」的 GitLab 待辦要到 GitLab 標為完成才會消失 | 否 |
| 推送後的議題單建議 | 推送成功後，App 看這次推送的提交（最多 50 個）訊息中的 `Refs #n`（不分大小寫、同單號只列一次；`group/proj#n` 不處理），列出這些議題單與建議的下一步按鈕（不會建議會關閉議題的動作，結案仍照原流程由提出人或 PM 驗收後按）。按下才寫入 GitLab，預設留言「已推送 <分支> 的 <n> 個提交：<短 hash 清單>」可修改或刪除 | 否 |
| 對話方式 | 個人偏好：詳細程度、表格或條列、先講結論、用詞白話程度、一次問一題或一次列全部、是否附 ADF 說法、結尾是否建議下一步，加上自由補充。內建「精簡結論」「表格整理」「逐步引導」「工程細節」四個範本（依角色預設），可另存自己的版本；工具列隨時切換，下一則訊息生效。只存在自己電腦，ADF 的限制一律優先 | 否 |
| 對話 | 依使用者角色（PM／SA／測試／工程師）調整說法；把日常說法對應成 ADF 說法（Work Type、Intent、Module、Skill）；說明下一步由誰做 | 是 |

AI 預設**唯讀**：只能讀檔與執行 ADF 唯讀工具；寫檔要先開「允許修改檔案」。

輸入框下方的「AI 操作授權」決定 AI 執行指令或修改檔案前要不要先問你：

| 選項 | 行為 |
|---|---|
| 依角色（預設） | 工程師＝非危險操作自動通過；其他角色＝每次詢問 |
| 每次詢問 | 只有讀取類指令（`ls`、`cat`、`git status`、ADF 唯讀工具等）自動通過，其他都會先問 |
| 非危險操作自動通過 | 一般指令（測試、建置等）與修改檔案直接進行；寫檔仍要開啟「允許修改檔案」，寫到專案外或 ADF 管理的路徑仍會問 |

**危險操作在任何模式都會先問**，詢問卡片會標出原因：刪除檔案、改變 Git 紀錄（commit、reset、checkout、merge 等）、安裝或執行外部套件（`npm install`、`npx`、`pip` 等）、送資料到網路、`sudo`、修改權限、結束程式、連線到其他電腦、讀取帳號密碼（`~/.ssh`、`.env` 等）。規則在 `adf_desktop/agents/runner.py` 的 `DANGER`。

提交（`git commit`）與推送（`git push`）屬於危險操作，只在你要求時由 AI 進行，每次都會在畫面上詢問。

以下事項在任何模式都一律拒絕：強制推送（`--force`）與刪除遠端分支、`rm -r`／`rm -f`、改 `.adf/` 與 `skills-lock.json`、開啟報表網頁（AI 只能用 `--json`）；AI 也不能把任何 Review／Stage 改成 `APPROVED`。

## 可切換的 AI

| AI | 接法 | 需要 |
|---|---|---|
| Claude Code | Claude Agent SDK | `claude` 已登入（訂閱或 `ANTHROPIC_API_KEY`） |
| Codex | ACP：`npx -y @zed-industries/codex-acp` | Codex CLI 已登入 |
| Antigravity（agy） | ACP：`agy acp` | agy 已登入；唯讀時切到 plan 模式 |
| Gemini CLI | ACP：`gemini --acp` | Google 帳號仍可使用 Gemini CLI |
| Grok | ACP：`grok --acp` | 支援 ACP 的 Grok CLI（指令依實際安裝調整） |
| 模擬 | 不連 AI | 練習與自動化測試用 |

找不到執行檔的 AI 會顯示「未安裝」。

### 登入引導

App 啟動與切換 AI 時會檢查登入狀態（不送提問、不耗額度）：Claude 用 `claude auth status`、agy 用 `agy usage`、Codex 用 `codex login status`，沒有檢查指令的 ACP agent 只建立連線不送提問。AI 選單旁的標示顯示「已登入／未登入／無法使用」。

未登入時（切換 AI、送出訊息，或對話中途登入過期）會開啟登入引導，提供四個方案：

1. **自己在終端機登入一次（建議）**：逐步說明、複製指令、「開啟終端機登入」（macOS 開 Terminal、Windows 開 cmd 執行登入指令），回到 App 自動重新檢查；成功後可一鍵重送剛才沒送出的訊息，不用重開 App。
2. **改用其他已登入的 AI**。
3. **先做不需要 AI 的事**：進度、待確認、Git、詞彙照常可用，或切到模擬練習。
4. **請工程師或 IT 協助**：一鍵複製求助訊息（AI 名稱、狀態、錯誤訊息、登入指令，不含帳密），並說明 API 金鑰等替代做法。

登入一律在使用者自己的終端機與瀏覽器完成，App 不經手也不儲存帳號密碼或金鑰。在 `agents.json` 可為自訂 AI 設定 `status_cmd`、`logged_out_match`、`login_cmd`、`login_steps`、`alt`。要改啟動指令或加入其他 ACP agent，建立 `~/.adf-desktop/agents.json`：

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

## 打包成 Mac App

```bash
packaging/build_mac.sh            # 產生 dist/ADF Desktop.app
packaging/build_mac.sh --install  # 另外安裝到 ~/Applications（已存在的舊版移到垃圾桶）
```

- 內嵌 Python：[python-build-standalone](https://github.com/astral-sh/python-build-standalone) 的 3.12（Apple Silicon），第一次打包時下載並以固定的 SHA256 核對，快取在 `packaging/.cache/`。使用者不需要另外安裝 Python。
- 套件從專案的 `.venv` 複製（先執行 `.venv/bin/pip install -r requirements.txt`），打包時不另外下載；Claude Agent SDK 內附 Claude CLI，所以 App 約 510 MB。
- **不包含 Node.js 與 Git**：仍需安裝在系統上。從 Finder 開啟時，啟動器會讀登入 shell 的 PATH（最多等 5 秒），所以 Homebrew、nvm 安裝的 node 與 AI CLI 都找得到。
- 執行記錄在 `~/.adf-desktop/logs/app.log`。
- 只有 ad-hoc 簽章，適合在自己的電腦使用；給別人時對方第一次要在 Finder 按右鍵選「打開」。正式發佈需要 Apple 開發者簽章與公證。
- 打包後的 App 也能跑畫面自測：`ADF_DESKTOP_SELFTEST=st.json "dist/ADF Desktop.app/Contents/MacOS/ADF Desktop" <暫存 clone> --agent mock`。

## 打包成 Windows 安裝程式

需要：Windows x64、PowerShell 7（`pwsh`）、[Inno Setup 6](https://jrsoftware.org/isinfo.php)（`winget install JRSoftware.InnoSetup`，可加 `--scope user`）、能連網（python.org、PyPI）；執行 pip 用的 Python 預設是專案的 `.venv`（或 `-Python <路徑>` 指定）。

```powershell
pwsh packaging\build_win.ps1
```

- 產物：`dist\win\ADF Desktop\`（App 資料夾）與 `dist\ADF-Desktop-Setup-0.1.0.exe`（約 137 MB；App 資料夾約 377 MB，主要是 Claude Agent SDK 內附的 `claude.exe`）。
- 內嵌 Python：python.org 官方的 Windows embeddable `python-3.12.10-embed-amd64.zip`（3.12 最後一個有 Windows 二進位檔的版本），以固定的 SHA256 核對，快取在 `packaging\.cache\`；`python312._pth` 加入 `Lib\site-packages` 與 `import site`。
- 套件：`pip install -r requirements.txt --target … --platform win_amd64 --python-version 3.12 --only-binary=:all:` 取得 3.12／win_amd64 的 wheel，不從 `.venv` 複製；只有 sdist 的純 Python 套件（目前是 `proxy-tools`）先用 pip 建成 wheel。不含 pip、setuptools。
- App 資料夾根目錄的 `adf-desktop.bundled` 是內嵌模式標記（`tools.is_bundled()`）：工作列身分、記錄寫到 `~\.adf-desktop\logs\app.log`、啟動時檢查 Git／Node.js。
- 安裝程式只裝給目前使用者（`%LOCALAPPDATA%\Programs\ADF Desktop`，不需要管理員權限），捷徑執行 `python\pythonw.exe -s -m adf_desktop`。安裝精靈是繁體中文；語系檔 `packaging/languages/ChineseTraditional.isl` 取自 Inno Setup 官方原始碼，需要 Inno Setup 6.5.0 以上。
- **未簽章**：第一次執行會出現 SmartScreen；正式發佈需要公司的程式碼簽章憑證。
- 安裝後的 App 也能跑畫面自測：`$env:ADF_DESKTOP_SELFTEST='st.json'; & "$env:LOCALAPPDATA\Programs\ADF Desktop\python\python.exe" -s -m adf_desktop --agent mock`。

### 給同事的安裝說明

1. 下載 `ADF-Desktop-Setup-0.1.0.exe`，按兩下執行。
2. 出現「Windows 已保護您的電腦」時，按「**其他資訊**」→「**仍要執行**」（安裝程式沒有數位簽章）。
3. 依畫面按「Next」→「Install」。只裝給自己，**不需要管理員權限**；可勾選建立桌面捷徑。
4. 從開始功能表開啟「ADF Desktop」。
5. 畫面上方出現「這台電腦缺少 Git／Node.js」時，按「**自動安裝**」：App 會從官方網站下載並裝到 `%LOCALAPPDATA%\ADF Desktop\tools\`，只給 App 使用，不影響電腦上其他程式。公司網路擋下載時，依畫面上的連結自己安裝，再重開 App。
6. 視窗打不開（多半是舊版 Windows 10 沒有 WebView2）：到微軟網站下載安裝「Microsoft Edge WebView2 Runtime」的 Evergreen 版本，再開一次。
7. 有問題時，把記錄檔 `%USERPROFILE%\.adf-desktop\logs\app.log` 傳給工程師。
8. 解除安裝：「設定 → 應用程式」找到 ADF Desktop。設定、專案清單（`~\.adf-desktop\`）、登入資訊與 App 裝的 Git／Node.js 都會保留。 解除安裝後，`%LOCALAPPDATA%\Programs\ADF Desktop` 可能留下空資料夾或 `unins000.exe`，確認沒有要用的檔案後可以手動刪除。

## 測試

```bash
.venv/bin/python -m unittest discover -s tests -v
```

需要 `../ADF-sample-`（或以 `ADF_SAMPLE` 指定已安裝 ADF 的專案）；clone、回應紀錄等寫入動作都在暫存的 clone 副本上做，不會改動 sample。ACP 流程以 `tests/fake_acp_agent.py` 離線驗證（權限拒絕強制推送、自動允許唯讀指令、唯讀時拒絕編輯並切 plan 模式、提問轉按鈕）。

畫面自動化測試（模擬 AI 跑完一輪，結果寫入 JSON）：

```bash
ADF_DESKTOP_SELFTEST=selftest.json .venv/bin/python -m adf_desktop <專案目錄> --agent mock
```

加上 `ADF_DESKTOP_SELFTEST_EDIT=1` 會另外測試 md 編輯（點回覆中的路徑 → 預覽 → 同頁錨點 → 編輯 → 儲存 → 衝突提示、已核准文件的確認）與 1360／1040 寬的版面。這一步會在專案中建立再刪除 `docs/adf-desktop-selftest.md`，**只對暫存 clone 使用**。結果中的 `dialogs` 是自測時攔下的 `alert`／`confirm`，`console_errors` 是畫面的 JS 錯誤。

加上 `ADF_DESKTOP_SELFTEST_CHANGES=1` 會測試本次異動（提醒列、Git 分頁變更清單、差異、請 AI 說明、只寫檔名的連結、刪除的檔案）：會暫時修改、刪除、新增專案中的檔案再還原，**只對暫存 clone 使用**。

加上 `ADF_DESKTOP_SELFTEST_OFFSCREEN=1` 會把視窗移到螢幕外執行，不擋畫面。自測期間視窗不能最小化，否則對話框與版面不會更新，會誤判失敗；結果的 `hidden_count` 不是 0 表示視窗曾經看不見。

加上 `ADF_DESKTOP_SELFTEST_UPDATE=1` 會測試 ADF 版本列與一鍵更新，**只在 `ADF_FRAMEWORK_REPO` 指向假的 repo 時執行**（不連網、不跑官方腳本）。假 repo 的更新腳本只改專案的 `skills-lock.json`，自測結束時還原。專案必須通過 `project.mjs VERIFY` 且 `skills-lock.json` 沒有未提交修改（sample 的 clone 需要先處理，見 `docs/design.md` 12.8.3）：

```bash
.venv/bin/python tests/fake_framework.py /tmp/adf-fw   # 印出 file:///tmp/adf-fw
ADF_FRAMEWORK_REPO=file:///tmp/adf-fw ADF_DESKTOP_SELFTEST_UPDATE=1 ADF_DESKTOP_HOME=/tmp/adf-home \
  ADF_DESKTOP_SELFTEST=selftest.json .venv/bin/python -m adf_desktop <暫存 clone> --agent mock
```

版本來源固定是 `https://github.com/chungtsai/adf-framework`；`ADF_FRAMEWORK_REPO` 只供測試使用（指向假 repo），不是使用者設定。

### 在 App 處理議題單

點議題單卡片開詳細視窗：上方顯示狀態、GitLab 開啟／關閉、負責人（沒有則「未指派」）、提出人，「異常關閉」與「Issue 未關閉」另外標示。下方動作列只列這張單目前可以走的下一步（PM、SA 把確認類按鈕放前面，工程師把處理類放前面；角色只影響排列，不限制誰能按，能不能做以 GitLab 專案權限為準），右側有「指派…」「留言…」（Issue 已關閉時隱藏）。按動作按鈕會在視窗內展開留言框，標示必填或選填，必填且空白時不能送出，按「送出」才寫入 GitLab；送出中所有按鈕停用。

| 目前狀態 | 按鈕（留言） |
|---|---|
| 待確認 | 確認（選填，可同時選負責人）、退回補充（必填）、不處理（必填，關閉 Issue） |
| 退回補充 | 重新送出（選填）、不處理（必填） |
| 已確認 | 開始處理（選填；沒有負責人時指派給自己）、不處理（必填） |
| 處理中 | 等待中（必填）、完成，請驗收（選填） |
| 等待中 | 繼續處理（選填） |
| 待驗收 | 驗收結案（選填，關閉 Issue）、退回處理（必填） |
| 已結案／不處理 | 重新開啟（必填）；Issue 仍開著時另有「補上關閉」 |
| 異常關閉 | 重新開啟（維持狀態）、確認結案 |
| 狀態不明 | 修正狀態（選 8 個狀態之一） |

- 衝突：送出時帶著開啟視窗時看到的更新時間；這張單在那之後被別人改過，就不寫入，顯示「這張單剛被別人改過，已重新載入，請再確認一次」並重讀詳細內容，請再確認一次。指派與單純留言不做這個檢查。
- 部分成功：狀態先改、留言後送。狀態已改但留言失敗時，顯示「狀態已改，留言沒有送出」，留言文字留在框內，改為只送留言（Issue 已關閉時不能在 App 留言，請到 GitLab 補上）。
- 其他錯誤（權限不足、連線問題等）顯示原因並保留輸入的文字，可以再送。
- 編輯內容：待確認、退回補充且 GitLab 開啟中的單，動作列有「編輯內容…」，可以改類型、標題、說明（附件連結請保留在說明中，新附件請到 GitLab 上傳）。說明最後一行給程式讀的資料區塊會保留；有人在 GitLab 網頁上改壞時，儲存時依標籤重建。改類型會同時換掉舊的 `adf-type::` 標籤。被別人先改過時會重新讀取，並把你剛才輸入的內容帶回表單。

### 議題單設定

「議題單」分頁 →「設定 ▾」→「議題單設定」：設定這個 GitLab 專案的單號前綴（例如 `REQ`，看板與詳細視窗顯示為 `REQ-128`，搜尋 `REQ-128` 或 `#128` 都找得到；提交訊息仍寫 `Refs #128`）與各類型的處理天數（預設問題 3 天、需求 20 天、其他 2 天）。設定存在專案的「設定用 Issue」：帶 `adf::config` 標籤的機密 Issue「ADF Desktop 議題單設定（請勿關閉）」，第一次按「儲存」時建立並鎖定討論，之後的修改留在這張 Issue 的歷史；請不要關閉或手動改它最後一行的設定區塊。

- 未完成（待確認、退回補充、已確認、處理中、等待）的單，建立後超過該類型的處理天數，卡片標示「逾期 n 天」。
- 沒有設定單、設定區塊讀不到或格式錯誤時用內建預設，看板上方與設定畫面說明原因；有多張設定單時用最早建立的一張並提示。
- 存檔前會重新讀取，設定被別人改過就重新載入請你再確認；沒有權限修改時畫面改唯讀並顯示「需要 Developer 以上權限，請 Maintainer 調整」。

### 議題單與安裝畫面的自測

畫面自測在 `ADF_DESKTOP_SELFTEST_GITLAB` 流程後面加跑 `steps.tickets` 與 `steps.ticket_actions`（詳細視窗的處理按鈕：待確認 → 退回補充 → 重新送出 → 確認 → 開始處理 → 完成 → 驗收結案、衝突、指派、留言、修正狀態、留言內的 HTML 不執行）：建一個 `origin` 指向假 GitLab 的暫存專案（尚未安裝 ADF），檢查安裝畫面（非工程師的說明、工程師的按鈕與確認對話框、「安裝未完成」的還原說明；**不執行安裝**），再檢查議題單分頁（未連線、看板 9 欄與各欄張數、篩選、提出需求（不加附件，自測無法操作系統的檔案選擇視窗）、詳細視窗不執行假造的 `<img onerror>`、1360／1040 寬沒有整頁橫向捲動）。假 GitLab 單獨啟動時（`python tests/fake_gitlab.py`）預先放了議題單資料（`g/p1`，13 張議題單與 1 張一般議題）；安裝畫面需要 `ADF_FRAMEWORK_REPO` 指向 `tests/fake_framework.py` 建立的假 repo，避免連到 GitHub。結束時暫存專案會移除、GitLab 連線會中斷。

同一段另跑 `steps.my_todos`（先查一次建立未讀基準 → 建一張指派給自己的單 → 「收件匣」未讀數、「指派給我」分組的「● 新」與「尚未確認」 → 點一列開詳細視窗並變成已讀）與 `steps.push_followup`（假 GitLab 不收 git push，所以用合成的推送結果呼叫畫面的推送後流程：列出 `Refs #<n>` 的單與建議按鈕、預設留言，按鈕只開啟處理表單，不寫入）。

自動回填進度記在 `steps.tickets` 的 `sync_*`：以假的本機報告對應新建的議題單，檢查看板上方的提示、勾選與取消、寫到假 GitLab 的留言與標籤、「最後同步」、「繼續處理」後不改回等待、「這次略過」、「自動回填」與簽核後自動改回處理中。假 GitLab 沒有 git 服務，所以 fetch 只驗證失敗時的提示，之後的步驟暫時把同步檢查換成固定結果；**fetch 成功與真的 GitLab 不在這段自測內**。留言時間用假 GitLab 專用的 `PUT /api/v4/fake/now` 設定。結束時還原設定、略過紀錄與同步檢查。

### GitLab 取得專案

`tests/test_gitlab.py` 測試 GitLab 連線、專案清單、git 帶 token、clone、推送與 App 對畫面的介面：以 `tests/fake_gitlab.py`（本機假 GitLab）與記憶體鑰匙圈進行，不連真的 GitLab、不動系統鑰匙圈。

相關環境參數：

- `ADF_DESKTOP_GITLAB_URL`：GitLab 位址（例如 `https://gitlab.example.com`），優先於設定畫面；設定後位址在畫面上唯讀。
- `ADF_DESKTOP_CA_FILE`：公司 CA 憑證（PEM）。macOS 內嵌的 Python 連內網 GitLab 需要；Windows 通常不需要，Git 的 schannel 也不會用它。
- `ADF_DESKTOP_TEST_ALLOW_HTTP=1`：只給測試用，讓 GitLab 位址可以是 `http://127.0.0.1` 或 `http://localhost`。

畫面自測（不需要專案）：先啟動假 GitLab，再設 `ADF_DESKTOP_SELFTEST_GITLAB=<假 GitLab 網址>` 執行。流程是開啟對話框 → 連線區塊 → 填 token 連線 → 清單 50 列 → 搜尋 → 載入更多 → 連線設定與測試連線 → 關閉，結果在 JSON 的 `steps.gitlab`；結束時中斷連線並刪除鑰匙圈項目。沒有專案時其餘步驟會略過。

```bash
.venv/bin/python tests/fake_gitlab.py        # 印出網址，Ctrl+C 結束；token 是 glpat-good；內有預先放好的議題單
.venv/bin/python tests/fake_framework.py /tmp/adf-fw   # 印出 file:///tmp/adf-fw（安裝畫面的版本來源）
ADF_FRAMEWORK_REPO=file:///tmp/adf-fw ADF_DESKTOP_TEST_ALLOW_HTTP=1 ADF_DESKTOP_GITLAB_URL=<網址> ADF_DESKTOP_SELFTEST_GITLAB=<網址> \
  ADF_DESKTOP_HOME=/tmp/adf-home ADF_DESKTOP_SELFTEST=selftest.json .venv/bin/python -m adf_desktop --agent mock
```

請務必用暫存的 `ADF_DESKTOP_HOME`，避免動到自己的設定。

自測會實際送出一筆待確認事項的回應（寫入專案的 `.adf-desktop/responses.jsonl`），請用 sample 的暫存 clone，並以 `ADF_DESKTOP_HOME` 指到暫存資料夾。

## 資料位置

| 位置 | 內容 | 提交 git |
|---|---|---|
| `~/.adf-desktop/`（`ADF_DESKTOP_HOME` 可改） | 專案清單、設定（含個人對話方式）、`agents.json`、匯出的報表、`settings.json`（含 `panel_width` 面板寬度） | — |
| `~/.adf-desktop/cache/versions.json`、`cache/<tag>/` | ADF 版本清單與相容性快取、下載的官方更新腳本 | — |
| `~/.adf-desktop/logs/` | ADF 更新記錄（最近 50 份） | — |
| `~/.adf-desktop/backups/` | 在 App 內編輯 md 時，儲存前的版本（每個檔案保留最近 20 份） | — |
| `~/.adf-desktop/clips/<專案路徑雜湊>.json` | 個人的補充詞（用在回應時，內容才隨回應寫入專案） | — |
| `<專案>/.adf-desktop/responses.jsonl` | 待確認事項的回應紀錄 | 是（團隊共用） |
| `<專案>/.adf-desktop/discussions/` | 「匯出對話」的 Markdown | 依團隊決定 |

PoC 程式保留在 `poc/`。
