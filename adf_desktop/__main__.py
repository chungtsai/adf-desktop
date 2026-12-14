import os
import sys
import time
from pathlib import Path

# 打包成 Mac App 時，啟動器以 PYTHONHOME 指定內嵌的 Python（packaging/build_mac.sh）。
# 直譯器啟動後就不需要了，移除以免傳給 App 啟動的子程序（git、node、AI CLI 或使用者的其他 Python）。
if os.environ.pop("ADF_DESKTOP_BUNDLED", None):
    for _k in ("PYTHONHOME", "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE"):
        os.environ.pop(_k, None)

LOG_MAX_BYTES = 5_000_000


def _set_app_user_model_id() -> None:
    """工作列顯示為 ADF Desktop 而不是 Python；失敗就算了。"""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("local.adf-desktop")
    except Exception:
        pass


def setup_bundled(home: Path) -> None:
    """Windows 內嵌模式（pythonw 沒有主控台）：設定工作列身分，並把 stdout／stderr 寫到 app.log。"""
    _set_app_user_model_id()
    logs = Path(home) / "logs"
    log = logs / "app.log"
    try:
        logs.mkdir(parents=True, exist_ok=True)
        if log.exists() and log.stat().st_size > LOG_MAX_BYTES:
            os.replace(log, logs / "app.log.1")
    except OSError:
        pass
    try:
        f = open(log, "a", encoding="utf-8", errors="backslashreplace", buffering=1)
    except OSError:
        f = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = f
    sys.stderr = f
    f.write(f"=== ADF Desktop 啟動 {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")


def startup() -> None:
    from . import tools
    if tools.is_bundled():
        from .config import app_dir
        setup_bundled(app_dir())
    tools.apply_env()


if __name__ == "__main__":
    startup()
    from .app import main
    main()
