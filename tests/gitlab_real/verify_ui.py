"""A2 畫面：在真正的視窗（macOS WebKit／Windows WebView2，移到螢幕邊緣）操作 13.21 的回填提示。
用法：python verify_ui.py <範例專案> reporter|denied   （denied：非成員，GitLab 回 403）"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from seed import BASE, LOCAL
from verify_flow import ACC, G, prepare

sample, case = str(Path(sys.argv[1]).resolve()), sys.argv[2]
tmp = Path(tempfile.mkdtemp(prefix=f"adf-ui-{case}-"))
os.environ["ADF_DESKTOP_HOME"] = str(tmp / "home")
import keyring  # noqa: E402
from keyring.backend import KeyringBackend  # noqa: E402


class Mem(KeyringBackend):
    priority = 1
    d: dict = {}
    def get_password(self, s, u): return self.d.get((s, u))
    def set_password(self, s, u, p): self.d[(s, u)] = p
    def delete_password(self, s, u): self.d.pop((s, u), None)


keyring.set_keyring(Mem())
import webview  # noqa: E402
from adf_desktop import gitlab, tickets  # noqa: E402
from adf_desktop.app import UI, Api  # noqa: E402
from adf_desktop.config import Store  # noqa: E402
from adf_desktop.selftest import _wait  # noqa: E402

role = "guest" if case == "denied" else case
pid, url, iids, src, owner = prepare(role, tmp, sample, "ui", internal=case == "denied")
api = Api(Store())
api._store.update_settings({"gitlab_url": BASE, "role": "dev", "name": "UI", "agent": "mock"})
assert api.gitlab_connect(ACC["users"][role]["token"]).get("ok")
j = api.gitlab_clone(url, str(tmp / "w"))
while not (r := api.gitlab_clone_poll(j["job"])).get("done"):
    time.sleep(0.2)
assert r.get("ok"), r
path = r["project"]["path"]
out: list = []


def rec(name, ok, detail=""):
    out.append((name, bool(ok), str(detail)[:300]))


def ticket(iid):
    return tickets.detail(BASE, owner, pid, iid)


def drive():
    w = api._window
    js = w.evaluate_js
    try:
        w.events.loaded.wait(120)
        js("window.__errs=[];addEventListener('error',e=>__errs.push(e.message));addEventListener('unhandledrejection',e=>__errs.push('rejection: '+e.reason));")
        _wait(js and w, "typeof S!=='undefined' && S.projects && S.projects.length>0", 60)
        js(f"selectProject({json.dumps(path)})")
        hint = _wait(w, "(()=>{const h=document.getElementById('syncHint');return h&&!h.hidden&&h.innerText})()", 60)
        rec("進度頁提示", hint and "可回填" in hint, hint)
        js("showTab('tickets')")
        txt = _wait(w, "(()=>{const h=document.getElementById('tkSync');return h&&!h.hidden&&h.innerText})()", 60)
        rec("看板上方提示", txt and "可回填 GitLab" in txt, txt)
        js("[...document.querySelectorAll('#tkSync button')].find(b=>b.textContent==='查看').click()")
        n = js("document.querySelectorAll('#tkSync input[type=checkbox]:checked').length")
        rec("展開清單並預設全勾", n and n >= 3 and js("!!document.getElementById('tkSyncGo')"), n)
        rec("面板沒有橫向溢出", js("(()=>{const e=document.getElementById('tkSync');return e.scrollWidth<=e.clientWidth+1})()"))
        # 全部取消 → 回填停用；再只勾第一張單的項目
        js("document.querySelectorAll('#tkSync input:checked').forEach(c=>c.click())")
        rec("全部取消時「回填」停用", js("document.getElementById('tkSyncGo').disabled"))
        k = js("(()=>{const it=TKS.data.items[0]; const k=tkSyncLines(it).length; [...document.querySelectorAll('#tkSync input')].slice(0,k).forEach(c=>c.click()); return k})()")
        before = [len(ticket(i)["notes"]) for i in iids]
        js("document.getElementById('tkSyncGo').click()")
        if case == "denied":
            err = _wait(w, "(()=>{const e=document.querySelector('#tkSync .err');return e&&e.innerText})()", 60)
            rec("403 顯示沒有權限", err and "沒有權限回填" in err, err)
            rec("403 時單沒有被改", [len(ticket(i)["notes"]) for i in iids] == before and ticket(iids[0])["status"] == "confirmed")
        else:
            first = iids[0]
            done = _wait(w, f"TKS.data && TKS.data.items && !TKS.data.items.some(x=>x.iid==={first}) && !TK.loading", 60)
            d = [ticket(i) for i in iids]
            rec("只寫勾選的單", done and d[0]["last_sync"] and not d[1]["last_sync"] and not d[2]["last_sync"], [k, [x["last_sync"] for x in d]])
            js(f"tkOpenAt(TK.path, {first}, TK.ctx)")
            t = _wait(w, "(()=>{const x=[...document.querySelectorAll('.mute')].find(e=>e.textContent.startsWith('最後同步：'));return x&&x.offsetParent&&x.innerText})()", 40)
            rec("詳細視窗「最後同步」", t and "測試 reporter" in t, t)
            rec("留言不顯示事件標記", js("!document.body.innerText.includes('adf-desktop:event')"))
            js("document.querySelectorAll('dialog[open]').forEach(d=>d.close())")
            js("if(!TKS.open) [...document.querySelectorAll('#tkSync button')].find(b=>b.textContent==='查看').click()")
            js("[...document.querySelectorAll('#tkSync button')].find(b=>b.textContent==='這次略過').click()")
            rec("略過後提示消失", _wait(w, "document.getElementById('tkSync').hidden", 20))
            js("tkBoard(null,true)"); time.sleep(1)
            _wait(w, "!TK.loading && TKS.data", 60); time.sleep(1)
            rec("重新整理後仍不提示", js("document.getElementById('tkSync').hidden"))
            (Path(api._sync_file())).unlink()   # 清掉略過紀錄，改自動模式
            js("(()=>{const s=document.getElementById('tkSyncMode');s.value='auto';s.onchange()})()")
            a = _wait(w, "(()=>{const h=document.getElementById('tkSync');return h&&!h.hidden&&h.innerText.includes('已回填')&&h.innerText})()", 60)
            rec("自動模式顯示已回填", a and ticket(iids[1])["last_sync"] and ticket(iids[2])["last_sync"], a)
        rec("沒有 JS 錯誤", js("__errs.length===0"), js("__errs.join('｜')"))
    except Exception as e:  # noqa: BLE001
        rec("腳本執行", False, f"{type(e).__name__}: {e}")
    finally:
        w.destroy()


scr = webview.screens[0]  # 只留一角在螢幕內：macOS 不接受完全移出螢幕的視窗
api._window = webview.create_window("ADF UI 驗證", str(UI), js_api=api, width=1360, height=860, x=scr.width - 30, y=scr.height - 120, focus=False)
webview.start(drive)
print(f"── {case}")
for n, ok, d in out:
    print("OK " if ok else "✗  ", n, "｜", d.replace("\n", " / "))
