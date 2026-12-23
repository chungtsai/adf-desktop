// 快捷按鈕、常用文字、跨專案總覽與快捷內容來源（設計 13.5、13.6）。在 app.js 之後載入，最後才呼叫 init()。
const QK = {buttons: [], snippets: [], vars: {}, remote: {}, portfolio: false, seq: 0};
const SLOT = /＿+/;
const SRC_ICON = {remote: '🌐', pack: '🧩'};
const srcText = x => x.source === 'remote' ? `團隊提供，版本 ${QK.remote.version || '？'}` : x.source === 'pack' ? `補充包 ${x.pack}` : x.source === 'own' ? '自己新增' : 'App 內建';

async function loadQuick() {
  const seq = ++QK.seq; let r;
  try { r = await api().quick_state(current); } catch (e) { return; }
  if (seq !== QK.seq) return;  // 切換專案或角色後才回來的舊結果
  Object.assign(QK, r); renderQuick();
  if ($('quickDlg').open) qkPaint();
  if ($('snipDlg').open) snipPaint();
}
function renderQuick() {
  const box = $('quick'); box.textContent = '';
  for (const q of QK.buttons.filter(x => !x.hidden)) {
    const b = tkBtn((SRC_ICON[q.source] ? SRC_ICON[q.source] + ' ' : '') + q.label, () => quickRun(q)); b.dataset.quick = q.key;
    b.title = [q.desc, q.source === 'builtin' ? '' : `（${srcText(q)}）`].join(''); box.append(b);
  }
  const set = tkBtn('⚙', openQuickDlg, 'qk-set'); set.id = 'btnQuickSet'; set.title = '調整快捷按鈕：隱藏、排序、新增自己的按鈕'; set.setAttribute('aria-label', '調整快捷按鈕'); box.append(set);
}
function quickHint(text) { $('quickHint').textContent = text || ''; $('quickHint').hidden = !text; }

// ---- 變數與空格 ----
const projName = () => S.projects.find(p => p.path === current)?.name || '';
const moduleIds = () => S.projects.find(p => p.path === current)?.modules || [];
function pickModule() {  // → Module ID；取消回 null。沒有 Module 時回 '＿＿' 讓使用者自己填
  const ids = moduleIds(); if (!ids.length) return Promise.resolve('＿＿');
  const names = Object.fromEntries((statusCache[current]?.report?.modules || []).map(m => [m.id, m.name]));
  const sel = $('qmSel'); sel.innerHTML = ''; ids.forEach(id => sel.add(new Option(names[id] && names[id] !== id ? `${id}（${names[id]}）` : id, id)));
  $('qmDlg').returnValue = ''; $('qmDlg').showModal(); sel.focus();
  return new Promise(r => { $('qmDlg').onclose = () => r($('qmDlg').returnValue === 'ok' ? sel.value : null); });
}
async function fillVars(text, needModule) {  // 代入變數；選 Module 時取消回 null
  let mod = '';
  if (needModule || text.includes('{module}')) {
    mod = await pickModule(); if (mod === null) return null;
    if (!text.includes('{module}')) text = `Module「{module}」：${text}`;
  }
  const v = {'專案': projName(), 'module': mod, '今天': QK.vars['今天'], '我的名字': QK.vars['我的名字'], '總覽檔': QK.vars['總覽檔']};
  return text.replace(/\{(專案|module|今天|我的名字|總覽檔)\}/g, (m, k) => v[k] || '＿＿');  // 一次換完，代入的內容不會再被當成變數
}
function putText(ta, text) {  // 插在游標處並選取第一個空格，直接打字就會取代
  const s = ta.selectionStart ?? ta.value.length, e = ta.selectionEnd ?? s, before = ta.value.slice(0, s);
  const gap = before && !/\s$/.test(before) ? '\n' : '', at = s + gap.length, m = text.match(SLOT);
  ta.value = before + gap + text + ta.value.slice(e); ta.focus();
  if (m) ta.setSelectionRange(at + m.index, at + m.index + m[0].length); else ta.setSelectionRange(at + text.length, at + text.length);
}

