#!/bin/bash
# 把 ADF Desktop 打包成 macOS App（內嵌 Python，不需要另外安裝 Python）。
#
#   packaging/build_mac.sh            產生 dist/ADF Desktop.app
#   packaging/build_mac.sh --install  另外安裝到 ~/Applications（已存在時先移到垃圾桶）
#
# - Python：python-build-standalone 的 3.12（arm64，靜態連結 libpython，可放在任何位置）。
#   下載後以固定的 SHA256 核對，快取在 packaging/.cache/。
# - 套件：從專案的 .venv 複製（同為 3.12／arm64），不另外從網路下載；不含 pip。
# - App 不包含 Node.js 與 Git，執行時沿用系統已安裝的版本（啟動器會讀登入 shell 的 PATH）。
# - 以 ad-hoc 簽章，只適合在自己的電腦使用；沒有 Apple 開發者簽章與公證。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="ADF Desktop"
BUNDLE_ID="local.adf-desktop"
APP_VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/adf_desktop/__init__.py")"
PY_VER="3.12"
PY_REL="20261208"
PY_TAR="cpython-3.12.16+${PY_REL}-aarch64-apple-darwin-install_only_stripped.tar.gz"
PY_SHA="141b69743c3d14686cce46e5264152f8f906ae31d41b2d8e2987542606ce24c9"
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PY_REL}/${PY_TAR//+/%2B}"
VENV="${ADF_VENV:-$ROOT/.venv}"
CACHE="$ROOT/packaging/.cache"
DIST="$ROOT/dist"
APP="$DIST/$APP_NAME.app"
INSTALL=0
[ "${1:-}" = "--install" ] && INSTALL=1

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '錯誤：%s\n' "$*" >&2; exit 1; }
[ -n "$APP_VERSION" ] || fail "讀不到版本號（adf_desktop/__init__.py 的 __version__）"

[ "$(uname -s)" = "Darwin" ] || fail "只能在 macOS 上打包"
[ "$(uname -m)" = "arm64" ] || fail "目前只支援 Apple Silicon（arm64）"
SITE_SRC="$VENV/lib/python$PY_VER/site-packages"
[ -d "$SITE_SRC" ] || fail "找不到 ${SITE_SRC}；請先建立 .venv 並安裝 requirements.txt"
for pkg in webview claude_agent_sdk objc keyring; do
  [ -d "$SITE_SRC/$pkg" ] || fail ".venv 中沒有 ${pkg}；請先執行 .venv/bin/pip install -r requirements.txt"
done

say "取得內嵌用的 Python（${PY_TAR}）"
mkdir -p "$CACHE"
if [ ! -f "$CACHE/$PY_TAR" ]; then
  curl -fSL --retry 2 -o "$CACHE/$PY_TAR.part" "$PY_URL"
  mv "$CACHE/$PY_TAR.part" "$CACHE/$PY_TAR"
fi
echo "$PY_SHA  $CACHE/$PY_TAR" | shasum -a 256 -c - >/dev/null || { rm -f "$CACHE/$PY_TAR"; fail "Python 壓縮檔的 SHA256 不符，已刪除，請重新執行"; }

say "建立 $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
RES="$APP/Contents/Resources"
tar -xzf "$CACHE/$PY_TAR" -C "$RES"   # → Resources/python
PY="$RES/python"
# 用不到的部分：開發標頭、IDLE／Tk 介面、測試、pip
rm -rf "$PY/include" "$PY/share" "$PY/lib/pkgconfig" \
       "$PY/lib/python$PY_VER/idlelib" "$PY/lib/python$PY_VER/tkinter" "$PY/lib/python$PY_VER/turtledemo" \
       "$PY/lib/python$PY_VER/test" "$PY/lib/python$PY_VER/ensurepip" \
       "$PY/lib/python$PY_VER/site-packages/pip" "$PY/lib/python$PY_VER/site-packages/"pip-*.dist-info
rm -f "$PY/bin/"{2to3*,idle3*,pip*,pydoc3*,python3*-config}
rm -rf "$PY/lib/"libtcl* "$PY/lib/"libtk* "$PY/lib/"tcl* "$PY/lib/"tk* "$PY/lib/"itcl* "$PY/lib/"thread*

say "複製套件（來源：${SITE_SRC}）"
SITE="$PY/lib/python$PY_VER/site-packages"
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude 'pip/' --exclude 'pip-*.dist-info/' \
  --exclude 'setuptools/' --exclude 'setuptools-*.dist-info/' --exclude '_distutils_hack/' --exclude 'distutils-precedence.pth' \
  "$SITE_SRC/" "$SITE/"
rsync -a --exclude '__pycache__' --exclude '*.pyc' "$ROOT/adf_desktop" "$SITE/"

# 直譯器放在 Contents/MacOS：macOS 才會把視窗、Dock 與選單列視為這個 App（名稱與圖示取自 Info.plist）
cp "$PY/bin/python$PY_VER" "$APP/Contents/MacOS/adf-desktop-python"

VERSION="$(git -C "$ROOT" describe --tags --always --dirty 2>/dev/null || echo dev)"
say "寫入 Info.plist 與啟動器（版本 ${VERSION}）"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleExecutable</key><string>$APP_NAME</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$APP_VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleDevelopmentRegion</key><string>zh_TW</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

