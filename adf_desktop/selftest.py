"""自動化畫面測試：ADF_DESKTOP_SELFTEST=<輸出 JSON 路徑> 時，啟動後自動操作畫面、記錄結果再關閉視窗。

流程：選第一個專案 → 等進度與待確認載入 → 送出快捷提問「專案現況」→ 自動回答提問卡片與權限卡片
→ 檢查詞彙標示、連結與文件檢視器 → 補充詞（選取文字 → 存成補充詞 → 插入回應，會寫入專案的
responses.jsonl，請用暫存 clone）→ Git 分頁、詞彙分頁 →（ADF_DESKTOP_SELFTEST_UPDATE=1）ADF 版本列與一鍵更新 →
1360／1040 寬度的橫向捲動 → 輸出事件、畫面文字與 console 錯誤。

ADF_DESKTOP_SELFTEST_GITLAB（假 GitLab，用 `python tests/fake_gitlab.py` 啟動，內有預先放好的議題單）另外跑 steps.tickets：
建一個 origin 指向假 GitLab 的暫存專案（尚未安裝 ADF）→ 安裝畫面（非工程師的說明、工程師的按鈕與確認對話框，不執行安裝、
安裝未完成的還原說明）→ 議題單分頁（未連線、看板 9 欄與各欄張數、篩選、提出需求、詳細視窗不執行假造的 HTML）→ 1360／1040 寬沒有
整頁橫向捲動。同一段裡的處理按鈕另記在 steps.ticket_actions（待確認 → 退回補充 → 重新送出 → 確認 → 開始處理 → 完成 →
驗收結案、衝突、指派、留言、修正狀態）；自動回填進度記在 steps.tickets 的 sync_*。安裝畫面需要 ADF_FRAMEWORK_REPO 指向假 repo（tests/fake_framework.py），避免連到 GitHub。

更新流程只在 ADF_FRAMEWORK_REPO 是 file://（tests/fake_framework.py 建立的假 repo）時執行：假的 update.sh 只改
專案的 skills-lock.json，自測結束時還原成原本的內容。
"""
from __future__ import annotations

import json
import os
import re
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
        _wait(w, "typeof S !== 'undefined' && !!S && !!GL.st", 60)  # init() 做完（GL.st 是最後一步），避免點太早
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


# 與 tests/fake_gitlab.py 的 SEED_COLUMNS 相同（單獨啟動時預先放的議題單資料）
SEED_COLUMNS = {"unknown": 2, "new": 2, "need-info": 1, "confirmed": 1, "in-progress": 2,
                "waiting": 1, "done": 1, "closed": 3, "rejected": 0}
_COL_NAMES = "狀態不明｜待確認｜退回補充｜已確認｜處理中｜等待｜待驗收｜已結案｜不處理"
_GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_TERMINAL_PROMPT": "0"}


def _git(args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=_GIT_ENV)


def _ticket_actions_flow(api, w, path: str, iid_new: int, a: dict) -> None:
    """詳細視窗的處理按鈕（設計 13.12.3）。對假 GitLab：開一張「待確認」→ 退回補充（必填留言）→ 重新送出 → 確認（選負責人）
    → 開始處理 → 完成 → 驗收結案，每步確認詳細視窗與看板欄位；另測衝突、指派、留言、修正狀態、留言裡的 HTML 不執行。"""
    js = w.evaluate_js
    col = lambda i: ("(()=>{const c=document.querySelector('#tkBoard .tk-card[data-iid=\"" + str(i) + "\"]'); return c ? c.closest('.tk-col').dataset.key : ''})()")  # noqa: E731
    status = "(document.querySelector('#tkdMeta .tk-st')||{}).textContent"
    notes = "document.querySelectorAll('#tkdNotes .tk-note-i').length"
    who = "(document.querySelector('#tkdMeta .tk-who')||{}).textContent"
    done = lambda st: _wait(w, f"document.getElementById('tkdMsg').textContent === '已完成' && {status} === {json.dumps(st)} && 'ok'", 30)  # noqa: E731

    def open_detail(i, act):
        js(f"tkOpenAt(TK.path, {i}, TK.ctx)")
        return _wait(w, f"!!document.querySelector('#tkdActs [data-act={act}]') && {status} && 'ok'", 20)

    def click_act(act):
        js(f"document.querySelector('#tkdActs [data-act={act}]').click()")
        return _wait(w, "!!document.getElementById('tkdText') && 'ok'", 10)

    def send(text=None):
        if text is not None:
            js(f"(()=>{{const t=document.getElementById('tkdText'); t.value={json.dumps(text)}; t.oninput();}})()")
        js("(()=>{const b=document.getElementById('tkdSend'); b.click(); b.click();})()")  # 連按兩次：只能送一次

    dialogs0 = js("__dialogs.length")
    # 角色排序（pm／sa 確認類在前）
    a["sort_pm"] = js("(()=>{const o=TK.ctx.role; TK.ctx.role='pm'; const x=tkSortActs([{id:'reopen'},{id:'accept'},{id:'confirm'}]).map(z=>z.id).join(); TK.ctx.role=o; return x})()")
    a["sort_dev"] = js("(()=>{const o=TK.ctx.role; TK.ctx.role='dev'; const x=tkSortActs([{id:'accept'},{id:'resume'},{id:'reopen'}]).map(z=>z.id).join(); TK.ctx.role=o; return x})()")
    # 待確認 → 退回補充（必填留言）
    a["open"] = open_detail(iid_new, "need_info")
    a["buttons_new"] = js("[...document.querySelectorAll('#tkdActs button')].map(b => b.textContent).join('｜')")
    a["meta_new"] = js("document.getElementById('tkdMeta').innerText")
    a["comment_form_hidden"] = js("document.getElementById('tkdForm').hidden")
    a["need_form"] = click_act("need_info")
    a["need_label"] = js("[...document.querySelectorAll('#tkdForm label')].map(l => l.textContent).join('|')")
    a["need_maxlength"] = js("document.getElementById('tkdText').maxLength")
    a["need_send_disabled_blank"] = js("document.getElementById('tkdSend').disabled")
    js("(()=>{const t=document.getElementById('tkdText'); t.value='   '; t.oninput();})()")
    a["need_send_disabled_spaces"] = js("document.getElementById('tkdSend').disabled")
    send('請補充報表欄位 <img src=x onerror="window.__xss=9"> 與範例')
    a["need_done"] = done("退回補充")
    a["need_notes"] = js(notes)
    a["need_col"] = _wait(w, f"{col(iid_new)} === 'need-info' && 'need-info'", 30)
    a["need_xss"] = json.loads(js("JSON.stringify({xss: window.__xss === undefined, imgs: document.querySelectorAll('#tkDetailDlg img').length,"
                                  " literal: document.getElementById('tkdNotes').textContent.includes('<img src=x onerror=')})"))
    # 退回補充 → 重新送出（選填，空白可送）
    a["resubmit_form"] = click_act("resubmit")
    a["resubmit_send_enabled_blank"] = js("!document.getElementById('tkdSend').disabled")
    a["resubmit_label"] = js("[...document.querySelectorAll('#tkdForm label')].map(l => l.textContent).join('|')")
    send()
    a["resubmit_done"] = done("待確認")
    a["resubmit_col"] = _wait(w, f"{col(iid_new)} === 'new' && 'new'", 30)
    # 待確認 → 確認（選負責人：只列有效成員、可搜尋）
    a["confirm_form"] = click_act("confirm")
    a["members_all"] = _wait(w, "document.querySelectorAll('#tkdForm .tk-mem').length === 2 && 2", 10)
    js("(()=>{const q=document.querySelector('#tkdForm .tk-pq'); q.value='李'; q.oninput();})()")
    a["members_search"] = _wait(w, "document.querySelectorAll('#tkdForm .tk-mem').length === 1 && document.querySelector('#tkdForm .tk-mem').textContent", 10)
    js("document.querySelector('#tkdForm .tk-mem').click()")
    a["confirm_picked"] = js("document.querySelector('#tkdForm .tk-assrow').textContent")
    send()
    a["confirm_done"] = done("已確認")
    a["confirm_who"] = js(who)
    a["confirm_col"] = _wait(w, f"{col(iid_new)} === 'confirmed' && 'confirmed'", 30)
    # 已確認 → 開始處理 → 完成 → 驗收結案
    a["start_form"] = click_act("start")
    send()
    a["start_done"] = done("處理中")
    a["start_col"] = _wait(w, f"{col(iid_new)} === 'in-progress' && 'in-progress'", 30)
    a["start_notes"] = js(notes)
    a["finish_form"] = click_act("finish")
    send("做完了")
    a["finish_done"] = done("待驗收")
    a["finish_col"] = _wait(w, f"{col(iid_new)} === 'done' && 'done'", 30)
    a["accept_form"] = click_act("accept")
    send()
    a["accept_done"] = done("已結案")
    a["accept_col"] = _wait(w, f"{col(iid_new)} === 'closed' && 'closed'", 30)
    a["closed_meta"] = js("document.getElementById('tkdMeta').innerText")
    a["closed_buttons"] = js("[...document.querySelectorAll('#tkdActs button')].map(b => b.textContent).join('｜')")
    a["closed_no_assign_comment"] = js("!document.getElementById('tkdAssignBtn') && !document.getElementById('tkdCommentBtn')")
    # 衝突：開著詳細視窗時，別人（這裡用 API 直接指派）改了這張單
    a["conflict_open"] = open_detail(1, "need_info")
    api.ticket_assign(path, 1, 7)
    click_act("need_info")
    send("我也要退回")
    a["conflict_msg"] = _wait(w, f"(()=>{{const m=document.getElementById('tkdMsg').textContent; return m.includes('剛被別人改過') && {who}.includes('李大華') && m}})()", 30)
    kept = "(()=>{const t=document.getElementById('tkdText'); return !!t && t.value === '我也要退回' && !document.getElementById('tkdForm').hidden && 'kept'})()"
    a["conflict_text_kept"] = _wait(w, kept, 10)  # 衝突重讀後，同一個動作的表單帶回剛打的字
    a["conflict_unchanged_col"] = js(col(1))
    # 再來一次：別人留言（updated_at 變了）→ 再送 → 又衝突，文字仍在
    api.ticket_comment(path, 1, "別人的留言")
    send()
    a["conflict2_msg"] = _wait(w, "document.getElementById('tkdMsg').textContent.includes('剛被別人改過') && document.querySelectorAll('#tkdNotes .tk-note-i').length === 1 && 'ok'", 30)
    a["conflict2_text_kept"] = _wait(w, kept, 10)
    js("document.getElementById('tkdCancel').click()")
    # 指派與取消指派、只留言（第 2 張，待確認）
    a["assign_open"] = open_detail(2, "confirm")
    js("document.getElementById('tkdAssignBtn').click()")
    a["assign_list"] = _wait(w, "[...document.querySelectorAll('#tkdForm .tk-mem')].some(b => b.textContent.includes('王小明')) && 'ok'", 10)
    a["unassign_hidden_when_none"] = js("!document.getElementById('tkdUnassign')")
    js("[...document.querySelectorAll('#tkdForm .tk-mem')].find(b => b.textContent.includes('王小明')).click()")
    a["assign_who"] = _wait(w, f"document.getElementById('tkdMsg').textContent === '已完成' && {who}.includes('王小明') && {who}", 30)
    js("document.getElementById('tkdAssignBtn').click()")
    a["unassign_button"] = _wait(w, "!!document.getElementById('tkdUnassign') && 'ok'", 10)
    js("document.getElementById('tkdUnassign').click()")
    a["unassign_who"] = _wait(w, f"document.getElementById('tkdMsg').textContent === '已完成' && {who}.includes('未指派') && {who}", 30)
    js("document.getElementById('tkdCommentBtn').click()")
    a["comment_form"] = _wait(w, "!!document.getElementById('tkdText') && 'ok'", 10)
    a["comment_send_disabled_blank"] = js("document.getElementById('tkdSend').disabled")
    send("自測的獨立留言")
    a["comment_notes"] = _wait(w, f"document.getElementById('tkdMsg').textContent === '已完成' && {notes} === 1 && 1", 30)
    a["comment_status_same"] = js(status)
    # 狀態不明 → 修正狀態（第 11 張，沒有狀態標籤）
    a["fix_open"] = open_detail(11, "fix_status")
    a["fix_buttons"] = js("[...document.querySelectorAll('#tkdActs button')].map(b => b.textContent).join('｜')")
    a["fix_form"] = click_act("fix_status")
    a["fix_options"] = js("[...document.querySelectorAll('#tkdToStatus option')].length")
    a["fix_send_disabled_nostatus"] = js("document.getElementById('tkdSend').disabled")
    js("(()=>{const s=document.getElementById('tkdToStatus'); s.value='new'; s.onchange();})()")
    a["fix_send_enabled"] = js("!document.getElementById('tkdSend').disabled")
    send()
    a["fix_done"] = done("待確認")
    a["fix_col"] = _wait(w, f"{col(11)} === 'new' && 'new'", 30)
    # 開始處理 → 交給 adf-develop（設計 13.20）：第 4 張（已確認、需求），以假的本機報告（admin-auth 正在處理 #5）
    api._reports[path] = {"modules": [{"id": "admin-auth", "work_item_id": "WI-003", "title": "#5 批次匯入", "done": 1, "total": 5, "current": "Design"},
                                      {"id": "survey", "work_item_id": "CHANGE_ME", "title": "CHANGE_ME", "done": 0, "total": 5, "current": ""}]}
    try:
        val = lambda i: f"document.getElementById('{i}').value"  # noqa: E731
        hint = "(()=>{const h=document.getElementById('tkdStartHint'); return h.hidden ? '' : h.textContent})()"
        set_role = lambda v: js(f"document.getElementById('role').value={json.dumps(v)}; document.getElementById('role').onchange()")  # noqa: E731
        set_role("pm")  # PM 不使用 adf-develop：只有改狀態的表單（設計 13.3）
        _wait(w, "S.settings.role === 'pm'", 10)
        a["ai_pm_open"] = open_detail(4, "start")
        js("document.querySelector('#tkdActs [data-act=start]').click()")
        a["ai_pm_form"] = js("!document.getElementById('tkdStartMod') && document.getElementById('tkdForm').innerText.includes('由工程師或 SA 進行')")
        js("document.getElementById('tkdCancel').click(); document.getElementById('tkdClose').click()")
        set_role("dev")
        _wait(w, "S.settings.role === 'dev'", 10)
        a["ai_open"] = open_detail(4, "start")
        js("document.querySelector('#tkdActs [data-act=start]').click()")
        a["ai_form"] = _wait(w, "!!document.getElementById('tkdStartMod') && 'ok'", 10)
        a["ai_default"] = js(f"[{val('tkdStartMod')}, {val('tkdStartKind')}, document.getElementById('tkdSend').disabled].join()")
        js("const m=document.getElementById('tkdStartMod'); m.value='admin-auth'; m.onchange()")
        a["ai_busy"] = js(f"{val('tkdStartKind')} + '｜' + {hint}")
        js("const m=document.getElementById('tkdStartMod'); m.value='survey'; m.onchange()")
        a["ai_free"] = js(f"{val('tkdStartKind')} + '｜' + {hint}")
        js("document.getElementById('tkdText').value='自測開始處理'; TK.cur.r.updated_at='stale'; document.getElementById('tkdSend').click()")
        a["ai_conflict"] = _wait(w, f"document.getElementById('tkdMsg').textContent.includes('剛被別人改過') && !!document.getElementById('tkdStartMod')"
                                    f" && {val('tkdStartMod')} === 'survey' && {val('tkdText')} === '自測開始處理' && 'ok'", 20)
        js("document.getElementById('input').value=''; const b=document.getElementById('tkdSend'); b.click(); b.click()")
        a["ai_chat"] = _wait(w, "!document.getElementById('tkDetailDlg').open && (chatOf(current).ticket||{}).iid === 4 && document.getElementById('input').value", 30)
        a["ai_notice"] = js("[...document.querySelectorAll('.chat.on .notice')].some(n => n.textContent.includes('已開始處理議題單 #4'))"
                            " && [...document.querySelectorAll('.chat.on .notice')].some(n => n.textContent.includes('下一則訊息會附上議題單 #4'))")
        a["ai_order"] = js("(()=>{const t=chatJoin(document.getElementById('input').value, {text: 'BG'}, chatOf(current).ticket, true);"
                           " return t.startsWith('/adf-develop ') && t.indexOf('<adf-desktop-ticket') > t.indexOf('Refs #4') && !t.includes('BG')})()")
        a["ai_col"] = _wait(w, f"{col(4)} === 'in-progress' && 'in-progress'", 30)
        d = api.ticket_detail(path, 4)
        a["ai_gitlab"] = {"labels": [x for x in d["labels"] if x.startswith(("adf-status", "adf-module"))],
                          "note": (d["notes"][-1]["body"] if d["notes"] else "")}
        js("[...document.querySelectorAll('.chat.on .notice button.link')].filter(b => b.textContent === '不要帶入').pop().click();"
           " document.getElementById('input').value = ''")
    finally:
        api._reports.pop(path, None)
    a["dialogs"] = js("__dialogs.length") - dialogs0
    js("(()=>{const d=document.getElementById('tkDetailDlg'); if (d.open) document.getElementById('tkdClose').click()})()")
    sx = a["need_xss"]
    a["pass"] = bool(
        a["sort_pm"] == "accept,confirm,reopen" and a["sort_dev"] == "resume,accept,reopen"
        and a["open"] and a["buttons_new"].startswith("確認｜退回補充｜不處理｜") and a["buttons_new"].endswith("指派…｜留言…")
        and "GitLab 開啟中" in a["meta_new"] and "未指派" in a["meta_new"] and a["comment_form_hidden"]
        and a["need_form"] and "必填" in a["need_label"] and a["need_maxlength"] == 10000
        and a["need_send_disabled_blank"] and a["need_send_disabled_spaces"]
        and a["need_done"] and a["need_notes"] == 1 and a["need_col"] and sx["xss"] and sx["imgs"] == 0 and sx["literal"]
        and a["resubmit_form"] and a["resubmit_send_enabled_blank"] and "選填" in a["resubmit_label"]
        and a["resubmit_done"] and a["resubmit_col"]
        and a["confirm_form"] and a["members_all"] == 2 and a["members_search"] and "李大華" in a["members_search"]
        and "李大華" in a["confirm_picked"] and a["confirm_done"] and "李大華" in (a["confirm_who"] or "") and a["confirm_col"]
        and a["start_form"] and a["start_done"] and a["start_col"] and a["start_notes"] == 2
        and a["finish_form"] and a["finish_done"] and a["finish_col"]
        and a["accept_form"] and a["accept_done"] and a["accept_col"]
        and "GitLab 已關閉" in a["closed_meta"] and a["closed_buttons"] == "重新開啟" and a["closed_no_assign_comment"]
        and a["conflict_open"] and a["conflict_msg"] and a["conflict_text_kept"] and a["conflict2_msg"] and a["conflict2_text_kept"] and a["conflict_unchanged_col"] == "new"
        and a["assign_open"] and a["assign_list"] and a["unassign_hidden_when_none"] and "王小明" in (a["assign_who"] or "")
        and a["unassign_button"] and "未指派" in (a["unassign_who"] or "")
        and a["comment_form"] and a["comment_send_disabled_blank"] and a["comment_notes"] == 1 and a["comment_status_same"] == "待確認"
        and a["fix_open"] and a["fix_buttons"] == "修正狀態｜Module…｜指派…｜留言…" and a["fix_form"] and a["fix_options"] == 9
        and a["fix_send_disabled_nostatus"] and a["fix_send_enabled"] and a["fix_done"] and a["fix_col"]
        and a["ai_pm_open"] and a["ai_pm_form"] and a["ai_open"] and a["ai_form"] and a["ai_default"] == ",NEW/FEATURE,true"
        and a["ai_busy"] == "CHANGE/FEATURE｜admin-auth 目前的 Work Item 是 WI-003（#5），尚未結案。先完成 #5，或改選別的 Module"
        and a["ai_free"] == "CHANGE/FEATURE｜" and a["ai_conflict"]
        and (a["ai_chat"] or "").startswith("/adf-develop 依議題單 #4 處理：Module survey，建立 CHANGE Work Item（Intent：FEATURE）。")
        and a["ai_notice"] and a["ai_order"] and a["ai_col"]
        and a["ai_gitlab"] == {"labels": ["adf-status::in-progress", "adf-module:survey"], "note": "開始處理，Module：survey（CHANGE／FEATURE）\n自測開始處理"}
        and a["dialogs"] == 0)