// ---- 按鈕 ----
async function quickRun(q) {
  if (q.action) return QUICK_ACTIONS[q.action]();
  if (!current) return;
  const path = current;
  if (q.needs === 'portfolio' && !QK.portfolio) { openPortfolio('還沒有彙總資料。彙總完成後再按一次「' + q.label + '」。'); return; }
  const text = await fillVars(q.text, q.needs === 'module'); if (text === null || path !== current) return;
  if (q.send && !SLOT.test(text) && !chats[current]?.busy && !updating[current]) { quickHint(''); send(text); return; }
  $('input').value = ''; skillMenuClose(); putText($('input'), text); quickHint(`${SRC_ICON[q.source] || '💡'} 這個按鈕用來：${q.desc || q.label}`);
}
async function quickTicketTab() {  // 開議題單分頁並等連線資訊；讀不到時分頁上會說明原因
  if (!current) { alert('請先選擇專案'); return false; }
  showTab('tickets'); const path = current;
  for (let i = 0; i < 100 && path === current && TK.path === path && !TK.ctx && !document.querySelector('#tab-tickets .gl-err'); i++) await new Promise(r => setTimeout(r, 200));
  return path === current && TK.path === path && !!TK.ctx;
}
const QUICK_ACTIONS = {
  portfolio: () => openPortfolio(),
  ticket_new: async () => { if (await quickTicketTab()) openTicketForm(); },
  ticket_proxy: async () => { if (await quickTicketTab()) { openTicketForm(); $('tkProxy').checked = true; $('tkProxy').onchange(); } },
  ticket_reply: async () => { if (await quickTicketTab()) quickHint('💡 在右側點開要回覆的議題單，按「給外部的回覆…」'); },
};
$('input').addEventListener('input', () => { if (!$('input').value) quickHint(''); });
$('form').addEventListener('submit', () => quickHint(''));

// ---------- 調整快捷按鈕 ----------
function qkMsg(text, bad) { const m = $('qkMsg'); m.hidden = !text; m.className = 'result' + (bad ? ' bad' : ' ok'); m.textContent = text || ''; }
async function openQuickDlg() {
  qkMsg(''); $('qkForm').hidden = true; await loadQuick(); qkPaint(); if (!$('quickDlg').open) $('quickDlg').showModal();
}
async function qkCall(p, done) { const r = await p; if (r.cancelled) return r; qkMsg(r.error || done || '', !!r.error); await loadQuick(); return r; }
function qkPaint() {
  $('qkRole').textContent = `目前角色：${S.roles[S.settings.role]}`;
  const box = $('qkList'); box.textContent = ''; const list = QK.buttons;
  const save = items => qkCall(api().quick_layout(items.filter(x => x.hidden).map(x => x.key), items.map(x => x.key)));
  list.forEach((q, i) => {
    const d = tkEl('div', 'qk'); d.dataset.key = q.key;
    const show = document.createElement('input'); show.type = 'checkbox'; show.checked = !q.hidden; show.title = '顯示這個按鈕'; show.setAttribute('aria-label', `顯示「${q.label}」`);
    show.onchange = () => save(list.map(x => x === q ? {...x, hidden: !show.checked} : x));
    const move = (n, t) => { const b = tkBtn(t, () => { const a = [...list]; a.splice(i, 1); a.splice(i + n, 0, q); save(a); }); b.title = n < 0 ? '往前移' : '往後移'; b.setAttribute('aria-label', `「${q.label}」${b.title}`); b.disabled = i + n < 0 || i + n >= list.length; return b; };
    const t = tkEl('div', 'qk-t'); t.append(tkEl('b', '', `${SRC_ICON[q.source] ? SRC_ICON[q.source] + ' ' : ''}${q.label}`), tkEl('span', 'mute small', `${q.desc || ''}（${srcText(q)}）`));
    d.append(show, t);
    if (q.source === 'own') d.append(tkBtn('編輯', () => qkEdit(q)), tkBtn('刪除', () => { if (confirm(`刪除按鈕「${q.label}」？`)) qkCall(api().quick_custom_delete(q.id), '已刪除'); }, 'danger'));
    d.append(move(-1, '↑'), move(1, '↓')); box.append(d);
  });
  qkSource();
}
function qkEdit(q) {
  qkMsg(''); $('qkForm').hidden = false; $('qkForm').dataset.id = q?.id || '';
  $('qkLabel').value = q?.label || ''; $('qkDesc').value = q?.desc || ''; $('qkText').value = q?.text || ''; $('qkSend').checked = !!q?.send; $('qkMod').checked = q?.needs === 'module'; $('qkLabel').focus();
}
$('qkNew').onclick = () => qkEdit(null);
$('qkCancel').onclick = () => { $('qkForm').hidden = true; };
$('qkForm').onsubmit = async ev => {
  ev.preventDefault();
  const r = await qkCall(api().quick_custom_save({id: $('qkForm').dataset.id, label: $('qkLabel').value, desc: $('qkDesc').value, text: $('qkText').value, send: $('qkSend').checked, needs: $('qkMod').checked ? 'module' : ''}), '已儲存');
  if (r.ok) $('qkForm').hidden = true;
};
$('qkReset').onclick = () => { if (confirm('恢復角色預設？\n所有角色的隱藏、排序與自己新增的按鈕都會清掉（常用文字不受影響）。')) qkCall(api().quick_reset(), '已恢復角色預設'); };
$('qkClose').onclick = () => $('quickDlg').close();