cat > "$APP/Contents/MacOS/$APP_NAME" <<'LAUNCH'
#!/bin/bash
# ADF Desktop 啟動器：設定內嵌 Python 與 PATH 後執行 App。
APP="$(cd "$(dirname "$0")/.." && pwd)"
HOME_DIR="${ADF_DESKTOP_HOME:-$HOME/.adf-desktop}"
mkdir -p "$HOME_DIR/logs"
LOG="$HOME_DIR/logs/app.log"
# 從 Finder 開啟時 PATH 只有系統路徑：讀登入 shell 的 PATH（node、git、AI CLI 通常裝在這裡），最多等 5 秒
# 同一次也讀 GitLab 相關環境變數（ADF_DESKTOP_GITLAB_URL／CA_FILE／QUICK_URL），有值才匯出
if [ -z "${ADF_DESKTOP_KEEP_PATH:-}" ]; then
  SH="${SHELL:-/bin/zsh}"
  OUT="$(/usr/bin/perl -e 'alarm 5; exec @ARGV' "$SH" -ilc 'printf "\n__ADF_PATH__=%s\n__ADF_GITLAB_URL__=%s\n__ADF_CA_FILE__=%s\n__ADF_QUICK_URL__=%s\n" "$PATH" "$ADF_DESKTOP_GITLAB_URL" "$ADF_DESKTOP_CA_FILE" "$ADF_DESKTOP_QUICK_URL"' </dev/null 2>/dev/null)"
  P="$(printf '%s\n' "$OUT" | /usr/bin/sed -n 's/^__ADF_PATH__=//p' | /usr/bin/tail -1)"
  export PATH="${P:+$P:}$PATH:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
  V="$(printf '%s\n' "$OUT" | /usr/bin/sed -n 's/^__ADF_GITLAB_URL__=//p' | /usr/bin/tail -1)"; [ -n "$V" ] && export ADF_DESKTOP_GITLAB_URL="$V"
  V="$(printf '%s\n' "$OUT" | /usr/bin/sed -n 's/^__ADF_CA_FILE__=//p' | /usr/bin/tail -1)"; [ -n "$V" ] && export ADF_DESKTOP_CA_FILE="$V"
  V="$(printf '%s\n' "$OUT" | /usr/bin/sed -n 's/^__ADF_QUICK_URL__=//p' | /usr/bin/tail -1)"; [ -n "$V" ] && export ADF_DESKTOP_QUICK_URL="$V"
fi
export PYTHONHOME="$APP/Resources/python" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 ADF_DESKTOP_BUNDLED=1
unset PYTHONPATH PYTHONSTARTUP
ARGS=()
for a in "$@"; do case "$a" in -psn_*) ;; *) ARGS+=("$a") ;; esac; done   # 舊版 macOS 會傳 -psn_ 參數
[ -f "$LOG" ] && [ "$(/usr/bin/stat -f %z "$LOG")" -gt 5000000 ] && mv -f "$LOG" "$LOG.1"
{ printf '\n=== %s 啟動 ===\n' "$(date '+%Y-%m-%d %H:%M:%S')"; } >>"$LOG"
exec "$APP/MacOS/adf-desktop-python" -s -m adf_desktop ${ARGS[@]+"${ARGS[@]}"} >>"$LOG" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/$APP_NAME"

say "預先編譯 .pyc（App 內不在執行時寫檔）"
PYTHONHOME="$PY" "$APP/Contents/MacOS/adf-desktop-python" -s -m compileall -q -j 0 "$PY/lib/python$PY_VER" >/dev/null || true

say "檢查內嵌 Python 可以載入 App"
PYTHONHOME="$PY" PYTHONNOUSERSITE=1 "$APP/Contents/MacOS/adf-desktop-python" -s -c \
  "import sys, webview, objc, claude_agent_sdk, adf_desktop.app; assert sys.prefix.startswith('$PY'), sys.prefix; print('  Python', sys.version.split()[0], '｜ pywebview', webview.__version__ if hasattr(webview, '__version__') else '')"

say "ad-hoc 簽章"
xattr -cr "$APP"
codesign --force -s - "$APP/Contents/MacOS/adf-desktop-python"
if ! codesign --force -s - "$APP" 2>"$DIST/codesign.log"; then
  echo "  （整個 App 的 ad-hoc 簽章失敗，App 仍可在本機執行；詳情見 $DIST/codesign.log）"
fi
du -sh "$APP" | sed 's/^/  大小：/'

if [ "$INSTALL" = 1 ]; then
  DEST="$HOME/Applications/$APP_NAME.app"
  say "安裝到 $DEST"
  # 不透過 Finder（AppleScript）搬移：Finder 沒有回應或未授權控制時會逾時中斷
  pgrep -f "$DEST/Contents/MacOS/adf-desktop-python" >/dev/null && fail "$APP_NAME 正在執行，請先結束再安裝（新版已在 ${APP}）"
  mkdir -p "$HOME/Applications" "$HOME/.Trash"
  # 先把新版完整複製到旁邊，再換上；中途失敗時舊版仍在原處
  STAGE="$(mktemp -d "$HOME/Applications/.adf-desktop-install.XXXXXX")"
  trap 'rm -rf "$STAGE"' EXIT
  ditto "$APP" "$STAGE/$APP_NAME.app"
  OLD=""
  if [ -e "$DEST" ]; then
    OLD="$HOME/.Trash/$APP_NAME $(date +%Y%m%d-%H%M%S).app"
    [ ! -e "$OLD" ] || fail "垃圾桶已有同名項目：${OLD}"
    mv "$DEST" "$OLD" || fail "無法把舊版移到垃圾桶，舊版未更動"
    echo "  舊版已移到垃圾桶：$(basename "$OLD")"
  fi
  if ! mv "$STAGE/$APP_NAME.app" "$DEST"; then
    [ -z "$OLD" ] || mv "$OLD" "$DEST"
    fail "無法放入新版，已還原舊版"
  fi
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$DEST" || true
  echo "  完成。可以從 Launchpad、Spotlight 或 Finder 的「應用程式」開啟 ${APP_NAME}。"
fi
echo
echo "完成：$APP"