def _todo_flow(api, w, path: str, t: dict, f: dict) -> None:
    """收件匣（設計 13.18）：先查一次建立未讀基準 → 建一張單指派給目前的使用者（wang.xm，成員編號 1）→ 未讀數、
    「指派給我」分組與「尚未確認」→ 點一列開詳細視窗、變成已讀（重查後仍是已讀）；
    推送後：以合成的推送結果呼叫 pushFollow（假 GitLab 不收 git push），檢查議題單與建議按鈕、預設留言。"""
    js = w.evaluate_js
    t.pop("skipped", None)
    f.pop("skipped", None)
    loaded = "(()=>{const n=TODO.last; return () => TODO.last > n && !TODO.loading})()"
    js(f"window.__todoDone = {loaded}; todoLoad(true)")
    _wait(w, "window.__todoDone()", 30)
    t["unread_before"] = js("TODO.unread")
    made = api.ticket_create(path, "feature", "自測待辦", "", [])
    iid = made["iid"]
    row = f"document.querySelector('#todoList section[data-group=assigned] .todo-row[data-iid=\"{iid}\"]')"
    try:
        api.ticket_assign(path, iid, 1)
        js(f"window.__todoDone = {loaded}; todoLoad(true)")
        _wait(w, "window.__todoDone()", 30)
        t["count"] = js("(()=>{const b=document.getElementById('btnTodo'); return !b.hidden && !document.getElementById('todoN').hidden && document.getElementById('todoN').textContent})()")
        t["button_text"] = js("document.getElementById('btnTodo').textContent")
        js("document.getElementById('btnTodo').click()")
        t["list_open"] = _wait(w, "document.getElementById('todoDlg').open && document.querySelectorAll('#todoList .todo-row').length", 10)
        t["groups"] = js("[...document.querySelectorAll('#todoList section')].map(x => x.dataset.group).join(',')")
        t["row_text"] = js(f"({row}||{{}}).innerText")
        t["row_class"] = js(f"({row}||{{}}).className")
        t["row_dot"] = js(f"!!({row} && {row}.querySelector('.todo-dot'))")
        js(f"{row}.click()")
        t["detail"] = _wait(w, "document.getElementById('tkDetailDlg').open && document.getElementById('tkdTitle').textContent.includes('自測待辦') && document.getElementById('tkdTitle').textContent", 20)
        t["detail_acts"] = js("[...document.querySelectorAll('#tkdActs button')].map(b => b.textContent).join('｜')")
        t["local_open"] = js(f"TK.dpath === {json.dumps(path)}")  # 同一個 GitLab 專案在專案清單：改用本機專案開啟（設計 13.20）
        t["read_local"] = js(f"!TODO.groups.flatMap(g => g.items).some(x => x.iid === {iid} && x.unread)")
        js("document.getElementById('tkdClose').click()")
        js(f"window.__todoDone = {loaded}; todoLoad(true)")
        _wait(w, "window.__todoDone()", 30)
        t["read_after_reload"] = js(f"TODO.groups.flatMap(g => g.items).filter(x => x.iid === {iid}).length > 0"
                                    f" && !TODO.groups.flatMap(g => g.items).some(x => x.iid === {iid} && x.unread)")
        # 推送後
        js("document.getElementById('pushDlg').showModal()")
        js(f"pushFollow({json.dumps(path)}, {{count: 2, branch: 'main', pushed: [{{short: 'abc1234'}}, {{short: 'def5678'}}], refs: [{iid}]}})")
        f["item"] = _wait(w, f"(()=>{{const d=document.querySelector('#pushFollow .pf-item[data-iid=\"{iid}\"]'); return d ? d.innerText : ''}})()", 20)
        f["buttons"] = js(f"[...document.querySelectorAll('#pushFollow .pf-item[data-iid=\"{iid}\"] button')].map(b => b.textContent).join('｜')")
        js(f"document.querySelector('#pushFollow .pf-item[data-iid=\"{iid}\"] [data-act=confirm]').click()")
        f["form_text"] = _wait(w, "(()=>{const t=document.getElementById('tkdText'); return t ? t.value : ''})()", 20)
        f["no_write"] = not any(x for x in [api.ticket_detail(path, iid)["notes"]])
        js("['tkDetailDlg', 'pushDlg'].forEach(i => { const d = document.getElementById(i); if (d.open) d.close(); })")
    finally:
        api.ticket_assign(path, iid, None)
    t["pass"] = bool(t["count"] and int(t["count"]) == t["unread_before"] + 1 and t["button_text"].startswith("收件匣")
                     and t["list_open"] and t["groups"] == "assigned,mentioned,created"
                     and f"#{iid}" in (t["row_text"] or "") and "自測待辦" in (t["row_text"] or "") and "待確認" in (t["row_text"] or "")
                     and "尚未確認" in (t["row_text"] or "") and t["row_dot"]
                     and "unread" in (t["row_class"] or "") and "unconfirmed" in (t["row_class"] or "")
                     and t["detail"] and "確認" in t["detail_acts"] and t["local_open"] and t["read_local"] and t["read_after_reload"])
    f["pass"] = bool("待確認" in (f["item"] or "") and "確認" in f["buttons"] and "完成，請驗收" not in f["buttons"]
                     and f["form_text"] == "已推送 main 的 2 個提交：abc1234、def5678" and f["no_write"])


_SYNC_KEYS = (("requirement", "需求"), ("design", "設計"), ("development", "開發"), ("test", "測試"))


def _sync_mod(mid: str, wi: str, iid: int, cur: str, state: str = "in_progress", **extra) -> dict:
    """假的本機報告裡的一個 Module（project.summarize 的格式）：做到 cur 階段，對應議題單 #iid。"""
    at = [k for k, _n in _SYNC_KEYS].index(cur)
    return {"id": mid, "work_item_id": wi, "title": f"#{iid} 自測回填", "done": at, "total": len(_SYNC_KEYS),
            "current": dict(_SYNC_KEYS)[cur], "current_key": cur, "verdict": "PENDING", "gates": [], "blockers": [],
            "stages": [{"key": k, "label": n, "state": "done" if i < at else state if i == at else "pending"}
                       for i, (k, n) in enumerate(_SYNC_KEYS)], **extra}


def _stale_read(api, w) -> dict:
    """一般讀取（之後要檢查回填）還沒回來時開始「只重讀」：先開始的較晚回來，不可蓋掉畫面，但它的檢查仍要做一次。"""
    js = w.evaluate_js
    # 換掉畫面呼叫的 API：第一次讀取 1.5 秒後才回來，內容是空的看板；檢查只計次數
    js("window.__tk = {api: window.pywebview.api, n: 0, checks: 0}; const real = __tk.api;"
       "window.pywebview.api = new Proxy(real, {get: (t, k) => k === 'ticket_board' ? (...x) => __tk.n++ ? t.ticket_board(...x)"
       " : new Promise(ok => setTimeout(() => ok({columns: []}), 1500))"
       " : k === 'ticket_sync_check' ? async () => { __tk.checks++; return {state: 'none', items: []}; } : t[k]});"
       "window.__tkDone = false; Promise.all([tkBoard(), tkBoard(null, false, true)]).then(() => { window.__tkDone = true; })")
    try:
        _wait(w, "window.__tkDone", 30)
        time.sleep(0.5)
        return {"old": "kept" if js("document.querySelectorAll('#tkBoard .tk-col').length === 9 && !TK.loading && !document.getElementById('tkRe').disabled")
                else "overwritten", "check": js("__tk.checks")}
    finally:
        js("window.pywebview.api = window.__tk.api")


