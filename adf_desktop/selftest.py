"""自動化畫面測試：ADF_DESKTOP_SELFTEST=<輸出 JSON 路徑> 時，啟動後自動操作畫面、記錄結果再關閉視窗。

流程：選第一個專案 → 等進度與待確認載入 → 送出快捷提問「專案現況」→ 自動回答提問卡片與權限卡片
→ 檢查詞彙標示、Git 分頁、詞彙分頁 → 輸出事件與畫面文字。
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
        result["ui"] = json.loads(w.evaluate_js(
            "JSON.stringify({robot: document.getElementById('robot').getAttribute('class'),"
            " status: document.getElementById('status').innerText,"
            " chat: document.querySelector('.chat.on').innerText,"
            " panel: document.getElementById('tab-status').innerText.slice(0, 1500),"
            " issues: document.getElementById('tab-issues').innerText.slice(0, 1500)})"))
    except Exception as e:  # noqa: BLE001
        result["error"] = f"{type(e).__name__}: {e}"
    shot = os.environ.get("ADF_DESKTOP_SHOT")
    if shot:
        result["screenshot"] = _screenshot(w, shot)
    result["events"] = api._events
    Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    w.destroy()
