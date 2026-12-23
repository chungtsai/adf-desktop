# 把 ADF Desktop 打包成 Windows 安裝程式（內嵌 Python，不需要另外安裝 Python）。
#
#   pwsh packaging\build_win.ps1     產生 dist\win\ADF Desktop\ 與 dist\ADF-Desktop-Setup-<版本>.exe
#
# - Python：python.org 官方的 Windows embeddable 3.12（x64），下載後以固定的 SHA256 核對，快取在 packaging\.cache\。
# - 套件：以 pip 取得 3.12／win_amd64 的 wheel（不從開發用的 .venv 複製，版本可能不同）；不含 pip、setuptools。
#   純 Python 套件若只有 sdist，先用 pip 建成 wheel 再安裝；有編譯碼的套件一律要官方 wheel。
# - App 不包含 Git 與 Node.js：缺少時由 App 在啟動時協助安裝（adf_desktop\tools.py）。
# - 安裝程式以 Inno Setup 6 產生，只裝給目前使用者；未簽章。
# 需要：PowerShell 7、Inno Setup 6、能連網；執行 pip 的 Python（預設用專案的 .venv，或以 -Python 指定）。
[CmdletBinding()]
param(
    [string]$Python = ""
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$AppName = 'ADF Desktop'
$AppVersion = [regex]::Match((Get-Content -Raw -Encoding utf8 (Join-Path $Root 'adf_desktop\__init__.py')), '(?m)^__version__ = "([^"]+)"').Groups[1].Value
if (-not $AppVersion) { throw '讀不到版本號（adf_desktop\__init__.py 的 __version__）' }
$PyVer = '3.12.10'
$PyZip = "python-$PyVer-embed-amd64.zip"
# SHA256 來源：python.org 該檔的 SPDX（$PyUrl.spdx.json）
$PySha = '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'
$PyUrl = "https://www.python.org/ftp/python/$PyVer/$PyZip"
$Cache = Join-Path $Root 'packaging\.cache'
$Wheels = Join-Path $Cache 'wheels'
$Dist = Join-Path $Root 'dist'
$App = Join-Path $Dist "win\$AppName"
$PyDir = Join-Path $App 'python'
$Site = Join-Path $PyDir 'Lib\site-packages'
$Marker = Join-Path $App 'adf-desktop.bundled'   # 與 adf_desktop.tools.BUNDLED_MARKER 相同
$Iss = Join-Path $PSScriptRoot 'adf-desktop.iss'
$Icon = Join-Path $PSScriptRoot 'adf-desktop.ico'
$Setup = Join-Path $Dist "ADF-Desktop-Setup-$AppVersion.exe"

function Say([string]$m) { Write-Host "`n==> $m" }
function Fail([string]$m) { Write-Host "錯誤：$m" -ForegroundColor Red; exit 1 }

# 執行外部程式：輸出同時顯示並收集，回傳 @{ Code; Out }
function Invoke-Native([string]$Exe, [string[]]$ArgList) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $Exe @ArgList 2>&1 | ForEach-Object { $s = "$_"; Write-Host "  $s"; $s }
        return @{ Code = $LASTEXITCODE; Out = ($out -join "`n") }
    } finally {
        $ErrorActionPreference = $prev
    }
}

# ---- 檢查環境 ----
if (-not $IsWindows) { Fail '只能在 Windows 上打包' }
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { Fail "目前只支援 Windows x64（這台是 $env:PROCESSOR_ARCHITECTURE）" }
if ($PSVersionTable.PSVersion.Major -lt 7) { Fail '請用 PowerShell 7（pwsh）執行' }

$IsccCandidates = @(
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
)
$cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($cmd) { $IsccCandidates = @($cmd.Source) + $IsccCandidates }
$Iscc = $IsccCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $Iscc) { Fail '找不到 Inno Setup 6。請先安裝 Inno Setup 6（winget install JRSoftware.InnoSetup）' }