def _sync_flow(api, w, path: str, gbase: str, r: dict) -> None:
    """自動回填進度（設計 13.21，steps.tickets 的 sync_*）：以假的本機報告對應新的單——
    A 已確認、設計中；B 處理中、等設計審查；C 處理中、結案預檢 BLOCKED 但沒有 blockers；D 給「自動回填」模式用。
    未同步的提示 → 看板提示與展開 → 等待事件與狀態一起勾、一起取消 → 套用前也檢查同步 → 全部取消勾選 → 只寫勾選的 → 最後同步
    → 繼續處理後不改回等待 → 略過後不再提示 → 自動回填寫入一次 → 簽核後自動改回處理中。
    假 GitLab 沒有 git 服務，真的 fetch 一定失敗：先確認失敗時的提示，之後把 api._sync_gate 換成一律通過。"""
    from . import gitlab, ticket_sync, tickets
    js = w.evaluate_js
    tok = gitlab.get_token(gbase)
    skip_file = api._sync_file()
    skip_before = skip_file.read_bytes() if skip_file.exists() else None
    mode_before = api._store.settings.get("ticket_sync") or ticket_sync.DEFAULT_MODE
    now_before = None
    errs0, dialogs0 = js("__errs.length"), js("__dialogs.length")
    set_mode = lambda v: js(f"S.settings.ticket_sync={json.dumps(v)}; document.getElementById('tkSyncMode').value={json.dumps(v)}")  # noqa: E731
    box = "document.getElementById('tkSync')"
    lines = "JSON.stringify([...document.querySelectorAll('#tkSync label')].map(l => l.textContent))"
    checked = "[...document.querySelectorAll('#tkSync label')].map(l => l.querySelector('input').checked ? 1 : 0).join('')"
    item = lambda n: f"(((TKS.data||{{}}).items||[]).find(x => x.iid === {n}) || null)"  # noqa: E731

    def made(name, status):
        iid = api.ticket_create(path, "feature", name, "", [])["iid"]
        gitlab.api(gbase, tok, "PUT", f"/projects/g%2Fp1/issues/{iid}",
                   body={"remove_labels": "adf-status::new", "add_labels": f"adf-status::{status}"})
        return iid

    def on_gitlab(iid):  # 直接讀假 GitLab 的原始資料（不經 App 的整理）
        issue, _ = gitlab.api(gbase, tok, "GET", f"/projects/g%2Fp1/issues/{iid}")
        notes, _ = gitlab.api(gbase, tok, "GET", f"/projects/g%2Fp1/issues/{iid}/notes", {"sort": "asc"})
        return {"status": [x for x in issue["labels"] if x.startswith("adf-status::")], "notes": [n["body"] for n in notes],
                "work_items": (tickets._block_of(issue["description"]) or {}).get("work_items")}

    def recheck(code="tkBoard()"):  # 執行 code 後，等在那之後才開始的檢查全部做完（之前開始、較晚回來的不算）
        js(f"window.__chk.from = window.__chk.n; {code}")
        return _wait(w, "window.__chk.n > window.__chk.from && window.__chk.done === window.__chk.n && !TK.loading && !!TKS.data && TKS.data.state", 60)

    def pick(text, on):  # 勾選或取消含有 text 的每一項；點一項可能連動並重畫清單，所以每次重新找下一項
        js(f"for (let i = 0; i < 20; i++) {{ const l = [...document.querySelectorAll('#tkSync label')].find(l => l.textContent.includes({json.dumps(text)})"
           f" && l.querySelector('input').checked !== {json.dumps(on)}); if (!l) break; l.querySelector('input').click(); }}")

    def toggle(text):  # 點一次含有 text 的那一項 → 各項的勾選狀態
        js(f"[...document.querySelectorAll('#tkSync label')].find(l => l.textContent.includes({json.dumps(text)})).querySelector('input').click()")
        return js(checked)

    def set_now(now):  # 假 GitLab 的留言時間（預設比標籤紀錄早，App 會當成等待是別人改的）；回原本的值
        r_, _ = gitlab.api(gbase, tok, "PUT", "/fake/now", body={"now": now})
        return r_["now"]

    def report(a_stage):
        api._reports[path] = {"modules": [
            _sync_mod("sync-a", "WI-101", a, a_stage), _sync_mod("sync-b", "WI-102", b, "design", "review"),
            _sync_mod("sync-c", "WI-103", c, "development", verdict="BLOCKED",
                      gates=[{"id": "G-02", "name": "規格", "state": "BLOCKED"}])]}

    js("window.__chk = {real: tkSyncCheck, n: 0, done: 0, from: 0};"  # 計算畫面檢查回填的開始與完成次數
       "tkSyncCheck = async f => { __chk.n++; try { return await __chk.real(f); } finally { __chk.done++; } }; void 0")
    try:
        a, b, c = made("自測回填甲", "confirmed"), made("自測回填乙", "in-progress"), made("自測回填丙", "in-progress")
        now_before = set_now("2026-12-13T00:00:00Z")  # 標籤紀錄都在 12-12
        if mode_before != "preview":
            api._store.update_settings({"ticket_sync": "preview"})
            set_mode("preview")
        report("design")
        js("document.querySelector('[data-tab=tickets]').click()")
        # ── 真的同步檢查：fetch 失敗，只顯示原因、沒有可以寫的項目 ──
        r["sync_blocked_state"] = recheck()
        r["sync_blocked"] = js(f"!{box}.hidden && !document.getElementById('tkSyncGo') && {box}.innerText")
        r["sync_reconnect_error"] = api.gitlab_connect("glpat-good").get("error")  # 假 GitLab 的 git 一律回 401，App 會把 token 標成失效
        api._sync_gate = lambda _path: None  # 以下沒有經過真的 fetch 與上游比對
        # ── 提示與展開 ──
        r["sync_state"] = recheck()
        r["sync_hint"] = js(f"!{box}.hidden && {box}.firstChild.textContent")
        r["sync_collapsed"] = js("document.querySelectorAll('#tkSync label').length === 0 && !document.getElementById('tkSyncGo')")
        js(f"[...{box}.querySelectorAll('button')].find(x => x.textContent === '查看').click()")
        r["sync_titles"] = js("[...document.querySelectorAll('#tkSync .tk-sync-t')].map(x => x.textContent).join('｜')")
        r["sync_lines"] = json.loads(js(lines))
        r["sync_blocked_verdict"] = json.loads(js(f"JSON.stringify({item(c)})"))  # C：預檢 BLOCKED 沒有 blockers，只有對應、不改狀態
        # ── 等待事件與狀態變更一起取消、一起勾回（從哪一項點都一樣），不影響其他項 ──
        r["sync_tied"] = [js(checked), toggle("等待 Human：設計審查核准"), toggle("等待 Human：設計審查核准"),
                          toggle("狀態：處理中 → 等待"), toggle("狀態：處理中 → 等待")]
        r["sync_tied_focus"] = js("(document.activeElement.closest('#tkSync label')||{}).textContent || ''")  # 重畫後焦點留在剛點的那一項
        # ── 顯示清單後本機變成不同步：按「回填」時會再檢查，什麼都不寫 ──
        api._sync_gate = lambda _path: ticket_sync.NOT_SYNCED_MSG
        r["sync_apply_gate_state"] = recheck("document.getElementById('tkSyncGo').click()")
        r["sync_apply_gate"] = js(f"{box}.innerText")
        r["sync_apply_gate_written"] = [on_gitlab(i)["notes"] for i in (a, b, c)]
        api._sync_gate = lambda _path: None
        recheck()
        # ── 全部取消勾選就不能回填；勾回一項又可以 ──
        r["sync_go_enabled"] = js("!document.getElementById('tkSyncGo').disabled")
        pick("", False)
        r["sync_none_disabled"] = js("document.querySelectorAll('#tkSync label input:checked').length === 0 && document.getElementById('tkSyncGo').disabled")
        r["sync_none_written"] = [on_gitlab(i)["notes"] for i in (a, b, c)]
        # ── 只寫勾選的：A 只留言不改狀態、B 全部、C 不寫 ──
        pick("sync-a / WI-101", True)
        r["sync_one_enabled"] = js("!document.getElementById('tkSyncGo').disabled")
        pick("sync-b / WI-102", True)
        pick("狀態：處理中 → 等待", True)
        r["sync_checked"] = js(checked)
        r["sync_after_apply"] = recheck("document.getElementById('tkSyncGo').click()")
        r["sync_gitlab_a"], r["sync_gitlab_b"], r["sync_gitlab_c"] = on_gitlab(a), on_gitlab(b), on_gitlab(c)
        r["sync_left"] = json.loads(js(lines))
        r["sync_col_b"] = js(f"document.querySelector('#tkBoard .tk-card[data-iid=\"{b}\"]').closest('.tk-col').dataset.key")
        r["sync_errors_shown"] = js("[...document.querySelectorAll('#tkSync .err')].map(x => x.textContent).join('｜')")
        # ── 詳細視窗：最後同步，留言看不到事件標記 ──
        js(f"tkOpenAt(TK.path, {b}, TK.ctx)")
        r["sync_last"] = _wait(w, "document.getElementById('tkDetailDlg').open && ([...document.querySelectorAll('#tkdNotes > .mute')]"
                                  ".map(x => x.textContent).find(x => x.startsWith('最後同步：')) || '')", 20)
        r["sync_detail_notes"] = json.loads(js("JSON.stringify([...document.querySelectorAll('#tkdNotes .tk-nb')].map(x => x.innerText.trim()))"))
        r["sync_marker_hidden"] = js("!document.getElementById('tkdNotes').innerHTML.includes('adf-desktop:event')")
        # ── 人按「繼續處理」：本機報告還是等審查，再檢查也不改回等待 ──
        r["sync_resume_btn"] = _wait(w, "!!document.querySelector('#tkdActs [data-act=resume]') && 'ok'", 10)
        js("document.querySelector('#tkdActs [data-act=resume]').click()")
        _wait(w, "!!document.getElementById('tkdSend')", 10)
        recheck("document.getElementById('tkdSend').click()")  # 送出後看板自己會重讀並檢查一次，等它做完
        r["sync_resumed"] = _wait(w, "document.getElementById('tkdMsg').textContent === '已完成' && document.querySelector('#tkdMeta .tk-st').textContent", 30)
        js("document.getElementById('tkdClose').click()")
        r["sync_resume_state"] = recheck()
        r["sync_resume_item"] = json.loads(js(f"JSON.stringify({item(b)})"))
        r["sync_resume_gitlab"] = on_gitlab(b)["status"]
        # ── C 的對應寫入後：不再提示，也沒有變成等待 ──
        pick("", False)
        pick("sync-c / WI-103", True)
        r["sync_c_apply"] = recheck("document.getElementById('tkSyncGo').click()")
        r["sync_c_item"] = json.loads(js(f"JSON.stringify({item(c)})"))
        r["sync_c_gitlab"] = on_gitlab(c)
        # ── 這次略過：重新讀取後不再提示、單沒有被改；有新的事件才再出現 ──
        r["sync_skip_lines"] = json.loads(js(lines))
        js("[...document.querySelectorAll('#tkSyncRow button')].find(x => x.textContent === '這次略過').click()")
        r["sync_skip_hidden"] = _wait(w, f"TKS.data === null && {box}.hidden", 20)
        r["sync_skip_state"] = recheck()
        r["sync_skip_still_hidden"] = js(f"{box}.hidden")
        r["sync_skip_gitlab"] = on_gitlab(a)["status"]
        report("development")
        r["sync_new_state"] = recheck()
        r["sync_new_lines"] = json.loads(js(lines))
        # ── 「自動回填」：從設定切換，D 等設計審查 → 直接寫入一次並顯示「已回填」，再檢查不重複寫 ──
        d = made("自測回填丁", "in-progress")
        mod_d = lambda *x: {"modules": [_sync_mod("sync-d", "WI-104", d, *x)]}  # noqa: E731
        api._reports[path] = mod_d("design", "review")
        r["sync_auto_state"] = recheck("(()=>{const m=document.getElementById('tkSyncMode'); m.value='auto'; m.onchange()})()")
        r["sync_auto_setting"] = api._store.settings.get("ticket_sync")
        r["sync_auto_hint"] = js(f"!{box}.hidden && {box}.firstChild.textContent")
        r["sync_auto_list"] = json.loads(js("JSON.stringify([...document.querySelectorAll('#tkSync > .mute')].map(x => x.textContent))"))
        r["sync_auto_readonly"] = js("!document.getElementById('tkSyncGo') && !document.querySelector('#tkSync input')")
        r["sync_auto_gitlab"] = on_gitlab(d)
        col_d = f"document.querySelector('#tkBoard .tk-card[data-iid=\"{d}\"]')?.closest('.tk-col').dataset.key || ''"
        r["sync_auto_again"] = recheck()
        r["sync_auto_again_hidden"] = js(f"{box}.hidden")
        r["sync_auto_notes_again"] = len(on_gitlab(d)["notes"])
        # ── 簽核後（設計完成、進到開發）App 自動改回處理中，看板也換欄 ──
        api._reports[path] = mod_d("development")
        js("tkOpenAt(TK.path, 13, TK.ctx); document.getElementById('tkSelect').click()")  # 重讀看板不可關掉詳細視窗、清掉批次選取
        _wait(w, "document.querySelectorAll('#tkdNotes .tk-note-i').length", 20)
        js("document.querySelector('#tkBoard .tk-card[data-iid=\"13\"]').click()")
        calls = []
        api.ticket_sync_check = lambda *x: (calls.append(1), type(api).ticket_sync_check(api, *x))[1]
        r["sync_signed_state"] = recheck()
        r["sync_signed_list"] = json.loads(js("JSON.stringify([...document.querySelectorAll('#tkSync > .mute')].map(x => x.textContent))"))
        r["sync_signed_gitlab"] = on_gitlab(d)["status"]
        r["sync_signed_col_first"] = js(col_d)
        time.sleep(3)  # 若重讀看板又觸發檢查，這段時間會多出呼叫、提示也會消失
        r["sync_signed_calls"] = len(calls)
        r["sync_signed_hint"] = js(f"!{box}.hidden && {box}.firstChild.textContent")
        r["sync_signed_kept"] = js("document.getElementById('tkDetailDlg').open + '|' + document.querySelectorAll('#tkBoard .tk-card.sel').length + '|'"
                                   " + document.getElementById('tkBatch').innerText.includes('已選 1 張')")
        api.__dict__.pop("ticket_sync_check", None)
        js("document.getElementById('tkdClose').click(); document.getElementById('tkSelect').click()")
        # ── 重讀看板時又開始新的讀取：較晚回來的舊結果不蓋掉新的 ──
        r["sync_stale_read"] = _stale_read(api, w)
        r["sync_signed_again"] = recheck()
        r["sync_signed_col"] = js(col_d)
        # ── 看板已開過，由進度頁的檢查觸發自動回填（D 又等開發審查）：看板跟著換欄，不多檢查一次 ──
        r["sync_hint_col_before"] = js(col_d)
        api._reports[path] = mod_d("development", "review")
        calls.clear()
        api.ticket_sync_check = lambda *x: (calls.append(1), type(api).ticket_sync_check(api, *x))[1]
        # 暫存專案沒有安裝 ADF，進度頁不會產生 #syncHint：沒有時放一個臨時的
        r["sync_hint_temp_el"] = js("(()=>{document.querySelector('[data-tab=status]').click(); if (document.getElementById('syncHint')) return false;"
                                    " const e=document.createElement('div'); e.id='syncHint'; e.hidden=true; e.dataset.selftest='1';"
                                    " document.getElementById('tab-status').append(e); return true})()")
        js(f"window.__hintDone = false; syncHint({json.dumps(path)}).then(() => {{ window.__hintDone = true; }})")
        _wait(w, "window.__hintDone && !TK.loading", 60)
        r["sync_hint_page"] = js("(()=>{const h=document.getElementById('syncHint'); return !h.hidden && h.textContent})()")
        js("document.querySelector('[data-tab=tickets]').click()")
        r["sync_hint_col"] = js(col_d)
        time.sleep(3)
        r["sync_hint_calls"] = len(calls)
        api.__dict__.pop("ticket_sync_check", None)
        r["sync_hint_gitlab"] = on_gitlab(d)["status"]
        r["sync_js_errors"] = js(f"__errs.slice({errs0})")
        r["sync_dialogs"] = js("__dialogs.length") - dialogs0
        head = ticket_sync.HEAD + "\n"
        text = lambda x: [n.split("\n\n<!-- adf-desktop:event ")[0] for n in x["notes"]]  # noqa: E731
        marked = lambda x: all(ticket_sync.parse_events([{"id": 1, "body": n}]) for n in x["notes"])  # noqa: E731
        map_a, map_b, map_c = (f"對應 Work Item：sync-{k} / WI-10{i}（目前：{n}）" for k, i, n in (("a", 1, "設計"), ("b", 2, "設計"), ("c", 3, "開發")))
        wait_b = "等待 Human：設計審查核准（sync-b / WI-102）"
        go_a, go_b = "狀態：已確認 → 處理中", "狀態：處理中 → 等待"
        map_d, wait_d, gd = "對應 Work Item：sync-d / WI-104（目前：設計）", "等待 Human：設計審查核准（sync-d / WI-104）", r["sync_auto_gitlab"]
        ga, gb, gc, cb = r["sync_gitlab_a"], r["sync_gitlab_b"], r["sync_gitlab_c"], r["sync_blocked_verdict"] or {}
        r["sync_pass"] = bool(
            r["sync_blocked_state"] == "blocked" and r["sync_blocked"] == ticket_sync.NOT_SYNCED_MSG and not r["sync_reconnect_error"]
            and r["sync_state"] == "preview" and r["sync_hint"] == "有 6 項進度可回填 GitLab" and r["sync_collapsed"]
            and all(x in r["sync_titles"] for x in ("自測回填甲", "自測回填乙", "自測回填丙"))
            and r["sync_lines"] == [map_a, go_a, map_b, wait_b, go_b, map_c]
            and [e["kind"] for e in cb.get("events", [])] == ["map"] and cb.get("status") is None
            and r["sync_tied"] == ["111111", "111001", "111111", "111001", "111111"] and r["sync_tied_focus"] == go_b
            and r["sync_apply_gate_state"] == "blocked" and r["sync_apply_gate"] == ticket_sync.NOT_SYNCED_MSG
            and r["sync_apply_gate_written"] == [[], [], []]
            and r["sync_go_enabled"] and r["sync_none_disabled"] and r["sync_none_written"] == [[], [], []]
            and r["sync_one_enabled"] and r["sync_checked"] == "101110" and r["sync_after_apply"] == "preview"
            and text(ga) == [head + map_a] and marked(ga) and ga["status"] == ["adf-status::confirmed"]
            and ga["work_items"] == [{"module": "sync-a", "id": "WI-101"}]
            and text(gb) == [head + map_b, head + wait_b] and marked(gb) and gb["status"] == ["adf-status::waiting"]
            and gb["work_items"] == [{"module": "sync-b", "id": "WI-102"}]
            and gc == {"status": ["adf-status::in-progress"], "notes": [], "work_items": None}
            and r["sync_left"] == [go_a, map_c] and r["sync_col_b"] == "waiting" and not r["sync_errors_shown"]
            and re.fullmatch(r"最後同步：\d{4}/\d\d/\d\d \d\d:\d\d，王小明的 App", r["sync_last"] or "")
            and len(r["sync_detail_notes"]) == 2 and all(n.startswith(ticket_sync.HEAD) for n in r["sync_detail_notes"]) and r["sync_marker_hidden"]
            and r["sync_resume_btn"] and r["sync_resumed"] == "處理中" and r["sync_resume_state"] == "preview"
            and r["sync_resume_item"] is None and r["sync_resume_gitlab"] == ["adf-status::in-progress"]
            and r["sync_c_apply"] == "preview" and r["sync_c_item"] is None and text(r["sync_c_gitlab"]) == [head + map_c]
            and r["sync_c_gitlab"]["status"] == ["adf-status::in-progress"]
            and r["sync_skip_lines"] == [go_a] and r["sync_skip_hidden"] and r["sync_skip_state"] == "none" and r["sync_skip_still_hidden"]
            and r["sync_skip_gitlab"] == ["adf-status::confirmed"]
            and r["sync_new_state"] == "preview" and r["sync_new_lines"] == ["進度：sync-a / WI-101　設計 已完成 → 開發"]
            and r["sync_auto_state"] == "applied" and r["sync_auto_setting"] == "auto" and r["sync_auto_hint"] == "已回填 3 項進度"
            and r["sync_auto_list"] == ["・" + map_d, "・" + wait_d, "・" + go_b] and r["sync_auto_readonly"]
            and text(gd) == [head + map_d, head + wait_d] and marked(gd) and gd["status"] == ["adf-status::waiting"]
            and r["sync_auto_again"] == "none" and r["sync_auto_again_hidden"] and r["sync_auto_notes_again"] == 2
            and r["sync_signed_state"] == "applied"
            and r["sync_signed_list"] == ["・進度：sync-d / WI-104　設計 已完成 → 開發", "・狀態：等待 → 處理中"]
            and r["sync_signed_col_first"] == "in-progress" and r["sync_signed_calls"] == 1 and r["sync_signed_hint"] == "已回填 2 項進度"
            and r["sync_signed_kept"] == "true|1|true" and r["sync_stale_read"] == {"old": "kept", "check": 1}
            and r["sync_signed_gitlab"] == ["adf-status::in-progress"] and r["sync_signed_again"] == "none" and r["sync_signed_col"] == "in-progress"
            and r["sync_hint_col_before"] == "in-progress" and r["sync_hint_col"] == "waiting" and r["sync_hint_calls"] == 1
            and r["sync_hint_page"] == "已回填 2 項進度到 GitLab 議題單" and r["sync_hint_gitlab"] == ["adf-status::waiting"]
            and not r["sync_js_errors"] and r["sync_dialogs"] == 0)
    finally:
        api.__dict__.pop("ticket_sync_check", None)
        api.__dict__.pop("_sync_gate", None)  # 還原成類別原本的同步檢查
        api._reports.pop(path, None)
        api._sync_fetched.pop(path, None)
        if skip_before is None:
            skip_file.unlink(missing_ok=True)
        else:
            skip_file.write_bytes(skip_before)
        api._store.update_settings({"ticket_sync": mode_before})
        set_mode(mode_before)
        if now_before:
            set_now(now_before)
        js("tkSyncCheck = window.__chk.real; document.querySelector('#syncHint[data-selftest]')?.remove(); TKS.seq++; TKS.data = null; TKS.open = false; tkSyncRender();"
           "(()=>{const d=document.getElementById('tkDetailDlg'); if (d.open) d.close();})()")
        r["sync_restored"] = ("_sync_gate" not in api.__dict__ and api._store.settings.get("ticket_sync") == mode_before
                              and (skip_file.read_bytes() if skip_file.exists() else None) == skip_before)