// ---- 快捷內容來源（設計 13.6）----
function qkSource() {
  const r = QK.remote, env = r.source === 'env';
  if (document.activeElement !== $('qkUrl')) $('qkUrl').value = r.url || '';
  $('qkUrl').readOnly = env; $('qkUrlSave').hidden = env; $('qkEnv').hidden = !env;
  $('qkState').textContent = [r.text, r.version && `版本 ${r.version}`, r.fetched_at && `更新於 ${fmtTime(r.fetched_at)}`, r.checked_at && `最後檢查 ${fmtTime(r.checked_at)}`].filter(Boolean).join('・');
  $('qkState').className = 'small ' + (['cached', 'error'].includes(r.state) ? 'bad' : 'mute');
  $('qkIgnored').hidden = !r.ignored?.length; $('qkIgnored').textContent = r.ignored?.length ? `內容中有不認得的項目，已忽略：${r.ignored.join('、')}` : '';
  $('qkRefresh').disabled = !r.url || r.paused; $('qkPause').hidden = !r.url; $('qkPause').textContent = r.paused ? '改回使用網址的內容' : '暫時改用內建';
}
function quickFormsChanged() {  // 議題單表單可能改了：重讀議題單分頁。正在填單或處理單時等對話框關掉
  if (document.querySelector('dialog[open]:not(#quickDlg)')) { setTimeout(quickFormsChanged, 2000); return; }
  if (lastPanelTab === 'tickets' && current) loadTickets(); else TK.path = null;  // 下次開分頁時重讀
}
async function quickRefresh(manual) {  // 啟動時與每 6 小時在背景檢查；manual：按「立即更新」
  let r; try { r = await api().quick_remote_refresh(); } catch (e) { r = {error: String(e)}; }
  if (r.updated) { quickNews(r); quickFormsChanged(); }
  if (r.updated || manual) await loadQuick(); else if (r.status) { QK.remote = r.status; if ($('quickDlg').open) qkSource(); }
  if (manual) qkMsg(r.error ? `沒有更新：${r.error}` : r.updated ? `已更新到 ${r.version}` : '已經是最新', !!r.error);
}
function quickNews(r) {  // 「快捷內容已更新到 …：新增 2、修改 1、停用 1」，可展開看清單
  const box = $('quickNews'); box.textContent = ''; const names = {added: '新增', changed: '修改', removed: '停用'};
  const parts = Object.entries(names).filter(([k]) => r.diff[k].length), d = document.createElement('details'), s = document.createElement('summary');
  s.textContent = `🌐 快捷內容已更新到 ${r.version}` + (parts.length ? '：' + parts.map(([k, n]) => `${n} ${r.diff[k].length}`).join('、') : ''); d.append(s);
  for (const [k, n] of parts) { const ul = document.createElement('ul'); r.diff[k].forEach(t => ul.append(tkEl('li', '', `${n}　${t}`))); d.append(ul); }
  box.append(d, tkBtn('知道了', () => { box.hidden = true; }, 'link')); box.hidden = false;
}
$('qkUrlSave').onclick = async () => {
  const r = await qkCall(api().quick_remote_set($('qkUrl').value, null), $('qkUrl').value.trim() ? '已儲存，正在取得內容…' : '已清除網址，使用 App 內建內容');
  if (r.ok) quickFormsChanged();
  if (r.ok && r.status.url && !r.status.paused) await quickRefresh(true);
};
$('qkRefresh').onclick = async () => { $('qkRefresh').disabled = true; qkMsg('正在取得…'); await quickRefresh(true); };
$('qkPause').onclick = async () => { const on = !QK.remote.paused; await qkCall(api().quick_remote_set(null, on), on ? '已暫時改用 App 內建內容' : '已改回使用網址的內容'); quickFormsChanged(); if (!on) await quickRefresh(true); };
$('qkCheck').onclick = async () => {
  const r = await api().quick_check_file(); if (r.cancelled) return;
  qkMsg(r.error ? `不合格：${r.error}` : `格式正確：版本 ${r.version}，${r.summary}` + (r.ignored.length ? `。不認得而會忽略：${r.ignored.join('、')}` : '') + (r.unknown_disabled.length ? `。disabled 中沒有這些內建項目：${r.unknown_disabled.join('、')}` : ''), !!r.error);
};