if (-not $Python) {
    $venvPy = Join-Path $Root '.venv\Scripts\python.exe'
    if (Test-Path $venvPy) { $Python = $venvPy }
    elseif (Get-Command py -ErrorAction SilentlyContinue) { $Python = (Get-Command py).Source }
    elseif (Get-Command python -ErrorAction SilentlyContinue) { $Python = (Get-Command python).Source }
    else { Fail '找不到執行 pip 用的 Python；請建立 .venv 或以 -Python 指定' }
}
$r = Invoke-Native $Python @('-m', 'pip', '--version')
if ($r.Code -ne 0) { Fail "$Python 沒有 pip" }
Write-Host "  Inno Setup：$Iscc"

# ---- 內嵌 Python ----
Say "取得內嵌用的 Python（$PyZip）"
New-Item -ItemType Directory -Force $Cache | Out-Null
$zip = Join-Path $Cache $PyZip
if (-not (Test-Path $zip)) {
    $part = "$zip.part"
    Invoke-WebRequest -Uri $PyUrl -OutFile $part -UseBasicParsing
    Move-Item -Force $part $zip
}
if ((Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower() -ne $PySha) {
    Remove-Item -Force $zip
    Fail 'Python 壓縮檔的 SHA256 不符，已刪除，請重新執行'
}

Say "建立 $App"
if (Test-Path $App) { Remove-Item -Recurse -Force $App }
New-Item -ItemType Directory -Force $PyDir | Out-Null
Expand-Archive -Path $zip -DestinationPath $PyDir
$pth = Join-Path $PyDir 'python312._pth'
if (-not (Test-Path $pth)) { Fail "找不到 $pth" }
# embeddable 預設不讀 site-packages：保留原有行，加入 Lib\site-packages 並啟用 import site
$lines = @(Get-Content $pth | Where-Object { $_ -notmatch '^\s*#?\s*import site\s*$' })
$lines += 'Lib\site-packages'
$lines += 'import site'
Set-Content -Path $pth -Value $lines -Encoding ascii
New-Item -ItemType Directory -Force $Site | Out-Null
$EmbedPy = Join-Path $PyDir 'python.exe'

# ---- 套件 ----
Say '取得套件（3.12／win_amd64 wheel）'
if (Test-Path $Wheels) { Remove-Item -Recurse -Force $Wheels }
New-Item -ItemType Directory -Force $Wheels | Out-Null
$Req = Join-Path $Root 'requirements.txt'
$Built = @()   # 只有 sdist、在建置時建成 wheel 的套件
for ($try = 0; ; $try++) {
    $pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input',
        '-r', $Req, '--target', $Site,
        '--platform', 'win_amd64', '--python-version', '3.12', '--implementation', 'cp', '--only-binary=:all:',
        '--find-links', $Wheels, '--upgrade')
    $r = Invoke-Native $Python $pipArgs
    if ($r.Code -eq 0) { break }
    # pip 找不到 wheel 的套件：舊版訊息「No matching distribution found for X」，
    # 新版在相依衝突後列出「no matching distributions available for your environment:」與套件名稱
    $missing = @([regex]::Matches($r.Out, 'No matching distribution found for ([A-Za-z0-9_.\-]+)') | ForEach-Object { $_.Groups[1].Value })
    $m = [regex]::Match($r.Out, 'no matching distributions available for your environment:\s*\n((?:[ \t]+[A-Za-z0-9_.\-]+[ \t]*\n?)+)')
    if ($m.Success) { $missing += @($m.Groups[1].Value -split '\s+' | Where-Object { $_ }) }
    $missing = @($missing | Select-Object -Unique | Where-Object { $Built -notcontains $_ })
    if (-not $missing.Count -or $try -ge 5) { Fail 'pip 安裝套件失敗（見上方訊息）' }
    foreach ($pkg in $missing) {
        Say "$pkg 沒有可用的 wheel，從 sdist 建立（只接受純 Python）"
        $r = Invoke-Native $Python @('-m', 'pip', 'wheel', '--disable-pip-version-check', '--no-input', '--no-deps', '--wheel-dir', $Wheels, $pkg)
        if ($r.Code -ne 0) { Fail "無法為 $pkg 建立 wheel" }
        $norm = ($pkg -replace '[-_.]+', '_')
        $whl = Get-ChildItem $Wheels -Filter '*.whl' | Where-Object { ($_.Name -split '-')[0] -ieq $norm } | Select-Object -First 1
        if (-not $whl) { Fail "找不到 $pkg 建出的 wheel" }
        if ($whl.Name -notmatch '-none-any\.whl$') {
            Remove-Item -Force $whl.FullName
            Fail "$pkg 不是純 Python 套件（$($whl.Name)），需要官方的 win_amd64 wheel"
        }
        $Built += $pkg
    }
}
foreach ($junk in @('pip', 'setuptools', '_distutils_hack', 'bin')) {
    $p = Join-Path $Site $junk
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
Get-ChildItem $Site -Directory | Where-Object { $_.Name -match '^(pip|setuptools)-.*\.dist-info$' } | Remove-Item -Recurse -Force
$dp = Join-Path $Site 'distutils-precedence.pth'
if (Test-Path $dp) { Remove-Item -Force $dp }

Say '複製 App 程式'
$src = Join-Path $Root 'adf_desktop'
$dst = Join-Path $Site 'adf_desktop'
Copy-Item -Recurse $src $dst
Get-ChildItem $Site -Recurse -Directory -Force -Filter '__pycache__' | Sort-Object { $_.FullName.Length } -Descending | Remove-Item -Recurse -Force
Get-ChildItem $dst -Recurse -File -Filter '*.pyc' | Remove-Item -Force
Copy-Item $Icon (Join-Path $App 'adf-desktop.ico')
Set-Content -Path $Marker -Value 'ADF Desktop 內嵌模式標記（adf_desktop.tools.is_bundled）' -Encoding utf8

Say '預先編譯 .pyc'
$r = Invoke-Native $EmbedPy @('-s', '-m', 'compileall', '-q', $Site)
if ($r.Code -ne 0) { Write-Host '  （部分檔案編譯失敗，不影響執行）' }

Say '檢查內嵌 Python 可以載入 App'
$check = @'
import os, sys, webview, clr, keyring, claude_agent_sdk, adf_desktop.app, adf_desktop.tools
app = os.path.normcase(os.path.abspath(sys.argv[1]))
assert os.path.normcase(os.path.abspath(sys.prefix)).startswith(app + os.sep), sys.prefix
assert adf_desktop.tools.is_bundled(), "is_bundled() 應為 True"
print("Python", sys.version)
print("sys.prefix", sys.prefix)
'@
$r = Invoke-Native $EmbedPy @('-s', '-c', $check, $App)
if ($r.Code -ne 0) { Fail '內嵌 Python 無法載入 App（見上方訊息）' }

$appBytes = (Get-ChildItem $App -Recurse -File | Measure-Object -Property Length -Sum).Sum
Write-Host ('  App 資料夾大小：{0:N0} MB' -f ($appBytes / 1MB))

# ---- 安裝程式 ----
Say "產生安裝程式（Inno Setup）"
if (Test-Path $Setup) { Remove-Item -Force $Setup }
$r = Invoke-Native $Iscc @('/Q', "/DAppVersion=$AppVersion", "/DSourceDir=$App", "/DOutputDir=$Dist", $Iss)
if ($r.Code -ne 0 -or -not (Test-Path $Setup)) { Fail 'Inno Setup 產生安裝程式失敗（見上方訊息）' }

if ($Built.Count) { Write-Host "`n從 sdist 建成 wheel 的套件：$($Built -join '、')" }
Write-Host ('安裝程式大小：{0:N1} MB（{1:N0} bytes）' -f ((Get-Item $Setup).Length / 1MB), (Get-Item $Setup).Length)
Write-Host "`n完成：$Setup"
