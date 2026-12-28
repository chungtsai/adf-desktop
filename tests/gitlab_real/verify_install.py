"""A6：在暫存專案實際執行 ADF 安裝與更新（連 GitHub、npx skills add）。用法：python verify_install.py install | update <ADF 範例專案>"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

mode = sys.argv[1]
tmp = Path(tempfile.mkdtemp(prefix=f"adf-{mode}-"))
os.environ["ADF_DESKTOP_HOME"] = str(tmp / "home")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from adf_desktop.app import Api  # noqa: E402
from adf_desktop.config import Store  # noqa: E402


def git(*a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *a], cwd=w, check=True, capture_output=True)


w = tmp / "p"
if mode == "install":
    w.mkdir()
    (w / "README.md").write_text("x\n")
    git("init", "-q"); git("add", "-A"); git("commit", "-qm", "init")
else:
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", sys.argv[2], str(w)], check=True)
api = Api(Store())
api._store.update_settings({"role": "dev"})
p = api._store.add_project(str(w))["path"]
v = api.adf_version(p, True)
tag = v.get("install_target") if mode == "install" else v.get("target") or v.get("latest")
print("版本資訊：", json.dumps({k: v.get(k) for k in ("status", "current", "latest", "target", "install_target", "button", "error")}, ensure_ascii=False), "→", tag)
tag = tag["tag"] if isinstance(tag, dict) else tag
chk = (api.adf_install_check if mode == "install" else api.adf_update_check)(p, tag)
print("前置檢查：", json.dumps(chk, ensure_ascii=False)[:500])
if chk.get("ok"):
    r = (api.adf_install if mode == "install" else api.adf_update)(p, tag)
    t = time.time()
    while p in api._updating and time.time() - t < 400:
        time.sleep(0.5)
    print("執行：", r, f"{time.time() - t:.0f} 秒")
    print("最後事件：", json.dumps(api._events[-1], ensure_ascii=False)[:900])
    info = api._project(p)
    print("安裝後狀態：", info.get("state"), "｜再查版本：", api.adf_version(p).get("status"))
    print(subprocess.run(["git", "status", "--short"], cwd=w, capture_output=True, text=True).stdout[:500])
