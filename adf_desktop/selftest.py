"""自動化畫面測試：ADF_DESKTOP_SELFTEST=<輸出 JSON 路徑> 時，啟動後自動操作畫面、記錄結果再關閉視窗。

流程：選第一個專案 → 等進度與待確認載入 → 送出快捷提問「專案現況」→ 自動回答提問卡片與權限卡片
→ 檢查詞彙標示、連結與文件檢視器 → 補充詞（選取文字 → 存成補充詞 → 插入回應，會寫入專案的
responses.jsonl，請用暫存 clone）→ Git 分頁、詞彙分頁 →（ADF_DESKTOP_SELFTEST_UPDATE=1）ADF 版本列與一鍵更新 →
1360／1040 寬度的橫向捲動 → 輸出事件、畫面文字與 console 錯誤。

更新流程只在 ADF_FRAMEWORK_REPO 是 file://（tests/fake_framework.py 建立的假 repo）時執行：假的 update.sh 只改
專案的 skills-lock.json，自測結束時還原成原本的內容。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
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


# 文件檢視器步驟需要 confirm 回答「確定」時（例如關閉全部），設 window.__confirm = true；預設沿用「取消」。
# 錯誤與對話框的收集在 run() 開頭（window.__errs／window.__dialogs）。
_HOOKS = "window.__confirm = false; window.confirm = m => (__dialogs.push('confirm: ' + m), !!window.__confirm);"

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


class _NoProject(Exception):
    pass


def _gitlab_flow(api, w, url: str) -> dict:
    """從 GitLab 取得專案的對話框（設計 13.10.2）：連線區塊 → 連線 → 清單 50 列 → 搜尋 → 載入更多 → 連線設定 → 關閉。

    對假 GitLab（tests/fake_gitlab.py，token 為 glpat-good）；結束時中斷連線並確認鑰匙圈項目已刪除。
    """
    from . import gitlab
    js = w.evaluate_js
    rows = "document.querySelectorAll('#glRows .gl-row').length"
    clone_parent = tempfile.mkdtemp(prefix="adf-selftest-clone-")
    r: dict = {}
    try:
        js("document.getElementById('btnGitlab').click()")
        r["dialog_open"] = _wait(w, "document.getElementById('gitlabDlg').open", 10)
        r["conn_visible"] = _wait(w, "!document.getElementById('glConn').hidden && document.getElementById('glList').hidden", 10)
        r["token_is_password"] = js("document.getElementById('glToken').type === 'password'")
        r["steps_text"] = js("document.querySelector('#glConn .gl-steps').innerText")
        js(f"(()=>{{const u=document.getElementById('glUrl'); if(!u.readOnly) u.value={json.dumps(url)};}})()")
        js("document.getElementById('glToken').value='glpat-bad'; document.getElementById('glConnect').click()")
        r["bad_token_error"] = _wait(w, "!document.getElementById('glErr').hidden && document.getElementById('glErr').textContent", 15)
        r["still_conn_after_bad"] = js("!document.getElementById('glConn').hidden")
        js("document.getElementById('glToken').value='glpat-good'; document.getElementById('glConnect').click()")
        r["list_visible"] = _wait(w, "!document.getElementById('glList').hidden && document.getElementById('glConn').hidden", 15)
        r["rows"] = _wait(w, f"{rows} === 50 && 50", 20)
        r["who"] = js("document.getElementById('glWho').textContent")
        r["more_visible"] = js("!document.getElementById('glMore').hidden")
        r["row_title"] = js("document.querySelector('#glRows .gl-row').title")
        js("document.getElementById('glSearch').value='p11'; document.getElementById('glSearch').dispatchEvent(new Event('input'))")
        r["rows_search"] = _wait(w, f"(()=>{{const n={rows}; return n > 0 && n < 50 && n}})()", 15)
        js("document.getElementById('glSearch').value=''; document.getElementById('glSearch').dispatchEvent(new Event('input'))")
        r["rows_cleared"] = _wait(w, f"{rows} === 50 && 50", 15)
        js("document.getElementById('glMore').click()")
        r["rows_more"] = _wait(w, f"(()=>{{const n={rows}; return n > 50 && n}})()", 15)
        js("document.getElementById('glSettings').click()")
        r["settings_conn"] = js("!document.getElementById('glConn').hidden && document.getElementById('glList').hidden")
        js("document.getElementById('glTest').click()")
        r["test_steps"] = _wait(w, "[...document.querySelectorAll('#glTestOut div')].map(d => d.textContent).join(' | ')", 15)
        r["layout_overflow"] = js("(()=>{const f=document.querySelector('#gitlabDlg .dlg'); return f.scrollWidth > f.clientWidth + 1})()")
        # 取得：假 GitLab 的 git info/refs 一律回 401，所以 clone 失敗；檢查走完輪詢、顯示錯誤、按鈕恢復
        js("document.getElementById('glConnect').click()")  # 沒有填 token：只確認不會出錯，回到清單要重新連線
        js("document.getElementById('glToken').value='glpat-good'; document.getElementById('glConnect').click()")
        _wait(w, f"{rows} === 50 && 50", 15)
        js(f"document.getElementById('glParent').value={json.dumps(clone_parent)}")
        js("document.querySelector('#glRows .gl-row button').click(); document.querySelector('#glRows .gl-row button')?.click()")
        r["clone_error"] = _wait(w, "!document.getElementById('glErr').hidden && document.getElementById('glErr').textContent", 30)
        r["clone_state_cleared"] = js("!GL.clone && !GL.starting")
        js("document.getElementById('glClose').click()")
        r["closed"] = js("!document.getElementById('gitlabDlg').open")
        r["pass"] = bool(r["dialog_open"] and r["conn_visible"] and r["token_is_password"] and r["bad_token_error"]
                         and r["still_conn_after_bad"] and r["list_visible"] and r["rows"] == 50
                         and r["rows_search"] and r["rows_search"] < 50 and r["rows_cleared"] == 50
                         and r["rows_more"] and r["rows_more"] > 50 and r["settings_conn"]
                         and r["clone_error"] and r["clone_state_cleared"]
                         and not r["layout_overflow"] and r["closed"])
    except Exception as e:  # noqa: BLE001
        r["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            js("(()=>{const d=document.getElementById('gitlabDlg'); if(d.open) d.close()})()")
        except Exception:  # noqa: BLE001
            pass
        api.gitlab_disconnect()
        shutil.rmtree(clone_parent, ignore_errors=True)
        try:
            base, _ = gitlab.base_url(api._store.settings)
        except gitlab.GitLabError:
            base = ""
        r["keyring_cleaned"] = bool(base) and gitlab.get_token(base) is None
    return r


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


def _doc_layout(w) -> dict:
    """1360 與 1040 寬：文件檢視器（一般與放大）開啟時沒有橫向捲動、分頁列沒有被蓋住。"""
    out = {}
    js = ("(()=>{const d=document.documentElement, b=document.querySelector('.tabs button[data-tab=status]').getBoundingClientRect();"
          "const el=document.elementFromPoint(b.left+b.width/2, b.top+b.height/2);"
          "return {scroll: d.scrollWidth - d.clientWidth, body: document.body.scrollWidth - document.body.clientWidth,"
          " tabs_visible: !!(el && el.closest('.tabs')), doc_open: !document.getElementById('doc').hidden,"
          " width: innerWidth, doc_width: document.getElementById('doc').offsetWidth,"
          " doc_overflow: [...document.querySelectorAll('#doc, #doc .doc-bar, #doc .doc-head, #panel .tabs')].some(x => x.scrollWidth > x.clientWidth + 1)}})()")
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
    w.evaluate_js("window.__errs=[];addEventListener('error',e=>__errs.push(String(e.message)));"
                  "addEventListener('unhandledrejection',e=>__errs.push('rejection: '+e.reason));"
                  "(()=>{const ce=console.error;console.error=(...a)=>{__errs.push(a.map(String).join(' '));ce(...a)}})();"
                  # alert／confirm 會擋住 evaluate_js：自測時只記錄，confirm 一律回答「取消」
                  "window.__dialogs=[];window.alert=m=>__dialogs.push('alert: '+m);"
                  "window.confirm=m=>(__dialogs.push('confirm: '+m),false)")
    try:
        w.evaluate_js(_HOOKS)
        gl_url = os.environ.get("ADF_DESKTOP_SELFTEST_GITLAB")
        if gl_url:
            result["steps"]["gitlab"] = _gitlab_flow(api, w, gl_url)
            if not api._store.projects:
                raise _NoProject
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
        result["steps"]["doc_layout"] = _doc_layout(w)
        w.evaluate_js("window.__confirm = true; document.getElementById('docClose').click(); window.__confirm = false")
        w.evaluate_js("document.querySelector('[data-tab=git]').click()")
        result["steps"]["git_commits"] = _wait(w, "document.querySelectorAll('.commit').length", 30)
        if os.environ.get("ADF_DESKTOP_SELFTEST_CHANGES") == "1":  # 會改動專案檔案再還原：只對暫存 clone 使用
            result["steps"]["changes"] = _changes_flow(api, w)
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
        if os.environ.get("ADF_DESKTOP_SELFTEST_UPDATE") == "1":
            if os.environ.get("ADF_FRAMEWORK_REPO", "").startswith("file://"):
                result["steps"]["update"] = _update_flow(api, w)
            else:
                result["steps"]["update"] = "skip：ADF_FRAMEWORK_REPO 必須是 file:// 的假 repo"
        result["steps"]["approval"] = _approval(api, w)
        result["steps"]["layout"] = _layout(w)
        result["ui"] = json.loads(w.evaluate_js(
            "JSON.stringify({robot: document.getElementById('robot').getAttribute('class'),"
            " status: document.getElementById('status').innerText,"
            " chat: document.querySelector('.chat.on').innerText,"
            " panel: document.getElementById('tab-status').innerText.slice(0, 1500),"
            " issues: document.getElementById('tab-issues').innerText.slice(0, 1500)})"))
    except _NoProject:
        result["steps"]["rest"] = "skip：沒有專案，只跑了 GitLab 流程"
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


def _update_flow(api, w) -> dict:
    """版本列（非工程師只有說明）→ 角色改工程師 → 前置檢查不通過（skills-lock.json 未提交）→ 確認對話框
    → 執行假的更新腳本 → 成功與建議提交訊息。

    會改專案的 skills-lock.json（假腳本改 ref）：不論成功或失敗，結束時寫回原本的內容。
    """
    project = Path(api._store.projects[0]["path"])
    lock = project / "skills-lock.json"
    before = lock.read_bytes()
    r: dict = {}
    js = w.evaluate_js
    role = api._store.settings.get("role")
    try:
        js("document.querySelector('[data-tab=status]').click()")
        js("document.getElementById('role').value='pm'; document.getElementById('role').onchange()")
        r["row_not_engineer"] = _wait(w, "(()=>{const e=document.getElementById('adfVer');return e&&e.querySelector('.vnote')"
                                         "&&!document.getElementById('verGo')?e.innerText:''})()", 90)
        r["api_rejects_not_engineer"] = api.adf_update(str(project), "v5.9.0")
        js("document.getElementById('role').value='dev'; document.getElementById('role').onchange()")
        r["row"] = _wait(w, "(()=>{const b=document.getElementById('verGo');return b?document.getElementById('adfVer').innerText:''})()", 90)
        r["dot"] = js("(()=>{const d=document.querySelector('.proj.on .vdot');return !!d&&!d.hidden})()")
        lock.write_bytes(before + b"\n")  # 未提交的修改：前置檢查要擋下
        js("document.getElementById('verGo').click()")
        r["blocked"] = _wait(w, "document.getElementById('updDlg').open && document.getElementById('upTitle').textContent.includes('不能更新')"
                                " && document.getElementById('upBody').innerText", 60)
        js("document.getElementById('updDlg').close()")
        lock.write_bytes(before)
        js("document.getElementById('verGo').click()")
        r["confirm"] = _wait(w, "document.getElementById('updDlg').open && document.getElementById('upTitle').textContent==='更新 ADF'"
                                " && document.getElementById('upBody').innerText", 60)
        r["confirm_links"] = js("[...document.querySelectorAll('#upBody a')].map(a=>a.textContent).join(' | ')")
        js("document.querySelector('#upActs button.primary').click()")
        r["send_blocked"] = _wait(w, "document.getElementById('sendBtn').disabled && document.querySelector('.proj.on').classList.contains('busy')", 10)
        r["done"] = _wait(w, "document.getElementById('upTitle').textContent==='ADF 已更新' && document.getElementById('upResult').innerText", 120)
        r["log"] = js("document.getElementById('upLog').textContent.split('\\n').filter(x=>x.includes('FAKE-UPDATE')||x.includes('完成')).join(' | ')")
        if not r["done"]:
            r["title"] = js("document.getElementById('upTitle').textContent")
            r["result"] = js("document.getElementById('upResult').innerText")
            r["full_log"] = js("document.getElementById('upLog').textContent")[-2000:]
        r["ref_after"] = json.loads(lock.read_text("utf-8"))["skills"]["adf-project-install"]["ref"]
        js("[...document.querySelectorAll('#upActs button')].find(b=>b.textContent==='關閉').click()")
        r["row_after"] = _wait(w, "(()=>{const e=document.getElementById('adfVer');return e&&e.innerText.includes('已是最新')?e.innerText:''})()", 60)
        r["dot_after"] = js("(()=>{const d=document.querySelector('.proj.on .vdot');return !!d&&!d.hidden})()")
        r["send_enabled"] = js("!document.getElementById('sendBtn').disabled")
        r["notice"] = js("[...document.querySelectorAll('.chat.on .notice')].map(x=>x.textContent).filter(t=>t.includes('ADF')).join(' | ')")
        js("document.querySelector('[data-tab=git]').click()")
        r["git_hint"] = _wait(w, "(()=>{const e=document.getElementById('gUpd');return e&&e.innerText})()", 30)
    except Exception as e:  # noqa: BLE001
        r["error"] = f"{type(e).__name__}: {e}"
    finally:
        lock.write_bytes(before)
        r["restored"] = lock.read_bytes() == before
        js(f"document.getElementById('role').value={json.dumps(role)}; document.getElementById('role').onchange()")
        js("document.querySelector('[data-tab=status]').click()")
    return r


def _changes_flow(api, w) -> dict:
    """本次異動：提醒列、Git 分頁的變更清單、差異檢視、只寫檔名的連結、刪除的檔案、請 AI 說明差異。

    在專案中改一個已提交的檔案、新增一個、刪除一個，結束時一律還原（只對暫存 clone 使用）。
    """
    js = w.evaluate_js
    proj = Path(js("current"))
    tracked = subprocess.run(["git", "ls-files", "*.md"], cwd=proj, capture_output=True, text=True).stdout.split()
    if len(tracked) < 2:
        return {"skip": "專案中已提交的 md 檔不足兩個"}
    mod, gone = proj / tracked[0], proj / tracked[1]
    new = proj / "adf-desktop-selftest-new.md"
    orig_mod, orig_gone = mod.read_bytes(), gone.read_bytes()
    r: dict = {"files": [tracked[0], tracked[1], new.name]}
    try:
        mod.write_bytes(orig_mod + "\n自測新增的一行\n".encode())
        gone.unlink()
        new.write_text("# 自測新增的檔案\n", "utf-8")
        js("refreshGitNag(current)")
        r["nag"] = _wait(w, "!document.getElementById('gitNag').hidden && document.getElementById('gitNag').innerText", 20)
        js("[...document.querySelectorAll('#gitNag button')].find(b => b.textContent === '查看變更').click()")
        r["rows"] = _wait(w, "document.querySelectorAll('#tab-git .chg').length", 20)
        r["labels"] = js("[...document.querySelectorAll('#tab-git .chg .tag')].map(x => x.textContent).sort().join('、')")
        js(f"[...document.querySelectorAll('#tab-git .chg')].find(x => x.querySelector('.nm').textContent.startsWith({json.dumps(tracked[0])})).querySelector('.df').click()")
        r["diff_added"] = _wait(w, "document.querySelectorAll('#docBody .diffv .add').length", 20)
        r["diff_bar"] = js("document.querySelector('#docBody .diff-bar span')?.textContent")
        # 請 AI 說明差異：攔下送出的文字（不真的送給 AI）
        js("window.__sent = null; window.__send = send; send = t => { window.__sent = t; }")
        js("[...document.querySelectorAll('#docBody .diff-bar button')].find(b => b.textContent.includes('AI')).click()")
        sent = _wait(w, "window.__sent", 10) or ""
        r["ask_has_diff"] = "自測新增的一行" in sent and "只說明，不要修改檔案" in sent
        js("[...document.querySelectorAll('#gitNag button, #gNagBox button')].find(b => b.textContent === '請 AI 協助提交').click()")
        r["commit_prompt"] = (js("window.__sent") or "")[:20]
        js("send = window.__send")
        # 只寫檔名的連結：新增的檔案、刪除的檔案
        js(f"addBot(current, '已建立 `{new.name}`，並刪除了 {Path(tracked[1]).name}。')")
        r["bare_links"] = _wait(w, "[...document.querySelectorAll('.chat.on .msg.bot:last-child .lnk')].map(x => JSON.parse(x.dataset.link).kind).join(',')", 20)
        js("document.querySelector('.chat.on .msg.bot:last-child .lnk.gone')?.click()")
        r["deleted_doc"] = _wait(w, "document.querySelector('#docPath')?.textContent.includes('已刪除') && document.querySelectorAll('#docBody .diffv .del').length", 20)
        if not r["deleted_doc"]:
            r["deleted_dbg"] = js("JSON.stringify({gone: document.querySelectorAll('.chat.on .lnk.gone').length, hidden: document.getElementById('doc').hidden,"
                                  " path: document.getElementById('docPath').textContent, body: document.getElementById('docBody').innerText.slice(0, 200),"
                                  " dialogs: window.__dialogs || null})")
    finally:
        mod.write_bytes(orig_mod)
        gone.write_bytes(orig_gone)
        new.unlink(missing_ok=True)
        js("window.__confirm = true; document.getElementById('docClose').click(); window.__confirm = false")
        js("refreshGitNag(current)")
    r["restored"] = subprocess.run(["git", "status", "--porcelain"], cwd=proj, capture_output=True, text=True).stdout.strip() == ""
    r["nag_after"] = _wait(w, "document.getElementById('gitNag').hidden", 10)
    return r


def _approval(api, w) -> dict:
    """AI 操作授權：選單三種模式、依角色的說明、詢問卡片顯示危險原因；結束時還原設定。"""
    js = w.evaluate_js
    before = {k: api._store.settings.get(k) for k in ("approval_mode", "role")}
    r: dict = {}
    try:
        r["options"] = js("[...document.querySelectorAll('#approval option')].map(o => o.text).join('｜')")
        js("document.getElementById('approval').value='auto'; document.getElementById('approval').dispatchEvent(new Event('change'))")
        time.sleep(0.5)
        r["saved"] = api._store.settings.get("approval_mode")
        r["hint_auto"] = js("document.getElementById('approvalHint').textContent")
        js("permissionCard(current, {id: 'selftest', tool: 'Bash', summary: 'git commit -m x', reason: '危險操作：改變 Git 版本紀錄或工作區'})")
        r["card_reason"] = js("[...document.querySelectorAll('.chat.on .perm-why')].pop()?.textContent || ''")
        js("document.querySelector('.chat.on .card:last-child')?.remove()")
        js("document.getElementById('approval').value='role'; document.getElementById('approval').dispatchEvent(new Event('change'))")
        time.sleep(0.5)
        r["hint_role"] = js("document.getElementById('approvalHint').textContent")
    finally:
        api._store.update_settings(before)
        js("fillApproval()")
    return r


def _layout(w) -> dict:
    """1360 與 1040 寬度：每個分頁與對話框都沒有橫向捲動。"""
    out = {}
    check = ("JSON.stringify((()=>{const bad=[];"
             "const over=(el,n)=>{if(el&&el.scrollWidth>el.clientWidth+1)bad.push(n+':'+el.scrollWidth+'>'+el.clientWidth)};"
             "over(document.documentElement,'page');over(document.body,'body');over(document.querySelector('main'),'main');"
             "over(document.querySelector('.chat.on'),'chat');over(document.querySelector('.toolbar'),'toolbar');"
             "over(document.querySelector('.tab.on'),document.querySelector('.tab.on').id);"
             "document.querySelectorAll('dialog[open] form, dialog[open] .dlg, dialog[open] pre').forEach(f=>over(f,'dialog'));"
             "over(document.getElementById('adfVer'),'adfVer');"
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
        # 更新確認對話框（以假的目標版本預覽，不執行）；結束後重新讀版本資訊
        w.evaluate_js("document.querySelector('[data-tab=status]').click();"
                      "versionCache[current]={...(versionCache[current]||{}),installed:true,current:'v5.9.0-beta.6',target:'v9.9.9-beta.1',"
                      "target_pre:true,button:'更新到 v9.9.9-beta.1',message:'有較新的測試版 v9.9.9-beta.1。'};renderVersion(current);startUpdate(current,true)")
        time.sleep(0.4)
        res.append(json.loads(w.evaluate_js(check)))
        w.evaluate_js("document.getElementById('updDlg').close(); loadVersion(current)")
        time.sleep(0.3)
        out[str(width)] = {"inner_width": res[0]["width"], "overflow": sorted({b for x in res for b in x["bad"]})}
    w.resize(1360, 860)
    return out