def _tickets_flow(api, w, url: str, actions: dict | None = None, todo: dict | None = None, follow: dict | None = None,
                  stats: dict | None = None, assist: dict | None = None) -> dict:
    """安裝畫面與議題單（設計 13.11）。對假 GitLab（token glpat-good）與 origin 指向它的暫存專案；
    不執行安裝、不開系統檔案視窗；結束時移除暫存專案並中斷連線。"""
    from . import gitlab
    js = w.evaluate_js
    r: dict = {}
    proj = Path(tempfile.mkdtemp(prefix="adf-selftest-tk-"))
    role_before = api._store.settings.get("role")
    path = ""
    set_role = lambda v: js(f"document.getElementById('role').value={json.dumps(v)}; document.getElementById('role').onchange()")  # noqa: E731
    cards = "document.querySelectorAll('#tkBoard .tk-card').length"
    try:
        api.gitlab_disconnect()  # 從未連線開始（上一段若有殘留的連線也先清掉）
        _git(["init", "-q"], proj)
        _git(["remote", "add", "origin", url.rstrip("/") + "/g/p1.git"], proj)
        (proj / "README.md").write_text("# 自測專案\n", "utf-8")
        _git(["add", "."], proj)
        _git(["commit", "-qm", "init"], proj)
        info = api.add_project(str(proj))
        path = info["path"]
        r["state"] = info["state"]
        js(f"(()=>{{S.projects.push({json.dumps(info)}); selectProject({json.dumps(path)});}})()")
        # ── 安裝畫面 ──
        js("document.querySelector('[data-tab=status]').click()")
        set_role("pm")
        r["install_not_engineer"] = _wait(w, "(()=>{const e=document.getElementById('adfVer'); return e && e.innerText.includes('請通知專案的工程師安裝')"
                                             " && !document.getElementById('verInstall') ? e.innerText : ''})()", 60)
        set_role("dev")
        r["install_button"] = _wait(w, "(()=>{const b=document.getElementById('verInstall'); return b ? b.textContent : ''})()", 90)
        js("document.getElementById('verInstall')?.click()")
        r["install_dialog"] = _wait(w, "document.getElementById('updDlg').open && /^安裝 ADF/.test(document.getElementById('upTitle').textContent)"
                                       " && document.getElementById('upTitle').textContent !== '安裝 ADF：檢查中…' && document.getElementById('upTitle').textContent", 60)
        r["install_dialog_text"] = js("document.getElementById('upBody').innerText")
        r["install_dialog_buttons"] = js("[...document.querySelectorAll('#upActs button')].map(b => b.textContent).join('｜')")
        js("document.getElementById('updDlg').close()")  # 不按安裝：自測不執行安裝腳本
        # 安裝未完成：有 adf-* Skill 但沒有完整安裝
        (proj / ".claude/skills/adf-selftest").mkdir(parents=True)
        js("loadStatus()")
        r["partial_engineer"] = _wait(w, "(()=>{const e=document.getElementById('adfVer'); return e && e.innerText.includes('ADF 安裝未完成，需要工程師先還原')"
                                         " && e.querySelectorAll('.restore .cmd code').length === 3 && !document.getElementById('verInstall') ? e.innerText : ''})()", 30)
        r["partial_commands"] = js("[...document.querySelectorAll('#adfVer .restore .cmd code')].map(c => c.textContent).join(' | ')")
        r["partial_state_label"] = js("document.querySelector('.proj.on small').textContent")
        set_role("pm")
        r["partial_other_role"] = _wait(w, "(()=>{const e=document.getElementById('adfVer'); return e && e.innerText.includes('ADF 安裝未完成')"
                                          " && e.querySelectorAll('.restore .cmd code').length === 0 ? e.innerText : ''})()", 30)
        shutil.rmtree(proj / ".claude")
        js("loadStatus()")
        r["partial_cleared"] = _wait(w, "(()=>{const e=document.getElementById('adfVer'); return e && !e.innerText.includes('安裝未完成') && e.innerText.includes('還沒有安裝')})()", 30)
        # ── 議題單：未連線 ──
        set_role("dev")
        js("document.querySelector('[data-tab=tickets]').click()")
        r["not_connected"] = _wait(w, "(()=>{const t=document.getElementById('tab-tickets'); return [...t.querySelectorAll('button')].some(x => x.textContent === '連線設定') ? t.innerText : ''})()", 20)
        js("[...document.querySelectorAll('#tab-tickets button')].find(x => x.textContent === '連線設定').click()")
        r["conn_dialog"] = _wait(w, "document.getElementById('gitlabDlg').open && !document.getElementById('glConn').hidden", 10)
        js("document.getElementById('gitlabDlg').close()")
        r["connect_error"] = api.gitlab_connect("glpat-good").get("error")
        js("[...document.querySelectorAll('#tab-tickets button')].find(x => x.textContent === '重新讀取').click()")
        # ── 看板 ──
        r["columns_count"] = _wait(w, "document.querySelectorAll('#tkBoard .tk-col').length === 9 && 9", 30)
        r["column_names"] = js("[...document.querySelectorAll('#tkBoard .tk-colh b')].map(b => b.textContent).join('｜')")
        r["columns"] = json.loads(js("JSON.stringify(Object.fromEntries([...document.querySelectorAll('#tkBoard .tk-col')].map(c => [c.dataset.key, c.querySelectorAll('.tk-card').length])))"))
        r["anomaly_cards"] = js("document.querySelectorAll('#tkBoard .tk-card.anomaly').length")
        r["reason_lines"] = js("document.querySelectorAll('#tkBoard .tk-reason').length")
        r["last_read"] = js("document.getElementById('tkTime').textContent")
        r["total_before"] = js(cards)
        js("const t=document.getElementById('tkType'); t.value='bug'; t.onchange()")
        r["filter_bug"] = js(cards)
        js("const t=document.getElementById('tkType'); t.value=''; t.onchange(); const q=document.getElementById('tkQ'); q.value='Excel'; q.oninput()")
        r["filter_text"] = js(cards)
        js("const q=document.getElementById('tkQ'); q.value=''; q.oninput()")
        r["filter_cleared"] = js(cards)
        # 設定選單：只顯示，不按（自測不寫 GitLab 的標籤與看板設定）
        js("document.getElementById('tkSet').click()")
        r["menu"] = js("document.getElementById('tkMenu').innerText")
        js("document.getElementById('tkSet').click()")
        # ── 提出需求（不加附件：自測無法開系統檔案視窗）──
        js("document.querySelector('.tk-top .primary').click()")
        r["form_open"] = _wait(w, "document.getElementById('tkNewDlg').open", 10)
        r["send_disabled_empty"] = js("document.getElementById('tkSend').disabled")
        js("const k=document.getElementById('tkKind'); k.value='feature'; k.onchange(); const t=document.getElementById('tkTitle'); t.value='自測提出的需求'; t.oninput();"
           "const n=document.getElementById('tkF_need'); n.value='這是畫面自測送出的說明。'; n.dispatchEvent(new Event('input'))")
        r["send_enabled_filled"] = js("!document.getElementById('tkSend').disabled")
        js("const b=document.getElementById('tkSend'); b.click(); b.click()")  # 連按兩次：只能建立一張
        r["sending_disabled"] = js("document.getElementById('tkSend').disabled")
        r["submitted"] = _wait(w, "(()=>{const n=document.getElementById('tkNote'); return !n.hidden && n.innerText.includes('已送出，單號 #') ? n.innerText : ''})()", 30)
        r["form_closed"] = js("!document.getElementById('tkNewDlg').open")
        r["total_after"] = _wait(w, f"{cards} === {r['total_before'] + 1} && {cards}", 30)
        r["new_column_after"] = js("document.querySelectorAll('#tkBoard .tk-col[data-key=new] .tk-card').length")
        # ── 詳細視窗：假造的 HTML 只當文字 ──
        js("document.querySelector('#tkBoard .tk-card[data-iid=\"13\"]').click()")
        r["detail_open"] = _wait(w, "document.getElementById('tkDetailDlg').open && document.querySelectorAll('#tkdNotes .tk-note-i').length && document.getElementById('tkdTitle').textContent", 20)
        r["detail_checks"] = json.loads(js(
            "JSON.stringify({xss: window.__xss === undefined, imgs: document.querySelectorAll('#tkDetailDlg img').length,"
            " scripts: document.querySelectorAll('#tkDetailDlg script').length,"
            " body_literal: document.getElementById('tkdBody').textContent.includes('<img src=x onerror='),"
            " note_literal: document.getElementById('tkdNotes').textContent.includes('<img src=x onerror='),"
            " title_literal: document.getElementById('tkdTitle').textContent.includes('<b>'),"
            " bold_in_title: document.querySelectorAll('#tkdTitle b').length,"
            " notes: document.querySelectorAll('#tkdNotes .tk-note-i').length,"
            " links: [...document.querySelectorAll('#tkdBody a')].map(a => a.textContent + (a.classList.contains('blocked') ? '(blocked)' : '') + (a.hasAttribute('href') ? '(href)' : '')).join(' | '),"
            " open_button: !document.getElementById('tkdOpen').hidden, status: document.querySelector('#tkdMeta .tk-st').textContent})"))
        # ── 在對話中討論（設計 13.15）：帶入、提示、輸入框；按「不要帶入」取消，不實際送出 ──
        js("document.getElementById('input').value = ''; document.getElementById('tkdChat').click()")
        r["chat_ready"] = _wait(w, "!document.getElementById('tkDetailDlg').open && !!chatOf(current).ticket", 20)
        r["chat_checks"] = json.loads(js(
            "JSON.stringify((()=>{const t=chatOf(current).ticket||{text:''}; return {iid: t.iid,"
            " block: t.text.includes('<adf-desktop-ticket project='), ends: (t.text.match(/<\\/adf-desktop-ticket>/g)||[]).length,"
            " notice: [...document.querySelectorAll('.chat.on .notice')].some(n => n.textContent.includes('議題單 #13')),"
            " input: document.getElementById('input').value}})())"))
        js("[...document.querySelectorAll('.chat.on .notice button.link')].filter(b => b.textContent === '不要帶入').pop().click();"
           " document.getElementById('input').value = ''")
        r["chat_cancelled"] = js("chatOf(current).ticket === null")
        js("document.getElementById('tkdClose').click()")
        # ── 編輯內容（設計 13.17）：等待中的 #13 不能編輯；待確認的 #2 改標題、類型、說明；被別人改過時帶回剛才的內容 ──
        js("tkOpenAt(TK.path, 13, TK.ctx)")
        r["edit_hidden_13"] = _wait(w, "document.getElementById('tkDetailDlg').open && document.querySelectorAll('#tkdActs button').length > 0"
                                       " && !document.getElementById('tkdEditBtn')", 20)
        js("tkOpenAt(TK.path, 2, TK.ctx)")
        _wait(w, "!!document.getElementById('tkdEditBtn')", 20)
        js("document.getElementById('tkdEditBtn').click()")
        r["edit_form"] = json.loads(js("JSON.stringify({title: document.getElementById('tkdEditTitle').value, kind: document.getElementById('tkdEditKind').value,"
                                       " desc: document.getElementById('tkdEditDesc').value})"))
        js("const t=document.getElementById('tkdEditTitle'); t.value='  '; t.oninput()")
        r["edit_empty_disabled"] = js("document.getElementById('tkdSend').disabled")
        js("const t=document.getElementById('tkdEditTitle'); t.value='報表匯出 Excel 錯誤（自測編輯）'; t.oninput();"
           "const k=document.getElementById('tkdEditKind'); k.value='feature'; k.onchange();"
           "document.getElementById('tkdEditDesc').value += '\\n補充：自測編輯'; document.getElementById('tkdSend').click()")
        r["edit_saved"] = _wait(w, "document.getElementById('tkdMsg').textContent === '已完成' && document.getElementById('tkdTitle').textContent", 20)
        r["edit_body"] = js("document.getElementById('tkdBody').textContent.includes('補充：自測編輯')")
        r["edit_card_type"] = _wait(w, "(()=>{const c=document.querySelector('#tkBoard .tk-card[data-iid=\"2\"]'); return c && c.querySelector('.tk-c2').textContent.includes('自測編輯') ? c.querySelector('.tk-type').textContent : ''})()", 20)
        js("document.getElementById('tkdEditBtn').click(); const t=document.getElementById('tkdEditTitle'); t.value='衝突時保留的標題'; t.oninput();"
           "TK.cur.r.updated_at = 'stale'; document.getElementById('tkdSend').click()")
        r["edit_conflict"] = _wait(w, "document.getElementById('tkdMsg').textContent.includes('剛被別人改過') && document.getElementById('tkdEditTitle')"
                                      " && document.getElementById('tkdEditTitle').value === '衝突時保留的標題'", 20)
        js("document.getElementById('tkdCancel').click(); document.getElementById('tkdClose').click()")
        # ── Module 標籤、處理中與排隊中（設計 13.19）：以假的本機報告（admin-auth 的 WI-003 對應 #5）──
        api._reports[path] = {"modules": [{"id": "admin-auth", "work_item_id": "WI-003", "title": "#5 批次匯入", "done": 1, "total": 5, "current": "Design"},
                                          {"id": "survey", "work_item_id": "CHANGE_ME", "title": "CHANGE_ME", "done": 0, "total": 5, "current": ""}]}
        js("tkOpenAt(TK.path, 4, TK.ctx)")
        _wait(w, "!!document.getElementById('tkdModBtn')", 20)
        js("document.getElementById('tkdModBtn').click()")
        r["module_list"] = js("[...document.querySelectorAll('#tkdModList input')].map(c => c.value + (c.checked ? '*' : '')).join(',')")
        r["module_same_disabled"] = js("document.getElementById('tkdSend').disabled")
        js("const i=document.getElementById('tkdModNew'); i.value='bad id'; document.getElementById('tkdModAdd').click()")
        r["module_bad_id"] = js("document.querySelectorAll('#tkdModList input').length === 2 && document.getElementById('tkdForm').textContent.includes('只能用英文')")
        js("const i=document.getElementById('tkdModNew'); i.value='ghost'; document.getElementById('tkdModAdd').click();"
           "document.querySelector('#tkdModList input[value=\"admin-auth\"]').click(); document.getElementById('tkdSend').click()")
        r["module_saved"] = _wait(w, "document.getElementById('tkdMsg').textContent === '已完成' && document.getElementById('tkdFlow').innerText", 20)
        r["module_queued"] = js("(document.querySelector('#tkdFlow [data-flow=queued]')||{}).textContent || ''")
        r["module_missing"] = js("(document.querySelector('#tkdFlow [data-flow=missing]')||{}).textContent || ''")
        r["module_card"] = _wait(w, "(()=>{const c=document.querySelector('#tkBoard .tk-card[data-iid=\"4\"]'); return c && c.querySelector('[data-flow=queued]')"
                                    " ? [...c.querySelectorAll('.tk-mod')].map(x => x.textContent).join(',') : ''})()", 20)
        r["module_working"] = js("(document.querySelector('#tkBoard .tk-card[data-iid=\"5\"] [data-flow=working]')||{}).textContent || ''")
        js("document.getElementById('tkdModBtn').click(); document.querySelector('#tkdModList input[value=\"ghost\"]').click();"
           "TK.cur.r.updated_at = 'stale'; document.getElementById('tkdSend').click()")
        r["module_conflict"] = _wait(w, "document.getElementById('tkdMsg').textContent.includes('剛被別人改過') && !!document.getElementById('tkdModList')"
                                        " && !document.querySelector('#tkdModList input[value=\"ghost\"]').checked", 20)
        js("document.querySelectorAll('#tkdModList input').forEach(c => { if (c.checked) c.click(); }); document.getElementById('tkdSend').click()")
        r["module_cleared"] = _wait(w, "document.getElementById('tkdMsg').textContent === '已完成' && document.getElementById('tkdFlow').hidden", 20)
        js("document.getElementById('tkdClose').click()")
        api._reports.pop(path, None)
        js("tkBoard()")
        _wait(w, "!TK.loading && !document.querySelector('#tkBoard [data-flow]')", 20)
        # ── 詳細視窗的處理按鈕（steps.ticket_actions）──
        if actions is not None:
            try:
                m = re.search(r"#(\d+)", r["submitted"] or "")
                _ticket_actions_flow(api, w, path, int(m.group(1)), actions)
            except Exception as e:  # noqa: BLE001
                actions["error"] = f"{type(e).__name__}: {e}"
                actions["pass"] = False
            js("(()=>{const d=document.getElementById('tkDetailDlg'); if(d.open) d.close();})()")
        # ── 我的待辦與推送後的議題單後續（steps.my_todos、steps.push_followup）──
        if todo is not None:
            try:
                _todo_flow(api, w, path, todo, follow if follow is not None else {})
            except Exception as e:  # noqa: BLE001
                todo["error"] = f"{type(e).__name__}: {e}"
                todo["pass"] = False
            js("['todoDlg', 'tkDetailDlg', 'pushDlg'].forEach(i => { const d = document.getElementById(i); if (d.open) d.close(); })")
        # ── 議題單設定（設計 13.16）：建立設定單、前綴與逾期、被別人改過時重新載入 ──
        js("document.querySelector('[data-tab=tickets]').click(); tkBoard()")
        _wait(w, "!TK.loading && document.querySelectorAll('#tkBoard .tk-card').length > 0", 30)
        late = "document.querySelectorAll('#tkBoard .tk-late').length"
        r["cfg_late_before"] = js(late)
        js("document.getElementById('tkSet').click(); [...document.querySelectorAll('#tkMenu button')].find(b => b.textContent === '議題單設定').click()")
        r["cfg_open"] = _wait(w, "document.getElementById('tkCfgDlg').open && document.getElementById('tkcInfo').textContent.includes('尚未設定') && document.getElementById('tkcBug').value", 20)
        js("const p=document.getElementById('tkcPrefix'); p.value='1X'; p.dispatchEvent(new Event('input'))")
        r["cfg_bad_prefix"] = js("document.getElementById('tkcSave').disabled && !document.getElementById('tkcErr').hidden")
        js("const p=document.getElementById('tkcPrefix'); p.value='REQ'; p.dispatchEvent(new Event('input'));"
           "const b=document.getElementById('tkcBug'); b.value='10'; b.dispatchEvent(new Event('input')); document.getElementById('tkcSave').click()")
        r["cfg_saved"] = _wait(w, "!document.getElementById('tkCfgDlg').open && document.getElementById('tkNote').innerText.includes('已建立議題單設定')"
                                  " && document.getElementById('tkNote').innerText", 20)
        r["cfg_prefix_card"] = js("document.querySelector('#tkBoard .tk-card[data-iid=\"13\"] .tk-iid').textContent")
        r["cfg_late_after"] = js(late)
        js("const q=document.getElementById('tkQ'); q.value='req-2'; q.oninput()")
        r["cfg_search"] = js(cards)
        js("const q=document.getElementById('tkQ'); q.value=''; q.oninput(); tkOpenAt(TK.path, 13, TK.ctx)")
        r["cfg_detail_title"] = _wait(w, "document.getElementById('tkDetailDlg').open && document.querySelectorAll('#tkdNotes .tk-note-i').length"
                                         " && document.getElementById('tkdTitle').textContent", 20)
        js("document.getElementById('tkDetailDlg').close(); openTicketConfig()")
        r["cfg_reopen"] = _wait(w, "document.getElementById('tkcInfo').textContent.includes('設定單 #') && document.getElementById('tkcPrefix').value", 20)
        js("TKC.cur.updated_at = 'stale'; document.getElementById('tkcSave').click()")  # 模擬別人先改過
        r["cfg_conflict"] = _wait(w, "document.getElementById('tkCfgDlg').open && !document.getElementById('tkcWarn').hidden"
                                     " && document.getElementById('tkcWarn').textContent.includes('剛被別人改過') && TKC.cur && TKC.cur.updated_at !== 'stale'", 20)
        js("document.getElementById('tkcCancel').click()")
        # ── 互斥標籤（設計 13.22）：#12 有 new 與 done 兩個狀態；在 GitLab 上重新加上 done（留下 label event）→ 以 done 為準，「現在清理」移除 new ──
        gbase, _ = gitlab.base_url(api._store.settings)
        gitlab.api(gbase, gitlab.get_token(gbase), "PUT", "/projects/g%2Fp1/issues/12",
                   body={"remove_labels": "adf-status::done", "add_labels": "adf-status::done"})
        js("tkBoard()")
        r["exclusive_card"] = _wait(w, "(()=>{const c=document.querySelector('#tkBoard .tk-col[data-key=done] .tk-card[data-iid=\"12\"]');"
                                       " return c && c.querySelector('.tk-multi') ? c.querySelector('.tk-multi').textContent : ''})()", 30)
        js("tkOpenAt(TK.path, 12, TK.ctx)")
        r["exclusive_detail"] = _wait(w, "(()=>{const m=document.getElementById('tkdMulti'); return m && document.querySelector('#tkdMeta .tk-st').textContent === '待驗收'"
                                         " && document.querySelector('#tkdMeta .tk-extra') ? document.querySelector('#tkdMeta .tk-extra').textContent : ''})()", 20)
        r["exclusive_actions"] = js("[...document.querySelectorAll('#tkdActs .tk-actb')].map(b => b.dataset.act).join(',')")
        js("document.getElementById('tkdClean').click()")
        r["exclusive_cleaned"] = _wait(w, "document.getElementById('tkdMsg').textContent.startsWith('已移除多餘的標籤') && !document.getElementById('tkdMulti')"
                                          " && document.getElementById('tkdMsg').textContent", 20)
        issue12, _ = gitlab.api(gbase, gitlab.get_token(gbase), "GET", "/projects/g%2Fp1/issues/12")
        r["exclusive_gitlab"] = [x for x in issue12.get("labels") or [] if x.startswith("adf-status::")]
        js("document.getElementById('tkdClose').click()")
        # ── 子類與欄位（設計 13.23）：角色 dev 看不到代填；選類型後出現子類與欄位；必填欄位空白不能送出 ──
        js("openTicketForm()")
        r["form_proxy_hidden_dev"] = _wait(w, "document.getElementById('tkNewDlg').open && document.getElementById('tkProxyBox').hidden", 10)
        r["form_sub_hidden"] = js("document.getElementById('tkSubBox').hidden")
        js("const k=document.getElementById('tkKind'); k.value='bug'; k.onchange(); const t=document.getElementById('tkTitle'); t.value='自測保修單'; t.oninput()")
        r["form_subtypes"] = js("[...document.getElementById('tkSubtype').options].map(o => o.value + ':' + o.text).join(',')")
        r["form_fields"] = js("[...document.querySelectorAll('#tkFields [data-fid]')].map(e => e.dataset.fid + ':' + (e.type || e.tagName)).join(',')")
        r["form_required_disabled"] = js("document.getElementById('tkSend').disabled")
        js("document.getElementById('tkCancel').click()")
        js("openTicketConfig()")
        r["form_cfg_subdays"] = _wait(w, "document.querySelectorAll('#tkcSubDays input').length === 4 && [...document.querySelectorAll('#tkcSubDays input')].map(e => e.dataset.sub).join(',')", 20)
        js("document.getElementById('tkcCancel').click()")
        # ── 代外部提出（角色 PM）：外部提出人、機密預設勾選、卡片與詳細視窗 ──
        set_role("pm")
        _wait(w, "S.settings.role === 'pm'", 10)
        js("openTicketForm()")
        r["requester_box"] = _wait(w, "document.getElementById('tkNewDlg').open && !document.getElementById('tkProxyBox').hidden && document.getElementById('tkReq').hidden", 10)
        if not r["requester_box"]:
            r["requester_box_dbg"] = js("JSON.stringify({role: S.settings.role, ctx: TK.ctx && TK.ctx.role, open: document.getElementById('tkNewDlg').open,"
                                        " box: document.getElementById('tkProxyBox').hidden, req: document.getElementById('tkReq').hidden})")
        js("const p=document.getElementById('tkProxy'); p.checked=true; p.onchange();"
           "const k=document.getElementById('tkKind'); k.value='bug'; k.onchange(); const s=document.getElementById('tkSubtype'); s.value='warranty'; s.onchange();"
           "const t=document.getElementById('tkTitle'); t.value='自測代填保修'; t.oninput();"
           "const f=document.getElementById('tkF_symptom'); f.value='列印報表欄位錯位'; f.dispatchEvent(new Event('input'));"
           "const o=document.getElementById('tkF_occurred_at'); o.value='2026-12-17T14:30'; o.dispatchEvent(new Event('input'))")
        r["requester_name_required"] = js("!document.getElementById('tkReq').hidden && document.getElementById('tkSend').disabled")
        js("const n=document.getElementById('tkReqName'); n.value='王大明'; n.oninput(); const g=document.getElementById('tkReqOrg'); g.value='甲公司'; g.oninput();"
           "const v=document.getElementById('tkReqVia'); v.value='cs'; v.onchange();")
        r["requester_conf_before"] = js("document.getElementById('tkConf').checked")
        js("const c=document.getElementById('tkReqContact'); c.value='0912-345-678'; c.oninput()")
        r["requester_conf_default"] = js("document.getElementById('tkConf').checked")
        js("document.getElementById('tkSend').click()")
        r["requester_submitted"] = _wait(w, "(()=>{const n=document.getElementById('tkNote'); return !document.getElementById('tkNewDlg').open && n.innerText.includes('（機密 Issue）') ? n.innerText : ''})()", 30)
        iid_m = re.search(r"#(\d+)", r["requester_submitted"] or "")
        riid = int(iid_m.group(1)) if iid_m else 0
        made = api.ticket_create(path, "feature", "自測期望完成日", "", [], {"subtype": "general", "fields": {"need": "x", "due": "2026-01-01"}})
        js("tkBoard()")
        card = f"document.querySelector('#tkBoard .tk-card[data-iid=\"{riid}\"]')"
        r["requester_card"] = _wait(w, f"(()=>{{const c={card}; return c ? [...c.querySelectorAll('.tk-c1 .tag')].map(t => t.textContent).join(',') : ''}})()", 30)
        dcard = f"document.querySelector('#tkBoard .tk-card[data-iid=\"{made.get('iid')}\"]')"
        r["form_due_card"] = _wait(w, f"(()=>{{const c={dcard}; return c ? [...c.querySelectorAll('.tk-c1 .tag')].map(t => t.textContent).join(',') : ''}})()", 30)
        js(f"tkOpenAt(TK.path, {riid}, TK.ctx)")
        r["requester_detail"] = _wait(w, "document.getElementById('tkDetailDlg').open && document.getElementById('tkdInfo') ? document.getElementById('tkdInfo').innerText.trim() : ''", 20)
        r["requester_detail_sub"] = js("document.querySelector('#tkdMeta .tk-sub')?.textContent || ''")
        js("document.getElementById('tkdClose').click()")
        issue_r, _ = gitlab.api(gbase, gitlab.get_token(gbase), "GET", f"/projects/g%2Fp1/issues/{riid}")
        r["requester_gitlab"] = {"confidential": bool(issue_r.get("confidential")),
                                 "from": [x for x in issue_r.get("labels") or [] if x.startswith("adf-from::")]}
        set_role("dev")
        # ── 批次處理（設計 13.24）：選取模式下點卡片只勾選；其中一張先在 GitLab 被改過 → 跳過，另一張確認成功 ──
        miid = int(made.get("iid") or 0)
        tcard = lambda n: f"document.querySelector('#tkBoard .tk-card[data-iid=\"{n}\"]')"  # noqa: E731
        js("document.getElementById('tkSelect').click()")
        r["batch_bar"] = _wait(w, "!document.getElementById('tkBatch').hidden && document.getElementById('tkBatch').innerText.includes('已選 0 張')", 10)
        js(f"{tcard(riid)}.click()")
        js(f"{tcard(miid)}.click()")
        r["batch_no_open"] = js("!document.getElementById('tkDetailDlg').open")
        r["batch_selected"] = js("document.querySelectorAll('#tkBoard .tk-card.sel').length")
        gitlab.api(gbase, gitlab.get_token(gbase), "PUT", f"/projects/g%2Fp1/issues/{miid}", body={"title": "自測期望完成日（別人改過）"})
        js("document.querySelector('#tkBatch [data-batch=confirm]').click()")
        r["batch_dialog"] = _wait(w, "document.getElementById('tkBatchDlg').open && !document.getElementById('tkbGo').disabled && document.getElementById('tkbTitle').textContent", 10)
        js("document.getElementById('tkbGo').click()")
        r["batch_done"] = _wait(w, "document.getElementById('tkbInfo').textContent.startsWith('完成') && document.getElementById('tkbInfo').textContent", 60)
        r["batch_results"] = js("[...document.querySelectorAll('#tkbResults li')].map(l => l.className + ':' + l.textContent.split('：').pop()).join('|')")
        js("document.getElementById('tkbCancel').click()")
        issue_r, _ = gitlab.api(gbase, gitlab.get_token(gbase), "GET", f"/projects/g%2Fp1/issues/{riid}")
        issue_m, _ = gitlab.api(gbase, gitlab.get_token(gbase), "GET", f"/projects/g%2Fp1/issues/{miid}")
        r["batch_gitlab"] = [[x for x in issue_r.get("labels") or [] if x.startswith("adf-status::")],
                             [x for x in issue_m.get("labels") or [] if x.startswith("adf-status::")]]
        r["batch_kept"] = _wait(w, f"(()=>{{const c={tcard(miid)}; return c && c.classList.contains('sel') && document.querySelectorAll('#tkBoard .tk-card.sel').length === 1 && !document.querySelector('#tkBoard .tk-col[data-key=new] .tk-card[data-iid=\"{riid}\"]')}})()", 30)
        js(f"{tcard(riid)}.click()")  # 已確認＋待確認：「確認」不能按
        r["batch_mixed_disabled"] = js("document.querySelector('#tkBatch [data-batch=confirm]').disabled && document.querySelector('#tkBatch [data-batch=confirm]').title")
        js("document.getElementById('tkSelect').click()")
        r["batch_exit"] = js("document.getElementById('tkBatch').hidden && !document.querySelector('#tkBoard .tk-chk')")
        # ── 跨專案看板（設計 13.24）：專案標籤、不顯示已結案與不處理兩欄、篩選、開啟詳細、批次留言 ──
        js("document.getElementById('btnCross').click()")
        xcard = lambda n: f"document.querySelector('#tkxBoard .tk-card[data-iid=\"{n}\"]')"  # noqa: E731
        r["cross_open"] = _wait(w, f"document.getElementById('tkCrossDlg').open && {xcard(riid)} && {xcard(riid)}.querySelector('.tk-proj').textContent", 60)
        r["cross_cols"] = js("[...document.querySelectorAll('#tkxBoard .tk-col')].map(c => c.dataset.key).join(',')")
        js("const q=document.getElementById('tkxQ'); q.value='自測代填'; q.oninput()")
        r["cross_search"] = js("document.querySelectorAll('#tkxBoard .tk-card').length")
        js("const q=document.getElementById('tkxQ'); q.value=''; q.oninput(); const l=document.getElementById('tkxLate'); l.checked=true; l.onchange()")
        r["cross_late"] = js("(()=>{const c=[...document.querySelectorAll('#tkxBoard .tk-card')]; return c.length > 0 && c.every(x => x.querySelector('.tk-late')) ? c.length : 0})()")
        js("const l=document.getElementById('tkxLate'); l.checked=false; l.onchange()")
        js(f"{xcard(riid)}.click()")
        r["cross_detail"] = _wait(w, "document.getElementById('tkDetailDlg').open && document.querySelector('#tkdMeta .tk-st') && document.getElementById('tkdTitle').textContent", 20)
        js("document.getElementById('tkdClose').click()")
        js("document.getElementById('tkxSelect').click()")
        js(f"{xcard(miid)}.click()")
        js("document.querySelector('#tkxBatch [data-batch=comment]').click()")
        r["cross_comment_disabled"] = _wait(w, "document.getElementById('tkBatchDlg').open && document.getElementById('tkbGo').disabled", 10)
        js("const t=document.getElementById('tkbComment'); t.value='自測批次留言'; t.oninput(); document.getElementById('tkbGo').click()")
        r["cross_comment_done"] = _wait(w, "document.getElementById('tkbInfo').textContent.startsWith('完成') && document.getElementById('tkbInfo').textContent", 60)
        js("document.getElementById('tkbCancel').click(); document.getElementById('tkxClose').click()")
        notes_m, _ = gitlab.api(gbase, gitlab.get_token(gbase), "GET", f"/projects/g%2Fp1/issues/{miid}/notes")
        r["cross_comment_gitlab"] = any(n.get("body") == "自測批次留言" for n in notes_m or [])
        # ── 議題統計（設計 13.25，steps.ticket_stats）──
        if stats is not None:
            try:
                _stats_flow(api, w, stats)
            except Exception as e:  # noqa: BLE001
                stats["error"] = f"{type(e).__name__}: {e}"
                stats["pass"] = False
        # ── 整理成 ADF 說法、給外部的回覆（設計 13.26，steps.ticket_assist）──
        if assist is not None:
            try:
                _assist_flow(api, w, path, gbase, assist)
            except Exception as e:  # noqa: BLE001
                assist["error"] = f"{type(e).__name__}: {e}"
                assist["pass"] = False
        # ── 自動回填進度（設計 13.21，sync_*）──
        try:
            _sync_flow(api, w, path, gbase, r)
        except Exception as e:  # noqa: BLE001
            r["sync_error"] = f"{type(e).__name__}: {e}"
            r["sync_pass"] = False
        # ── 版面：1360／1040 寬沒有整頁橫向捲動 ──
        chk = ("JSON.stringify((()=>{const d=document.documentElement, t=document.getElementById('tab-tickets'), tabs=document.querySelector('#panel .tabs');"
               "const bad=[]; document.querySelectorAll('dialog[open] .dlg').forEach(f => { if (f.scrollWidth > f.clientWidth + 1) bad.push('dialog') });"
               "return {width: innerWidth, page: d.scrollWidth - d.clientWidth, body: document.body.scrollWidth - document.body.clientWidth,"
               " tab: t.scrollWidth - t.clientWidth, tabs: tabs.scrollWidth - tabs.clientWidth, dialog: bad.length}})())")
        r["layout"] = {}
        for width in (1360, 1040):
            w.resize(width, 860)
            time.sleep(0.8)
            js("document.querySelector('[data-tab=tickets]').click()")
            res = {"board": json.loads(js(chk))}
            js("openTicketForm()")
            time.sleep(0.3)
            res["form"] = json.loads(js(chk))
            js("document.getElementById('tkNewDlg').close(); tkOpenAt(TK.path, 13, TK.ctx)")
            _wait(w, "document.getElementById('tkDetailDlg').open && document.querySelectorAll('#tkdNotes .tk-note-i').length", 20)
            res["detail"] = json.loads(js(chk))
            js("document.getElementById('tkDetailDlg').close()")
            r["layout"][str(width)] = res
        w.resize(1360, 860)
        ok = lambda x: x["page"] <= 1 and x["body"] <= 1 and x["tab"] <= 1 and x["tabs"] <= 1 and x["dialog"] == 0  # noqa: E731
        d = r["detail_checks"]
        r["pass"] = bool(
            r["state"] == "not_installed" and r["install_not_engineer"] and (r["install_button"] or "").startswith("安裝 ADF v")
            and r["install_dialog"] and r["partial_engineer"] and r["partial_other_role"] and r["partial_cleared"]
            and r["not_connected"] and r["conn_dialog"] and not r["connect_error"]
            and r["columns_count"] == 9 and r["column_names"] == _COL_NAMES and r["columns"] == SEED_COLUMNS
            and r["anomaly_cards"] == 1 and r["reason_lines"] == 3 and r["total_before"] == 13
            and r["filter_bug"] == 3 and r["filter_text"] == 1 and r["filter_cleared"] == 13
            and r["form_open"] and r["send_disabled_empty"] and r["send_enabled_filled"] and r["sending_disabled"]
            and r["submitted"] and r["form_closed"] and r["total_after"] == 14 and r["new_column_after"] == 3
            and r["detail_open"] and d["xss"] and d["imgs"] == 0 and d["scripts"] == 0 and d["body_literal"] and d["note_literal"]
            and d["title_literal"] and d["bold_in_title"] == 0 and d["notes"] == 1 and d["open_button"]
            and r["chat_ready"] and r["chat_checks"]["iid"] == 13 and r["chat_checks"]["block"] and r["chat_checks"]["ends"] == 1
            and r["chat_checks"]["notice"] and r["chat_checks"]["input"] == "請協助我處理議題單 #13：" and r["chat_cancelled"]
            and r["edit_hidden_13"] and r["edit_form"] == {"title": "報表匯出 Excel 錯誤", "kind": "bug", "desc": "匯出後欄位錯位。"}
            and r["edit_empty_disabled"] and (r["edit_saved"] or "").endswith("報表匯出 Excel 錯誤（自測編輯）") and r["edit_body"]
            and r["edit_card_type"] == "需求" and r["edit_conflict"]
            and r["module_list"] == "admin-auth,survey" and r["module_same_disabled"] and r["module_bad_id"] and r["module_saved"]
            and r["module_queued"] == "排隊中（admin-auth 正在處理 WI-003／#5）" and r["module_missing"] == "本機找不到 Module：ghost"
            and sorted((r["module_card"] or "").split(",")) == ["admin-auth", "ghost"] and r["module_working"] == "處理中：admin-auth WI-003（Design）"
            and r["module_conflict"] and r["module_cleared"]
            and r["cfg_late_before"] >= 1 and r["cfg_open"] == "3" and r["cfg_bad_prefix"] and r["cfg_saved"]
            and r["cfg_prefix_card"] == "REQ-13" and r["cfg_late_after"] == 0 and r["cfg_search"] == 1
            and (r["cfg_detail_title"] or "").startswith("REQ-13 ") and r["cfg_reopen"] == "REQ" and r["cfg_conflict"]
            and r["exclusive_card"] == "有多個狀態標籤，以最近加上的「待驗收」為準" and r["exclusive_detail"] == "adf-status::new"
            and r["exclusive_actions"] == "accept,rework" and r["exclusive_cleaned"] == "已移除多餘的標籤：adf-status::new"
            and r["exclusive_gitlab"] == ["adf-status::done"]
            and r["form_proxy_hidden_dev"] and r["form_sub_hidden"] and r["form_subtypes"] == "general:一般,warranty:保修"
            and r["form_fields"] == "symptom:textarea,occurred_at:datetime-local" and r["form_required_disabled"]
            and r["form_cfg_subdays"] == "general,warranty,inquiry,chore"
            and r["requester_box"] and r["requester_name_required"] and not r["requester_conf_before"] and r["requester_conf_default"]
            and r["requester_submitted"] and riid and re.fullmatch(r"問題・保修,代：甲公司(,逾期 \d+ 天)?", r["requester_card"] or "")  # 發生時間是固定日期，過了期限會多出逾期
            and (r["form_due_card"] or "").startswith("需求・一般,期望 1/1,逾期 ")
            and r["requester_detail"] == "外部提出人：王大明（甲公司）・來源：客服・聯絡方式：0912-345-678\n發生時間：2026-12-17 14:30"
            and r["requester_detail_sub"] == "子類：保修" and r["requester_gitlab"] == {"confidential": True, "from": ["adf-from::cs"]}
            and r["batch_bar"] and r["batch_no_open"] and r["batch_selected"] == 2 and (r["batch_dialog"] or "").startswith("批次：確認（2 張）")
            and (r["batch_done"] or "").startswith("完成：成功 1 張") and r["batch_results"] == "ok:成功|skip:被別人改過，已跳過"
            and r["batch_gitlab"] == [["adf-status::confirmed"], ["adf-status::new"]] and r["batch_kept"]
            and "不能做「確認」" in (r["batch_mixed_disabled"] or "") and r["batch_exit"]
            and r["cross_open"] == "p1" and r["cross_cols"] == "unknown,new,need-info,confirmed,in-progress,waiting,done"
            and r["cross_search"] == 1 and r["cross_late"] and (r["cross_detail"] or "").startswith("REQ-")
            and r["cross_comment_disabled"] and (r["cross_comment_done"] or "").startswith("完成：成功 1 張") and r["cross_comment_gitlab"]
            and r["sync_pass"] and r["sync_restored"]
            and all(ok(v) for x in r["layout"].values() for v in x.values()))
    except Exception as e:  # noqa: BLE001
        r["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            js("['updDlg', 'tkNewDlg', 'tkDetailDlg', 'tkCfgDlg', 'tkBatchDlg', 'tkCrossDlg', 'tkStatsDlg', 'gitlabDlg'].forEach(i => { const d = document.getElementById(i); if (d.open) d.close(); })")
            if path:
                js(f"(()=>{{S.projects = S.projects.filter(x => x.path !== {json.dumps(path)}); current = null; tkReset(); renderProjects();"
                   " $('title').innerText = '請選擇或加入專案'; document.querySelector('[data-tab=status]').click();})()")
                api.remove_project(path)
            set_role(role_before)
        except Exception as e:  # noqa: BLE001
            r["cleanup_error"] = f"{type(e).__name__}: {e}"
        api.gitlab_disconnect()
        shutil.rmtree(proj, onerror=lambda f, p, _e: (os.chmod(p, 0o700), f(p)))  # .git 內的檔案是唯讀的
        try:
            base, _ = gitlab.base_url(api._store.settings)
        except gitlab.GitLabError:
            base = ""
        r["keyring_cleaned"] = bool(base) and gitlab.get_token(base) is None
        r["project_removed"] = not proj.exists() and not any(p["path"] == path for p in api._store.projects)
    return r


def _stats_flow(api, w, s: dict) -> None:
    """議題統計（設計 13.25）：進度與取消、數字與跨專案看板一致、切換期間、點數字開看板、匯出 CSV（不開存檔視窗）。"""
    from . import tickets
    s.pop("skipped", None)
    js = w.evaluate_js
    slow = tickets.label_events
    out = Path(tempfile.mkdtemp(prefix="adf-selftest-stats-"))
    try:
        def lag(*a, **kw):
            time.sleep(1.0)
            return slow(*a, **kw)
        tickets.label_events = lag  # 讀處理紀錄變慢，才看得到進度、來得及取消
        api._stats_cache.clear()
        js("TS.data = null; TS.projs = null; document.getElementById('tsDays').value = '90'; document.getElementById('btnStats').click()")
        s["progress"] = _wait(w, "(()=>{const t=document.getElementById('tsProgText').textContent; return !document.getElementById('tsProg').hidden && t.startsWith('讀取處理紀錄') ? t : ''})()", 60)
        js("document.getElementById('tsCancel').click()")
        s["cancelled"] = _wait(w, "document.getElementById('tsProg').hidden && document.getElementById('tsBody').innerText.includes('已取消統計')", 30)
        tickets.label_events = slow
        js("document.getElementById('tsRe').click()")
        s["loaded"] = _wait(w, "!!document.getElementById('tsTotal') && !TS.busy", 60)
        s["projects"] = js("document.querySelectorAll('#tsProjs input').length")
        s["total"] = js("+document.querySelector('#tsTotal b').textContent")
        s["late"] = js("+document.querySelector('#tsLate b').textContent")
        js("window.__tsx = null; api().ticket_cross_board().then(r => { window.__tsx = r; })")
        _wait(w, "!!window.__tsx", 60)
        s["board_total"] = js("window.__tsx.columns.reduce((n, c) => n + c.cards.length, 0)")
        s["board_late"] = js("window.__tsx.columns.reduce((n, c) => n + c.cards.filter(k => tkLate(k, c.key, undefined,"
                             " {config: (window.__tsx.projects.find(p => p.path === k.project_path) || {}).config || {}})).length, 0)")
        s["trend_rows"] = js("document.querySelectorAll('#tsTrendTbl tbody tr').length")
        s["chart_bars"] = js("document.querySelectorAll('.ts-chart path.s1').length")
        s["phase_rows"] = js("[...document.querySelectorAll('#tsPhaseTbl tbody tr')].map(r => r.cells[0].textContent).join(',')")
        s["dwell_rows"] = js("document.querySelectorAll('#tsDwellTbl tbody tr').length")
        s["events"] = js("JSON.stringify(TS.data.events)")
        # 切換期間：重新統計（處理紀錄用記憶體中的快取）
        js("const d=document.getElementById('tsDays'); d.value='30'; d.onchange()")
        s["period_30"] = _wait(w, "!TS.busy && TS.data && TS.data.days === 30 && document.getElementById('tsTime').textContent.startsWith('30 天')", 60)
        s["cache_used"] = js("TS.data.events.cached > 0 && TS.data.events.read === 0")
        # 匯出：自測不開存檔視窗
        target = out / "stats.csv"
        api._stats_save_path = lambda name: str(target)
        js("document.getElementById('tsExport').click()")
        s["exported"] = _wait(w, "(()=>{const e=document.querySelector('#tsNote .ts-exported'); return e ? e.textContent : ''})()", 20)
        summary = out / "stats_彙總.csv"
        s["export_files"] = target.exists() and summary.exists() and target.read_bytes().startswith(b"\xef\xbb\xbf")
        s["export_rows"] = len(target.read_bytes().decode("utf-8-sig").strip().split("\r\n")) - 1 if target.exists() else -1
        s["rows"] = js("TS.data.rows.length")
        # 點數字開看板：逾期 → 只看逾期；負責人 → 搜尋文字
        js("document.getElementById('tsLate').click()")
        s["late_board"] = _wait(w, "!document.getElementById('tkStatsDlg').open && document.getElementById('tkCrossDlg').open && !TKX.loading && TKX.data"
                                   " && document.getElementById('tkxLate').checked && document.querySelectorAll('#tkxBoard .tk-card').length", 60)
        js("document.getElementById('tkxClose').click(); document.getElementById('btnStats').click()")
        _wait(w, "!!document.getElementById('tsTotal') && !TS.busy", 60)
        s["assignee_count"] = js("(()=>{const r=document.querySelector('[data-dim=\"負責人\"] tr[data-key=\"李大華\"]'); return r ? +r.cells[1].textContent : 0})()")
        js("document.querySelector('[data-dim=\"負責人\"] tr[data-key=\"李大華\"] .ts-num').click()")
        s["assignee_board"] = _wait(w, "document.getElementById('tkCrossDlg').open && !TKX.loading && TKX.data && document.getElementById('tkxQ').value === '李大華'"
                                       " && !document.getElementById('tkxLate').checked && document.querySelectorAll('#tkxBoard .tk-card').length", 60)
        js("const q=document.getElementById('tkxQ'); q.value=''; q.oninput(); document.getElementById('tkxClose').click()")
        s["pass"] = bool(
            s["progress"] and s["cancelled"] and s["loaded"] and s["projects"] == 1
            and s["total"] == s["board_total"] and s["total"] > 0 and s["late"] == s["board_late"]
            and s["trend_rows"] >= 13 and s["chart_bars"] >= 1 and s["phase_rows"] == "確認時間,開工時間,處理時間,驗收時間" and s["dwell_rows"] == 6
            and s["period_30"] and s["cache_used"] and (s["exported"] or "").startswith("已匯出：")
            and s["export_files"] and s["export_rows"] == s["rows"] and s["late_board"]
            and s["assignee_count"] > 0 and s["assignee_board"] == s["assignee_count"])
    finally:
        tickets.label_events = slow
        api.__dict__.pop("_stats_save_path", None)
        js("['tkStatsDlg', 'tkCrossDlg'].forEach(i => { const d = document.getElementById(i); if (d.open) d.close(); });"
           " TKX.projs = null; TKX.type = ''; TKX.late = false; TKX.q = ''; document.getElementById('tkxLate').checked = false; document.getElementById('tkxQ').value = ''")
        shutil.rmtree(out, ignore_errors=True)


def _assist_flow(api, w, path: str, gbase: str, s: dict) -> None:
    """整理成 ADF 說法與給外部的回覆（設計 13.26，--agent mock）：提出需求時整理 → 送出 → 詳細視窗再整理一次（取代同一段）
    → 寫入時衝突帶回 → 給外部的回覆（範本、AI 改寫、規則檢查、勾選才能複製、留言記錄）→ 開始處理依 ADF 說法預選 → 工程師看不到按鈕。"""
    from . import gitlab
    from .agents import oneshot
    s.pop("skipped", None)
    js = w.evaluate_js
    tok = gitlab.get_token(gbase)
    delay = oneshot.MOCK_DELAY
    oneshot.MOCK_DELAY = 3.0  # 畫面上看得到「AI 整理中」、來得及按取消
    role_before = api._store.settings.get("role")
    set_role = lambda v: js(f"document.getElementById('role').value={json.dumps(v)}; document.getElementById('role').onchange()")  # noqa: E731
    api._reports[path] = {"modules": [{"id": "admin-auth", "name": "後台認證", "work_item_id": "WI-003", "title": "#5 批次匯入", "done": 1, "total": 5,
                                       "current": "Design", "current_key": "design"},
                                      {"id": "survey-public", "name": "民眾問卷", "work_item_id": "WI-001", "title": "", "done": 0, "total": 5}]}
    try:
        set_role("pm")
        _wait(w, "S.settings.role === 'pm'", 10)
        # ── 提出需求表單 ──
        js("openTicketForm(); const k=document.getElementById('tkKind'); k.value='feature'; k.onchange()")
        s["form_row"] = js("!document.getElementById('tkAdfRow').hidden && document.getElementById('tkAdfBtn').disabled")
        js("const t=document.getElementById('tkTitle'); t.value='自測：客戶想匯出問卷'; t.oninput();"
           "const f=document.getElementById('tkF_need'); f.value='客戶說希望能把問卷結果下載成 Excel'; f.dispatchEvent(new Event('input'))")
        s["form_btn_enabled"] = js("!document.getElementById('tkAdfBtn').disabled")
        js("document.getElementById('tkAdfBtn').click()")
        s["form_progress"] = _wait(w, "(()=>{const e=document.getElementById('tkAdfStatus'); return e && e.textContent.includes('AI 整理中') ? e.textContent : ''})()", 20)
        s["form_send_blocked"] = js("document.getElementById('tkSend').disabled")
        s["form_result"] = _wait(w, "(()=>{const e=document.getElementById('tkAdfSummary'); return e ? e.value : ''})()", 30)
        s["form_modules"] = js("[...document.querySelectorAll('#tkAdfMods input')].map(c => c.value + (c.checked ? '+' : '-')).join(',')")
        s["form_work"] = js("document.getElementById('tkAdfWork').value")
        js("const u=document.getElementById('tkAdfUseTitle'); u.checked=true; u.onchange()")
        s["title_used"] = js("document.getElementById('tkTitle').value")
        js("const u=document.getElementById('tkAdfUseTitle'); u.checked=false; u.onchange()")
        s["title_restored"] = js("document.getElementById('tkTitle').value") == "自測：客戶想匯出問卷"
        # 再整理一次並取消：保留上一次的結果
        js("document.getElementById('tkAdfBtn').click()")
        _wait(w, "!!document.getElementById('tkAdfCancel')", 10)
        js("document.getElementById('tkAdfCancel').click()")
        s["form_cancel_kept"] = _wait(w, "document.getElementById('tkAdfBox').innerText.includes('已取消（保留上一次的結果）') && !!document.getElementById('tkAdfSummary')", 20)
        js("const w2=document.getElementById('tkAdfWork'); w2.value='CHANGE/BUGFIX'; w2.onchange();"
           "const m=document.getElementById('tkAdfSummary'); m.value='自測整理：問卷結果匯出為 Excel'; m.oninput()")
        js("document.getElementById('tkSend').click()")
        sent = _wait(w, "(()=>{const n=document.getElementById('tkNote'); return !document.getElementById('tkNewDlg').open && n.innerText.includes('已送出') ? n.innerText : ''})()", 30)
        m = re.search(r"#(\d+)", sent or "")
        iid = int(m.group(1)) if m else 0
        s["created"] = iid
        it, _ = gitlab.api(gbase, tok, "GET", f"/projects/g%2Fp1/issues/{iid}")
        desc = it.get("description") or ""
        s["created_gitlab"] = {"section": "**ADF 說法**（含 AI 整理，" in desc and "自測整理：問卷結果匯出為 Excel" in desc,
                               "original": desc.index("客戶說希望") < desc.index("adf-desktop:adf-begin") if "adf-desktop:adf-begin" in desc else False,
                               "modules": [x for x in it.get("labels") or [] if x.startswith("adf-module:")],
                               "block": '"adf":{"kind":"CHANGE","intent":"BUGFIX"' in desc}
        # ── 詳細視窗：再整理一次，取代同一段 ──
        js(f"tkOpenAt(TK.path, {iid}, TK.ctx)")
        s["detail_buttons"] = _wait(w, "!!document.getElementById('tkdAdfBtn') && !!document.getElementById('tkdReplyBtn')", 20)
        js("document.getElementById('tkdAdfBtn').click()")
        s["detail_ready"] = _wait(w, "!!document.querySelector('#tkdForm #tkAdfSummary') && !document.getElementById('tkdSend').disabled", 30)
        js("const w3=document.getElementById('tkAdfWork'); w3.value='CHANGE/BUGFIX'; w3.onchange();"
           "const m=document.querySelector('#tkdForm #tkAdfSummary'); m.value='自測第二次整理'; m.oninput();"
           "document.getElementById('tkdSend').click()")
        s["detail_applied"] = _wait(w, "(()=>{const e=document.getElementById('tkdMsg'); return !e.hidden && e.textContent === '已完成'})()", 30)
        it, _ = gitlab.api(gbase, tok, "GET", f"/projects/g%2Fp1/issues/{iid}")
        desc = it.get("description") or ""
        s["detail_gitlab"] = desc.count("adf-desktop:adf-begin") == 1 and "自測第二次整理" in desc and "自測整理：問卷" not in desc
        # 寫入前被別人改過：重讀並帶回剛才的內容（不再呼叫 AI）
        js("document.getElementById('tkdAdfBtn').click()")
        _wait(w, "!!document.getElementById('tkAdfSummary') && !document.getElementById('tkdSend').disabled", 30)
        gitlab.api(gbase, tok, "PUT", f"/projects/g%2Fp1/issues/{iid}", body={"title": "自測：客戶想匯出問卷（別人改過）"})
        js("const m=document.getElementById('tkAdfSummary'); m.value='自測衝突時的描述'; m.oninput(); document.getElementById('tkdSend').click()")
        s["conflict_kept"] = _wait(w, "(()=>{const e=document.getElementById('tkdMsg'), m=document.getElementById('tkAdfSummary');"
                                      " return !e.hidden && e.textContent.includes('剛被別人改過') && m && m.value === '自測衝突時的描述'})()", 30)
        js("document.getElementById('tkdCancel').click()")
        # ── 給外部的回覆 ──
        js("document.getElementById('tkdReplyBtn').click()")
        s["reply_template"] = _wait(w, "(()=>{const t=document.getElementById('tkrText'); return t && t.value ? document.getElementById('tkrKind').value + '|' + t.value.split('\\n')[2] : ''})()", 20)
        s["reply_clean"] = _wait(w, "document.getElementById('tkrPreview').dataset.warn === '0' && !document.getElementById('tkrCopy').disabled", 10)
        js("const k=document.getElementById('tkrKind'); k.value='progress'; k.onchange()")
        s["reply_kind_changed"] = _wait(w, "document.getElementById('tkrText').value.includes('目前狀態：已收到，確認中')", 10)
        js("document.getElementById('tkrAi').click()")
        s["reply_ai_progress"] = _wait(w, "document.getElementById('tkrStatus').textContent.includes('AI 整理中')", 20)
        s["reply_ai_done"] = _wait(w, "document.getElementById('tkrStatus').textContent.includes('AI 已改寫')", 30)
        s["reply_marks"] = _wait(w, "document.getElementById('tkrPreview').dataset.warn !== '0' && [...document.querySelectorAll('#tkrPreview mark.warn')].map(m => m.textContent).join(',')", 10)
        s["reply_copy_blocked"] = js("document.getElementById('tkrCopy').disabled && !document.getElementById('tkrAck').closest('label').hidden")
        js("const a=document.getElementById('tkrAck'); a.checked=true; a.onchange(); const l=document.getElementById('tkrLog'); l.checked=true;"
           "document.getElementById('tkrCopy').click()")
        s["reply_copied"] = _wait(w, "(()=>{const d=document.getElementById('tkrDone'); return !d.hidden && d.textContent.includes('並在單上留言記錄') && TK.lastCopied === document.getElementById('tkrText').value})()", 30)
        notes, _ = gitlab.api(gbase, tok, "GET", f"/projects/g%2Fp1/issues/{iid}/notes")
        s["reply_logged"] = any((n.get("body") or "").startswith("已回覆外部") and "src/report/app.py" in (n.get("body") or "") for n in notes or [])
        js("document.getElementById('tkdCancel').click(); document.getElementById('tkdClose').click()")
        # ── 開始處理：依 ADF 說法預選工作類型 ──
        it, _ = gitlab.api(gbase, tok, "GET", f"/projects/g%2Fp1/issues/{iid}")
        gitlab.api(gbase, tok, "PUT", f"/projects/g%2Fp1/issues/{iid}", body={"add_labels": "adf-status::confirmed", "remove_labels": "adf-status::new"})
        js(f"tkOpenAt(TK.path, {iid}, TK.ctx)")
        _wait(w, "!!document.querySelector('#tkdActs [data-act=start]')", 20)
        s["no_adf_after_confirm"] = js("!document.getElementById('tkdAdfBtn') && !!document.getElementById('tkdReplyBtn')")
        js("document.getElementById('tkdClose').click()")
        set_role("dev")  # PM 不使用 adf-develop（設計 13.3）：開始處理的 ADF 表單用工程師檢查
        _wait(w, "S.settings.role === 'dev'", 10)
        js(f"tkOpenAt(TK.path, {iid}, TK.ctx)")
        _wait(w, "!!document.querySelector('#tkdActs [data-act=start]')", 20)
        js("document.querySelector('#tkdActs [data-act=start]').click()")
        s["start_preselect"] = _wait(w, "(()=>{const k=document.getElementById('tkdStartKind'), h=document.getElementById('tkdStartHint');"
                                        " return k ? document.getElementById('tkdStartMod').value + '|' + k.value + '|' + (h.hidden ? '' : h.textContent) : ''})()", 20)
        js("document.getElementById('tkdCancel').click(); document.getElementById('tkdClose').click()")
        # ── 工程師看不到這兩個按鈕 ──
        set_role("dev")
        _wait(w, "S.settings.role === 'dev'", 10)
        js(f"tkOpenAt(TK.path, {iid}, TK.ctx)")
        _wait(w, "document.getElementById('tkDetailDlg').open && document.querySelectorAll('#tkdActs button').length", 20)
        s["dev_hidden"] = js("!document.getElementById('tkdAdfBtn') && !document.getElementById('tkdReplyBtn')")
        js("document.getElementById('tkdClose').click(); openTicketForm(); const k=document.getElementById('tkKind'); k.value='feature'; k.onchange()")
        s["dev_form_hidden"] = js("document.getElementById('tkAdfRow').hidden")
        js("document.getElementById('tkCancel').click()")
        s["pass"] = bool(
            s["form_row"] and s["form_btn_enabled"] and s["form_progress"] and s["form_send_blocked"] and s["form_result"]
            and s["form_modules"] == "admin-auth+,survey-public-" and s["form_work"] == "CHANGE/FEATURE"
            and (s["title_used"] or "").startswith("（模擬）") and s["title_restored"] and s["form_cancel_kept"] and iid
            and s["created_gitlab"] == {"section": True, "original": True, "modules": ["adf-module:admin-auth"], "block": True}
            and s["detail_buttons"] and s["detail_applied"] and s["detail_gitlab"] and s["conflict_kept"]
            and (s["reply_template"] or "").startswith("received|您反映的「自測：客戶想匯出問卷") and s["reply_clean"]
            and s["reply_kind_changed"] and s["reply_ai_progress"] and s["reply_ai_done"] and "src/report/app.py" in (s["reply_marks"] or "")
            and s["reply_copy_blocked"] and s["reply_copied"] and s["reply_logged"]
            and (s["start_preselect"] or "").startswith("admin-auth|CHANGE/BUGFIX|工作類型依單上的「ADF 說法」預選")
            and s["no_adf_after_confirm"] and s["dev_hidden"] and s["dev_form_hidden"])
    finally:
        oneshot.MOCK_DELAY = delay
        api._reports.pop(path, None)
        js("['tkNewDlg', 'tkDetailDlg'].forEach(i => { const d = document.getElementById(i); if (d.open) d.close(); })")
        set_role(role_before)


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
                  "window.confirm=m=>(__dialogs.push('confirm: '+m),false);"
                  # 視窗最小化時 WebView2 停止重繪：對話框的 close 事件與版面都不更新，後面的步驟會誤判失敗
                  "window.__hidden=document.hidden?1:0;document.addEventListener('visibilitychange',()=>{if(document.hidden)__hidden++})")
    if os.environ.get("ADF_DESKTOP_SELFTEST_OFFSCREEN") == "1":  # 移到螢幕外：不擋使用者的畫面，也不會被順手最小化
        w.move(-6000, 100)
    try:
        w.evaluate_js(_HOOKS)
        gl_url = os.environ.get("ADF_DESKTOP_SELFTEST_GITLAB")
        if gl_url:
            result["steps"]["gitlab"] = _gitlab_flow(api, w, gl_url)
            result["steps"]["ticket_actions"] = actions = {"pass": False, "skipped": "tickets 步驟尚未跑完"}
            result["steps"]["my_todos"] = todo = {"pass": False, "skipped": "tickets 步驟尚未跑完"}
            result["steps"]["push_followup"] = follow = {"pass": False, "skipped": "tickets 步驟尚未跑完"}
            result["steps"]["ticket_stats"] = stats = {"pass": False, "skipped": "tickets 步驟尚未跑完"}
            result["steps"]["ticket_assist"] = assist = {"pass": False, "skipped": "tickets 步驟尚未跑完"}
            result["steps"]["tickets"] = _tickets_flow(api, w, gl_url, actions, todo, follow, stats, assist)
            if not api._store.projects:
                raise _NoProject
            # 議題單流程清理時會取消選取（current = null），App 不會自己選回來：重新選取命令列指定的專案，後面的步驟才有進度畫面
            w.evaluate_js("if (!current && S.projects.length) selectProject(S.projects[0].path)")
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
        w.evaluate_js("document.querySelector('[data-quick=status]').click()")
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
        result["steps"]["panel"] = _panel_flow(api, w)
        if os.environ.get("ADF_DESKTOP_SELFTEST_CHANGES") == "1":  # 會改動專案檔案再還原：只對暫存 clone 使用
            result["steps"]["changes"] = _changes_flow(api, w)
            result["steps"]["bring_to_chat"] = _bring_flow(api, w)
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
        result["steps"]["project_switch"] = _project_switch(api, w)
        result["steps"]["approval"] = _approval(api, w)
        result["steps"]["role_skills"] = _role_skills(api, w)
        result["steps"]["packs"] = _packs(api, w)
        result["steps"]["quick"] = _quick(api, w)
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
        result["hidden_count"] = w.evaluate_js("window.__hidden")  # 不是 0：視窗曾經看不見，失敗的步驟要重跑才算數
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
        _wait(w, "[...document.querySelectorAll('#gitNag button')].some(b => b.textContent === '查看變更')", 20)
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
        _wait(w, "[...document.querySelectorAll('#gitNag button, #gNagBox button')].some(b => b.textContent === '請 AI 協助提交')", 20)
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


