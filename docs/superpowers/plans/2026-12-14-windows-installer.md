# Windows 安裝程式 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 產生給 PM、SA 用的 Windows 安裝程式（內嵌 Python embeddable，只裝給目前使用者），App 啟動時缺 Git／Node.js 可一鍵協助安裝。

**Architecture:** 執行期的工具管理放在新模組 `adf_desktop/tools.py`（偵測、PATH 與環境、下載核對解壓）；`__main__.py` 在 Windows 內嵌模式設定工作列身分、記錄與 PATH；`app.py`＋UI 提供「缺少 Git／Node.js」提示與自動安裝；`packaging/build_win.ps1`＋`packaging/adf-desktop.iss` 組出 App 資料夾並以 Inno Setup 產生安裝程式。

**Tech Stack:** Python 3.12 stdlib（`urllib`、`hashlib`、`tarfile`、`zipfile`、`ctypes`）、pywebview（WebView2）、PowerShell 7、Inno Setup 6。

**Spec:** `docs/design.md` 13.13。

## Global Constraints

- 畫面文字、提交訊息用繁體中文；提交訊息結尾空一行加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- 只裝給目前使用者：`PrivilegesRequired=lowest`，安裝到 `%LOCALAPPDATA%\Programs\ADF Desktop`；不需要管理員權限；不改系統 PATH。
- 工具資料夾：`%LOCALAPPDATA%\ADF Desktop\tools\git\`、`%LOCALAPPDATA%\ADF Desktop\tools\node\`。解除安裝不刪它、不刪 `~\.adf-desktop\`、不刪鑰匙圈。
- Git 用 git-for-windows 官方的完整可攜版 `Git-<版本>-64-bit.tar.bz2`（含 bash，不用 MinGit）；Node.js 用 nodejs.org 官方 LTS `node-v<版本>-win-x64.zip`；Python 用 python.org `python-3.12.x-embed-amd64.zip`。版本、網址、SHA256 固定寫在程式或腳本裡，以官方發佈頁／`SHASUMS256.txt` 為準。
- 下載只限固定的 https 網址＋SHA256 核對；不符就刪除、不解壓。解壓前檢查每個項目都在目標資料夾內（防路徑穿越、拒絕絕對路徑與連結）。先解到暫存資料夾、成功後再改名；失敗不留半套。不執行下載的程式。
- App 用自己裝的 Git 時，只對 App 設 `CLAUDE_CODE_GIT_BASH_PATH=<tools>\git\bin\bash.exe` 與 `GIT_CONFIG_COUNT=1`、`GIT_CONFIG_KEY_0=http.sslBackend`、`GIT_CONFIG_VALUE_0=schannel`。
- 工作列身分 `AppUserModelID = local.adf-desktop`；記錄 `~\.adf-desktop\logs\app.log`，超過 5,000,000 bytes 時改名為 `app.log.1`。
- 版本 `0.1.0`；安裝程式檔名 `ADF-Desktop-Setup-0.1.0.exe`，放在 `dist\`。
- 安裝程式未簽章；文件寫清楚 SmartScreen「其他資訊 → 仍要執行」。
- 測試不連外網（下載用本機假的 HTTP 伺服器）。這台機器記憶體少、很慢：一次只跑一個測試指令；不動、不提交 `docs/` 下的 `.pptx`／`.docx`／`~$` 檔；`dist/`、`packaging/.cache/` 不提交。
- 不 push、不 merge（由控制者在最後處理）。

## Review Focus

1. 壓縮檔內有 `../x` 或絕對路徑、符號連結 → 拒絕、目標資料夾不變。→ Task 1 `test_extract_rejects_traversal`。
2. 下載中斷或 SHA 不符 → 不留半套 `tools\git`，下次可重試。→ Task 1 `test_sha_mismatch_leaves_nothing`、`test_extract_failure_leaves_nothing`。
3. 系統已有 git／node → 不提示、不改 PATH 順序以外的東西；只有 App 自己裝的才設 bash 路徑與 schannel。→ Task 1 `test_env_only_for_own_git`。
4. 內嵌模式啟動時 stdout/stderr 為 None（pythonw）→ 不當掉、寫入 app.log。→ Task 1 `test_bundled_logging`。
5. 安裝後從捷徑啟動、解除安裝不刪使用者資料。→ Task 3 建置驗證。

---

### Task 1: 工具管理模組與啟動設定

**Files:**
- Create: `adf_desktop/tools.py`
- Modify: `adf_desktop/__main__.py`
- Test: `tests/test_tools.py`

**Interfaces:**
- Produces:
  - `TOOLS: dict[str, dict]`：`"git"` 與 `"node"`，各含 `version`、`url`、`sha256`、`size`（約略，畫面顯示用）、`kind`（`"tar.bz2"`／`"zip"`）、`bin`（相對於工具資料夾、要加進 PATH 的子資料夾清單：git 為 `["cmd", "bin"]`；node 為 zip 內頂層資料夾本身）。實作時從官方發佈頁查定版本與 SHA256，寫進程式並在報告列出來源網址。
  - `tools_root() -> Path`（`%LOCALAPPDATA%\ADF Desktop\tools`；測試可用環境變數 `ADF_DESKTOP_TOOLS_DIR` 覆寫）。
  - `own_paths() -> list[str]`（已安裝的 App 自用工具的 bin 路徑）。
  - `apply_env(environ: dict = os.environ) -> None`：把 `own_paths()` 加到 PATH 最前面（不重複）；App 自己有 git 時設 `CLAUDE_CODE_GIT_BASH_PATH` 與 `GIT_CONFIG_*`（已有 `GIT_CONFIG_COUNT` 時接在後面，不覆蓋）；內嵌模式時另把 `claude_agent_sdk\_bundled` 加到 PATH。
  - `missing() -> list[str]`（`"git"`、`"node"` 中 `shutil.which` 找不到的）。
  - `install(name: str, progress: Callable[[str, int, int], None]) -> None`：下載（`urllib`，系統代理與 Windows 憑證存放區）→ 核對 SHA256 → 解壓到 `tools_root()/.tmp-<name>` → 改名為 `tools_root()/<name>`（已存在時先改名舊的、成功後刪除）→ `apply_env()`。錯誤以 `ToolError(kind, message)` 拋出，kind：`network`、`sha_mismatch`、`bad_archive`、`io`。progress 的階段 `"download"`／`"extract"`。
  - `is_bundled() -> bool`（Windows 且 `sys.prefix` 下有 `pythonw.exe`，且 `sys.prefix` 的上一層有 `adf_desktop` 安裝標記檔 `adf-desktop.bundled`）。
- `__main__.py`：內嵌模式（`is_bundled()`）時：`SetCurrentProcessExplicitAppUserModelID("local.adf-desktop")`（失敗忽略）；stdout／stderr 改寫到 app.log（含輪替與啟動時間行）；任何模式都呼叫 `tools.apply_env()`；保留既有的 macOS `ADF_DESKTOP_BUNDLED` 處理。

- [ ] **Step 1: 寫失敗的測試**（`tests/test_tools.py`，以 `http.server` 在背景執行緒提供測試用的 zip 與 tar.bz2，`ADF_DESKTOP_TOOLS_DIR` 指向暫存資料夾，`TOOLS` 以 `unittest.mock.patch.dict` 換成本機網址與正確雜湊）：
  - `test_install_zip_and_paths`：安裝 node 假 zip → `tools_root()/node` 存在、`own_paths()` 含其 bin、`apply_env` 後 PATH 第一項是它、重複呼叫不重複加入。
  - `test_install_tar_bz2_git_env`：安裝 git 假 tar.bz2（含 `cmd/git.exe`、`bin/bash.exe` 空檔）→ `apply_env` 後 `CLAUDE_CODE_GIT_BASH_PATH` 指向 bash、`GIT_CONFIG_KEY_0 == "http.sslBackend"`、`GIT_CONFIG_VALUE_0 == "schannel"`；原本已有 `GIT_CONFIG_COUNT=1` 時新設定放在索引 1。
  - `test_env_only_for_own_git`：沒有安裝 App 自己的 git → 不設 `CLAUDE_CODE_GIT_BASH_PATH`、不設 `GIT_CONFIG_*`。
  - `test_sha_mismatch_leaves_nothing`：雜湊錯 → `ToolError(kind="sha_mismatch")`、`tools_root()` 下沒有 `git`、沒有 `.tmp-*`、暫存下載檔已刪。
  - `test_extract_rejects_traversal`：zip 內有 `../evil.txt`、tar 內有絕對路徑與符號連結 → `bad_archive`、目標外沒有檔案、沒有半套。
  - `test_extract_failure_leaves_nothing`：壞掉的壓縮檔 → `bad_archive`、沒有半套；之後用正確檔可以再裝成功。
  - `test_reinstall_replaces`：已裝舊版再裝 → 新內容、舊的被移除。
  - `test_network_error`：伺服器回 404／連不上 → `ToolError(kind="network")`，訊息含「無法下載」，不含網址以外的機密。
  - `test_progress_called`：progress 收到 `download` 與 `extract`，下載的位元組遞增。
  - `test_missing`：以 `patch("shutil.which")` 控制 → 回傳缺少的名稱。
  - `test_bundled_logging`：以暫存資料夾模擬內嵌結構呼叫 `__main__` 中抽出的 `setup_bundled(home)`（stdout/stderr 為 None）→ 寫入 app.log；檔案超過 5,000,000 bytes 時先改名為 app.log.1。
- [ ] **Step 2: 跑測試確認失敗**：`.venv/Scripts/python.exe -m unittest tests.test_tools -v`。
- [ ] **Step 3: 實作** `tools.py` 與 `__main__.py`（把內嵌模式的設定抽成 `setup_bundled(home: Path)` 方便測試）。
- [ ] **Step 4: 跑測試確認通過**：同上 → OK。
- [ ] **Step 5: Commit**：`工具管理：偵測與協助安裝 Git／Node.js、Windows 內嵌模式的工作列身分與記錄`

### Task 2: 缺少 Git／Node.js 的提示與自動安裝（App 與畫面）

**Files:**
- Modify: `adf_desktop/app.py`、`adf_desktop/ui/app.js`、`adf_desktop/ui/index.html`、`adf_desktop/ui/style.css`
- Test: `tests/test_tools.py`（`ApiToolsTest`）

**Interfaces:**
- Consumes: Task 1 的 `tools.missing`、`tools.install`、`tools.TOOLS`、`ToolError`。
- Produces：
  - `Api.tools_status() -> {missing: [..], windows: bool, items: [{name, label, version, size_mb}]}`（`label`：「Git」「Node.js」）。只有 Windows 時 `missing` 才可能非空（其他平台回空清單）。
  - `Api.tools_install(names: list[str]) -> {ok: True} | {error, kind}`：在背景執行，逐一安裝；進度以既有的事件機制送到畫面（比照 `adf_install` 的 job 事件），事件 `tools_progress {name, phase, done, total}` 與 `tools_end {ok, error?, kind?, missing}`；同時只能有一個安裝在跑（`kind: "busy"`）；名稱不在 `TOOLS` → `kind: "invalid"`。
  - 既有 `get_init` 的 `env.node`／`env.git` 在安裝完成後由畫面重新讀取。

- [ ] **Step 1: 寫失敗的測試**：`test_status_non_windows_empty`（`patch("os.name","posix")` 或抽出平台判斷）、`test_install_invalid_and_busy`、`test_install_emits_progress_and_end`（以 Task 1 的假伺服器）、`test_install_error_event`（SHA 不符 → `tools_end.ok == False`、`kind == "sha_mismatch"`）。
- [ ] **Step 2: 跑測試確認失敗**：`.venv/Scripts/python.exe -m unittest tests.test_tools -v`。
- [ ] **Step 3: 實作 Api**。
- [ ] **Step 4: 畫面**：啟動後呼叫 `tools_status`；`missing` 非空時在主畫面上方顯示一列「這台電腦缺少 Git／Node.js，部分功能（從 GitLab 取得專案、讀取 ADF 進度）無法使用」與「自動安裝」「稍後」。「自動安裝」→ 確認視窗列出要下載的項目、版本、大約大小、安裝位置，並說明「不需要系統管理員權限，不會改動電腦上已經安裝的版本」→ 進度（「下載中 n MB／m MB」「解壓中」），進行中按鈕停用 → 成功：「已安裝，可以開始使用」，提示列消失、重讀 `get_init` 的 env；失敗：顯示 `error` 與手動方式（git-scm.com／nodejs.org 下載頁，以外部瀏覽器開啟；「自己安裝後請重新開啟 App」）。「稍後」本次不再提示。所有文字用 `textContent`。
- [ ] **Step 5: 驗證**：`node --check adf_desktop/ui/app.js`；`tests.test_tools` OK；`tests.test_tickets` OK（確認沒有被影響）。
- [ ] **Step 6: Commit**：`啟動時提示缺少 Git／Node.js，一鍵安裝到 App 自用的工具資料夾`

### Task 3: 打包腳本、安裝程式、建置驗證與文件

**Files:**
- Create: `packaging/build_win.ps1`、`packaging/adf-desktop.iss`、`packaging/adf-desktop.ico`
- Modify: `.gitignore`（`dist/`、`packaging/.cache/` 已忽略則不動）、`README.md`、`docs/design.md`（13.13 加「實作狀態」）

**Interfaces:**
- Consumes: Task 1 的 `is_bundled()` 標記檔名 `adf-desktop.bundled`。

- [ ] **Step 1: `build_win.ps1`**（PowerShell 7，`$ErrorActionPreference='Stop'`）：
  - 檢查 Windows x64；找 `ISCC.exe`（`Inno Setup 6` 的標準路徑、`PATH`、`%LOCALAPPDATA%\Programs\Inno Setup 6`），找不到 → 「請先安裝 Inno Setup 6（winget install JRSoftware.InnoSetup）」並停止。
  - 下載 python embeddable（固定版本＋SHA256，快取 `packaging\.cache\`）→ 解到 `dist\win\ADF Desktop\python\`；改寫 `python312._pth`：保留原有行、加入 `Lib\site-packages` 與 `import site`。
  - `pip install -r requirements.txt --target "...\python\Lib\site-packages" --platform win_amd64 --python-version 3.12 --implementation cp --only-binary=:all:`；若純 Python 套件只有 sdist 而失敗，改對那個套件用 `pip wheel --no-deps` 建 wheel 後再以 `--no-index --find-links` 安裝（在報告記下是哪些套件）。移除 `pip`、`setuptools`、`_distutils_hack`、`__pycache__`。
  - 複製 `adf_desktop\`（不含 `__pycache__`）到 site-packages；寫入標記檔 `dist\win\ADF Desktop\adf-desktop.bundled`；以內嵌 python `-m compileall -q`。
  - 自我檢查：`python.exe -s -c "import sys, webview, clr, keyring, claude_agent_sdk, adf_desktop.app, adf_desktop.tools; assert adf_desktop.tools.is_bundled() or True; print(sys.version)"` 並確認 `sys.prefix` 在 App 資料夾內。
  - 呼叫 `ISCC.exe packaging\adf-desktop.iss /DAppVersion=0.1.0 /DSourceDir=...` → `dist\ADF-Desktop-Setup-0.1.0.exe`；印出大小。
- [ ] **Step 2: `adf-desktop.iss`**：`AppId` 固定 GUID；`AppName=ADF Desktop`；`PrivilegesRequired=lowest`；`DefaultDirName={localappdata}\Programs\ADF Desktop`；`DisableProgramGroupPage=yes`；中文介面（ChineseTraditional 語系檔若沒有內建就用英文並在報告註明）；`[Icons]` 開始功能表與 `desktopicon` 工作（選用）→ `Filename: {app}\python\pythonw.exe`、`Parameters: -s -m adf_desktop`、`WorkingDir: {app}`、`IconFilename: {app}\adf-desktop.ico`、`AppUserModelID: local.adf-desktop`；`[Run]` 安裝完可勾選「啟動 ADF Desktop」；`[UninstallDelete]` 只刪 `{app}` 內產生的 `__pycache__`。不刪使用者資料與工具資料夾。
- [ ] **Step 3: 圖示**：做一個簡單的 `adf-desktop.ico`（多尺寸 16–256，可以用 Python 標準庫寫 ICO＋PNG 內容），提交。
- [ ] **Step 4: 建置驗證**（一次一個指令）：
  1. 安裝 Inno Setup 6：`winget install --id JRSoftware.InnoSetup -e --scope user --accept-package-agreements --accept-source-agreements`（使用者已同意；`--scope user` 不行時再用預設範圍，並在報告記下）。
  2. `pwsh packaging\build_win.ps1` → 產生安裝程式。
  3. 靜默安裝：`dist\ADF-Desktop-Setup-0.1.0.exe /VERYSILENT /SUPPRESSMSGBOXES /CURRENTUSER /NORESTART` → 確認 `%LOCALAPPDATA%\Programs\ADF Desktop\python\pythonw.exe` 與開始功能表捷徑存在。
  4. 以捷徑同樣的指令啟動（`pythonw.exe -s -m adf_desktop`，工作目錄為 App 資料夾），等 20 秒，確認 `~\.adf-desktop\logs\app.log` 有本次的啟動時間行、沒有 Traceback，再結束這個行程（只結束自己啟動的 PID）。
  5. 用安裝後的 python 跑畫面自測：`ADF_DESKTOP_SELFTEST=<暫存>\st.json` 加 `--agent mock`（不給專案，跑基本步驟），回報 `console_errors`、`dialogs`。
  6. 協助安裝的實際下載驗證：以安裝後的 python 執行一段腳本，`ADF_DESKTOP_TOOLS_DIR` 指向暫存資料夾，呼叫 `tools.install("node", …)` 與 `tools.install("git", …)`（真的從官方網址下載、核對 SHA256、解壓），確認 `node.exe --version`、`git.exe --version`、`bash.exe --version` 可以執行；結束後刪除暫存資料夾。
  7. 解除安裝：`"%LOCALAPPDATA%\Programs\ADF Desktop\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES` → App 資料夾移除、`~\.adf-desktop\` 仍在。
- [ ] **Step 5: 文件**：README 新增「打包成 Windows 安裝程式」（需求：PowerShell 7、Inno Setup 6、能連網；指令；產物位置與大小；未簽章）與「給同事的安裝說明」（下載安裝程式 → SmartScreen 按「其他資訊 → 仍要執行」→ 安裝不需要管理員 → 從開始功能表開啟 → 缺 Git／Node.js 時按「自動安裝」→ 沒有 WebView2 時到微軟網站安裝 Evergreen Runtime → 記錄位置 `~\.adf-desktop\logs\app.log`）；design 13.13 加「實作狀態」：已實作、測試數、建置驗證結果（安裝程式大小、各步結果）、沒有驗證的項目。
- [ ] **Step 6: Commit**：分「Windows 打包腳本與安裝程式設定」「文件」兩個提交（`dist/`、`packaging/.cache/` 不提交）。