// ---------- 常用文字 ----------
let snipTarget = null, snipShown = [];
const snipSel = new Set();  // 勾選要匯出的
function snipMsg(text, bad) { const m = $('snMsg'); m.hidden = !text; m.className = 'result' + (bad ? ' bad' : ' ok'); m.textContent = text || ''; }
async function openSnippets(target) {
  if ($('snipDlg').open) return;
  snipTarget = target; snipSel.clear(); snipMsg(''); $('snForm').hidden = true; $('snQ').value = '';
  $('snipDlg').showModal(); $('snQ').focus(); snipPaint(); await loadQuick();
}
function snipPaint() {
  const q = $('snQ').value.trim().toLowerCase(), box = $('snList'); box.textContent = '';
  snipShown = QK.snippets.filter(x => !q || (x.title + '\n' + x.text).toLowerCase().includes(q));
  if (!snipShown.length) box.append(tkEl('p', 'mute', q ? '沒有符合的常用文字。' : '還沒有常用文字，按「新增」寫一個。'));
  for (const x of snipShown) {
    const own = x.source === 'own', d = tkEl('div', 'snip'); d.dataset.key = x.key;
    const top = tkEl('div', 'snip-h');
    if (own) { const c = document.createElement('input'); c.type = 'checkbox'; c.checked = snipSel.has(x.id); c.title = '勾選後可以匯出'; c.setAttribute('aria-label', `勾選「${x.title}」`); c.onchange = () => { c.checked ? snipSel.add(x.id) : snipSel.delete(x.id); snipBtns(); }; top.append(c); }
    top.append(tkEl('b', '', `${x.pinned ? '📌 ' : ''}${SRC_ICON[x.source] ? SRC_ICON[x.source] + ' ' : ''}${x.title}`), tkEl('span', 'mute small', own ? '' : srcText(x)));
    const acts = tkEl('div', 'snip-a'); acts.append(tkBtn('插入', () => snipInsert(x), 'primary'));
    if (own) acts.append(tkBtn(x.pinned ? '取消釘選' : '釘選', () => snipCall(api().snippet_save({id: x.id, pinned: !x.pinned}))), tkBtn('編輯', () => snipEdit(x)),
      tkBtn('刪除', () => { if (confirm(`刪除常用文字「${x.title}」？`)) { snipSel.delete(x.id); snipCall(api().snippet_delete(x.id), '已刪除'); } }, 'danger'));
    else acts.append(tkBtn('另存成自己的', () => snipEdit({...x, id: '', roles: []})));
    top.append(acts); d.append(top, tkEl('div', 'snip-x', x.text)); box.append(d);
  }
  snipBtns();
}
function snipBtns() { $('snExport').disabled = !snipSel.size; $('snExport').textContent = snipSel.size ? `匯出 ${snipSel.size} 筆` : '匯出勾選的'; }
async function snipCall(p, done) { const r = await p; if (r.cancelled) return r; snipMsg(r.error || done || '', !!r.error); await loadQuick(); return r; }
async function snipInsert(x) {
  const path = current, text = await fillVars(x.text); if (text === null || path !== current) return;
  $('snipDlg').close(); if (snipTarget === $('input')) skillMenuClose(); putText(snipTarget, text);
}
function snipEdit(x) {
  snipMsg(''); $('snForm').hidden = false; $('snForm').dataset.id = x?.id || ''; $('snTitle').value = x?.title || ''; $('snText').value = x?.text || '';
  $('snRole').checked = !!x?.roles?.length; $('snRoleBox').lastChild.textContent = ` 只在角色是「${(x?.roles?.length ? x.roles : [S.settings.role]).map(k => S.roles[k]).join('、')}」時顯示`;
  $('snForm').dataset.roles = JSON.stringify(x?.roles?.length ? x.roles : [S.settings.role]); $('snTitle').focus();
}
$('snNew').onclick = () => snipEdit(null);
$('snCancel').onclick = () => { $('snForm').hidden = true; };
$('snForm').onsubmit = async ev => {
  ev.preventDefault();
  const r = await snipCall(api().snippet_save({id: $('snForm').dataset.id, title: $('snTitle').value, text: $('snText').value, roles: $('snRole').checked ? JSON.parse($('snForm').dataset.roles) : []}), '已儲存');
  if (r.ok) $('snForm').hidden = true;
};
$('snQ').oninput = snipPaint;
$('snQ').onkeydown = ev => { if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); if (snipShown.length) snipInsert(snipShown[0]); } };
$('snExport').onclick = async () => { const r = await api().snippets_export([...snipSel]); if (!r.cancelled) snipMsg(r.error || `已匯出 ${r.count} 筆：${r.file}`, !!r.error); };
$('snImport').onclick = async () => {
  let r = await api().snippets_import(); if (r.cancelled) return;
  if (r.conflicts) r = await api().snippets_import_confirm(confirm(`有 ${r.conflicts.length} 筆和你現有的不同：\n${r.conflicts.slice(0, 10).map(x => `・${x.title}`).join('\n')}${r.conflicts.length > 10 ? '\n…' : ''}\n\n按「確定」用匯入的覆蓋，按「取消」略過這幾筆（其他的照樣匯入）。`));
  snipMsg(r.error || `已匯入：新增 ${r.added} 筆、覆蓋 ${r.updated} 筆、略過 ${r.skipped} 筆`, !!r.error); await loadQuick();
};
$('snClose').onclick = () => $('snipDlg').close();
$('snipBtn').onclick = () => openSnippets($('input'));
$('respSnip').onclick = () => openSnippets($('respNote'));
document.addEventListener('keydown', ev => {  // Ctrl／⌘＋;（中文輸入法下 key 可能是「；」）
  if (!(ev.metaKey || ev.ctrlKey) || ev.altKey || ev.shiftKey || !(ev.key === ';' || ev.key === '；' || ev.code === 'Semicolon')) return;
  const open = document.querySelector('dialog[open]'); if (open && open !== $('respDlg')) return;
  ev.preventDefault(); openSnippets(open ? $('respNote') : $('input'));
});