def _panel_flow(api, w) -> dict:
    """右側面板：拖曳調整寬度（範圍內、存入設定、重新讀取設定後套用）、展開（≥ 視窗寬 − 250）、Esc 還原（對話框開著時不動）。"""
    js = w.evaluate_js
    before = api._store.settings.get("panel_width")
    r: dict = {}
    try:
        w.resize(1360, 860)
        _wait(w, "innerWidth >= 1300", 15)
        time.sleep(0.8)
        pw = "document.getElementById('panel').offsetWidth"
        drag = ("(x => { const h = document.getElementById('panelResize'); const o = {pointerId: 1, button: 0, bubbles: true};"
                "h.dispatchEvent(new PointerEvent('pointerdown', {...o, clientX: innerWidth - 390}));"
                "h.dispatchEvent(new PointerEvent('pointermove', {...o, clientX: x}));"
                "h.dispatchEvent(new PointerEvent('pointerup', {...o, clientX: x})); })(%s)")
        r["width_before"] = js(pw)
        js(drag % "innerWidth - 500")
        time.sleep(0.8)
        r["width_dragged"] = js(pw)
        r["saved"] = api._store.settings.get("panel_width")
        js(drag % "0")  # 拖到最左：不得超過上限
        time.sleep(0.8)
        r["width_max"] = js(pw)
        r["max_allowed"] = js("innerWidth - 240 - 360")
        js(drag % "innerWidth")  # 拖到最右：不得小於下限
        time.sleep(0.8)
        r["width_min"] = js(pw)
        js(drag % "innerWidth - 520")
        time.sleep(0.8)
        # 「重新整理」：還原成預設寬度，重新讀取設定後套用
        js("document.documentElement.style.setProperty('--panel-w', '390px'); window.__pw = null;"
           "api().save_settings({panel_width: 520}).then(x => { S.settings = x; applyPanelWidth(S.settings.panel_width); window.__pw = document.getElementById('panel').offsetWidth; })")
        r["width_after_reload"] = _wait(w, "window.__pw", 20)
        r["handle_hidden_at_1040"] = None
        w.resize(1040, 800)
        time.sleep(0.8)
        r["handle_hidden_at_1040"] = js("getComputedStyle(document.getElementById('panelResize')).display === 'none'")
        r["width_at_1040"] = js(pw)
        r["max_at_1040"] = js("innerWidth - 240 - 360")
        w.resize(1360, 860)
        time.sleep(0.8)
        # 展開與還原
        js("document.getElementById('panelExpand').click()")
        time.sleep(0.5)
        r["expanded"] = js("document.body.classList.contains('panel-wide')")
        r["width_expanded"] = js(pw)
        r["window_width"] = js("innerWidth")
        r["expand_label"] = js("document.getElementById('panelExpand').textContent")
        js("document.getElementById('styleDlg').showModal()")
        js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}))")
        r["esc_ignored_with_dialog"] = js("document.body.classList.contains('panel-wide')")
        js("document.getElementById('styleDlg').close()")
        js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}))")
        time.sleep(0.5)
        r["esc_restored"] = not js("document.body.classList.contains('panel-wide')")
        r["width_restored"] = js(pw)
        js("document.getElementById('panelExpand').click()")
        js("document.getElementById('panelExpand').click()")
        r["button_restores"] = not js("document.body.classList.contains('panel-wide')")
        mx, w0 = r["max_allowed"], r["width_before"]
        r["pass"] = bool(
            r["width_dragged"] == 500 and r["saved"] == 500 and r["width_max"] == mx and r["width_min"] == 320
            and r["width_after_reload"] == 520 and r["handle_hidden_at_1040"] and r["width_at_1040"] <= r["max_at_1040"]
            and r["expanded"] and r["width_expanded"] >= r["window_width"] - 240 - 10 and r["expand_label"] == "⤡ 還原"
            and r["esc_ignored_with_dialog"] and r["esc_restored"] and r["width_restored"] == 520 and r["button_restores"])
    finally:
        js("document.body.classList.remove('panel-wide')")
        api._store.update_settings({"panel_width": before if isinstance(before, int) else 390})
        js("applyPanelWidth(S.settings.panel_width = %d)" % (before if isinstance(before, int) else 390))
        w.resize(1360, 860)
    return r


