import os

# 打包成 Mac App 時，啟動器以 PYTHONHOME 指定內嵌的 Python（packaging/build_mac.sh）。
# 直譯器啟動後就不需要了，移除以免傳給 App 啟動的子程序（git、node、AI CLI 或使用者的其他 Python）。
if os.environ.pop("ADF_DESKTOP_BUNDLED", None):
    for _k in ("PYTHONHOME", "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE"):
        os.environ.pop(_k, None)

from .app import main  # noqa: E402

main()