// ---------- 跨專案總覽 ----------
const PF = {timer: null, data: null, updates: null};
async function openPortfolio(note) {
  $('pfNote').hidden = !note; $('pfNote').textContent = note || ''; PF.updates = null;
  const st = await api().portfolio_state(); PF.data = st.data; pfPaint(); if (!$('pfDlg').open) $('pfDlg').showModal();
  if (st.running) pfWatch(); else if (!st.data && st.projects) pfStart(false);
}
async function pfStart(update) { PF.updates = null; pfBusy(true, '準備中…'); await api().portfolio_start(update); pfWatch(); }
function pfBusy(on, text) { $('pfRe').disabled = $('pfUpdate').disabled = on; $('pfStop').hidden = !on; $('pfProg').hidden = !on; if (text) $('pfProg').textContent = text; }
function pfWatch() {
  clearInterval(PF.timer); pfBusy(true, '彙總中…');
  PF.timer = setInterval(async () => {
    let r; try { r = await api().portfolio_poll(); } catch (e) { r = {done: true, error: String(e)}; }
    if (!r.done) { pfBusy(true, `${r.phase === 'update' ? '更新專案' : '取得遠端狀態並讀取進度'}：${r.n}／${r.total}`); return; }
    if (!PF.timer) return; clearInterval(PF.timer); PF.timer = null; pfBusy(false);
    $('pfNote').hidden = !(r.error || r.cancelled); $('pfNote').textContent = r.error ? `⚠ 彙總失敗：${r.error}` : r.cancelled ? '已停止，顯示的是先前的彙總。' : '';
    if (r.data) { PF.data = r.data; QK.portfolio = true; } PF.updates = r.updates || null; pfPaint();
    if (current && (r.updates || []).some(x => x.path === current && x.result === 'updated')) { loadStatus(true); loadGit(); }
  }, 400);
}
function pfPaint() {
  const d = PF.data, box = $('pfBody'); box.textContent = ''; $('pfAsk').disabled = $('pfWeekly').disabled = !d || !current;
  $('pfTime').textContent = d ? `彙總時間 ${fmtTime(d.generated_at)}` : '';
  if (PF.updates) {
    const names = {updated: '✅', latest: '✅', skipped: '⏭', failed: '⚠'}, ul = tkEl('ul', 'pf-up');
    for (const u of PF.updates) ul.append(tkEl('li', '', `${names[u.result]} ${u.name}：${u.result === 'skipped' ? '略過，' : ''}${u.text}`)); box.append(ul);
  }
  if (!d) { box.append(tkEl('p', 'mute', S.projects.length ? '還沒有彙總資料。' : '還沒有加入任何專案。')); return; }
  const t = d.totals, sum = tkEl('div', 'sum');
  for (const [n, v] of [['專案', t.projects], ['Module', t.modules], ['被阻擋', t.blocked], ['等待確認', t.human], ['議題單', t.tickets], ['逾期', t.late]]) { const x = tkEl('div'); x.append(tkEl('b', '', String(v)), tkEl('small', '', n)); sum.append(x); }
  box.append(sum); if (d.tickets_note) box.append(tkEl('p', 'mute small', d.tickets_note));
  const known = new Set(S.projects.map(p => p.path)), added = S.projects.filter(p => !d.projects.some(x => x.path === p.path));
  if (added.length) box.append(tkEl('p', 'bad small', `彙總後才加入、還沒有資料的專案：${added.map(p => p.name).join('、')}。請按「重新彙總」。`));
  for (const p of d.projects) {
    const c = tkEl('div', 'pf-p'), h = tkEl('div', 'pf-h'), g = p.git || {}, mods = p.modules || [];
    const name = known.has(p.path) ? tkBtn(p.name, () => { $('pfDlg').close(); selectProject(p.path); }, 'link') : tkEl('b', '', p.name); name.title = p.path;
    h.append(name, tkEl('span', 'mute small', p.adf ? `${mods.length} 個 Module${p.percent != null ? `・完成 ${p.percent}%` : ''}・ADF ${p.version || '？'}` : p.note || ''));
    if (p.tickets) h.append(tkEl('span', 'tag gray', `議題單 ${p.tickets.open}`)); if (p.tickets?.late) h.append(tkEl('span', 'tag BLOCKED', `逾期 ${p.tickets.late}`)); c.append(h);
    if (p.error) c.append(tkEl('div', 'bad small', `⚠ 讀不到進度：${p.error}`)); if (p.adf && p.note) c.append(tkEl('div', 'mute small', p.note));
    const fresh = !g.git ? '不是 Git 專案' : [g.error ? `⚠ ${g.error}` : '', g.fetch_error ? `⚠ 無法確認是否最新：${g.fetch_error}` : '', g.behind ? `本機落後 ${g.behind} 個提交，資料可能不是最新` : g.upstream && !g.fetch_error ? '本機沒有落後遠端' : g.error || g.fetch_error ? '' : '沒有對應的遠端分支',
      g.changes ? `${g.changes} 個未提交的變更` : '', g.last_sync ? `最後同步 ${fmtTime(g.last_sync)}` : '', g.last_commit ? `最後異動 ${fmtTime(g.last_commit.time)} ${g.last_commit.author || ''}` : ''].filter(Boolean).join('・');
    c.append(tkEl('div', 'small ' + (g.behind || g.fetch_error || g.error ? 'bad' : 'mute'), fresh));
    const hot = mods.filter(m => m.blockers.length || m.human.length || ['BLOCKED', 'FATAL', 'HUMAN_REQUIRED'].includes(m.verdict));
    if (hot.length) {
      const dt = document.createElement('details'), sm = document.createElement('summary'); sm.textContent = `需要注意的 Module：${hot.length} 個`; dt.append(sm);
      const ul = tkEl('ul', 'small'); for (const m of hot) {
        const why = [...m.blockers, ...m.blocked, ...m.human], li = tkEl('li', '', `${m.name || m.id}（${m.verdict_text || '？'}，${m.percent ?? '？'}%）${why.length ? '：' + why.slice(0, 4).join('；') + (why.length > 4 ? `…等 ${why.length} 項` : '') : ''}${m.who ? `　→ ${m.who}` : ''}`);
        li.title = why.join('\n'); ul.append(li);
      }
      dt.append(ul); c.append(dt);
    }
    box.append(c);
  }
}
$('pfRe').onclick = () => pfStart(false);
$('pfUpdate').onclick = () => { if (confirm('把所有專案更新到遠端的最新版本？\n\n只做不需要合併的更新；有未提交變更或和遠端分歧的專案會略過並列出原因。')) pfStart(true); };
$('pfStop').onclick = async () => { $('pfProg').textContent = '停止中（等目前的專案處理完）…'; await api().portfolio_cancel(); };
$('pfClose').onclick = () => $('pfDlg').close();
async function pfSend(text) { $('pfDlg').close(); await quickRun({text, send: true, label: '跨專案總覽', source: 'builtin', desc: '依彙總說明所有專案的狀況'}); }
$('pfAsk').onclick = () => pfSend('請讀取跨專案總覽的彙總檔 `{總覽檔}`，用白話說明所有專案的整體狀況：先用一句話總結，再用表格列出每個專案的進度、阻擋、等待確認與議題單，最後列出最需要我處理的 3 件事。只用彙總檔裡的資料，不要掃描其他專案；本機落後遠端的專案要註明資料可能不是最新。');
$('pfWeekly').onclick = () => { $('pfDlg').close(); const q = QK.buttons.find(x => x.key === 'pm-weekly'); if (q) quickRun(q); };

init();