def _bring_flow(api, w) -> dict:
    """帶入對話：Git 變更清單（含空白與中文檔名）與檔案檢視的選取文字；輸入框內容符合格式，沒有送出。只對暫存 clone 使用。"""
    js = w.evaluate_js
    proj = Path(js("current"))
    tracked = subprocess.run(["git", "ls-files", "*.md"], cwd=proj, capture_output=True, text=True).stdout.split()
    if not tracked:
        return {"skip": "專案中沒有已提交的 md 檔"}
    mod = proj / tracked[0]
    new = proj / "自測 帶入 檔案.md"
    orig = mod.read_bytes()
    r: dict = {}
    head = "請協助處理下列檔案（目前的修改見 git diff）：\n"
    try:
        mod.write_bytes(orig + "\n自測新增的一行\n".encode())
        new.write_text("# 標題\n第二行\n第三行\n" + "字" * 4100 + "\n", "utf-8")
        js("window.__sent = null; window.__send = send; send = t => { window.__sent = t; }")
        js("document.getElementById('input').value = ''")
        msgs = js("document.querySelectorAll('.chat.on .msg').length")
        js("document.querySelector('[data-tab=git]').click(); loadGit()")
        r["rows"] = _wait(w, "document.querySelectorAll('#tab-git .chg .pick').length", 20)
        _wait(w, "document.getElementById('gBring')", 20)
        r["button_all"] = js("document.getElementById('gBring').textContent")
        js("document.getElementById('gBring').click()")
        v = js("document.getElementById('input').value")
        lines = v.split("\n")
        r["all_text"] = v
        r["all_ok"] = (v.startswith(head) and len(lines) == 1 + r["rows"]
                       and "- @自測 帶入 檔案.md（新增）" in lines and f"- @{tracked[0]}（修改）" in lines)
        # 勾選一個：接在原有文字後（空一行）
        js("document.getElementById('input').value = '你好'")
        js("(() => { const p = [...document.querySelectorAll('#tab-git .chg .pick')].find(x => x.dataset.rel === '自測 帶入 檔案.md'); p.checked = true; p.dispatchEvent(new Event('change')); })()")
        r["button_picked"] = js("document.getElementById('gBring').textContent")
        js("document.getElementById('gBring').click()")
        v = js("document.getElementById('input').value")
        r["picked_ok"] = v == "你好\n\n" + head + "- @自測 帶入 檔案.md（新增）"
        r["focused"] = js("document.activeElement && document.activeElement.id") == "input"
        # 檔案檢視：無選取、選取幾行、選取超過 4,000 字
        js("document.getElementById('input').value = ''")
        js("openDoc(current, '自測 帶入 檔案.md')")
        _wait(w, "document.querySelector('#docMode [data-mode=source]') && !document.getElementById('doc').hidden && document.getElementById('docPath').textContent.includes('檔案.md')", 20)
        js("document.querySelector('#docMode [data-mode=source]').click()")
        r["doc_rows"] = _wait(w, "document.querySelectorAll('#docBody .ln').length >= 4", 20)
        if not r["doc_rows"]:
            r["doc_dbg"] = js("JSON.stringify({hidden: document.getElementById('doc').hidden, path: document.getElementById('docPath').textContent, body: document.getElementById('docBody').innerText.slice(0, 200), dlg: window.__dialogs})")
        js("getSelection().removeAllRanges(); document.getElementById('docBring').click()")
        r["doc_plain"] = js("document.getElementById('input').value")
        sel = ("(a, b) => { const rows = document.querySelectorAll('#docBody .ln'), g = document.createRange();"
               "document.activeElement.blur(); g.setStart(rows[a].firstChild, 0); g.setEnd(rows[b].firstChild, rows[b].firstChild.length);"
               "const s = getSelection(); s.removeAllRanges(); s.addRange(g); document.getElementById('input').value = '';"
               "document.getElementById('docBring').click(); return document.getElementById('input').value; }")
        r["doc_lines"] = js(f"({sel})(1, 2)")
        r["doc_long"] = js(f"({sel})(3, 3)")
        js("getSelection().removeAllRanges()")
        js("document.getElementById('input').value = ''")
        r["sent"] = js("window.__sent")
        r["messages_unchanged"] = js("document.querySelectorAll('.chat.on .msg').length") == msgs
        r["pass"] = bool(
            r["all_ok"] and r["picked_ok"] and r["focused"] and r["button_all"] == "全部帶入" and r["button_picked"] == "帶入對話（1）"
            and r["doc_plain"] == "@自測 帶入 檔案.md" and r["doc_lines"] == "@自測 帶入 檔案.md 第 2～3 行：\n> 第二行\n> 第三行"
            and r["doc_long"] == "@自測 帶入 檔案.md 第 4 行" and r["sent"] is None and r["messages_unchanged"])
    finally:
        mod.write_bytes(orig)
        new.unlink(missing_ok=True)
        js("send = window.__send; document.getElementById('input').value = ''")
        js("window.__confirm = true; document.getElementById('docClose').click(); window.__confirm = false")
        js("refreshGitNag(current)")
    r["restored"] = subprocess.run(["git", "status", "--porcelain"], cwd=proj, capture_output=True, text=True).stdout.strip() == ""
    return r


