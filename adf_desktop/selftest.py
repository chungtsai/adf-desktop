"""自動化畫面測試：ADF_DESKTOP_SELFTEST=<輸出 JSON 路徑> 時，啟動後自動操作畫面、記錄結果再關閉視窗。

流程：選第一個專案 → 等進度與待確認載入 → 送出快捷提問「專案現況」→ 自動回答提問卡片與權限卡片
→ 檢查詞彙標示、連結與文件檢視器 → 補充詞（選取文字 → 存成補充詞 → 插入回應，會寫入專案的
responses.jsonl，請用暫存 clone）→ Git 分頁、詞彙分頁 → 1360／1040 寬度的橫向捲動 → 輸出事件、畫面文字與
console 錯誤。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def _wait(w, js: str, timeout: float = 60, step: float = 0.3):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = w.evaluate_js(js)
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return v
        time.sleep(step)
    return None


def _screenshot(w, out: str) -> str:
    """只擷取本 App 的視窗（macOS：screencapture -l）。需要終端機有「螢幕錄製」權限。"""
    if sys.platform != "darwin":
        return "skip"
    try:
        import Quartz
        wins = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
        wid = next(x["kCGWindowNumber"] for x in wins
                   if x.get("kCGWindowOwnerPID") == os.getpid() and x.get("kCGWindowLayer") == 0)
        w.evaluate_js("document.querySelector('[data-tab=status]').click()")
        time.sleep(0.5)
        subprocess.run(["screencapture", "-x", "-o", "-l", str(wid), out], check=True, timeout=20)
        return out
    except Exception as e:  # noqa: BLE001
        return f"failed: {e}"


def run(api, out: str) -> None:
    w = api._window
    result: dict = {"steps": {}}
    w.events.loaded.wait(180)  # 第一次啟動 WebKit／WebView2 可能超過 pywebview 預設的 20 秒
    w.evaluate_js("window.__errs=[];addEventListener('error',e=>__errs.push(String(e.message)));"
                  "addEventListener('unhandledrejection',e=>__errs.push('rejection: '+e.reason));"
                  "(()=>{const ce=console.error;console.error=(...a)=>{__errs.push(a.map(String).join(' '));ce(...a)}})();"
                  # alert／confirm 會擋住 evaluate_js：自測時只記錄，confirm 一律回答「取消」
                  "window.__dialogs=[];window.alert=m=>__dialogs.push('alert: '+m);"
                  "window.confirm=m=>(__dialogs.push('confirm: '+m),false)")
    try:
        result["steps"]["projects"] = _wait(w, "document.querySelectorAll('.proj').length")
        result["steps"]["modules"] = _wait(w, "document.querySelectorAll('.mod').length", 120)
        result["steps"]["issues"] = w.evaluate_js("document.querySelectorAll('.issue').length")
        result["steps"]["issue_badge"] = w.evaluate_js("document.getElementById('issueCount').textContent")
        result["steps"]["terms_in_status"] = w.evaluate_js("document.querySelectorAll('#tab-status .term').length")
        # 最後異動（git）與節點查詢
        result["steps"]["last_change"] = _wait(w, "(()=>{const e=document.querySelector('.mod .last');"
                                                 "return e&&e.textContent.includes('最後異動')?e.textContent:''})()", 30)
        result["steps"]["project_last"] = w.evaluate_js("document.getElementById('projLast').textContent")
        w.evaluate_js("document.querySelector('.mod .nd').click()")
        result["steps"]["nodes"] = _wait(w, "document.querySelectorAll('.mod .node').length", 30)
        result["steps"]["node_text"] = w.evaluate_js("document.querySelector('.mod .nodes').innerText.slice(0, 600)")
        total = w.evaluate_js("document.querySelectorAll('.mod').length")
        w.evaluate_js("const s=document.getElementById('qCur'); s.value='__none'; s.onchange()")
        result["steps"]["filter_all_done"] = [w.evaluate_js("document.querySelectorAll('.mod').length"), total,
                                              w.evaluate_js("document.getElementById('qCount').textContent")]
        w.evaluate_js("const s=document.getElementById('qCur'); s.value=''; s.onchange()")
        w.evaluate_js("document.querySelector('[data-quick=\"專案現況\"]').click()")
        end = time.time() + 300
        clicked = []
        while time.time() < end:
            time.sleep(0.3)
            label = w.evaluate_js("(()=>{const b=document.querySelector('.chat.on .card:not(.done) button');"
                                  "if(!b) return ''; const t=b.innerText; b.click(); return t;})()")
            if label:
                clicked.append(label)
            if any(e.get("type") == "result" for e in api._events) and \
                    w.evaluate_js("document.getElementById('status').innerText") in ("待命中", "發生錯誤"):
                break
        time.sleep(0.5)
        result["steps"]["clicked"] = clicked
        result["steps"]["terms_in_chat"] = w.evaluate_js("document.querySelectorAll('.chat.on .term').length")
        result["steps"]["tables_in_chat"] = w.evaluate_js("document.querySelectorAll('.chat.on table').length")
        # 連結與文件檢視器（設計 12.6）
        result["steps"]["chat_links"] = _wait(w, "[...document.querySelectorAll('.chat.on .lnk')].map(x=>x.textContent).join(' | ')", 20)
        w.evaluate_js("document.querySelector('.chat.on code.lnk').click()")
        result["steps"]["doc_source_lines"] = _wait(w, "!document.getElementById('doc').hidden && document.querySelectorAll('#docBody .ln').length", 20)
        w.evaluate_js("document.querySelector('[data-tab=issues]').click()")
        time.sleep(1)
        # sample 的待確認事項指向的檔案多半不存在（缺少測試報告等），只記錄數量、不點擊；不存在的不應變成連結
        result["steps"]["issue_links"] = w.evaluate_js("document.querySelectorAll('#tab-issues .lnk').length")
        w.evaluate_js("openDoc(current, 'modules/admin-auth/design/design.md', {line: 12})")
        result["steps"]["doc_line_hl"] = _wait(w, "(()=>{const h=document.querySelector('#docBody .ln.hl');return h?h.dataset.n:''})()", 20)
        w.evaluate_js("document.querySelector('#docMode [data-mode=preview]').click()")
        result["steps"]["doc_preview"] = _wait(w, "document.querySelectorAll('#docBody .md-doc h2, #docBody .md-doc h3').length", 20)
        result["steps"]["doc_tabs"] = w.evaluate_js("document.querySelectorAll('.dtab').length")
        w.evaluate_js("document.getElementById('docClose').click()")
        w.evaluate_js("document.querySelector('[data-tab=git]').click()")
        result["steps"]["git_commits"] = _wait(w, "document.querySelectorAll('.commit').length", 30)
        w.evaluate_js("document.querySelector('[data-tab=glossary]').click()")
        result["steps"]["glossary_terms"] = _wait(w, "document.querySelectorAll('.gterm').length", 30)
        # 補充詞（最後會開新對話，所以放在對話相關檢查之後）。回應事項需要名字（沒有名字時 respond() 會跳出 alert 卡住自測）
        w.evaluate_js("saveSettings({user_name: S.settings.user_name || '自測'})")
        _wait(w, "S.settings.user_name", 10)
        result["steps"]["clips"] = clip_steps = {}
        try:
            _clips(w, clip_steps)
        except Exception as e:  # noqa: BLE001
            clip_steps["error"] = f"{type(e).__name__}: {e}"
        result["steps"]["layout"] = _layout(w)
        result["ui"] = json.loads(w.evaluate_js(
            "JSON.stringify({robot: document.getElementById('robot').getAttribute('class'),"
            " status: document.getElementById('status').innerText,"
            " chat: document.querySelector('.chat.on').innerText,"
            " panel: document.getElementById('tab-status').innerText.slice(0, 1500),"
            " issues: document.getElementById('tab-issues').innerText.slice(0, 1500)})"))
    except Exception as e:  # noqa: BLE001
        result["error"] = f"{type(e).__name__}: {e}"
    try:
        result["console_errors"] = w.evaluate_js("window.__errs || []")
        result["dialogs"] = w.evaluate_js("window.__dialogs || []")
    except Exception as e:  # noqa: BLE001
        result["console_errors"] = [f"無法讀取：{e}"]
    shot = os.environ.get("ADF_DESKTOP_SHOT")
    if shot:
        result["screenshot"] = _screenshot(w, shot)
    result["events"] = api._events
    Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    w.destroy()


def _clips(w, r: dict) -> None:
    """補充詞（設計 12.3）：選取文字 → 存成補充詞 → 插入對話與回應；新對話帶入釘選補充詞。結果逐步寫入 r。"""
    trace = os.environ.get("ADF_DESKTOP_SELFTEST_TRACE")  # 除錯用：逐步記錄執行的 JS 與目前結果

    def js(code):
        if trace:
            with open(trace, "a", encoding="utf-8") as f:
                f.write(code[:120] + "\n")
        v = w.evaluate_js(code)
        if trace:
            with open(trace, "a", encoding="utf-8") as f:
                f.write("  => " + json.dumps(r, ensure_ascii=False)[-300:] + "\n")
        return v

    r["buttons"] = json.loads(js("JSON.stringify({message: document.querySelectorAll('.chat.on .msg.bot .clip-all').length,"
                                 " adf_terms: document.querySelectorAll('.chat.on .clip-mini').length,"
                                 " option: document.querySelectorAll('.chat.on .clipbtn').length})"))
    js("(()=>{const tr=document.querySelectorAll('.chat.on .msg.bot table tr')[1]; const rg=document.createRange();"
       "rg.selectNodeContents(tr); const s=getSelection(); s.removeAllRanges(); s.addRange(rg);"
       "tr.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));})()")
    r["popup"] = _wait(w, "!document.getElementById('clipSel').hidden", 10)
    js("document.getElementById('clipSel').click()")
    r["dialog"] = _wait(w, "document.getElementById('clipDlg').open && JSON.stringify({text: document.getElementById('clipText').textContent,"
                           " module: document.getElementById('clipModule').value, meta: document.getElementById('clipMeta').textContent})", 10)
    js("document.getElementById('clipTitle').value='自測補充詞'; document.getElementById('clipPin').checked=true;"
       "document.getElementById('clipSave').click()")
    r["saved"] = _wait(w, "(clipsCache[current]||[]).length && JSON.stringify(clipsCache[current][0])", 10)
    js("document.querySelector('[data-tab=clips]').click()")
    r["cards"] = _wait(w, "document.querySelectorAll('#cList .clip').length", 10)
    js("document.querySelector('#cList .clip .ins').click()")
    r["input"] = js("document.getElementById('input').value")
    js("document.querySelector('#cList .clip .cont').click()")
    r["input_continue"] = js("document.getElementById('input').value.split('\\n').slice(-1)[0]")
    js("document.getElementById('input').value=''")
    # 回應待確認事項：補充說明上方列出補充詞，插入時標註出處，quotes 寫入 responses.jsonl
    js("document.querySelector('[data-tab=issues]').click()")
    _wait(w, "document.querySelectorAll('#tab-issues .reply').length", 10)
    js("document.querySelector('#tab-issues .reply').click()")
    r["resp_clips"] = _wait(w, "document.getElementById('respDlg').open && document.querySelectorAll('#respClipList .rc').length", 10)
    js("document.querySelector('#respClipList .rc').click(); document.getElementById('respAsk').checked=false")
    r["resp_note"] = js("document.getElementById('respNote').value")
    # 送出會寫入專案的 .adf-desktop/responses.jsonl：先記下原狀，讀完後還原，自測不留下紀錄
    rfile = Path(js("current")) / ".adf-desktop/responses.jsonl"
    before = rfile.read_bytes() if rfile.exists() else None
    made_dir = not rfile.parent.exists()
    js("document.querySelector('#respForm button.primary').click()")
    r["resp_tag"] = _wait(w, "(()=>{const t=document.querySelector('#tab-issues .tag.aiq'); return t ? t.textContent + '｜' + t.title : ''})()", 10)
    try:
        lines = rfile.read_text("utf-8").splitlines()
        r["resp_record_quotes"] = json.loads(lines[-1]).get("quotes")
    finally:
        if before is not None:
            rfile.write_bytes(before)
        elif rfile.exists():
            rfile.unlink()
            if made_dir and not any(rfile.parent.iterdir()):
                rfile.parent.rmdir()
        r["resp_restored"] = (rfile.read_bytes() if rfile.exists() else None) == before
    # 新對話：勾選帶入已釘選的補充詞
    js("document.getElementById('btnNew').click()")
    r["new_dialog"] = _wait(w, "document.getElementById('newDlg').open && document.querySelectorAll('#newBgList li').length", 10)
    js("document.getElementById('newBg').checked=true; document.querySelector('#newDlg button.primary').click()")
    r["background"] = _wait(w, "(chatOf(current).background||{}).n", 10)
    r["background_notice"] = js("[...document.querySelectorAll('.chat.on .notice')].map(x=>x.textContent).join(' | ')")


def _layout(w) -> dict:
    """1360 與 1040 寬度：每個分頁與對話框都沒有橫向捲動。"""
    out = {}
    check = ("JSON.stringify((()=>{const bad=[];"
             "const over=(el,n)=>{if(el&&el.scrollWidth>el.clientWidth+1)bad.push(n+':'+el.scrollWidth+'>'+el.clientWidth)};"
             "over(document.documentElement,'page');over(document.body,'body');over(document.querySelector('main'),'main');"
             "over(document.querySelector('.chat.on'),'chat');over(document.querySelector('.toolbar'),'toolbar');"
             "over(document.querySelector('.tab.on'),document.querySelector('.tab.on').id);"
             "document.querySelectorAll('dialog[open] form').forEach(f=>over(f,'dialog'));"
             "return {width: innerWidth, bad}})())")
    for width in (1360, 1040):
        w.resize(width, 860)
        time.sleep(0.8)
        res = []
        for tab in ("status", "issues", "git", "clips", "glossary"):
            w.evaluate_js(f"document.querySelector('[data-tab={tab}]').click()")
            time.sleep(0.3)
            res.append(json.loads(w.evaluate_js(check)))
        w.evaluate_js("respond(statusCache[current].issues[0])")
        time.sleep(0.3)
        res.append(json.loads(w.evaluate_js(check)))
        w.evaluate_js("document.getElementById('respDlg').close()")
        out[str(width)] = {"inner_width": res[0]["width"], "overflow": sorted({b for x in res for b in x["bad"]})}
    w.resize(1360, 860)
    return out
