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


# alert／confirm 會擋住 evaluate_js：自測時改成記錄下來（confirm 回傳 window.__confirm，預設 true）；同時收集 JS 錯誤
_HOOKS = """
window.__dialogs = []; window.__errors = []; window.__confirm = true;
window.alert = m => { window.__dialogs.push(['alert', String(m)]); };
window.confirm = m => { window.__dialogs.push(['confirm', String(m)]); return window.__confirm; };
window.addEventListener('error', e => window.__errors.push(String(e.message)));
window.addEventListener('unhandledrejection', e => window.__errors.push('unhandled: ' + String(e.reason && e.reason.message || e.reason)));
const _ce = console.error; console.error = (...a) => { window.__errors.push(a.map(String).join(' ')); _ce(...a); };
"""

SELFTEST_DOC = "docs/adf-desktop-selftest.md"
_DOC_TEXT = ("\ufeff# 自測文件\r\n\r\n[跳到第二節](#第二節-細節)\r\n\r\n## 第二節 細節 附錄\r\n\r\n" + "填充行\r\n" * 60 +
             "\r\n## 第二節 細節\r\n\r\n這裡是第二節。\r\n" + "填充行\r\n" * 60)


def _long_md(api) -> str | None:
    """專案內第一份超過 12 行的 md（用來測試帶行號開啟；sample 中未追蹤的檔案在 clone 裡不存在）。"""
    project = api._store.projects[0]["path"]
    for p in sorted(Path(project).glob("**/modules/**/*.md")):
        try:
            if p.read_text("utf-8").count("\n") > 12:
                return p.relative_to(project).as_posix()
        except (OSError, UnicodeDecodeError):
            continue
    return None


def _edit_flow(api, w) -> dict:
    """建立測試檔跑編輯流程；不論成功或中途失敗，結束時都刪掉測試檔（與自測建立的資料夾），專案還原成原狀。"""
    project = Path(api._store.projects[0]["path"])
    f = project / SELFTEST_DOC
    made = [d for d in reversed(f.relative_to(project).parents) if str(d) != "." and not (project / d).exists()]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(_DOC_TEXT.encode("utf-8"))
    r: dict = {}
    try:
        _edit_steps(api, w, project, f, r)
    except Exception as e:  # noqa: BLE001
        r["error"] = f"{type(e).__name__}: {e}"
    finally:
        f.unlink(missing_ok=True)
        for d in reversed(made):
            try:
                (project / d).rmdir()
            except OSError:
                pass
        r["cleaned"] = not f.exists() and not any((project / d).exists() for d in made)
    return r


def _edit_steps(api, w, project: Path, f: Path, r: dict) -> None:
    """點回覆中的 md 路徑 → 預覽 → 同頁錨點 → 編輯 → 儲存（差異確認）→ 外部修改後儲存 → 衝突提示 → 重新載入。"""
    w.evaluate_js(f"addBot(current, '請看 `{SELFTEST_DOC}` 的第二節。')")
    r["link"] = _wait(w, f"(()=>{{const c=[...document.querySelectorAll('.chat.on code.lnk')].find(x=>x.textContent==={json.dumps(SELFTEST_DOC)});"
                         "if(c){c.click();return true}})()", 20)
    r["preview"] = _wait(w, f"document.getElementById('docPath').textContent.startsWith({json.dumps(SELFTEST_DOC)})"
                            " && document.querySelectorAll('#docBody .md-doc [data-anchor]').length", 20)
    _wait(w, "(()=>{const a=document.querySelector('#docBody .md-doc .lnk');if(a){a.click();return true}})()", 10)
    r["anchor"] = _wait(w, "(()=>{const h=document.querySelector('#docBody .md-doc .hl');return h?h.textContent:''})()", 10)
    w.evaluate_js("document.querySelector('#docMode [data-mode=edit]').click()")
    r["editor"] = _wait(w, "!!document.querySelector('#docBody textarea.doc-edit')", 10)
    if not r["editor"]:
        r["note"] = w.evaluate_js("document.getElementById('docNote').textContent")
        return
    w.evaluate_js("(()=>{const t=document.querySelector('#docBody textarea.doc-edit'); t.value=t.value.replace('這裡是第二節。','這裡是第二節（已修改）。'); t.dispatchEvent(new Event('input'))})()")
    r["dirty_tab"] = w.evaluate_js("!!document.querySelector('.dtab.on.dirty')")
    w.evaluate_js("document.getElementById('docSave').click()")
    r["diff_dialog"] = _wait(w, "document.getElementById('diffDlg').open && document.getElementById('dfDiff').innerText", 10)
    w.evaluate_js("[...document.querySelectorAll('#dfActs button')].find(b=>b.textContent==='儲存').click()")
    r["saved_note"] = _wait(w, "(()=>{const n=document.getElementById('docNote');return !n.hidden&&n.textContent.includes('已儲存')?n.textContent:''})()", 10)
    data = f.read_bytes()
    r["saved_keeps_bom_crlf"] = data.startswith(b"\xef\xbb\xbf") and "這裡是第二節（已修改）。\r\n".encode() in data and b"\n" not in data.replace(b"\r\n", b"")
    r["undo_button"] = w.evaluate_js("!document.getElementById('docUndo').hidden")
    # 外部修改（模擬 AI 或 git pull），再儲存 → 衝突
    w.evaluate_js("(()=>{const t=document.querySelector('#docBody textarea.doc-edit'); t.value=t.value+'我的新段落\\n'; t.dispatchEvent(new Event('input'))})()")
    f.write_bytes(data.replace("這裡是第二節（已修改）。".encode(), "外部程式改的。".encode()))
    w.evaluate_js("document.getElementById('docSave').click()")
    _wait(w, "document.getElementById('diffDlg').open", 10)
    w.evaluate_js("[...document.querySelectorAll('#dfActs button')].find(b=>b.textContent==='儲存').click()")
    r["conflict"] = _wait(w, "document.getElementById('diffDlg').open && document.getElementById('dfTitle').textContent.includes('被改過')"
                             " && [...document.querySelectorAll('#dfActs button')].map(b=>b.textContent).join('|')", 10)
    r["not_overwritten"] = "外部程式改的。" in f.read_text("utf-8-sig")
    w.evaluate_js("[...document.querySelectorAll('#dfActs button')].find(b=>b.textContent.startsWith('重新載入')).click()")
    r["reloaded"] = _wait(w, "(()=>{const t=document.querySelector('#docBody textarea.doc-edit');return t&&t.value.includes('外部程式改的。')&&!t.value.includes('我的新段落')})()", 10)
    # 已核准（APPROVED）Module 的文件：要勾選確認才進入編輯（不儲存）
    approved = next((m for m in (api._reports.get(str(project)) or {}).get("modules", []) if m.get("review") == "APPROVED"), None)
    doc = next(iter(sorted((project / (approved or {}).get("path", "-")).glob("*.md"))), None) if approved else None
    if doc:
        w.evaluate_js(f"openDoc(current, {json.dumps(doc.relative_to(project).as_posix())})")
        _wait(w, f"document.getElementById('docPath').textContent.startsWith({json.dumps(doc.relative_to(project).as_posix())})", 10)
        w.evaluate_js("document.querySelector('#docMode [data-mode=edit]').click()")
        r["approved_note"] = _wait(w, "(()=>{const n=document.getElementById('docNote');return !n.hidden&&!document.querySelector('#docBody textarea')"
                                      "&&n.querySelector('input[type=checkbox]')?n.textContent:''})()", 10)
        w.evaluate_js("(()=>{const c=document.querySelector('#docNote input[type=checkbox]');c.checked=true;c.dispatchEvent(new Event('change'));"
                      "[...document.querySelectorAll('#docNote button')].find(b=>b.textContent==='開始編輯').click()})()")
        r["approved_editor"] = _wait(w, "!!document.querySelector('#docBody textarea.doc-edit')", 10)