def _project_switch(api, w) -> dict:
    """專案清單：搜尋不到時的說明、清除搜尋、釘選並存檔、設定對話框；結束時還原釘選。"""
    js, before, r = w.evaluate_js, list(api._store.settings.get("pinned_projects") or []), {}
    search = "(()=>{const s=document.getElementById('projSearch'); s.value=%s; s.oninput(); return document.querySelectorAll('.proj').length})()"
    try:
        total = js("S.projects.length")
        r["no_match"] = js(search % "'＿找不到＿'") == 0 and js("!!document.querySelector('.proj-none')")
        r["cleared"] = js(search % "''") == total
        r["last_project"] = api._store.settings.get("last_project") == js("current")
        api._store.update_settings({"pinned_projects": []})
        js("S.settings.pinned_projects=[]; renderProjects(); document.querySelector('.proj.on .pin').click()")
        r["pinned"] = bool(_wait(w, "document.querySelector('.proj').classList.contains('pinned')", 10))
        r["pin_saved"] = api._store.settings["pinned_projects"] == [js("current")]
        js("document.getElementById('btnSettings').click()")
        r["settings"] = js("document.getElementById('setDlg').open && !!document.querySelector('#setDlg #role')")
        js("document.getElementById('setClose').click()")
        r["pass"] = all(r.values())
    finally:
        api._store.update_settings({"pinned_projects": before})
        js(f"S.settings.pinned_projects={json.dumps(before)}; renderProjects()")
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


def _packs(api, w) -> dict:
    """我的 Skill（設計 13.4）：建立 → 選單與工具列標示 → 改角色條件 → 匯出 → 拒絕不合格的 zip → 覆蓋 → 刪除。
    會在 ADF_DESKTOP_HOME 建立再刪除 selftest-kit。"""
    import zipfile
    from . import packs
    js, r = w.evaluate_js, {}
    tmp = Path(tempfile.mkdtemp())
    good, bad = tmp / "selftest-kit.zip", tmp / "bad.zip"
    dialog, source = api._pack_dialog, [good]
    api._pack_dialog = lambda kind, name="": str(source[0])
    card = "document.querySelector('.pack[data-id=selftest-kit]')"
    msg = lambda t: _wait(w, f"!document.getElementById('pkMsg').hidden && document.getElementById('pkMsg').textContent.includes({json.dumps(t)})", 15)  # noqa: E731
    try:
        js("document.getElementById('btnPacks').click()")
        r["open"] = _wait(w, "document.getElementById('packDlg').open", 10)
        js("document.getElementById('pkNew').click()")
        for k, v in (("pkId", "selftest-kit"), ("pkDesc", "自測"), ("pkSkill", "say-hi"), ("pkWhen", "打招呼時"), ("pkSteps", "1. 說你好")):
            js(f"document.getElementById('{k}').value={json.dumps(v)}")
        js("document.getElementById('pkCreate').click()")
        r["created"] = msg("已加入並啟用")
        r["card"] = _wait(w, f"({card}||{{}}).innerText", 15)  # 訊息先出現，卡片之後才重畫
        _wait(w, "personalOf[current].length", 20)  # 卡片之後才重新載入 Skill 清單
        r["menu_first"] = js("roleSkills(current)[0].name")
        for width in (1360, 1040):
            w.resize(width, 860)
            time.sleep(0.8)
            r[f"overflow_{width}"] = js("(()=>{const d=document.querySelector('#packDlg .dlg');return Math.max(d.scrollWidth-d.clientWidth, document.documentElement.scrollWidth-innerWidth)})()")
        w.resize(1360, 860)
        shot = os.environ.get("ADF_DESKTOP_SHOT_PACKS")
        if shot:
            r["shot"] = _screenshot(w, shot)
        other = "sa" if api._store.settings.get("role") != "sa" else "pm"
        js(f"[...{card}.querySelectorAll('.pick label')].find(l => l.textContent === S.roles[{json.dumps(other)}]).querySelector('input').click()")
        r["role_off"] = _wait(w, f"{card}?.querySelector('.st').textContent === '目前的角色不使用' && !personalOf[current].length", 10)
        js(f"[...{card}.querySelectorAll('.btnrow button')].find(b => b.textContent === '匯出 zip').click()")
        r["exported"] = msg("已匯出") and zipfile.ZipFile(good).namelist()
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr(".claude-plugin/plugin.json", '{"name": "x-kit"}')
            z.writestr("hooks/hooks.json", "{}")
        source[0] = bad
        js("document.getElementById('pkZip').click()")
        r["rejected"] = msg("不接受 hooks")
        source[0] = good
        js("window.__confirm = true; document.getElementById('pkZip').click()")
        r["replaced"] = msg("已更新")
        r["kept_roles"] = packs.config_of(api._store.settings, "selftest-kit")["roles"] == [other]
        js(f"[...{card}.querySelectorAll('.pick label')].find(l => l.textContent === S.roles[{json.dumps(other)}]).querySelector('input').click()")
        _wait(w, "personalOf[current].length", 10)
        js("document.getElementById('packDlg').close(); send('/selftest-kit:say-hi')")
        r["chip"] = _wait(w, "[...document.querySelectorAll('.chat.on .tool')].some(t => t.textContent === '🧩 selftest-kit:say-hi')", 20)
        js("document.getElementById('btnStop').click(); document.getElementById('btnPacks').click()")
        _wait(w, f"!!{card}", 10)
        js(f"{card}.querySelector('.danger').click()")
        r["deleted"] = bool(msg("已刪除") and not packs.installed().count("selftest-kit")
                            and _wait(w, "!personalOf[current].length", 20))  # 訊息先出現，Skill 清單之後才重新載入
    finally:
        js("window.__confirm = false; document.getElementById('packDlg').close()")
        # 模擬 AI 可能在按過「停止」後才出現提問卡片：持續按停止，直到這回合結束
        _wait(w, "(()=>{const b=chatOf(current).busy; if (b) document.getElementById('btnStop').click(); return !b})()", 30)
        api._pack_dialog = dialog
        if "selftest-kit" in packs.installed():
            api.pack_delete("selftest-kit")
        shutil.rmtree(tmp, ignore_errors=True)
    r["pass"] = bool(all(r.get(k) for k in ("open", "created", "role_off", "exported", "rejected", "replaced", "kept_roles", "chip", "deleted"))
                     and r["menu_first"] == "selftest-kit:say-hi" and r["overflow_1360"] <= 0 and r["overflow_1040"] <= 0)
    return r


def _quick(api, w) -> dict:
    """快捷按鈕、常用文字、跨專案總覽（設計 13.5）與遠端更新（13.6，本機的假網站）。結束時還原設定。"""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from . import gitlab, quick
    js, r = w.evaluate_js, {}
    old = {k: json.loads(json.dumps(api._store.settings[k])) for k in ("quick", "quick_url", "quick_builtin", "role")}
    ids = {x["id"] for x in quick.own_snippets()}
    names = "[...document.querySelectorAll('#quick [data-quick]')].map(b => b.dataset.quick)"
    has = lambda k, t=15: _wait(w, f"{names}.includes({json.dumps(k)})", t)  # noqa: E731
    role = lambda v: js(f"(()=>{{const s=document.getElementById('role'); s.value='{v}'; s.onchange()}})()")  # noqa: E731
    click = lambda i: js(f"document.getElementById('{i}').click()")  # noqa: E731
    msg = lambda i, t: _wait(w, f"!document.getElementById('{i}').hidden && document.getElementById('{i}').textContent.includes({json.dumps(t)})", 15)  # noqa: E731
    over = {}

    def widths(dlg):
        for width in (1360, 1040):
            w.resize(width, 860)
            time.sleep(0.6)
            over[f"{dlg}_{width}"] = js(f"(()=>{{const d=document.querySelector('#{dlg} .dlg');return Math.max(d.scrollWidth-d.clientWidth, document.documentElement.scrollWidth-innerWidth)}})()")
        w.resize(1360, 860)

    body = json.dumps({"format": 1, "version": "selftest-1", "disabled": ["quick:next"], "quick": [
        {"id": "team", "label": "團隊按鈕", "desc": "自測用", "text": "團隊文字", "send": True}]}).encode()

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    site, loopback = HTTPServer(("127.0.0.1", 0), Site), gitlab.ALLOW_HTTP_LOOPBACK
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        for v, want in (("dev", "tour"), ("sa", "sa-rules"), ("pm", "pm-weekly")):
            role(v)
            r[f"role_{v}"] = has(want)
        js("document.getElementById('input').value=''")
        js("document.querySelector('[data-quick=pm-standard]').click()")
        r["slot"] = _wait(w, "(()=>{const i=document.getElementById('input');return i.value.slice(i.selectionStart,i.selectionEnd)==='＿＿＿＿' && !document.getElementById('quickHint').hidden})()", 10)
        # 調整：隱藏、自訂
        click("btnQuickSet")
        _wait(w, "document.getElementById('quickDlg').open && document.querySelectorAll('.qk').length", 10)
        widths("quickDlg")
        js("document.querySelector('.qk[data-key=pm-risk] input').click()")
        r["hidden"] = _wait(w, f"!{names}.includes('pm-risk')", 10)
        click("qkNew")
        js("document.getElementById('qkLabel').value='自測按鈕'; document.getElementById('qkText').value='看 {module}（{專案}）'; document.getElementById('qkMod').checked=true; document.getElementById('qkForm').requestSubmit()")
        r["custom"] = msg("qkMsg", "已儲存") and _wait(w, "QK.buttons.some(b => b.label === '自測按鈕')", 10)
        # 遠端：取得、標示、只放進輸入框
        gitlab.ALLOW_HTTP_LOOPBACK = True
        js(f"document.getElementById('qkSrc').open=true; document.getElementById('qkUrl').value='http://127.0.0.1:{site.server_port}/q.json'; document.getElementById('qkUrlSave').click()")
        r["remote"] = msg("qkMsg", "已更新到 selftest-1") and has("team") and js(f"!{names}.includes('next')")
        r["news"] = js("document.getElementById('quickNews').innerText")
        js("document.getElementById('quickDlg').close(); document.getElementById('input').value=''; document.querySelector('[data-quick=team]').click()")
        r["remote_input"] = _wait(w, "document.getElementById('input').value==='團隊文字' && document.getElementById('quickHint').textContent.startsWith('🌐') && !chatOf(current).busy", 10)
        r["remote_state"] = js("[document.getElementById('input').value, document.getElementById('quickHint').textContent, !!chatOf(current).busy, chatOf(current).log.slice(-2).map(x => x.text.slice(0, 60)).join('|')]")
        js("document.getElementById('input').value=''; [...document.querySelectorAll('#quick button')].find(b => b.textContent === '自測按鈕').click()")
        r["module"] = _wait(w, "document.getElementById('qmDlg').open", 10)
        js("document.querySelector('#qmDlg button[value=ok]').click()")
        r["module_text"] = _wait(w, "document.getElementById('input').value.startsWith('看 ' + moduleIds()[0])", 10)
        # 常用文字：快捷鍵、新增、插入
        js("document.getElementById('input').value=''; document.dispatchEvent(new KeyboardEvent('keydown', {key: ';', ctrlKey: true, bubbles: true}))")
        r["shortcut"] = _wait(w, "document.getElementById('snipDlg').open && document.querySelectorAll('.snip').length", 10)
        widths("snipDlg")
        click("snNew")
        js("document.getElementById('snTitle').value='自測文字'; document.getElementById('snText').value='您好 ＿＿ {今天}'; document.getElementById('snForm').requestSubmit()")
        r["snippet"] = msg("snMsg", "已儲存")
        js("const q=document.getElementById('snQ'); q.value='自測文字'; q.oninput(); document.querySelector('.snip .primary').click()")
        r["inserted"] = _wait(w, "/^您好 ＿＿ \\d{4}-\\d\\d-\\d\\d$/.test(document.getElementById('input').value) && !document.getElementById('snipDlg').open", 10)
        # 跨專案總覽
        js("document.getElementById('input').value=''; document.querySelector('[data-quick=pm-portfolio]').click()")
        r["portfolio"] = _wait(w, "document.getElementById('pfDlg').open && document.querySelectorAll('.pf-p').length && document.getElementById('pfProg').hidden", 120)
        r["portfolio_text"] = js("document.getElementById('pfBody').innerText.slice(0, 600)")
        widths("pfDlg")
        shot = os.environ.get("ADF_DESKTOP_SHOT_QUICK")
        if shot:
            r["shot"] = _screenshot(w, shot)
    finally:
        js("['quickDlg','snipDlg','pfDlg','qmDlg'].forEach(i => document.getElementById(i).close()); document.getElementById('input').value=''; quickHint(''); document.getElementById('quickNews').hidden=true")
        site.shutdown()
        gitlab.ALLOW_HTTP_LOOPBACK = loopback
        for x in quick.own_snippets():
            if x["id"] not in ids:
                quick.remove_snippet(x["id"])
        api._store.update_settings(old)
        api._remote.load()
        role(old["role"])
        time.sleep(1)
    r["overflow"] = over
    r["pass"] = bool(all(r.get(k) for k in ("role_dev", "role_sa", "role_pm", "slot", "hidden", "custom", "remote", "remote_input", "module",
                                            "module_text", "shortcut", "snippet", "inserted", "portfolio")) and max(over.values()) <= 0)
    return r


def _role_skills(api, w) -> dict:
    """角色 → Skill 對照（設計 13.3）：PM 的 Skill 選單只列可用的、直接輸入 /adf-develop 送出前說明轉交對象並保留文字；
    工程師的選單不受限；ACP 顯示「僅為提示」。結束時還原角色。"""
    js = w.evaluate_js
    before = api._store.settings.get("role")
    set_role = lambda v: (js(f"document.getElementById('role').value={json.dumps(v)}; document.getElementById('role').onchange()"),  # noqa: E731
                          _wait(w, f"S.settings.role === {json.dumps(v)}", 10))
    r: dict = {}
    try:
        r["total"] = _wait(w, "(skillsOf[current] || []).length", 20)
        set_role("pm")
        r["pm_menu"] = js("roleSkills(current).map(s => s.name).join()")
        js("document.getElementById('input').value=''; send('/adf-develop 自測')")
        r["pm_blocked"] = _wait(w, "[...document.querySelectorAll('.chat.on .notice')].some(n => n.textContent.includes('這一步（adf-develop）由SA 或工程師負責'))"
                                   " && document.getElementById('input').value === '/adf-develop 自測' && !chatOf(current).busy && 'ok'", 10)
        js("document.getElementById('input').value=''")
        r["acp_hint"] = js("(()=>{const o=S.agents.find(a => a.id === document.getElementById('agent').value), k=o.kind;"
                           " o.kind='acp'; refreshRoleHint(); const t=document.getElementById('roleHint').textContent; o.kind=k; refreshRoleHint(); return t})()")
        set_role("dev")
        r["dev_total"] = js("roleSkills(current).length")
        r["dev_hint_hidden"] = js("document.getElementById('roleHint').hidden")
    finally:
        set_role(before)
    r["pass"] = bool(r["total"] and (r["pm_menu"] or "").startswith("adf-acceptance-checklist,adf-ask,") and "adf-develop" not in r["pm_menu"]
                     and r["pm_blocked"] and "僅為提示" in r["acp_hint"] and r["dev_total"] == r["total"] and r["dev_hint_hidden"])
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
    w.evaluate_js("document.getElementById('toolbar').hidden && document.getElementById('btnMore').click()")  # 展開 AI 與對話設定才量得到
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
    out["pass"] = not any(v["overflow"] for v in out.values())
    w.evaluate_js("document.getElementById('btnMore').click()")
    w.resize(1360, 860)
    return out