def _layout(w) -> dict:
    """1360 與 1040 寬：文件檢視器（一般與放大）開啟時沒有橫向捲動、分頁列沒有被蓋住。"""
    out = {}
    js = ("(()=>{const d=document.documentElement, b=document.querySelector('.tabs button[data-tab=status]').getBoundingClientRect();"
          "const el=document.elementFromPoint(b.left+b.width/2, b.top+b.height/2);"
          "return {scroll: d.scrollWidth - d.clientWidth, body: document.body.scrollWidth - document.body.clientWidth,"
          " tabs_visible: !!(el && el.closest('.tabs')), doc_open: !document.getElementById('doc').hidden,"
          " width: innerWidth, doc_width: document.getElementById('doc').offsetWidth,"
          " doc_overflow: [...document.querySelectorAll('#doc, #doc .doc-bar, #doc .doc-head')].some(x => x.scrollWidth > x.clientWidth + 1)}})()")
    for width in (1360, 1040):
        w.resize(width, 800)
        time.sleep(0.8)
        w.evaluate_js("document.getElementById('docTabBtn').click()")
        time.sleep(0.3)
        out[f"{width}"] = w.evaluate_js(js)
        w.evaluate_js("document.getElementById('docWide').click()")
        time.sleep(0.3)
        out[f"{width}_wide"] = w.evaluate_js(js)
        w.evaluate_js("document.getElementById('docWide').click()")
    w.resize(1360, 860)
    return out


def run(api, out: str) -> None:
    w = api._window
    result: dict = {"steps": {}}
    w.events.loaded.wait(180)  # 第一次啟動 WebKit／WebView2 可能超過 pywebview 預設的 20 秒
    try:
        w.evaluate_js(_HOOKS)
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
        result["steps"]["doc_collapsed_by_panel_tab"] = w.evaluate_js(
            "document.getElementById('doc').hidden && !document.getElementById('docTabBtn').hidden")
        # sample 的待確認事項指向的檔案多半不存在（缺少測試報告等），只記錄數量、不點擊；不存在的不應變成連結
        result["steps"]["issue_links"] = w.evaluate_js("document.querySelectorAll('#tab-issues .lnk').length")
        long_md = _long_md(api)
        if long_md:
            w.evaluate_js(f"openDoc(current, {json.dumps(long_md)}, {{line: 12}})")
            result["steps"]["doc_line_hl"] = _wait(w, "(()=>{const h=document.querySelector('#docBody .ln.hl');return h?h.dataset.n:''})()", 20)
            w.evaluate_js("document.querySelector('#docMode [data-mode=preview]').click()")
            result["steps"]["doc_preview"] = _wait(w, "document.querySelectorAll('#docBody .md-doc h2, #docBody .md-doc h3').length", 20)
        result["steps"]["doc_tabs"] = w.evaluate_js("document.querySelectorAll('.dtab').length")
        if os.environ.get("ADF_DESKTOP_SELFTEST_EDIT") == "1":  # 會寫入專案：只對暫存 clone 使用
            result["steps"]["edit"] = _edit_flow(api, w)
        result["steps"]["layout"] = _layout(w)
        w.evaluate_js("window.__confirm = true; document.getElementById('docClose').click()")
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
    try:
        result["dialogs"] = json.loads(w.evaluate_js("JSON.stringify(window.__dialogs || [])"))
        result["js_errors"] = json.loads(w.evaluate_js("JSON.stringify(window.__errors || [])"))
    except Exception:  # noqa: BLE001
        pass
    result["events"] = api._events
    Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    w.destroy()
