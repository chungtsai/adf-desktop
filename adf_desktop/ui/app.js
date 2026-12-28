const $ = id => document.getElementById(id);
const STATE_TEXT = {idle: '待命中', thinking: '思考中…', working: '查資料／執行工具中…', asking: '等待你的確認', error: '發生錯誤'};
const PROJECT_STATE = {installed: (v, ref) => 'ADF ' + (ref || 'v' + v), legacy: () => '舊版痕跡（需升級）', not_installed: () => '尚未安裝 ADF', partial: () => 'ADF 安裝未完成', missing: () => '找不到資料夾'};
const LEVEL_TEXT = {BLOCKED: '阻擋', ERROR: '錯誤', HUMAN: '待人確認', WARN: '提醒'};
const TOOL_TEXT = {Bash: '執行指令', Write: '建立／覆寫檔案', Edit: '修改檔案', MultiEdit: '修改檔案', edit: '修改檔案', delete: '刪除檔案', move: '搬移檔案'};
let S = null, current = null, chats = {}, statusCache = {};
const api = () => window.pywebview.api;

// ---------- 啟動 ----------
async function init() {
  await new Promise(r => window.pywebview?.api ? r() : window.addEventListener('pywebviewready', r));
  S = await api().init_state();
  showEnv();
  for (const [k, v] of Object.entries(S.roles)) $('role').add(new Option(v, k));
  fillApproval(); applyPanelWidth(S.settings.panel_width); $('tkSyncMode').value = S.settings.ticket_sync || 'preview';
  $('role').value = S.settings.role; $('userName').value = S.settings.user_name || '';
  markNeedName();
  fillAgents();
  const usable = S.agents.find(a => a.id === S.settings.agent && a.available) || S.agents.find(a => a.available);
  $('agent').value = usable.id; if (usable.id !== S.settings.agent) await saveSettings({agent: usable.id});
  fillModels(); fillStyles(); $('allowWrite').checked = !!S.settings.allow_write;
  renderProjects();
  const last = S.projects.find(p => p.path === S.settings.last_project && p.state !== 'missing') || S.projects[0];  // 回到上次使用的專案
  if (last) selectProject(last.path); else loadQuick();
  checkAllAgents(); checkVersions(); glStatus(); toolsCheck(); todoLoad(true);
  quickRefresh(); setInterval(quickRefresh, 6 * 3600 * 1000);  // 團隊的快捷內容（設計 13.6）
}

function fillAgents() {
  const sel = $('agent'), cur = sel.value;
  sel.innerHTML = '';
  for (const a of S.agents) {
    const o = new Option(a.label + (a.available ? '' : '（未安裝）'), a.id); o.disabled = !a.available; o.title = a.available ? '' : a.hint || '';
    sel.add(o);
  }
  if (cur && S.agents.some(a => a.id === cur)) sel.value = cur;
}

function showEnv() {
  $('env').innerText = `ADF Desktop ${S.app_version}\nNode.js：${S.env.node ? '已安裝' : '未安裝（進度功能需要）'}\nGit：${S.env.git ? '已安裝' : '未安裝'}\nClaude 計費：${S.env.billing}`;
}

// ---------- 缺少 Git／Node.js：提示與一鍵安裝 ----------
const TL = {items: [], busy: false, dismissed: false, location: ''};
const TOOLS_PAGES = [['Git 下載頁（git-scm.com）', 'https://git-scm.com/download/win'], ['Node.js 下載頁（nodejs.org）', 'https://nodejs.org/en/download']];
const mb = n => (n / 1048576).toFixed(1);

async function toolsCheck() {
  let st; try { st = await api().tools_status(); } catch (_) { return; }
  TL.items = st.items || []; TL.location = st.location || '';
  renderToolsBar();
}
function renderToolsBar() {
  const show = !TL.dismissed && TL.items.length > 0;
  $('toolsBar').hidden = !show;
  if (show) $('toolsBarText').textContent = `這台電腦缺少 ${TL.items.map(i => i.label).join('、')}，部分功能（從 GitLab 取得專案、讀取 ADF 進度）無法使用`;
}
function toolsLinks() {
  const box = $('tlLinks'); box.innerHTML = '';
  for (const [text, url] of TOOLS_PAGES) {
    const a = document.createElement('a'); a.href = '#'; a.textContent = text;
    a.onclick = ev => { ev.preventDefault(); api().open_external(url); };
    box.appendChild(a);
  }
}
function toolsSetBusy(b) {
  TL.busy = b; $('tlGo').disabled = b; $('tlClose').disabled = b; $('toolsInstall').disabled = b; $('toolsLater').disabled = b;
}
function openToolsDlg() {
  if (!TL.items.length) return;
  $('tlTitle').textContent = '安裝缺少的工具';
  $('tlMsg').textContent = '將從官方網站下載下列項目（會核對檔案雜湊值）：';
  const ul = $('tlList'); ul.innerHTML = '';
  for (const i of TL.items) { const li = document.createElement('li'); li.textContent = `${i.label} ${i.version}（下載約 ${i.size_mb} MB）`; ul.appendChild(li); }
  const slow = TL.items.some(i => i.name === 'git') ? 'Git 檔案較大，在較慢的電腦上可能需要 10–20 分鐘。' : '';
  $('tlNote').textContent = `安裝位置：${TL.location}（App 自己的工具資料夾）。不需要系統管理員權限，不會改動電腦上已經安裝的版本。${slow}`;
  $('tlProg').hidden = true; $('tlErr').hidden = true;
  $('tlGo').textContent = '開始安裝'; $('tlGo').hidden = false; $('tlClose').textContent = '取消';
  toolsSetBusy(false);
  if (!$('toolsDlg').open) $('toolsDlg').showModal();
}
async function toolsGo() {
  if (TL.busy) return;
  $('tlErr').hidden = true; $('tlProg').hidden = false; $('tlProg').textContent = '準備下載…';
  toolsSetBusy(true);
  try {
    const r = await api().tools_install(TL.items.map(i => i.name));
    if (r && r.error) toolsFail(r.error);
  } catch (err) { toolsFail(String(err && err.message || err)); }
}
function toolsFail(text) {
  toolsSetBusy(false);
  $('tlProg').hidden = true;
  $('tlErrText').textContent = text; toolsLinks(); $('tlErr').hidden = false;
  $('tlGo').textContent = '重試'; $('tlClose').textContent = '關閉';
}
function onToolsProgress(e) {
  if (!TL.busy) return;
  const label = (TL.items.find(i => i.name === e.name) || {}).label || e.name;
  let t;
  if (e.phase === 'download') t = e.total ? `下載中 ${label}：${mb(e.done)} MB／${mb(e.total)} MB` : `下載中 ${label}：${mb(e.done)} MB`;
  else t = e.total ? `解壓中 ${label}（${e.done}／${e.total}）` : `準備解壓中 ${label}…`;
  $('tlProg').hidden = false; $('tlProg').textContent = t;
}
async function onToolsEnd(e) {
  toolsSetBusy(false);
  const names = new Set(e.missing || []);
  TL.items = TL.items.filter(i => names.has(i.name));
  if (e.ok) {
    $('tlProg').hidden = false; $('tlProg').textContent = '已安裝，可以開始使用';
    $('tlErr').hidden = true; $('tlGo').hidden = true; $('tlClose').textContent = '完成';
    try {
      const st = await api().init_state();
      S.env = st.env; showEnv();
      S.agents = st.agents; fillAgents(); checkAllAgents();   // 裝好 Node 後 AI 清單的可用狀態也要更新
    } catch (_) { /* 下次啟動會重新讀取 */ }
    renderToolsBar();
  } else {
    toolsFail(e.error || '安裝失敗');
    renderToolsBar();
  }
}
$('toolsInstall').onclick = openToolsDlg;
$('toolsLater').onclick = () => { TL.dismissed = true; renderToolsBar(); };
$('tlGo').onclick = toolsGo;
$('tlClose').onclick = () => { if (!TL.busy) $('toolsDlg').close(); };
$('toolsDlg').addEventListener('cancel', ev => { if (TL.busy) ev.preventDefault(); });

async function saveSettings(changes) { S.settings = await api().save_settings(changes); }
function markNeedName() {  // 左下角顯示目前的名字與角色；還沒填名字時提醒
  const name = $('userName').value.trim(); $('userName').classList.toggle('need', !name); $('btnSettings').classList.toggle('need', !name);
  $('meName').textContent = name || '請填寫你的名字'; $('meRole').textContent = S.roles[S.settings.role] || '';
}
function fillModels() {
  const a = S.agents.find(x => x.id === $('agent').value) || {};
  $('moreAgent').textContent = a.label || 'AI';
  $('modelList').innerHTML = ''; (a.models || []).forEach(m => $('modelList').append(new Option(m, m)));
  $('model').value = (S.settings.models || {})[a.id] || '';
}

// ---------- 個人對話策略 ----------
const presetOf = id => S.styles.presets.find(p => p.id === id);
const roleStyle = () => presetOf(S.styles.role_default[S.settings.role] || 'concise');
const customStyles = () => S.settings.chat_styles || [];
function styleName(id) {
  if (!id) return roleStyle().name;
  return (presetOf(id) || customStyles().find(c => c.id === id) || roleStyle()).name;
}
function fillStyles() {
  const sel = $('style'); sel.innerHTML = '';
  sel.add(new Option(`依角色（${roleStyle().name}）`, ''));
  const g1 = document.createElement('optgroup'); g1.label = '範本';
  S.styles.presets.forEach(p => { const o = new Option(p.name, p.id); o.title = p.desc; g1.appendChild(o); });
  sel.appendChild(g1);
  if (customStyles().length) {
    const g2 = document.createElement('optgroup'); g2.label = '我的';
    customStyles().forEach(c => g2.appendChild(new Option(c.name, c.id)));
    sel.appendChild(g2);
  }
  const want = S.settings.chat_style || '';
  sel.value = [...sel.options].some(o => o.value === want) ? want : '';
}
async function useStyle(id, quiet) {
  await saveSettings({chat_style: id}); fillStyles();
  if (current && !quiet) notice(current, `之後改用「${styleName(id)}」對話方式（下一則訊息生效）。`);
}

let styleEdit = null;  // {id: 自訂策略 id 或 null（以範本為基礎，儲存時另存）}
function styleForm(base) {
  $('stName').value = base.custom ? base.name : (base.id ? `我的${base.name}` : '');
  for (const [k, f] of Object.entries(S.styles.fields)) $('st_' + k).value = base[k] || f.default;
  $('stExtra').value = base.extra || ''; styleEdit = {id: base.custom ? base.id : null};
  $('stDelete').hidden = !styleEdit.id; $('stSaveAs').hidden = !styleEdit.id;
  styleChanged();
}
function collectStyle() {
  const st = {name: $('stName').value.trim(), extra: $('stExtra').value};
  for (const k of Object.keys(S.styles.fields)) st[k] = $('st_' + k).value;
  return st;
}
let previewTimer = null;
function styleChanged() {
  $('stCount').textContent = `${$('stExtra').value.length} / ${S.styles.extra_max}`;
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => { $('stPreview').textContent = await api().style_preview(collectStyle()); }, 150);
}
function openStyle() {
  const box = $('stFields');
  if (!box.childElementCount) {
    for (const [k, f] of Object.entries(S.styles.fields)) {
      const l = document.createElement('label'); l.textContent = f.label;
      const sel = document.createElement('select'); sel.id = 'st_' + k;
      f.options.forEach(([v, t]) => sel.add(new Option(t, v))); sel.onchange = styleChanged;
      l.appendChild(sel); box.appendChild(l);
    }
    $('stExtra').oninput = styleChanged; $('stName').oninput = styleChanged;
  }
  const base = $('stBase'); base.innerHTML = '';
  S.styles.presets.forEach(p => base.add(new Option(`範本：${p.name}－${p.desc}`, p.id)));
  customStyles().forEach(c => base.add(new Option(`我的：${c.name}`, c.id)));
  const cur = S.settings.chat_style || roleStyle().id;
  base.value = [...base.options].some(o => o.value === cur) ? cur : roleStyle().id;
  base.onchange = () => {
    const c = customStyles().find(x => x.id === base.value);
    styleForm(c ? {...c, custom: true} : presetOf(base.value));
  };
  base.onchange();
  $('styleDlg').showModal();
}
async function saveStyle(asNew) {
  const st = collectStyle();
  if (!st.name) { alert('請為這個對話方式取個名字'); $('stName').focus(); return; }
  if (styleEdit.id && !asNew) st.id = styleEdit.id;
  const r = await api().save_chat_style(st);
  if (r.error) { alert(r.error); return; }
  S.settings = r.settings; $('styleDlg').close(); fillStyles();
  if (current) notice(current, `已儲存「${r.style.name}」並開始使用（下一則訊息生效）。`);
}
$('style').onchange = () => useStyle($('style').value);
$('btnStyle').onclick = openStyle;
$('stSave').onclick = () => saveStyle(false);
$('stSaveAs').onclick = () => saveStyle(true);
$('stDelete').onclick = async () => {
  if (!styleEdit?.id || !confirm(`刪除「${$('stName').value}」？`)) return;
  const r = await api().delete_chat_style(styleEdit.id); S.settings = r.settings; $('styleDlg').close(); fillStyles();
  if (current) notice(current, `已刪除，之後使用「${styleName(S.settings.chat_style)}」對話方式。`);
};

// ---------- 專案 ----------
let projSel = -1;  // 搜尋時以鍵盤選到的位置；-1 是還沒選
const isPinned = path => (S.settings.pinned_projects || []).includes(path);
const parentName = path => path.split(/[\\/]/).filter(Boolean).slice(-2, -1)[0] || '';
function shownProjects() {  // 釘選的在前，其餘照加入順序；搜尋比對名稱與上層資料夾，空白分隔的每個詞都要符合
  const words = $('projSearch').value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const hit = S.projects.filter(p => { const t = `${p.name} ${parentName(p.path)}`.toLowerCase(); return words.every(w => t.includes(w)); });
  return [...hit.filter(p => isPinned(p.path)), ...hit.filter(p => !isPinned(p.path))];
}
function renderProjects() {
  const box = $('projects'), top = box.scrollTop, list = shownProjects(); box.innerHTML = '';
  $('projCount').textContent = S.projects.length || '';
  list.forEach((p, i) => {
    const d = document.createElement('div'), pin = isPinned(p.path);
    d.className = 'proj' + (p.path === current ? ' on' : '') + (chats[p.path]?.busy || updating[p.path] ? ' busy' : '') + (i === projSel ? ' kb' : '') + (pin ? ' pinned' : '');
    d.dataset.path = p.path;
    d.innerHTML = `<span class="n"></span><span class="dot" title="處理中"></span><span class="vdot" title="有新版 ADF 可以更新"></span><small></small><span class="pa"><button class="pin"></button><button class="rm" title="從清單移除（不會刪除檔案）" aria-label="從清單移除">×</button></span>`;
    d.querySelector('.vdot').hidden = !versionCache[p.path]?.button;
    d.querySelector('.n').textContent = p.name;
    const same = S.projects.some(x => x !== p && x.name === p.name);  // 同名專案加上層資料夾分辨
    const state = (PROJECT_STATE[p.state] || (() => p.state))(p.version, p.ref) + (p.modules?.length ? `・${p.modules.length} 個 Module` : '');
    const small = d.querySelector('small'); small.textContent = (same ? parentName(p.path) + '・' : '') + state;
    small.hidden = p.state === 'installed' && p.path !== current && !same;  // 正常的專案只留一行名稱，清單看得到更多
    d.title = `${p.path}\n${state}`;
    d.onclick = () => pickProject(p.path);
    const pb = d.querySelector('.pin'); pb.textContent = pin ? '★' : '☆'; pb.title = pin ? '取消釘選' : '釘選在最上面'; pb.setAttribute('aria-label', pb.title);
    pb.onclick = async ev => {
      ev.stopPropagation(); const old = S.settings.pinned_projects || [];
      await saveSettings({pinned_projects: isPinned(p.path) ? old.filter(x => x !== p.path) : [...old, p.path]}); renderProjects();
    };
    d.querySelector('.rm').onclick = async ev => {
      ev.stopPropagation(); if (!confirm(`從清單移除「${p.name}」？（不會刪除電腦上的檔案）`)) return;
      await api().remove_project(p.path); S.projects = S.projects.filter(x => x.path !== p.path);
      if (current === p.path) { current = null; $('title').innerText = '請選擇或加入專案'; }
      renderProjects();
    };
    box.appendChild(d);
  });
  if (!list.length) { const n = document.createElement('p'); n.className = 'proj-none'; n.textContent = S.projects.length ? '找不到符合的專案' : '按「＋ 新增」加入第一個專案'; box.appendChild(n); }
  box.scrollTop = top;  // 重畫後留在原本的位置
}
function pickProject(path) {
  selectProject(path);
  if (current !== path || !$('projSearch').value) return;  // 有未儲存文件而取消切換時，保留搜尋
  $('projSearch').value = ''; projSel = -1; renderProjects(); showCurrentProject();
}
const showCurrentProject = () => document.querySelector('.proj.on')?.scrollIntoView({block: 'nearest'});
$('projSearch').oninput = () => { projSel = $('projSearch').value.trim() ? 0 : -1; $('projects').scrollTop = 0; renderProjects(); };
$('projSearch').onblur = () => { if (projSel >= 0) { projSel = -1; document.querySelector('.proj.kb')?.classList.remove('kb'); } };
$('projSearch').onkeydown = ev => {
  if (ev.isComposing || ev.keyCode === 229) return;
  const list = shownProjects();
  if ((ev.key === 'ArrowDown' || ev.key === 'ArrowUp') && list.length) {
    ev.preventDefault(); projSel = projSel < 0 ? (ev.key === 'ArrowDown' ? 0 : list.length - 1) : (projSel + (ev.key === 'ArrowDown' ? 1 : -1) + list.length) % list.length;
    renderProjects(); document.querySelector('.proj.kb')?.scrollIntoView({block: 'nearest'});
  } else if (ev.key === 'Enter') {
    ev.preventDefault(); const p = list[projSel]; if (!p) return;
    pickProject(p.path); if (current === p.path) $('input').focus();
  } else if (ev.key === 'Escape') {
    ev.preventDefault(); $('projSearch').value = ''; projSel = -1; renderProjects(); $('projSearch').blur(); showCurrentProject();
  }
};
document.addEventListener('keydown', ev => {
  if (!(ev.metaKey || ev.ctrlKey) || ev.altKey || ev.shiftKey || ev.key.toLowerCase() !== 'k' || document.querySelector('dialog[open]')) return;
  ev.preventDefault(); $('projSearch').focus(); $('projSearch').select();
});
$('addMenu').querySelectorAll('button').forEach(b => b.addEventListener('click', () => { $('addMenu').open = false; }));
document.addEventListener('click', ev => { if (!ev.target.closest('#addMenu')) $('addMenu').open = false; });

// ---------- 設定（偶爾才改的項目） ----------
function openSettings(needName) { $('setDlg').showModal(); if (needName) $('userName').focus(); }
$('btnSettings').onclick = () => openSettings(!$('userName').value.trim());
$('setClose').onclick = () => $('setDlg').close();
$('btnMore').onclick = () => { const on = $('toolbar').hidden; $('toolbar').hidden = !on; $('btnMore').setAttribute('aria-expanded', String(on)); };

function chatOf(path) {
  if (!chats[path]) {
    const el = document.createElement('div'); el.className = 'chat'; $('chats').appendChild(el);
    chats[path] = {el, botMsg: null, busy: false, state: 'idle', log: []};
  }
  return chats[path];
}

async function selectProject(path) {
  const dirty = current && current !== path ? dirtyTabs(current) : [];
  if (dirty.length && !confirm(`這個專案有 ${dirty.length} 份文件還沒儲存（${dirty.map(t => t.data.name).join('、')}）。\n\n切換後修改會保留在這個專案的文件頁籤中，切回來可以繼續編輯或儲存。要切換專案嗎？`)) return;
  current = path; renderProjects(); showCurrentProject();
  api().save_settings({last_project: path});  // 不更新 S.settings：避免較晚回來的舊內容蓋掉剛改的設定
  const p = S.projects.find(x => x.path === path);
  $('title').innerText = p.name;
  document.querySelectorAll('.chat').forEach(c => c.classList.remove('on'));
  const c = chatOf(path); c.el.classList.add('on'); setState(c.state);
  if (!c.el.childElementCount) welcome(p);
  tkReset(); if (lastPanelTab === 'tickets') loadTickets();
  loadGlossary(); loadStatus(); loadGit(); loadClips(); renderDoc(); refreshGitNag(path); loadSkills(path); quickHint(''); loadQuick();
}

function welcome(p) {
  const who = S.settings.user_name ? `${S.settings.user_name}，` : '';
  const text = p.state === 'installed'
    ? `${who}你好！我是小 A，這個專案（${p.name}，ADF v${p.version}）的助手。\n\n` +
      `- 右側「**進度**」與「**待確認**」直接讀專案資料，不經 AI。\n` +
      `- 不熟悉的 ADF 名詞會加上虛線，**滑過**看解釋、**點一下**到詞彙表。\n` +
      `- 想做什麼用自己的話說就好，我會幫你對應成 ADF 的說法，並說明下一步由誰處理。\n\n` +
      `可以先點下方「**專案現況**」${S.role_skills[S.settings.role] ? '' : '或「**ADF 入門導覽**」'}。`
    : `這個資料夾${PROJECT_STATE[p.state] ? '「' + PROJECT_STATE[p.state](p.version) + '」' : ''}，進度與待確認功能需要已安裝 ADF 的專案。仍然可以問 AI 一般問題。`;
  addBot(p.path, text, true);
}

// ---------- ADF Skill 選單 ----------
const skillsOf = {};  // 專案路徑 → [{name, description}]
const personalOf = {};  // 專案路徑 → 目前角色與專案啟用的個人 Skill
const unassignedOf = {};  // 專案路徑 → {names, version}：角色對照還沒有的 ADF Skill
const skillAllowed = name => {  // 依角色分工（設計 13.3）；與 roles.allowed 相同
  const r = S.role_skills[S.settings.role]; return !r || !name.startsWith('adf-') || r.primary.includes(name) || r.available.includes(name);
};
function roleSkills(path) {  // 選單：這個角色可用的 Skill，主要的排前面
  const r = S.role_skills[S.settings.role], all = (skillsOf[path] || []).filter(s => skillAllowed(s.name));
  const adf = r ? [...all.filter(s => r.primary.includes(s.name)), ...all.filter(s => !r.primary.includes(s.name))] : all;
  return [...(personalOf[path] || []), ...adf];  // 個人 Skill（設計 13.4）是自己啟用的，放最前面
}
function refreshRoleHint() {
  const lines = [], u = unassignedOf[current], acp = S.agents.find(a => a.id === $('agent').value)?.kind === 'acp';
  if (acp && personalOf[current]?.length) lines.push('此 AI 以讀檔方式使用個人 Skill。');
  if (S.role_skills[S.settings.role]) {
    if (acp) lines.push('此 AI 的角色分工僅為提示。');
    if (u?.names.length) lines.push(`此專案的 ADF 有 ${u.names.length} 支 Skill 尚未分配角色，先視為工程師專用（對照依 ADF ${u.version}）。`);
  }
  $('roleHint').textContent = lines.join(''); $('roleHint').hidden = !lines.length; $('roleHint').title = lines.length && u ? u.names.join('、') : '';
}
let skillSel = 0, skillShown = [];
async function loadSkills(path) {
  let r; try { r = await api().skills(path); } catch (e) { r = {}; }
  skillsOf[path] = (r && r.skills) || []; personalOf[path] = (r && r.personal) || []; unassignedOf[path] = {names: (r && r.unassigned) || [], version: (r && r.roles_adf_version) || ''};
  if (path === current) { refreshSkillBtn(); refreshRoleHint(); }
}
function refreshSkillBtn() {
  const none = !roleSkills(current).length;
  $('skillBtn').disabled = none; $('skillBtn').title = none ? '這個專案沒有 ADF Skill' : '選擇這個專案的 ADF Skill 或自己的 Skill';
}
let skillBlurTimer = null;
function skillMenuClose() { $('skillMenu').hidden = true; skillShown = []; }
function skillMenuOpen(q) {
  const m = $('skillMenu'); const all = roleSkills(current);
  const k = (q || '').toLowerCase();
  const hit = all.filter(s => !k || s.name.toLowerCase().includes(k) || (s.description || '').toLowerCase().includes(k));
  skillShown = hit.slice(0, 12);
  m.textContent = '';
  if (!skillShown.length) { skillMenuClose(); return; }
  skillSel = Math.min(skillSel, skillShown.length - 1);
  skillShown.forEach((s, i) => {
    const d = document.createElement('div'); d.className = 'sk' + (i === skillSel ? ' on' : '');
    const b = document.createElement('b'); b.textContent = (s.personal ? '🧩 /' : '/') + s.name;
    const t = document.createElement('span'); t.textContent = s.description || '';
    d.append(b, t);
    d.onmousedown = ev => { ev.preventDefault(); skillPick(s.name); };
    m.appendChild(d);
  });
  if (hit.length > skillShown.length) {  // 提示還有更多；不可選取
    const e = document.createElement('div'); e.className = 'sk-empty'; e.textContent = `還有 ${hit.length - skillShown.length} 個，請輸入文字過濾`;
    e.onmousedown = ev => ev.preventDefault(); m.appendChild(e);
  }
  clearTimeout(skillBlurTimer); m.hidden = false;
  const on = m.querySelector('.sk.on'); if (on) on.scrollIntoView({block: 'nearest'});
}
function skillPick(name) {
  const i = $('input'); const draft = i.value; const m = draft.match(/^\/\S*\s*([\s\S]*)$/);
  i.value = '/' + name + ' ' + (m ? m[1] : draft); skillMenuClose(); i.focus();
  i.setSelectionRange(i.value.length, i.value.length);
}
function skillInputChanged() {
  const v = $('input').value;
  if (/^\/[^\s]*$/.test(v)) { skillSel = 0; skillMenuOpen(v.slice(1)); } else skillMenuClose();
}
function skillKey(ev) {  // 清單開啟時才攔截按鍵；關閉時不影響 Enter 送出
  if ($('skillMenu').hidden || !skillShown.length || ev.isComposing || ev.keyCode === 229) return false;
  if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
    ev.preventDefault(); skillSel = (skillSel + (ev.key === 'ArrowDown' ? 1 : -1) + skillShown.length) % skillShown.length;
    skillMenuOpen($('input').value.slice(1).trim() && /^\/[^\s]*$/.test($('input').value) ? $('input').value.slice(1) : ''); return true;
  }
  if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); skillPick(skillShown[skillSel].name); return true; }
  if (ev.key === 'Escape') { ev.preventDefault(); skillMenuClose(); return true; }
  return false;
}
$('skillBtn').onclick = () => {
  if (!$('skillMenu').hidden) { skillMenuClose(); return; }
  skillSel = 0; skillMenuOpen(''); $('input').focus();
};
$('input').addEventListener('input', skillInputChanged);
$('input').addEventListener('blur', () => { clearTimeout(skillBlurTimer); skillBlurTimer = setTimeout(skillMenuClose, 150); });
$('skillBtn').onmousedown = ev => ev.preventDefault();  // 不讓輸入框失焦
$('skillMenu').onmousedown = ev => ev.preventDefault();  // 拖曳捲軸也不失焦

// ---------- 我的 Skill：個人補充包（設計 13.4）----------
let packItems = [];
function packMsg(text, bad, items) {
  const m = $('pkMsg'); m.hidden = !text; m.className = 'result' + (bad ? ' bad' : ' ok'); m.textContent = text || '';
  if (items?.length) { const ul = document.createElement('ul'); items.forEach(t => { const li = document.createElement('li'); li.textContent = t; ul.appendChild(li); }); m.appendChild(ul); }
  if (text) m.scrollIntoView({block: 'nearest'});
}
async function packLoad() {
  packItems = (await api().packs_list(current)).packs; const box = $('pkList'); box.textContent = '';
  if (!packItems.length) { const p = document.createElement('p'); p.className = 'mute'; p.textContent = '還沒有補充包。可以從範本建立一個，或匯入同事給你的 zip。'; box.appendChild(p); }
  packItems.forEach(p => box.appendChild(packCard(p)));
}
async function packChanged() { await packLoad(); if (current) await loadSkills(current); await loadQuick(); }
function packCheck(text, on, fn) {
  const l = document.createElement('label'), c = document.createElement('input'); c.type = 'checkbox'; c.checked = on; c.onchange = () => fn(c.checked); l.append(c, text); return l;
}
function packCard(p) {
  const d = document.createElement('div'); d.className = 'pack'; d.dataset.id = p.id;
  const set = async ch => { const r = await api().pack_set(p.id, ch); if (r.error) packMsg(r.error, true); await packChanged(); };
  const row = (cls, ...els) => { const e = document.createElement('div'); e.className = cls; e.append(...els); d.appendChild(e); return e; };
  const span = (cls, t) => { const e = document.createElement('span'); e.className = cls; e.textContent = t; return e; };
  const name = document.createElement('b'); name.textContent = `🧩 ${p.id}`;
  row('top', packCheck('啟用', p.enabled, v => set({enabled: v})), name, span('mute', `v${p.version || '？'}・${p.skills.length} 個 Skill`), span('st' + (p.why ? '' : ' on'), p.why || '使用中'));
  if (p.description) row('mute', p.description);
  if (p.problems.length) {
    row('bad', '檢查沒有通過，不會交給 AI：');
    const ul = document.createElement('ul'); ul.className = 'bad'; p.problems.forEach(t => { const li = document.createElement('li'); li.textContent = t; ul.appendChild(li); }); d.appendChild(ul);
  }
  const ul = document.createElement('ul'); p.skills.forEach(s => { const li = document.createElement('li'), c = document.createElement('code'); c.textContent = `/${p.id}:${s.name}`; li.append(c, ` ${s.description}`); ul.appendChild(li); }); d.appendChild(ul);
  row('pick', span('mute', '角色（都不勾＝全部）'), ...Object.entries(S.roles).map(([k, t]) => packCheck(t, p.roles.includes(k), v => set({roles: v ? [...p.roles, k] : p.roles.filter(x => x !== k)}))));
  const all = p.projects === 'all', sel = document.createElement('select');
  sel.add(new Option('所有專案', 'all')); sel.add(new Option('只在勾選的專案', 'some')); sel.value = all ? 'all' : 'some';
  sel.onchange = () => set({projects: sel.value === 'all' ? 'all' : current ? [current] : []});
  const pick = row('pick', span('mute', '專案'), sel);
  if (!all) S.projects.forEach(x => { const l = packCheck(x.name, p.projects.includes(x.path), v => set({projects: v ? [...p.projects, x.path] : p.projects.filter(y => y !== x.path)})); l.title = x.path; pick.appendChild(l); });
  const btn = (t, fn, cls) => { const b = document.createElement('button'); b.type = 'button'; b.textContent = t; b.className = cls || ''; b.onclick = fn; return b; };
  const exp = btn('匯出 zip', async () => { const r = await api().pack_export(p.id); if (!r.cancelled) packMsg(r.error || `已匯出：${r.file}`, !!r.error, r.problems); });
  exp.disabled = !!p.problems.length;
  row('btnrow', btn('開啟檔案位置', async () => { const r = await api().pack_reveal(p.id); if (r.error) packMsg(r.error, true); }), exp,
    btn('刪除', async () => {
      if (!confirm(`刪除補充包「${p.id}」？\n（最後一份會留在 ~/.adf-desktop/packs-old/，需要時可以找回）`)) return;
      const r = await api().pack_delete(p.id); packMsg(r.error || `已刪除「${p.id}」`, !!r.error); await packChanged();
    }, 'danger'));
  return d;
}
async function packAdded(r) {
  if (r.cancelled) return;
  if (r.exists) {
    if (!confirm(`已經有「${r.id}」（v${r.old_version || '？'}），要用匯入的 v${r.version || '？'} 覆蓋嗎？\n（啟用設定會保留；原本那份會留在 ~/.adf-desktop/packs-old/）`)) return;
    r = await api().pack_import_replace();
  }
  if (r.error) { packMsg(r.error, true, r.problems); return; }
  packMsg(`「${r.id}」已${r.replaced ? '更新' : '加入並啟用'}（${r.skills} 個 Skill），下一則訊息生效。`, false, r.skipped?.length ? [`沒有複製（補充包用不到）：${r.skipped.join('、')}`] : []);
  $('pkForm').hidden = true; await packChanged();
}
$('btnPacks').onclick = async () => {
  packMsg(''); $('pkForm').hidden = true; $('pkAcp').hidden = S.agents.find(a => a.id === $('agent').value)?.kind !== 'acp';
  await packLoad(); if (!$('packDlg').open) $('packDlg').showModal();
};
$('pkClose').onclick = () => $('packDlg').close();
$('pkZip').onclick = async () => { packMsg(''); await packAdded(await api().pack_import('zip')); };
$('pkFolder').onclick = async () => { packMsg(''); await packAdded(await api().pack_import('folder')); };
$('pkNew').onclick = () => { packMsg(''); $('pkForm').reset(); $('pkForm').hidden = false; $('pkId').focus(); };
$('pkCancel').onclick = () => { $('pkForm').hidden = true; packMsg(''); };
$('pkForm').onsubmit = async ev => {
  ev.preventDefault(); $('pkCreate').disabled = true;
  try { await packAdded(await api().pack_create(...['pkId', 'pkDesc', 'pkSkill', 'pkWhen', 'pkSteps'].map(k => $(k).value))); }
  finally { $('pkCreate').disabled = false; }
};

// ---------- 對話 ----------
function setState(s) {
  $('robot').setAttribute('class', s); $('status').innerText = STATE_TEXT[s] || s;
  const busy = chats[current]?.busy;
  $('sendBtn').disabled = !!busy || !!updating[current]; $('btnStop').disabled = !busy;
}
function addEl(path, cls, text, html) {
  const c = chatOf(path); const d = document.createElement('div'); d.className = cls;
  if (html !== undefined) d.innerHTML = html; else d.textContent = text;
  c.el.appendChild(d); c.el.scrollTop = 1e9; return d;
}
function addBot(path, text, noclip) {
  const d = addEl(path, 'msg bot', '', md(text)); d.dataset.raw = text; markTerms(d); linkify(d, path);
  if (noclip) d.classList.add('noclip'); else clipControls(d, path);
  chatOf(path).log.push({who: 'AI', text}); return d;
}
function chatJoin(text, bg, tk, isSkill) {  // Skill 訊息：/ 在最前面，議題單接在說明之後；一般訊息：議題單、補充詞在前
  return (isSkill ? [text, tk?.text] : [tk?.text, bg?.text, text]).filter(Boolean).join('\n\n---\n\n');
}
function addUser(path, text, bg, tk, isSkill) {
  chatOf(path).lastUser = text; const d = addEl(path, 'msg user', text);
  if (tk) { const n = document.createElement('small'); n.className = 'bgnote'; n.textContent = `＋ 議題單 #${tk.iid}`; d.appendChild(n); }
  if (bg) { const n = document.createElement('small'); n.className = 'bgnote'; n.textContent = `＋ 背景：${bg.n} 則釘選補充詞`; d.appendChild(n); }
  chatOf(path).log.push({who: S.settings.user_name || '我', text: chatJoin(text, bg, tk, isSkill)});
}
function notice(path, text) { addEl(path, 'notice', text); chatOf(path).log.push({who: '系統', text}); }

async function send(text) {
  if (!current || !text.trim()) return;
  const c = chatOf(current); if (c.busy) return;
  if (updating[current]) { notice(current, '正在安裝或更新 ADF，完成後才能送出訊息。'); return; }
  const isSkill = /^\/(adf-[A-Za-z0-9_-]+|[a-z0-9-]+:[a-z0-9_-]+)(\s|$)/.test(text.trim());
  const bg = isSkill ? null : c.background;  // 呼叫 Skill 時 / 要在最前面，不併入背景補充詞
  const tk = c.ticket;                       // 議題單內容（設計 13.15）；Skill 訊息時接在說明之後（設計 13.20）
  addUser(current, text, bg, tk, isSkill); c.botMsg = null;
  if (isSkill && c.background) notice(current, '釘選的補充詞改在下一則訊息帶入');
  c.busy = true; renderProjects(); setState('thinking');
  const r = await api().send(current, chatJoin(text, bg, tk, isSkill));
  if (r.ok && bg) c.background = null;
  if (r.ok && tk && c.ticket === tk) c.ticket = null;
  if (r.auth) {
    c.busy = false; renderProjects(); setState('idle');
    notice(current, '這則訊息還沒送出：目前選的 AI 尚未登入。登入後可以一鍵重新送出。');
    showLogin(r.auth, {text, project: current});
  } else if (r.error) { c.busy = false; renderProjects(); notice(current, '⚠ ' + r.error); setState(r.kind === 'role' ? 'idle' : 'error'); if (r.kind === 'role' && !$('input').value) $('input').value = text; }
}

let renderTimer = null;
function renderStreaming(c) {
  if (renderTimer) return;
  renderTimer = requestAnimationFrame(() => {
    renderTimer = null; if (!c.botMsg) return;
    c.botMsg.innerHTML = md(c.botMsg.dataset.raw); c.el.scrollTop = 1e9;
  });
}

window.onAgentEvent = e => {
  if (e.type === 'job') return onJob(e);
  if (e.type === 'tools_progress') return onToolsProgress(e);
  if (e.type === 'tools_end') return onToolsEnd(e);
  const path = e.project, c = chatOf(path);
  switch (e.type) {
    case 'state':
      c.state = e.state; if (path === current) setState(e.state); break;
    case 'delta':
      if (!c.botMsg) { c.botMsg = addEl(path, 'msg bot', ''); c.botMsg.dataset.raw = ''; }
      c.botMsg.dataset.agent = c.botMsg.dataset.agent || S.settings.agent; c.botMsg.dataset.q = c.lastUser || '';
      c.botMsg.dataset.raw += e.text; renderStreaming(c); break;
    case 'text_end':
      if (c.botMsg) { c.botMsg.innerHTML = md(c.botMsg.dataset.raw); markTerms(c.botMsg); linkify(c.botMsg, path); clipControls(c.botMsg, path); c.log.push({who: 'AI', text: c.botMsg.dataset.raw}); }
      c.botMsg = null; break;
    case 'text': c.botMsg = null; addBot(path, e.text); break;
    case 'tool': if (c.botMsg) window.onAgentEvent({type: 'text_end', project: path}); addEl(path, 'tool', e.name === 'Skill' && /^\/?[a-z0-9-]+:/.test(e.summary) ? `🧩 ${e.summary.replace(/^\//, '')}` : `⚙ ${e.name}：${e.summary}`); break;
    case 'notice': if (c.botMsg) window.onAgentEvent({type: 'text_end', project: path}); notice(path, e.text); break;
    case 'permission': permissionCard(path, e); break;
    case 'question': questionCard(path, e); break;
    case 'result':
      if (c.botMsg) window.onAgentEvent({type: 'text_end', project: path});
      c.busy = false; renderProjects(); if (path === current) setState(c.state);
      if (!e.ok) notice(path, `⚠ ${e.error || '執行失敗'}`);
      if (e.auth) showLogin(S.settings.agent, {text: c.lastUser, project: path}, true);
      else if (e.cost_usd) addEl(path, 'tool', `完成（約 US$${e.cost_usd.toFixed(4)}；使用訂閱登入時算在訂閱額度內）`);
      if (path === current) { loadStatus(true); refreshGitNag(path); if (lastPanelTab === 'git') loadGit(); }
      break;
  }
};

// ---- AI 操作授權（role／ask／auto，規則在 agents/runner.py）----
const APPROVAL_TEXT = {
  ask: '只有讀取類的指令自動通過，其他每次都會先問你。',
  auto: '一般指令與修改檔案（需開啟「允許修改檔案」）自動通過；危險操作仍會先問你，禁止的操作一律拒絕。',
};
const effectiveApproval = () => {
  const m = S.settings.approval_mode || 'role';
  return m === 'role' ? (S.approval.role_map[S.settings.role] || 'ask') : (m === 'auto' ? 'auto' : 'ask');
};
function fillApproval() {
  const sel = $('approval'), roleMode = S.approval.role_map[S.settings.role] || 'ask';
  sel.innerHTML = '';
  for (const [k, v] of Object.entries(S.approval.modes))
    sel.add(new Option(k === 'role' ? `${v}（${S.roles[S.settings.role] || '未設定'}：${S.approval.modes[roleMode]}）` : v, k));
  sel.value = S.settings.approval_mode || 'role';
  $('approvalHint').textContent = sel.title = APPROVAL_TEXT[effectiveApproval()];
}

function permissionCard(path, e) {
  chatOf(path).botMsg = null;
  const c = addEl(path, 'card', '', `<h4>AI 想要${TOOL_TEXT[e.tool] || '執行 ' + esc(e.tool)}，是否允許？</h4><p class="perm-why" hidden></p><code></code>`);
  c.querySelector('code').textContent = e.summary;
  if (e.reason) { const w = c.querySelector('.perm-why'); w.hidden = false; w.textContent = '⚠ ' + e.reason; }
  for (const [v, label] of [['allow', '允許這一次'], ['deny', '拒絕']]) {
    const b = document.createElement('button'); b.textContent = label; if (v === 'allow') b.className = 'primary';
    b.onclick = () => { c.classList.add('done'); c.querySelectorAll('button').forEach(x => x.disabled = true); addEl(path, 'tool', `你選擇：${label}`); api().answer(e.id, v); };
    c.appendChild(b); c.append(' ');
  }
}

function questionCard(path, e) {
  chatOf(path).botMsg = null;
  const answers = {}; const c = addEl(path, 'card q', '');
  const done = () => {
    c.classList.add('done'); c.querySelectorAll('button:not(.clipbtn),input').forEach(x => x.disabled = true);
    if (e.followup) send(Object.entries(answers).map(([q, a]) => `${q}：${a}`).join('\n'));
    else api().answer(e.id, answers);
  };
  for (const q of e.questions) {
    const h = document.createElement('h4'); h.textContent = q.question; c.appendChild(h);
    const pick = label => {
      answers[q.question] = label;
      c.querySelectorAll(`[data-q="${CSS.escape(q.question)}"]`).forEach(x => x.classList.toggle('primary', x.dataset.label === label));
      if (Object.keys(answers).length === e.questions.length) done();
    };
    const opts = q.options || [], recIdx = Math.max(0, opts.findIndex(o => /推薦|建議|recommend/i.test(o.label)));
    opts.forEach((o, i) => {
      const b = document.createElement('button'); b.className = 'opt'; b.dataset.q = q.question; b.dataset.label = o.label;
      b.innerHTML = '<span></span><small></small>'; b.querySelector('span').textContent = o.label; b.querySelector('small').textContent = o.description || '';
      b.onclick = () => pick(o.label);
      if (i !== recIdx) { c.appendChild(b); return; }
      const row = document.createElement('div'); row.className = 'optrow'; row.appendChild(b);
      const s = document.createElement('button'); s.type = 'button'; s.className = 'clipbtn'; s.textContent = '存'; s.title = '把這個建議存成補充詞';
      s.onclick = () => openClip(path, {text: o.label + (o.description ? '：' + o.description : ''), source: 'option',
                                         agent: S.settings.agent, question: q.question});
      row.appendChild(s); c.appendChild(row);
    });
    const row = document.createElement('div'); row.className = 'row';
    row.innerHTML = '<input placeholder="都不是？輸入自己的回答" style="flex:1"> <button>用這個回答</button>';
    row.style.display = 'flex'; row.style.gap = '6px'; row.style.marginTop = '4px';
    row.querySelector('button').onclick = () => { const v = row.querySelector('input').value.trim(); if (v) pick(v); };
    c.appendChild(row);
  }
}

// ---------- 進度 ----------
const STAGE_TEXT = {done: '完成', review: '審查中', failed: '失敗', na: '不適用', pending: '未開始'};
const SINCE_TEXT = {done: '完成', review: '送審', failed: '標為失敗', na: '標為不適用'};
const activityCache = {}, progFilter = {}, openNodes = {};
const fmtTime = iso => { if (!iso) return ''; const d = new Date(iso);
  return `${d.getFullYear()}/${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };
const commitTip = c => `${c.subject}\n${c.author} <${c.email}>・${fmtTime(c.time)}・${c.short}`;

async function loadStatus(quiet) {
  if (!current) return;
  const path = current, box = $('tab-status');
  if (!quiet) box.innerHTML = '<p class="mute">讀取進度中（執行專案的 report.mjs）…</p>';
  const r = await api().project_status(path);
  if (path !== current) return;
  statusCache[path] = r;
  const pi = S.projects.findIndex(x => x.path === path); if (pi >= 0 && r.info) { S.projects[pi] = r.info; renderProjects(); }
  if (r.error) {
    const st = r.info?.state;  // 看專案狀態（partial 的版本狀態也是 not_installed，錯誤訊息是「專案狀態不明」）
    if (st === 'not_installed' || st === 'partial') {
      box.innerHTML = '<div id="adfVer" class="ver"></div>'; renderVersion(path); if (st === 'not_installed') loadVersion(path);
      renderIssues(); return;
    }
    box.innerHTML = `<p>⚠ </p>`; box.querySelector('p').append(r.error); renderIssues(); return;
  }
  const t = r.report.totals, v = t.verdicts || {};
  const f = progFilter[path] || (progFilter[path] = {q: '', cur: '', done: '', verdict: '', sort: ''});
  const labels = [...new Map(r.report.modules.flatMap(m => m.stages).map(s => [s.key, s.label])).entries()];
  const opts = (sel, first) => `<option value="">${first}</option>` + labels.map(([k, l]) => `<option value="${esc(k)}"${sel === k ? ' selected' : ''}>${esc(l)}</option>`).join('');
  box.innerHTML = `
    <div id="adfVer" class="ver"></div>
    <div class="sum"><div><b>${t.percent ?? '—'}%</b><small>整體完成</small></div><div><b>${t.modules}</b><small>Module</small></div>
      <div><b style="color:var(--bad)">${v.BLOCKED || 0}</b><small>被阻擋</small></div><div><b style="color:var(--warn)">${v.HUMAN_REQUIRED || 0}</b><small>待人確認</small></div><div><b style="color:var(--ok)">${v.READY || 0}</b><small>可結案</small></div></div>
    <div id="projLast" class="last mute"></div>
    <div id="syncHint" class="tk-sync" hidden></div>
    <div class="btnrow"><button id="rpIn">開啟完整報表</button><button id="rpOut">用瀏覽器開啟</button><button id="rpRe">重新整理</button></div>
    <div class="query">
      <input id="qText" placeholder="搜尋 Module ID、名稱或工作標題" value="${esc(f.q)}">
      <details class="qmore"${f.cur || f.done || f.verdict || f.sort ? ' open' : ''}><summary>篩選與排序</summary>
      <div class="qrow">
        <label>目前節點<select id="qCur">${opts(f.cur, '全部')}<option value="__none"${f.cur === '__none' ? ' selected' : ''}>全部完成</option></select></label>
        <label>已完成節點<select id="qDone">${opts(f.done, '不限')}</select></label>
      </div>
      <div class="qrow">
        <label>結論<select id="qVerdict"><option value="">全部</option>${Object.entries({READY: '可以結案', HUMAN_REQUIRED: '等待人確認', BLOCKED: '被阻擋', FATAL: '檢查失敗'}).map(([k, l]) => `<option value="${k}"${f.verdict === k ? ' selected' : ''}>${l}</option>`).join('')}</select></label>
        <label>排序<select id="qSort"><option value="">原始順序</option><option value="recent"${f.sort === 'recent' ? ' selected' : ''}>最後異動（新到舊）</option><option value="percent"${f.sort === 'percent' ? ' selected' : ''}>完成度（低到高）</option></select></label>
      </div>
      </details>
      <div id="qCount" class="mute"></div>
    </div>
    <div id="mods"></div><p class="mute">資料時間：${esc(r.report.generated_at ? fmtTime(r.report.generated_at) : '')}（不建立快照、不修改專案）</p>`;
  const bind = (id, k, ev = 'onchange') => { $(id)[ev] = () => { f[k] = $(id).value; renderMods(); }; };
  bind('qText', 'q', 'oninput'); bind('qCur', 'cur'); bind('qDone', 'done'); bind('qVerdict', 'verdict'); bind('qSort', 'sort');
  $('rpIn').onclick = () => openReport(false); $('rpOut').onclick = () => openReport(true); $('rpRe').onclick = () => loadStatus();
  renderMods(); renderIssues(); loadActivity(path); renderVersion(path); loadVersion(path); syncHint(path);
}
async function syncHint(path) {  // 進度更新後也檢查一次可回填的議題單進度（設計 13.21）
  let r; try { r = await api().ticket_sync_check(path, false); } catch (e) { return; }
  // 自動回填改了單，而且這個專案的看板已經開過：重讀看板讓卡片換欄（不再檢查一次）
  if (r.state === 'applied' && ((r.items || []).length || (r.errors || []).length) && TK.ctx && TK.path === path) tkBoard(null, false, true);
  const box = $('syncHint'); if (path !== current || !box || r.error) return;
  const n = (r.items || []).reduce((a, it) => a + it.events.length + (it.status ? 1 : 0), 0);
  if (r.state === 'applied' && n) { box.hidden = false; box.textContent = `已回填 ${n} 項進度到 GitLab 議題單`; }
  else if (r.state === 'preview' && n) {
    box.hidden = false; box.textContent = `有 ${n} 項進度可回填 GitLab 議題單`;
    const b = document.createElement('button'); b.type = 'button'; b.className = 'link'; b.textContent = '到議題單查看';
    b.onclick = () => { showTab('tickets'); if (TK.ctx && TK.path === current) tkSyncCheck(false); }; box.append(b);
  } else box.hidden = true;
}

async function loadActivity(path) {
  const a = await api().module_activity(path);
  activityCache[path] = a;
  if (path === current && $('mods')) renderMods();
}

function renderMods() {
  const path = current, r = statusCache[path]; if (!r?.report || !$('mods')) return;
  const f = progFilter[path], act = activityCache[path] || {}, ma = act.modules || {};
  const pl = $('projLast');
  if (!act.git) pl.textContent = act.git === false ? '' : '讀取最後異動中…';
  else if (act.error) pl.textContent = '⚠ 無法讀取 git 紀錄：' + act.error;
  else {
    pl.textContent = act.project ? `專案最後異動：${fmtTime(act.project.time)}・${act.project.author}` : '專案還沒有任何提交';
    if (act.project) pl.title = commitTip(act.project);
    if (act.shallow) pl.textContent += '（淺層 clone，較早的時間可能不完整）';
  }
  const q = f.q.trim().toLowerCase();
  let list = r.report.modules.filter(m =>
    (!q || [m.id, m.name, m.title].some(x => (x || '').toLowerCase().includes(q))) &&
    (!f.cur || (f.cur === '__none' ? !m.current_key : m.current_key === f.cur)) &&
    (!f.done || m.stages.some(s => s.key === f.done && s.state === 'done')) &&
    (!f.verdict || m.verdict === f.verdict));
  const ts = m => Date.parse(ma[m.id]?.last?.time || '') || 0;  // 帶時區的時間要換成時間點再比，不能比字串
  if (f.sort === 'recent') list = [...list].sort((a, b) => ts(b) - ts(a));
  if (f.sort === 'percent') list = [...list].sort((a, b) => (a.percent ?? 0) - (b.percent ?? 0));
  $('qCount').textContent = list.length === r.report.modules.length ? '' : `符合 ${list.length} / ${r.report.modules.length} 個 Module`;
  const box = $('mods'); box.innerHTML = '';
  if (!list.length) box.innerHTML = '<p class="mute">沒有符合條件的 Module。</p>';
  for (const m of list) {
    const d = document.createElement('div'); d.className = 'mod'; d.dataset.id = m.id;
    d.innerHTML = `<div class="top"><span class="name"></span><span class="tag gray"></span><span class="tag ${esc(m.verdict)}">${esc(m.verdict_text || '')}</span></div>
      <div class="mute id"></div><div class="bar"><i style="width:${m.percent || 0}%"></i></div>
      <div class="stages">${m.stages.map(s => `<i class="${esc(s.state)}${s.key === m.current_key ? ' cur' : ''}" title="${esc(s.label)}：${esc(STAGE_TEXT[s.state] || s.state)}"></i>`).join('')}</div>
      <div class="last mute"></div>
      <div class="why"></div><div class="nodes" hidden></div>
      <div class="btnrow" style="margin:6px 0 0"><button class="nd">查看節點</button><button class="ask">問 AI 這個 Module</button><button class="iss">看待確認事項</button></div>`;
    d.querySelector('.name').textContent = m.name || m.id;
    d.querySelector('.tag.gray').textContent = m.work_type + (m.intents.length ? '＋' + m.intents.join('、') : '');
    const doneN = m.done ?? m.stages.filter(s => s.state === 'done').length, totalN = m.total ?? m.stages.length;
    d.querySelector('.id').textContent = `${m.id}・完成 ${doneN}/${totalN} 個節點（${m.percent ?? 0}%）・目前：${m.current || '全部完成'}`;
    const info = ma[m.id], last = d.querySelector('.last');
    if (info?.last?.boundary) { last.textContent = `最後異動：無法確定（淺層 clone 只保留 ${fmtTime(info.last.time)} 之後的紀錄）`; last.title = '淺層 clone 的起點提交看起來「新增了所有檔案」，作者與時間不代表真正的異動。可以請工程師執行 git fetch --unshallow 取得完整紀錄。'; }
    else if (info?.last) { last.textContent = `最後異動：${fmtTime(info.last.time)}・${info.last.author}`; last.title = commitTip(info.last); }
    else if (act.git && !act.error) last.textContent = '最後異動：尚未提交到 git';
    if (info?.local_changes) {
      const b = document.createElement('span'); b.className = 'local'; b.textContent = `本機 ${info.local_changes} 個檔案未提交`;
      b.title = '這些修改還在這台電腦上，提交並推送前其他人看不到'; last.append(' ', b);
    }
    const why = d.querySelector('.why');
    if (m.next) {
      why.textContent = `建議下一步：${m.next_label || m.next}・${m.who || ''}`;
      const sub = document.createElement('div'); sub.className = 'mute';
      sub.textContent = `${m.next_reason_text || ''}（ADF Skill：${m.next}）`; why.appendChild(sub);
    }
    d.querySelector('.ask').onclick = async () => send(await api().module_prompt(m.id));
    d.querySelector('.iss').onclick = () => { showTab('issues'); $('issueFilter').value = m.id; renderIssues(); };
    d.querySelector('.nd').onclick = () => toggleNodes(path, m, d);
    markTerms(d.querySelector('.why')); markTerms(d.querySelector('.top'));
    box.appendChild(d);
    if (openNodes[path + '|' + m.id]) toggleNodes(path, m, d, true);
  }
}

async function toggleNodes(path, m, d, keep) {
  const box = d.querySelector('.nodes'), btn = d.querySelector('.nd'), k = path + '|' + m.id;
  if (!keep && !box.hidden) { box.hidden = true; btn.textContent = '查看節點'; delete openNodes[k]; return; }
  openNodes[k] = true; box.hidden = false; btn.textContent = '收合節點';
  box.innerHTML = '<p class="mute">讀取節點歷程中（manifest 的 git 紀錄）…</p>';
  const t = await api().module_timeline(path, m.id);
  if (!d.isConnected) return;
  if (t.error) { box.innerHTML = '<p></p>'; box.querySelector('p').textContent = '⚠ ' + t.error; return; }
  box.innerHTML = '';
  for (const s of t.stages) {
    const row = document.createElement('div'); const isCur = s.key === m.current_key;
    row.className = `node ${s.state}${isCur ? ' cur' : ''}`;
    row.innerHTML = '<span class="ic"></span><span class="lb"></span><span class="st"></span><span class="when"></span>';
    row.querySelector('.ic').textContent = isCur ? '▶' : {done: '✓', review: '…', failed: '✕', na: '—'}[s.state] || '○';
    row.querySelector('.lb').textContent = s.label;
    row.querySelector('.st').textContent = isCur ? '目前' : (STAGE_TEXT[s.state] || s.state);
    const w = row.querySelector('.when');
    if (s.state !== 'pending' && s.local_only) { w.textContent = '本機已更新，尚未提交'; w.classList.add('local'); }
    else if (s.state !== 'pending' && s.since?.boundary) { w.textContent = '完成時間無法確定（淺層 clone）'; w.title = commitTip(s.since); }
    else if (s.state !== 'pending' && s.since) { w.textContent = `${SINCE_TEXT[s.state] || '更新'} ${fmtTime(s.since.time)}・${s.since.author}`; w.title = commitTip(s.since); }
    box.appendChild(row);
    if (isCur) {
      const n = document.createElement('div'); n.className = 'node-next';
      n.innerHTML = '<span></span> <button class="link">問 AI 這個節點要做什麼</button>';
      n.querySelector('span').textContent = `${m.who || ''}${s.skill ? `（ADF Skill：${s.skill}）` : ''}`;
      n.querySelector('button').onclick = () => send(`Module「${m.id}」目前在「${s.label}」節點。請用白話說明這個節點要完成什麼、需要誰做什麼、完成的判斷標準，以及建議使用的 ADF Skill。`);
      markTerms(n.querySelector('span')); box.appendChild(n);
    }
  }
  if (!t.git) box.insertAdjacentHTML('beforeend', '<p class="mute">這個資料夾不是 Git repository，無法顯示完成時間。</p>');
  else if (t.shallow) box.insertAdjacentHTML('beforeend', '<p class="mute">淺層 clone：只保留部分歷史，較早完成的節點無法確定時間。</p>');
}
async function openReport(external) {
  notice(current, '正在開啟報表（report.mjs open）…');
  const r = await api().open_report(current, external);
  if (r.error) return notice(current, '⚠ 報表開啟失敗：' + r.error);
  if (r.live) notice(current, '已開啟報表。報表中的「更新資料」會在專案的 .adf/reports/snapshots/ 建立快照。');
  else notice(current, '⚠ ' + (r.notice || '這個版本的報表只能檢視') + (r.detail ? '（' + r.detail + '）' : ''));
}

// ---------- 待確認 ----------
function renderIssues() {
  const box = $('tab-issues'), r = statusCache[current];
  if (!r || r.error || !r.issues) { box.innerHTML = '<p class="mute">沒有資料。</p>'; $('issueCount').textContent = ''; return; }
  const open = r.issues.filter(i => !i.responses.length).length;
  $('issueCount').textContent = open || '';
  const keep = $('issueFilter')?.value || '';
  box.innerHTML = `<select id="issueFilter" class="filter"><option value="">全部 Module（${r.issues.length} 項，尚未回應 ${open} 項）</option>${r.report.modules.map(m => `<option value="${esc(m.id)}">${esc(m.name || m.id)}</option>`).join('')}</select>
    <p class="mute">這裡列出結案預檢沒過、需要人知道或決定的事。看不懂可以按「請 AI 白話解釋」；決定後按「我要回應」留下紀錄。</p><div id="issueList"></div>`;
  $('issueFilter').value = keep; $('issueFilter').onchange = renderIssues;
  for (const it of r.issues.filter(i => !keep || i.module === keep)) {
    const d = document.createElement('div'); d.className = 'issue';
    d.innerHTML = `<div class="meta"><span class="tag ${esc(it.level)}">${LEVEL_TEXT[it.level] || esc(it.level)}</span><span class="m"></span><code class="code"></code></div>
      <div class="t"></div><ul></ul><div class="resps"></div>
      <div class="acts"><button class="explain">請 AI 白話解釋</button><button class="reply primary">我要回應</button></div>`;
    d.querySelector('.m').textContent = it.module; d.querySelector('.code').textContent = it.code;
    d.querySelector('.t').textContent = it.title;
    for (const x of it.detail) { const li = document.createElement('li'); li.textContent = x; d.querySelector('ul').appendChild(li); }
    for (const rs of it.responses) {
      const p = document.createElement('div'); p.className = 'resp';
      p.textContent = `${rs.author}（${S.roles[rs.role] || rs.role}）${rs.time.replace('T', ' ').slice(0, 16)}：${S.decisions[rs.decision] || rs.decision}${rs.note ? '－' + rs.note : ''}`;
      if (rs.quotes?.length) {
        const t = document.createElement('span'); t.className = 'tag aiq'; t.textContent = '含 AI 摘錄';
        t.title = `補充說明中有 ${rs.quotes.length} 段摘自 AI 回覆（${rs.quotes.map(q => `${agentLabel(q.agent)} ${fmtShort(q.time)}`).join('、')}），由 ${rs.author} 採用`;
        p.append(' ', t);
      }
      d.querySelector('.resps').appendChild(p);
    }
    d.querySelector('.explain').onclick = async () => send(await api().issue_prompt(it));
    d.querySelector('.reply').onclick = () => respond(it);
    markTerms(d.querySelector('.t')); markTerms(d.querySelector('ul')); markTerms(d.querySelector('.meta'));
    linkify(d.querySelector('ul'), current, it.base);
    $('issueList').appendChild(d);
  }
}

function respond(it) {
  if (!S.settings.user_name) { alert('請先填寫你的名字，回應會以名字記錄，讓團隊知道是誰決定的。'); openSettings(true); return; }
  $('respIssue').textContent = `${it.module}・${it.code}：${it.title}`;
  $('respChoices').innerHTML = Object.entries(S.decisions).map(([k, v], i) => `<label><input type="radio" name="dec" value="${k}" ${i ? '' : 'checked'}> ${esc(v)}</label>`).join('');
  $('respNote').value = ''; respQuotes = []; $('respClipQ').value = ''; respClipFor = it; renderRespClips();
  $('respDlg').onclose = async () => {
    if ($('respDlg').returnValue !== 'ok') return;
    const dec = document.querySelector('input[name=dec]:checked').value, note = $('respNote').value;
    const quotes = respQuotes.filter(q => note.includes(q.mark)).map(({source, agent, time}) => ({source, agent, time}));
    const r = await api().save_response(current, it, dec, note, quotes);
    if (r.error) { alert(r.error); return; }
    notice(current, `已記錄回應：${it.module} ${it.code} → ${S.decisions[dec]}（.adf-desktop/responses.jsonl）`);
    it.responses.push(r.record); renderIssues();
    if ($('respAsk').checked) send(r.followup);
  };
  $('respDlg').returnValue = ''; $('respDlg').showModal();
}

// ---------- ADF 版本與更新（設計 12.1）----------
const versionCache = {}, updating = {}, updateDone = {};
let upJob = null;  // {path, job, tag, running}
const VER_ICON = {latest: '✅', newer: '⬆', to_final: '⬆', pre_ahead: 'ℹ', ahead: 'ℹ', needs_sop: '⚠', unknown: '⚠', no_tags: '⚠', error: '⚠'};

async function checkVersions() {  // 啟動時依序檢查（tag 清單有快取，只連線一次），有新版的專案在清單加小點
  for (const p of S.projects.filter(x => x.state === 'installed')) {
    if (!versionCache[p.path]) versionCache[p.path] = await api().adf_version(p.path);
  }
  renderProjects();
}
async function loadVersion(path, refresh) {
  if (refresh && $('adfVer') && path === current) $('adfVer').querySelector('.vmsg')?.replaceChildren('重新檢查中…');
  versionCache[path] = await api().adf_version(path, !!refresh);
  renderProjects(); if (path === current) renderVersion(path);
}
function renderVersion(path) {
  const box = $('adfVer'), v = versionCache[path]; if (!box || path !== current) return;
  const pst = S.projects.find(x => x.path === path)?.state;
  if (pst === 'partial') return renderPartial(box);
  if (pst === 'not_installed') return renderInstallRow(box, path, v);
  if (!v) { box.innerHTML = '<span class="mute">ADF 版本檢查中…</span>'; return; }
  if (!v.installed) { box.hidden = true; return; }
  box.hidden = false;
  const run = v.button && v.can_run;
  box.className = 'ver ' + (v.button ? 'has-new' : v.status === 'needs_sop' ? 'warn' : '');
  box.innerHTML = `<div class="vline"><span class="vpair">${verPair(v)}</span>
      <span class="vbtns">${run ? `<button type="button" class="primary" id="verGo"></button>` : ''}<button type="button" id="verRe" title="不使用 6 小時內的快取，重新查詢可用的版本">重新檢查</button></span></div>
    <div class="vmsg"></div>${v.button && !v.can_run ? '<div class="vnote"></div>' : ''}
    <div class="vfoot"><label class="toggle" title="把 -beta／-rc 測試版也列入比較（只建議在測試專案使用）"><input type="checkbox" id="verPre"> 顯示測試版</label><span class="vlinks"></span><span class="vtime mute"></span></div>`;
  box.querySelector('.vmsg').textContent = `${VER_ICON[v.status] || ''} ${v.message || ''}`.trim();
  if (v.button && !v.can_run) box.querySelector('.vnote').textContent = '🔒 ' + (v.run_note || '需要由工程師執行更新');
  if (run) { $('verGo').textContent = v.updating || updating[path] ? '更新中…' : v.button; $('verGo').disabled = !!(v.updating || updating[path]); $('verGo').onclick = () => startUpdate(path); }
  $('verRe').onclick = () => loadVersion(path, true);
  $('verPre').checked = !!S.settings.show_prerelease;
  $('verPre').onchange = async () => { await saveSettings({show_prerelease: $('verPre').checked}); for (const k in versionCache) delete versionCache[k]; loadVersion(path); checkVersions(); };
  const links = box.querySelector('.vlinks');
  const link = (text, url) => { const a = document.createElement('a'); a.href = '#'; a.textContent = text; a.onclick = ev => { ev.preventDefault(); api().open_external(url); }; links.appendChild(a); };
  if (v.notes_url && v.other) link(`${v.other} 版本說明`, v.notes_url);
  if (v.sop_url) link('升級 SOP', v.sop_url);
  const t = v.checked_at ? fmtTime(v.checked_at) : '';
  box.querySelector('.vtime').textContent = v.offline ? (t ? `無法連線，以上為 ${t} 的結果` : '無法連線到版本來源') : (t ? `檢查時間 ${t}` : '');
  if (v.offline && v.error) box.querySelector('.vtime').title = v.error;
}

const RESTORE_CMDS = ['git status', 'git clean -fd -- .claude/skills .agents/skills .adf', 'git checkout -- skills-lock.json'];
function restoreBox(eng) {  // 安裝沒裝完時的還原說明：只有工程師看得到可複製的指令，App 不自動清除
  const d = document.createElement('div'); d.className = 'restore';
  const p = document.createElement('p');
  p.textContent = eng ? '請在專案資料夾的終端機依序執行，先用 git status 確認要還原的內容：' : '請通知專案的工程師還原。';
  d.appendChild(p);
  if (eng) for (const c of RESTORE_CMDS) {
    const row = document.createElement('div'); row.className = 'cmd'; const code = document.createElement('code'), b = document.createElement('button');
    code.textContent = c; b.type = 'button'; b.textContent = '複製'; b.onclick = () => copyPlain(c, b); row.append(code, b); d.appendChild(row);
  }
  return d;
}
function renderPartial(box) {
  box.hidden = false; box.className = 'ver warn'; box.innerHTML = '<div class="vmsg"></div>';
  box.querySelector('.vmsg').textContent = '⚠ ADF 安裝未完成，需要工程師先還原';
  box.append(restoreBox(S.settings.role === 'dev'));
}
function renderInstallRow(box, path, v) {
  const eng = S.settings.role === 'dev';
  box.hidden = false; box.className = 'ver warn';
  box.innerHTML = '<div class="vline"><span class="vpair"></span><span class="vbtns"></span></div><div class="vmsg"></div>';
  const pair = box.querySelector('.vpair'), btns = box.querySelector('.vbtns'), msg = box.querySelector('.vmsg');
  pair.textContent = '這個專案還沒有安裝 ADF';
  if (!eng) { msg.textContent = '這個專案還沒有安裝 ADF，請通知專案的工程師安裝'; return; }
  if (!v) { msg.textContent = '檢查可安裝的版本中…'; return; }
  const re = document.createElement('button'); re.type = 'button'; re.textContent = '重新檢查'; re.title = '不使用 6 小時內的快取，重新查詢可用的版本';
  re.onclick = () => { msg.textContent = '重新檢查中…'; loadVersion(path, true); };
  if (v.can_install) {
    const go = document.createElement('button'); go.type = 'button'; go.className = 'primary';
    go.textContent = updating[path] ? '安裝中…' : `安裝 ADF ${v.install_target}`; go.disabled = !!updating[path]; go.id = 'verInstall';
    go.onclick = () => startInstall(path, v.install_target); btns.append(go);
    msg.textContent = `會安裝最新${S.settings.show_prerelease ? '' : '正式'}版 ${v.install_target}。安裝前會先檢查環境，並請你確認。`;
  } else msg.textContent = `⚠ 目前無法取得可以安裝的版本${v.offline ? '（連不上版本來源）' : ''}。`;
  btns.append(re);
  if (v.offline && v.error) msg.title = v.error;
}

function verPair(v) {  // 「目前 vX → 更新到 vY」；不能更新時也列出比較的版本
  const cur = `目前 <b>${esc(v.current || '未知')}</b>`, o = v.other ? `<b>${esc(v.other)}</b>` : '';
  if (!o) return `ADF ${cur}`;
  if (v.button) return `ADF ${cur} → 更新到 ${o}`;
  if (v.status === 'needs_sop') return `ADF ${cur} → 新版 ${o}（不能一鍵更新）`;
  return `ADF ${cur}・${v.status === 'pre_ahead' ? '最新正式版' : '可取得的最新版本'} ${o}`;
}

function upDialog({title, body, log, result, buttons}) {
  $('upTitle').textContent = title;
  if (body !== undefined) { $('upBody').innerHTML = ''; if (body) $('upBody').append(body); }
  if (log !== undefined) { $('upLog').hidden = !log; if (log === 'reset') $('upLog').textContent = ''; }
  if (result !== undefined) { $('upResult').hidden = !result; $('upResult').innerHTML = ''; if (result) $('upResult').append(result); }
  const acts = $('upActs'); acts.innerHTML = '';
  for (const [label, fn, cls] of buttons || []) {
    const b = document.createElement('button'); b.type = 'button'; b.textContent = label; if (cls) b.className = cls;
    b.onclick = fn; acts.appendChild(b);
  }
  if (!$('updDlg').open) $('updDlg').showModal();
}
const frag = html => document.createRange().createContextualFragment(html);
$('updDlg').addEventListener('cancel', ev => { if (upJob?.running) ev.preventDefault(); });  // 更新中不能按 Esc 關閉

async function startUpdate(path, preview) {
  const v = versionCache[path]; if (!v?.button) return;
  const tag = v.target, p = S.projects.find(x => x.path === path);
  upDialog({title: '更新 ADF：檢查中…', body: frag('<p class="mute">確認目前沒有 AI 在處理、Skill 目錄沒有未提交的修改，並執行 VERIFY…</p>'), log: false, result: false, buttons: [['取消', () => $('updDlg').close()]]});
  const chk = preview ? {ok: true} : await api().adf_update_check(path, tag);
  if (!chk.ok) {
    const ul = document.createElement('ul'); ul.className = 'up-reasons';
    for (const r of chk.reasons || []) {
      const li = document.createElement('li'); li.textContent = r.text;
      if (r.detail) { const pre = document.createElement('pre'); pre.textContent = r.detail; li.appendChild(pre); }
      ul.appendChild(li);
    }
    const f = frag('<p>目前不能更新，原因：</p>'); f.append(ul);
    f.append(frag('<p class="mute">處理後再按一次更新。如果不確定怎麼處理，請把這個畫面給工程師看。</p>'));
    upDialog({title: '更新 ADF：目前不能更新', body: f, buttons: [['關閉', () => $('updDlg').close(), 'primary']]});
    return;
  }
  const f = frag(`<div class="up-proj mute"></div><div class="up-ver">目前 <b class="cv"></b> → 更新到 <b class="tv"></b></div>
    <ul class="up-list">
      <li>會改：<code>.claude/skills</code>／<code>.agents/skills</code> 下的 <code>adf-*</code> Skill 與 <code>skills-lock.json</code>。不改 <code>standards/</code>、<code>modules/</code>、<code>.adf/</code>，也不改核准狀態。</li>
      <li>執行 ADF 官方更新腳本（下載自 <span class="tg"></span> 版本）：先備份到專案外，失敗會自動還原。過程需要網路（GitHub 與 npm），約需一到數分鐘。</li>
      <li><b>更新後要提交到 git</b>，團隊拉取後才會一致；App 不代為提交。</li>
      <li>更新後這個專案的 AI 對話會重新開始（Skill 已改變）。</li>
    </ul>
    ${v.target_pre ? '<p class="warn-line">⚠ 目標是測試版，只建議在測試專案或分支使用；正式版發布後請再更新一次。</p>' : ''}
    <p class="up-links"></p>`);
  f.querySelector('.up-proj').textContent = `專案：${p?.name || ''}`;
  f.querySelector('.cv').textContent = v.current; f.querySelector('.tv').textContent = tag; f.querySelector('.tg').textContent = tag;
  if (v.notes_url) { const a = document.createElement('a'); a.href = '#'; a.textContent = `${tag} 版本說明（${v.notes_url.split('/').slice(-3).join('/')}）`; a.onclick = ev => { ev.preventDefault(); api().open_external(v.notes_url); }; f.querySelector('.up-links').appendChild(a); }
  upDialog({title: '更新 ADF', body: f, log: false, result: false,
            buttons: [['取消', () => $('updDlg').close()], [v.button, () => runUpdate(path, tag), 'primary']]});
}

async function runUpdate(path, tag) {
  upDialog({title: `更新 ADF 到 ${tag}`, body: frag('<p class="mute">再次檢查後開始執行…</p>'), log: 'reset', result: false, buttons: [['更新中…', null]]});
  $('upActs').querySelector('button').disabled = true;
  upJob = {path, tag, running: true};
  updating[path] = true; renderProjects(); if (path === current) setState(chatOf(path).state);
  const r = await api().adf_update(path, tag);
  if (!r.ok) {
    upJob = null; delete updating[path]; renderProjects(); if (path === current) setState(chatOf(path).state);
    const ul = document.createElement('ul'); ul.className = 'up-reasons';
    for (const x of r.reasons || []) { const li = document.createElement('li'); li.textContent = x.text; ul.appendChild(li); }
    const f = frag('<p>沒有執行更新：</p>'); f.append(ul);
    upDialog({title: '更新 ADF：沒有執行', body: f, log: false, buttons: [['關閉', () => $('updDlg').close(), 'primary']]});
    return;
  }
  upJob.job = r.job;
  $('upBody').innerHTML = '<p class="up-run">更新中，請不要關閉 App…</p>';
  notice(path, `開始更新 ADF 到 ${tag}（更新期間暫停送出訊息）。`);
}

function onJob(e) {
  if (e.kind !== 'adf_update' && e.kind !== 'adf_install') return;
  const mine = upJob && upJob.job === e.job, log = $('upLog');
  if (e.phase === 'start' && mine) { log.hidden = false; log.textContent = ''; }
  if (e.phase === 'line' && mine) {
    const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    log.textContent += e.text + '\n'; if (atEnd) log.scrollTop = log.scrollHeight;
  }
  if (e.phase !== 'end') return;
  const path = e.project; delete updating[path];
  if (e.info) { const i = S.projects.findIndex(x => x.path === path); if (i >= 0) S.projects[i] = e.info; }
  delete versionCache[path]; delete glossaries[path]; loadSkills(path);
  if (e.kind === 'adf_install') return installEnd(e, mine);
  if (e.ok) {
    updateDone[path] = {tag: e.tag, msg: e.commit_message};
    const c = chatOf(path); c.botMsg = null;
    notice(path, `ADF 已更新到 ${e.tag}。這個專案的 AI 連線已關閉，下一則訊息會開始新的對話。` +
                 (e.changes ? `本機有 ${e.changes} 個檔案變更，請提交到 git（建議訊息：${e.commit_message}）。` : ''));
  } else notice(path, `⚠ ADF 更新沒有完成（${e.tag}）。完整記錄：${e.log}`);
  loadVersion(path);
  if (path === current) { setState(chatOf(path).state); loadStatus(true); loadGlossary(); loadGit(); }
  renderProjects();
  if (!mine) return;
  upJob.running = false;
  const RES = {
    ok: '✅ 已更新到 <b></b>，並通過 VERIFY。',
    restored: '⚠ 更新失敗，官方腳本已自動還原成更新前的版本。',
    restore_failed: '❌ 更新失敗，而且自動還原沒有完成。請立刻找工程師處理（記錄中有備份位置），先不要提交這些變更。',
    not_started: '⚠ 無法開始更新（下載或啟動官方腳本失敗），專案沒有被修改。',
    failed: '⚠ 更新沒有完成。官方腳本在寫入前停止，或已自動還原；請看記錄最後幾行。',
  };
  const f = frag(`<p>${RES[e.outcome] || RES.failed}</p>`);
  if (e.ok) {
    f.querySelector('b').textContent = e.tag;
    f.append(frag(`<p>接下來：請把 <code>skills-lock.json</code> 與 Skill 目錄提交到 git${e.changes ? `（本機有 ${e.changes} 個檔案變更）` : ''}，App 不代為提交。建議的提交訊息：</p><div class="cmd"><code></code><button type="button">複製</button></div>`));
    f.querySelector('.cmd code').textContent = e.commit_message;
    const b = f.querySelector('.cmd button'); b.onclick = () => copyPlain(e.commit_message, b);
  }
  const lp = frag('<p class="mute">完整記錄：<span></span></p>'); lp.querySelector('span').textContent = e.log || ''; f.append(lp);
  upDialog({title: e.ok ? 'ADF 已更新' : '更新 ADF：沒有完成', body: null, result: f,
            buttons: [['開啟記錄資料夾', () => api().open_update_logs()], ['關閉', () => { $('updDlg').close(); upJob = null; }, 'primary']]});
}
function reasonList(reasons) {
  const ul = document.createElement('ul'); ul.className = 'up-reasons';
  for (const r of reasons || []) {
    const li = document.createElement('li'); li.textContent = r.text;
    if (r.detail) { const pre = document.createElement('pre'); pre.textContent = r.detail; li.appendChild(pre); }
    ul.appendChild(li);
  }
  return ul;
}
async function startInstall(path, tag) {
  const p = S.projects.find(x => x.path === path);
  upDialog({title: '安裝 ADF：檢查中…', body: frag('<p class="mute">確認角色、目前沒有 AI 在處理，以及 node、npx、git 等工具與專案狀態…</p>'), log: false, result: false, buttons: [['取消', () => $('updDlg').close()]]});
  const chk = await api().adf_install_check(path, tag);
  if (!chk.ok) {
    const f = frag('<p>目前不能安裝，原因：</p>'); f.append(reasonList(chk.reasons));
    f.append(frag('<p class="mute">處理後再按一次安裝。如果不確定怎麼處理，請把這個畫面給工程師看。</p>'));
    upDialog({title: '安裝 ADF：目前不能安裝', body: f, buttons: [['關閉', () => $('updDlg').close(), 'primary']]});
    return;
  }
  const f = frag(`<div class="up-proj mute"></div><div class="up-ver">安裝 ADF <b class="tv"></b></div>
    <ul class="up-list">
      <li>會寫入：<code>.claude/skills/</code>、<code>skills-lock.json</code>、<code>.adf/</code>。<b>不會寫</b> <code>standards/</code>、<code>modules/</code>、<code>CLAUDE.md</code>、<code>AGENTS.md</code>。</li>
      <li>執行 ADF 官方安裝腳本（下載自 <span class="tg"></span> 版本），一律安裝成 Claude Code 用的實體檔案（不建立符號連結）。過程需要網路（GitHub 與 npm），約需一到數分鐘。</li>
      <li>安裝中不能取消；失敗時腳本不會自動還原，會留下需要工程師處理的檔案。</li>
      <li><b>安裝結果要提交進版控，全團隊共用</b>；App 不代為提交。</li>
      <li>安裝後這個專案的 AI 對話會重新開始（Skill 已改變）。</li>
    </ul>`);
  f.querySelector('.up-proj').textContent = `專案：${p?.name || ''}`;
  f.querySelector('.tv').textContent = tag; f.querySelector('.tg').textContent = tag;
  upDialog({title: '安裝 ADF', body: f, log: false, result: false,
            buttons: [['取消', () => $('updDlg').close()], [`安裝 ADF ${tag}`, () => runInstall(path, tag), 'primary']]});
}
async function runInstall(path, tag) {
  upDialog({title: `安裝 ADF ${tag}`, body: frag('<p class="mute">再次檢查後開始執行…</p>'), log: 'reset', result: false, buttons: [['安裝中…', null]]});
  $('upActs').querySelector('button').disabled = true;
  upJob = {path, tag, running: true, kind: 'install'};
  updating[path] = true; renderProjects(); if (path === current) setState(chatOf(path).state);
  const r = await api().adf_install(path, tag);
  if (!r.ok) {
    upJob = null; delete updating[path]; renderProjects(); if (path === current) setState(chatOf(path).state);
    const f = frag('<p>沒有執行安裝：</p>'); f.append(reasonList(r.reasons));
    upDialog({title: '安裝 ADF：沒有執行', body: f, log: false, buttons: [['關閉', () => $('updDlg').close(), 'primary']]});
    return;
  }
  upJob.job = r.job;
  $('upBody').innerHTML = '<p class="up-run">安裝中，請不要關閉 App…</p>';
  notice(path, `開始安裝 ADF ${tag}（安裝期間暫停送出訊息）。`);
}
function installEnd(e, mine) {
  const path = e.project;
  if (e.ok) {
    updateDone[path] = {tag: e.tag, msg: e.commit_message, install: true};
    chatOf(path).botMsg = null;
    notice(path, `ADF ${e.tag} 已安裝。這個專案的 AI 連線已關閉，下一則訊息會開始新的對話。` +
                 (e.changes ? `本機有 ${e.changes} 個檔案變更，請提交到 git（建議訊息：${e.commit_message}）。` : ''));
  } else if (e.outcome === 'partial') notice(path, `⚠ ADF 安裝沒有完成（${e.tag}），專案留下一部分檔案，請先不要提交，並請工程師還原。完整記錄：${e.log}`);
  else if (e.outcome === 'failed') notice(path, `⚠ ADF 安裝過程中發生錯誤（${e.tag}），不確定專案有沒有被修改，請先不要提交並檢查 git status。${e.error ? '錯誤：' + e.error + '。' : ''}完整記錄：${e.log || '（無）'}`);
  else notice(path, `⚠ ADF 沒有安裝（${e.tag}）。完整記錄：${e.log}`);
  if (path === current) { setState(chatOf(path).state); loadStatus(); loadGlossary(); loadGit(); }
  renderProjects();
  if (!mine) return;
  upJob.running = false;
  const eng = S.settings.role === 'dev', f = document.createDocumentFragment();
  const para = (t, cls) => { const p = document.createElement('p'); if (cls) p.className = cls; p.textContent = t; f.append(p); return p; };
  if (e.ok) {
    para(`✅ 已安裝 ADF ${e.tag}。`);
    para(`接下來：請把 .claude/skills/、skills-lock.json 與 .adf/ 提交進版控，全團隊共用${e.changes ? `（本機有 ${e.changes} 個檔案變更）` : ''}，App 不代為提交。建議的提交訊息：`);
    const row = document.createElement('div'); row.className = 'cmd'; const code = document.createElement('code'), b = document.createElement('button');
    code.textContent = e.commit_message; b.type = 'button'; b.textContent = '複製'; b.onclick = () => copyPlain(e.commit_message, b); row.append(code, b); f.append(row);
    para('可以接著安裝起始規範（之後提供）。', 'mute');
  } else if (e.outcome === 'not_started') {
    para('⚠ 無法開始安裝（下載或啟動官方腳本失敗），專案沒有被修改。');
  } else if (e.outcome === 'partial') {
    para('❌ 安裝沒有完成，專案留下一部分檔案。請先不要提交這些變更，需要工程師先還原。');
    f.append(restoreBox(eng));
  } else if (e.outcome === 'failed') {  // 安裝過程中程式本身出錯：不知道有沒有寫入檔案，不能說「沒有留下檔案」
    para('⚠ 安裝過程中發生錯誤，無法確認專案有沒有被修改。請先不要提交，並確認這個專案進度分頁的版本列與 git status（若有留下 adf-* Skill，版本列會顯示「ADF 安裝未完成」）。');
    const er = document.createElement('pre'); er.textContent = e.error || '（沒有錯誤訊息）'; f.append(er);
  } else {
    para('⚠ 官方安裝腳本拒絕安裝，沒有留下任何檔案。腳本最後的輸出：');
    const pre = document.createElement('pre'); pre.textContent = $('upLog').textContent.trim().split('\n').slice(-12).join('\n'); f.append(pre);
  }
  para(`完整記錄：${e.log || ''}`, 'mute');
  upDialog({title: e.ok ? 'ADF 已安裝' : '安裝 ADF：沒有完成', body: null, result: f,
            buttons: [['開啟記錄資料夾', () => api().open_update_logs()], ['關閉', () => { $('updDlg').close(); upJob = null; }, 'primary']]});
}
function copyPlain(text, btn) {
  const done = () => { const t = btn.textContent; btn.textContent = '已複製'; setTimeout(() => btn.textContent = t, 1500); };
  if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done)); else fallbackCopy(text, done);
}

// ---------- Git ----------
async function loadGit() {
  const path = current, box = $('tab-git');
  const keep = new Set([...box.querySelectorAll('.pick:checked')].map(x => x.dataset.rel)); box.innerHTML = '<p class="mute">讀取中…</p>';
  const g = await api().git_changes(path); if (path !== current) return;
  if (g.git_missing) { box.innerHTML = '<p class="mute">這台電腦找不到 Git，無法顯示版本紀錄。安裝後再重新整理。</p>'; return; }
  if (!g.git) { box.innerHTML = '<p class="mute">這個資料夾不是 Git repository。可以用左上角「Clone 專案」從遠端下載。</p>'; return; }
  if (g.error) { box.innerHTML = '<p></p>'; box.querySelector('p').textContent = '⚠ ' + g.error; return; }
  const sync = g.upstream ? (g.behind ? `遠端有 ${g.behind} 個新提交` : '') + (g.ahead ? `${g.behind ? '；' : ''}本機有 ${g.ahead} 個提交還沒推送` : '') || '與遠端一致（以上次檢查為準）' : '沒有追蹤遠端分支';
  box.innerHTML = `<div class="git-kv"><div><span>遠端</span><span class="r"></span></div><div><span>分支</span><span class="b"></span></div>
      <div><span>同步</span><span>${esc(sync)}</span></div><div><span>本機修改</span><span>${g.change_count} 個檔案</span></div></div>
    <div class="btnrow"><button id="gFetch">檢查遠端更新</button><button id="gPull" class="${g.behind ? 'primary' : ''}">拉取最新內容</button></div>
    <p class="mute">「拉取」只做安全的快轉更新；本機有衝突時會停下來，請工程師協助。提交與推送請 AI 協助，每次都會先問你。</p>
    <div id="gNagBox"></div>
    ${g.change_count ? `<h4 style="margin:12px 0 4px">本次異動（尚未提交 ${g.change_count} 個檔案）</h4><div class="chg-acts"><button type="button" id="gAskAll">請 AI 說明這些變更</button><button type="button" id="gBring" title="把檔案清單放進對話輸入框，不會自動送出">全部帶入</button></div><div class="chg-list"></div>` : ''}
    <div id="gUpd"></div>
    <h4 style="margin:12px 0 4px">最近的提交（誰改了什麼）</h4><div id="commits"></div>`;
  const ud = updateDone[path];
  if (ud && g.change_count) {
    $('gUpd').className = 'upd-commit';
    $('gUpd').innerHTML = ud.install
      ? `<b>ADF ${esc(ud.tag)} 已安裝，還沒提交</b><p class="mute">請把 .claude/skills/、skills-lock.json 與 .adf/ 提交進版控，全團隊共用（App 不代為提交）。建議的提交訊息：</p>`
      : `<b>ADF 已更新到 ${esc(ud.tag)}，還沒提交</b><p class="mute">請提交 skills-lock.json 與 Skill 目錄，團隊拉取後才會一致（App 不代為提交）。建議的提交訊息：</p>`;
    $('gUpd').innerHTML += `<div class="cmd"><code></code><button type="button">複製</button></div>`;
    $('gUpd').querySelector('code').textContent = ud.msg;
    const b = $('gUpd').querySelector('button'); b.onclick = () => copyPlain(ud.msg, b);
  }
  box.querySelector('.r').textContent = g.remote || '（無）'; box.querySelector('.b').textContent = g.branch;
  if (g.change_count) { const l = box.querySelector('.chg-list'); renderChanges(path, g, l); l.querySelectorAll('.pick').forEach(x => { if (keep.has(x.dataset.rel)) x.checked = true; }); refreshBringBtn(l); }
  renderGitNag(path, g, $('gNagBox'), true);
  for (const c of g.commits) {
    const d = document.createElement('div'); d.className = 'commit'; d.innerHTML = '<div class="s"></div><small></small>';
    d.querySelector('.s').textContent = c.subject; d.querySelector('small').textContent = `${c.author}・${c.date}・${c.hash}`;
    $('commits').appendChild(d);
  }
  $('gFetch').onclick = async () => { $('gFetch').disabled = true; const r = await api().git_fetch(path); if (!r.ok) alert(r.error); loadGit(); };
  $('gPull').onclick = async () => {
    $('gPull').disabled = true; const r = await api().git_pull(path);
    if (!r.ok) alert(r.error); else notice(path, '已拉取最新內容。' + (r.log ? '\n' + r.log : ''));
    loadGit(); loadStatus(true);
  };
}

// ---------- 本次異動與提交／推送提醒 ----------
const CHG_CLASS = {'?': 'new', A: 'new', M: 'mod', D: 'del', R: 'mod', C: 'new', U: 'conf', T: 'mod'};
function renderChanges(path, g, list) {
  list.innerHTML = '';
  for (const c of g.files) {
    const row = document.createElement('div'); row.className = 'chg';
    row.innerHTML = '<input type="checkbox" class="pick"><span class="tag"></span><span class="nm"></span><button type="button" class="link df">差異</button>';
    row.querySelector('.pick').title = '勾選後按「帶入對話」'; row.querySelector('.pick').onchange = () => refreshBringBtn(list);
    row.querySelector('.pick').dataset.rel = c.rel; row.querySelector('.pick').dataset.code = c.code;
    row.querySelector('.tag').textContent = c.label; row.querySelector('.tag').classList.add(CHG_CLASS[c.code] || 'mod');
    const nm = row.querySelector('.nm'); nm.textContent = c.rel + (c.orig ? `（原：${c.orig}）` : ''); nm.title = c.rel;
    if (c.code === 'D') nm.classList.add('gone');
    nm.onclick = () => openDoc(path, c.rel, c.code === 'D' ? {mode: 'diff'} : {});
    row.querySelector('.df').onclick = () => openDoc(path, c.rel, {mode: 'diff'});
    list.appendChild(row);
  }
  if (g.change_count > g.files.length) list.insertAdjacentHTML('beforeend', `<p class="mute">只列出前 ${g.files.length} 個。</p>`);
  $('gBring').onclick = () => {
    const picked = [...list.querySelectorAll('.pick:checked')], all = [...list.querySelectorAll('.pick')];
    bringToChat(bringFilesText((picked.length ? picked : all).map(x => ({rel: x.dataset.rel, code: x.dataset.code}))));
  };
  $('gAskAll').onclick = async () => {
    const b = $('gAskAll'); b.disabled = true; b.textContent = '讀取差異中…';
    const diffs = [];
    for (const c of g.files.slice(0, 30)) { const x = await api().git_diff(path, c.rel); if (x.changed && !x.binary) diffs.push(x); }
    b.disabled = false; b.textContent = '請 AI 說明這些變更';
    if (diffs.length) askDiff(diffs); else alert('沒有可以說明的文字差異');
  };
}

function refreshBringBtn(list) {
  const n = list.querySelectorAll('.pick:checked').length;
  $('gBring').textContent = n ? `帶入對話（${n}）` : '全部帶入';
}

const COMMIT_PROMPT = '請協助我提交目前的變更：\n1. 用 git status 與 git diff 說明每個檔案改了什麼（白話），標出可能不該提交的檔案（暫存檔、個人設定、帳號密碼、大型產出物）。\n' +
  '2. 列出建議要提交的檔案與提交訊息（繁體中文，第一行 50 字以內）。\n3. 等我確認後，只用 git add 加入清單中的檔案，再 git commit。不要推送、不要修改檔案內容。';
const PUSH_PROMPT = '請協助我把本機的提交推送到遠端：\n1. 說明目前分支、遠端與追蹤分支，以及還沒推送的提交（git log @{u}..HEAD；沒有追蹤分支時說明會建立哪個遠端分支）。\n' +
  '2. 如果遠端有新的提交或本機還有未提交的修改，先說明並建議怎麼處理，不要強制推送。\n3. 等我確認後再執行 git push（不可使用 --force），完成後回報結果。';
const nagSnooze = {};  // 專案 → 已按「稍後」時的狀態；狀態改變才再提醒
const nagKey = g => `${g.branch}:${g.change_count}:${g.ahead}:${(g.commits?.[0] || {}).hash || ''}`;
function nagText(g) {
  const parts = [];
  if (g.change_count) parts.push(`${g.change_count} 個檔案尚未提交`);
  if (g.ahead) parts.push(`${g.ahead} 個提交尚未推送`);
  else if (!g.upstream && g.remote && (g.commits || []).length && !g.change_count) parts.push(`分支 ${g.branch} 還沒有推送到遠端`);
  return parts.join('・');
}
function renderGitNag(path, g, box, inGitTab) {
  if (!box) return;
  const text = g && g.git && !g.error ? nagText(g) : '';
  if (!text || (!inGitTab && nagSnooze[path] === nagKey(g))) { box.hidden = true; box.innerHTML = ''; return; }
  box.hidden = false; box.className = 'git-nag';
  box.innerHTML = '<span class="t"></span><span class="acts"></span>';
  box.querySelector('.t').textContent = `⚠ ${text}。` + (g.change_count ? '提交後團隊才看得到，推送前也請確認內容。' : '推送後團隊才拉得到。');
  const acts = box.querySelector('.acts');
  const btn = (label, fn, primary) => { const b = document.createElement('button'); b.type = 'button'; b.textContent = label; if (primary) b.className = 'primary'; b.onclick = fn; acts.appendChild(b); };
  if (!inGitTab) btn('查看變更', () => { showTab('git'); loadGit(); });
  const busy = () => chats[path]?.busy ? (alert('AI 正在處理其他訊息，請稍後再試'), true) : false;
  if (g.change_count) btn('請 AI 協助提交', () => { if (!busy()) send(COMMIT_PROMPT); }, true);
  if (g.remote && !(g.gitlab && g.detached) && (g.ahead || (!g.upstream && !g.change_count)))
    g.gitlab ? btn('推送到 GitLab', () => openPush(path), !g.change_count) : btn('請 AI 協助推送', () => { if (!busy()) send(PUSH_PROMPT); }, !g.change_count);
  if (!inGitTab) btn('稍後', () => { nagSnooze[path] = nagKey(g); box.hidden = true; });
}
async function refreshGitNag(path) {
  if (!path) return;
  const g = await api().git_changes(path);
  if (path === current) renderGitNag(path, g, $('gitNag'), false);
}

// ---------- 連結（設計 12.6）----------
// 候選：md 連結（a.lnk-c）、行內程式碼與一般文字中的網址或檔案路徑。由 Python 批次確認存在且在專案內才變成可點擊。
const URL_RE = /\b(?:https?:\/\/|mailto:)[^\s<>（）「」『』，。；、]+/g;
const PATH_RE = /(?:\.{1,2}\/)?(?:[\p{L}\p{N}_@.-]+\/)+[\p{L}\p{N}_@.-]+(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)?|[\p{L}\p{N}_@-][\p{L}\p{N}_@.-]*\.(?:md|markdown|ya?ml|json|java|kt|sql|jsp|jsx?|tsx?|mjs|cjs|py|go|cs|rb|php|vue|html?|css|scss|xml|properties|gradle|toml|ini|cfg|conf|txt|csv|log|sh|ps1|bat|cmd|env|feature)(?::\d+(?:-\d+)?)?/gu;
const count = (s, c) => s.split(c).length - 1;
function trimTail(t) {  // 去掉句尾標點；「)」只在括號不成對時去掉（維基百科這類網址的括號要保留）
  for (;;) {
    let s = t.replace(/[.,:;!?'"）\]]+$/, '');
    if (s.endsWith(')') && count(s, '(') < count(s, ')')) s = s.slice(0, -1);
    if (s === t) return t;
    t = s;
  }
}
function scanText(text) {
  const hits = [];
  for (const re of [URL_RE, PATH_RE]) {
    re.lastIndex = 0; let m;
    while ((m = re.exec(text))) {
      const t = trimTail(m[0]); if (!t || /^\d/.test(t) && !t.includes('/')) continue;
      if (!hits.some(h => m.index < h.i + h.t.length && h.i < m.index + t.length)) hits.push({i: m.index, t});
    }
  }
  return hits.sort((a, b) => a.i - b.i);
}
const REVEAL_TEXT = '在 Finder／檔案總管中顯示';
function linkTitle(r) {
  if (r.kind === 'url') return r.url.startsWith('mailto:') ? `用郵件程式寫信給 ${r.url.slice(7)}` : `用瀏覽器開啟：${r.url}`;
  if (r.kind === 'anchor') return `跳到本文件的「${r.anchor}」`;
  if (r.kind === 'deleted') return `這次異動中刪除了 ${r.rel}：點一下看刪掉的內容`;
  if (r.viewer === 'dir') return `${REVEAL_TEXT}：${r.rel}`;
  if (r.viewer === 'blocked') return `${r.reason || '不會開啟這個檔案'}（${r.rel}）`;
  return `開啟 ${r.rel}${r.line ? ' 第 ' + r.line + ' 行' : ''}` + (r.guessed ? `（依檔名找到${r.alts?.length ? `；另有 ${r.alts.length} 個同名檔案：${r.alts.join('、')}` : ''}）` : '');
}
function makeLink(el, path, r) {
  el.classList.add('lnk'); el.dataset.project = path; el.dataset.link = JSON.stringify(r); el.title = linkTitle(r);
  if (r.kind === 'url') el.classList.add('ext');
  if (r.viewer === 'blocked') el.classList.add('blocked');
}

async function linkify(root, path, base) {
  if (!root || !path) return;
  const inDoc = !!root.closest('.md-doc, .doc-pv');
  const cands = [];
  root.querySelectorAll('a.lnk-c').forEach(a => cands.push({el: a, t: a.dataset.href, kind: 'a'}));
  root.querySelectorAll('code').forEach(c => {
    if (c.closest('pre, a, .lnk')) return;
    const t = trimTail(c.textContent.trim()); const h = scanText(t);
    if (h.length === 1 && h[0].i === 0 && h[0].t === t) cands.push({el: c, t, kind: 'code'});
  });
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT); const nodes = [];
  while (walker.nextNode()) { const n = walker.currentNode; if (!n.parentElement.closest('pre, code, a, .lnk, .term')) nodes.push(n); }
  for (const n of nodes) {
    const hits = scanText(n.nodeValue); if (!hits.length) continue;
    const frag = document.createDocumentFragment(); let last = 0;
    for (const h of hits) {
      frag.append(n.nodeValue.slice(last, h.i));
      const sp = document.createElement('span'); sp.textContent = h.t; frag.append(sp);
      cands.push({el: sp, t: h.t, kind: 'text'}); last = h.i + h.t.length;
    }
    frag.append(n.nodeValue.slice(last)); n.replaceWith(frag);
  }
  root.querySelectorAll('img.mdimg[data-src]').forEach(async img => {
    const r = await api().read_image(path, img.dataset.src, base || null);
    if (r.src) { img.src = r.src; return; }
    const sp = document.createElement('span'); sp.textContent = `［${r.url ? '網路圖片' : '圖片'}：${img.alt || img.dataset.src}］`;
    if (r.url) { makeLink(sp, path, {kind: 'url', url: r.url}); sp.title = `App 不載入網路圖片（避免被追蹤）。點一下用瀏覽器開啟：${r.url}`; }
    img.replaceWith(sp);
  });
  if (!cands.length) return;
  const res = await api().resolve_links(path, [...new Set(cands.map(c => c.t))], base || null);
  for (const c of cands) {
    const r = res[c.t] || {kind: 'missing'};
    if (r.kind === 'url' || r.kind === 'file' || r.kind === 'deleted' || (r.kind === 'anchor' && inDoc)) { makeLink(c.el, path, r); if (r.kind === 'deleted') c.el.classList.add('gone'); }
    else if (c.kind === 'a') {
      const sp = document.createElement('span'); sp.className = 'dead'; sp.textContent = c.el.textContent;
      sp.title = {outside: '不在專案資料夾內，不能開啟', invalid: '不支援的連結', anchor: '同一份文件內的連結，在文件檢視器中才能使用'}[r.kind] || `找不到檔案：${c.t}`;
      c.el.replaceWith(sp);
    }
  }
}

async function openLink(el) {
  const r = JSON.parse(el.dataset.link), path = el.dataset.project;
  if (r.kind === 'url') { const x = await api().open_external(r.url); if (!x.ok) alert(x.error || '無法開啟連結'); return; }
  if (r.kind === 'anchor') { scrollToAnchor(el.closest('.md-doc, .doc-pv'), r.anchor); return; }
  if (r.kind === 'deleted') return openDoc(path, r.rel, {mode: 'diff'});
  if (r.viewer === 'md' || r.viewer === 'text') return openDoc(path, r.rel, {line: r.line, anchor: r.anchor});
  if (r.viewer === 'dir') return api().reveal_in_folder(path, r.rel);
  if (r.viewer === 'blocked') return blockedFile(path, r.rel, r.reason);
  const x = await api().open_with_system(path, r.rel);
  if (!x.ok) x.blocked ? blockedFile(path, r.rel, x.error) : alert(x.error || '無法開啟');
}
function blockedFile(path, rel, reason) {
  if (confirm(`${reason || 'App 不會開啟這個檔案。'}\n\n${rel}\n\n要${REVEAL_TEXT}它的位置嗎？（只顯示位置，不會開啟或執行）`)) api().reveal_in_folder(path, rel);
}

// ---------- 文件檢視器：預覽／編輯／並排／原始內容（設計 12.6）----------
// tab：{rel, data, mode, line, anchor, draft（編輯中的內容；null＝沒有修改）, approvedOk, lastSave, note}
const docState = {};  // path → {tabs, active, collapsed}
const docsOf = path => docState[path] || (docState[path] = {tabs: [], active: -1, collapsed: false});
const dirOf = rel => rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : '.';
const activeTab = () => { const st = current && docState[current]; return st && st.tabs[st.active]; };
const isDirty = t => t && t.draft !== null && t.draft !== undefined && t.draft !== t.data.text;
const dirtyTabs = path => (docState[path]?.tabs || []).filter(isDirty);
const MODE_TEXT = {preview: '預覽', edit: '編輯', split: '並排', source: '原始內容'};
let lastPanelTab = 'status';

async function openDoc(path, rel, opt = {}) {
  const st = docsOf(path); let i = st.tabs.findIndex(t => t.rel === rel);
  if (i >= 0 && isDirty(st.tabs[i])) {  // 編輯中的分頁不重新讀檔，避免蓋掉修改
    Object.assign(st.tabs[i], {line: opt.line || null, anchor: opt.anchor || null});
    st.active = i; st.collapsed = false; renderDoc(); return;
  }
  let data = await api().read_file(path, rel);
  if (data.error && opt.mode === 'diff') {  // 已刪除的檔案：只能看差異
    data = {rel, name: rel.split('/').pop(), viewer: 'text', text: '', deleted: true, git_change: '刪除', can_system_open: false};
  }
  if (data.error) { alert(data.error); return; }
  if (opt.mode === 'diff' && !('text' in data)) data = {...data, text: '', diff_only: true};
  if (data.too_large || !('text' in data)) {
    if (data.viewer === 'blocked' || !data.can_system_open) return blockedFile(path, rel, data.reason);
    if (confirm(`${rel} ${data.too_large ? '超過 2 MB' : '不是文字檔'}，要用預設程式開啟嗎？`)) api().open_with_system(path, rel);
    return;
  }
  const tab = {rel: data.rel || rel, data, line: opt.line || null, anchor: opt.anchor || null, draft: null,
               mode: opt.mode === 'diff' ? 'diff' : (data.viewer === 'md' && !opt.line ? 'preview' : 'source')};
  if (i >= 0) { tab.approvedOk = st.tabs[i].approvedOk; tab.lastSave = st.tabs[i].lastSave; st.tabs[i] = tab; }
  else { st.tabs.push(tab); i = st.tabs.length - 1; }
  st.active = i; st.collapsed = false; renderDoc();
}

function tabLabels(tabs) {  // 同名檔案加上層資料夾，直到可以分辨
  const parts = tabs.map(t => t.rel.split('/'));
  const depth = tabs.map(() => 1);
  for (let round = 0; round < 6; round++) {
    const labels = parts.map((p, i) => p.slice(-depth[i]).join('/'));
    let changed = false;
    labels.forEach((l, i) => { if (labels.filter(x => x === l).length > 1 && depth[i] < parts[i].length) { depth[i]++; changed = true; } });
    if (!changed) return labels;
  }
  return parts.map((p, i) => p.slice(-depth[i]).join('/'));
}

function panelNav(open) {
  const nav = $('panel').querySelector('.tabs');
  nav.querySelectorAll('button[data-tab]').forEach(b => b.classList.toggle('on', !open && b.dataset.tab === lastPanelTab));
  $('docTabBtn').classList.toggle('on', open);
  return nav;
}

function renderDoc() {
  const st = current && docState[current], box = $('doc');
  const n = st ? st.tabs.length : 0, dirty = current ? dirtyTabs(current).length : 0;
  $('docTabBtn').hidden = !n; $('docCount').textContent = n ? (dirty ? `${n}・${dirty} 未存` : n) : '';
  if (!n || st.collapsed) { box.hidden = true; panelNav(false); return; }
  const nav = panelNav(true);
  box.style.top = Math.round(nav.getBoundingClientRect().bottom) + 'px';
  box.hidden = false;
  const tabs = $('docTabs'); tabs.innerHTML = '';
  const labels = tabLabels(st.tabs);
  st.tabs.forEach((t, i) => {
    const b = document.createElement('span'); b.className = 'dtab' + (i === st.active ? ' on' : '') + (isDirty(t) ? ' dirty' : ''); b.title = t.rel;
    b.innerHTML = '<span class="nm"></span><button type="button" title="關閉這份文件">×</button>';
    b.querySelector('.nm').textContent = labels[i]; b.querySelector('.nm').onclick = () => { st.active = i; renderDoc(); };
    b.querySelector('button').onclick = () => closeTab(i);
    tabs.appendChild(b);
  });
  tabs.querySelector('.dtab.on')?.scrollIntoView({block: 'nearest', inline: 'nearest'});
  const t = st.tabs[st.active], body = $('docBody'), d = t.data;
  const path = [t.rel + (d.module ? `（Module：${d.module}）` : '')];
  if (d.encoding_issue) path.push('⚠ 無法判斷編碼，部分文字可能顯示不正確');
  else if (d.encoding && d.encoding !== 'utf-8') path.push(`編碼：${d.encoding_label}`);
  if (d.viewer === 'md' && !d.editable) path.push(`唯讀：${d.readonly_reason}`);
  if (d.review_status === 'APPROVED') path.push('已核准的文件');
  if (d.git_change) path.push(`本機${d.git_change}，尚未提交`);
  if (d.deleted) path.push('這個檔案已刪除，只能看差異');
  $('docPath').textContent = path.join('・');
  const isMd = d.viewer === 'md';
  $('docMode').hidden = false;
  $('docMode').querySelectorAll('button').forEach(b => {
    const m = b.dataset.mode, onlyDiff = d.deleted || d.diff_only;
    b.hidden = m === 'diff' ? !d.git_change && t.mode !== 'diff' : (onlyDiff || (!isMd && m !== 'source'));
    b.classList.toggle('on', m === t.mode);
    const editing = m === 'edit' || m === 'split';
    b.disabled = editing && !d.editable; b.title = b.disabled ? d.readonly_reason || '' : (m === 'diff' ? '與最後一次提交比較' : '');
  });
  const editingMode = t.mode === 'edit' || t.mode === 'split';
  $('docSave').hidden = !isMd || !d.editable; $('docSave').disabled = !isDirty(t);
  $('docUndo').hidden = !t.lastSave?.backup; $('docReview').hidden = !t.lastSave?.diff;
  $('docSys').disabled = !d.can_system_open; $('docSys').title = d.can_system_open ? '用這台電腦的預設程式開啟' : (d.reason || '這種檔案類型不會從 App 用系統程式開啟');
  renderNote(t);
  body.innerHTML = ''; body.scrollTop = 0; body.className = 'doc-body' + (t.mode === 'split' ? ' split' : '');
  if (t.mode === 'diff') {
    renderDiff(t, body);
  } else if (t.mode === 'preview') {
    const art = renderPreview(t.draft ?? d.text, t); body.appendChild(art);
    if (t.anchor && !scrollToAnchor(art, t.anchor)) t.anchor = null;
  } else if (editingMode) {
    const ta = document.createElement('textarea'); ta.className = 'doc-edit'; ta.spellcheck = false;
    ta.value = t.draft ?? d.text; ta.setAttribute('aria-label', `編輯 ${t.rel}`);
    body.appendChild(ta);
    let pv = null, timer = null;
    if (t.mode === 'split') { pv = document.createElement('div'); pv.className = 'doc-pv'; pv.appendChild(renderPreview(ta.value, t)); body.appendChild(pv); }
    ta.oninput = () => {
      t.draft = ta.value; refreshDirty(t);
      if (pv) { clearTimeout(timer); timer = setTimeout(() => { const top = pv.scrollTop; pv.innerHTML = ''; pv.appendChild(renderPreview(ta.value, t)); pv.scrollTop = top; }, 300); }
    };
    if (t.line) { const pos = ta.value.split('\n').slice(0, t.line - 1).join('\n').length; ta.setSelectionRange(pos, pos); }
    requestAnimationFrame(() => ta.focus({preventScroll: !!t.line}));
  } else {
    const pre = document.createElement('div'); pre.className = 'src';
    const frag = document.createDocumentFragment();
    (t.draft ?? d.text).split('\n').forEach((line, i) => {
      const r = document.createElement('div'); r.className = 'ln'; r.dataset.n = i + 1; r.textContent = line || ' ';
      frag.appendChild(r);
    });
    pre.appendChild(frag); body.appendChild(pre);
    if (t.line) {
      const r = pre.children[t.line - 1];
      if (r) { r.classList.add('hl'); requestAnimationFrame(() => r.scrollIntoView({block: 'center'})); }
    }
  }
}

// ---- 差異（與最後一次提交比較）----
async function renderDiff(t, body) {
  const path = current;
  if (!t.diff) {
    body.innerHTML = '<p class="mute">讀取差異中…</p>';
    t.diff = await api().git_diff(path, t.rel);
    if (path !== current || activeTab() !== t || t.mode !== 'diff') return;
  }
  body.innerHTML = '';
  const g = t.diff;
  if (g.error) { const p = document.createElement('p'); p.textContent = '⚠ ' + g.error; body.appendChild(p); return; }
  const bar = document.createElement('div'); bar.className = 'diff-bar';
  const info = document.createElement('span');
  info.textContent = g.changed ? `${g.label}・+${g.added} 行／−${g.removed} 行${g.truncated ? '（內容過長，只顯示前面部分）' : ''}` : '與最後一次提交相同，沒有變更';
  bar.appendChild(info);
  if (g.changed) {
    const ask = document.createElement('button'); ask.type = 'button'; ask.textContent = '請 AI 說明這個差異';
    ask.onclick = () => askDiff([g]); bar.appendChild(ask);
  }
  const re = document.createElement('button'); re.type = 'button'; re.className = 'link'; re.textContent = '重新整理';
  re.onclick = () => { t.diff = null; renderDoc(); }; bar.appendChild(re);
  body.appendChild(bar);
  if (!g.changed) return;
  if (g.binary) { const p = document.createElement('p'); p.className = 'mute'; p.textContent = '二進位檔案，無法顯示文字差異。'; body.appendChild(p); return; }
  body.appendChild(diffView(g.diff));
}
function diffView(text) {
  const box = document.createElement('div'); box.className = 'diffv';
  const frag = document.createDocumentFragment();
  for (const line of text.split('\n')) {
    if (/^(diff --git|index |--- |\+\+\+ |new file mode|deleted file mode|similarity index|rename (from|to))/.test(line)) continue;
    const r = document.createElement('div');
    r.className = line.startsWith('@@') ? 'hunk' : line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : 'ctx';
    r.textContent = line || ' '; frag.appendChild(r);
  }
  box.appendChild(frag); return box;
}
const DIFF_LIMIT = 12000;
function askDiff(diffs) {  // 把差異帶進對話，請 AI 白話說明（AI 也可以自己再用 git diff 查看）
  if (!current || chats[current]?.busy) { alert('AI 正在處理其他訊息，請稍後再試'); return; }
  let body = '', cut = false;
  for (const g of diffs) {
    const part = `\n### ${g.rel}（${g.label}）\n\`\`\`diff\n${g.diff}\n\`\`\`\n`;
    if (body.length + part.length > DIFF_LIMIT) { cut = true; break; }
    body += part;
  }
  send(`請用白話說明下列變更：每個檔案改了什麼、為什麼可能這樣改、對功能或 ADF 文件（需求、規則、設計、測試）的影響，以及提交前要注意的地方（例如不該提交的檔案、可能遺漏的對應修改）。只說明，不要修改檔案。` +
       (cut ? '\n（差異太長，以下只附部分；其餘請自己用 git diff 查看。）' : '') + '\n' + body);
}

// 標題 id 與錨點用同一個規則（GitHub 式）：小寫、去標點、空白換成 -；比對時完全相等，不用前綴比對
const slug = s => String(s).trim().toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, '').replace(/\s/g, '-').replace(/-+/g, '-');
function renderPreview(src, t) {
  let text = src, fm = '';
  const m = text.match(/^---\n([\s\S]*?)\n---\n?/);
  if (m) { fm = m[1]; text = text.slice(m[0].length); }
  const art = document.createElement('article'); art.className = 'md-doc';
  if (fm) {
    const keys = ['id', 'title', 'status', 'version', 'change_policy'].map(k => [k, (fm.match(new RegExp('^' + k + ':\\s*(.+)$', 'm')) || [])[1]]).filter(x => x[1]);
    const d = document.createElement('details'); d.className = 'fm';
    d.innerHTML = '<summary></summary><pre></pre>';
    d.querySelector('summary').textContent = '文件資訊' + (keys.length ? '：' + keys.map(([k, v]) => `${k} ${v}`).join('・') : '');
    d.querySelector('pre').textContent = fm; art.appendChild(d);
  }
  const div = document.createElement('div'); div.innerHTML = md(text); art.appendChild(div);
  const used = {};
  art.querySelectorAll('h2,h3,h4,h5').forEach(h => {
    let id = slug(h.textContent);
    if (used[id] !== undefined) id += '-' + (++used[id]); else used[id] = 0;
    h.dataset.anchor = id;
  });
  markTerms(art); linkify(art, current, dirOf(t.rel));
  return art;
}
function scrollToAnchor(root, anchor) {
  if (!root || !anchor) return false;
  let want = anchor; try { want = decodeURIComponent(anchor); } catch { /* 保留原字串 */ }
  want = slug(want);
  const h = [...root.querySelectorAll('[data-anchor]')].find(x => x.dataset.anchor === want);
  if (!h) return false;
  root.querySelectorAll('.hl').forEach(x => x.classList.remove('hl'));
  requestAnimationFrame(() => h.scrollIntoView({block: 'start'})); h.classList.add('hl');
  return true;
}

function refreshDirty(t) {
  $('docSave').disabled = !isDirty(t);
  const st = docState[current], el = $('docTabs').children[st.tabs.indexOf(t)];
  if (el) el.classList.toggle('dirty', isDirty(t));
  const n = st.tabs.length, dirty = dirtyTabs(current).length;
  $('docCount').textContent = dirty ? `${n}・${dirty} 未存` : n;
}

function renderNote(t) {
  const box = $('docNote'); box.innerHTML = ''; box.className = 'doc-note';
  const note = t.note; box.hidden = !note;
  if (!note) return;
  box.classList.add(note.kind || 'info');
  const p = document.createElement('span'); p.textContent = note.text; box.appendChild(p);
  if (note.approve) {
    const l = document.createElement('label'); l.innerHTML = '<input type="checkbox"> 我了解，仍要編輯';
    const b = document.createElement('button'); b.type = 'button'; b.textContent = '開始編輯'; b.className = 'primary'; b.disabled = true;
    l.querySelector('input').onchange = ev => { b.disabled = !ev.target.checked; };
    b.onclick = () => { t.approvedOk = true; t.note = null; t.mode = note.approve; renderDoc(); };
    box.append(' ', l, ' ', b);
  }
  const x = document.createElement('button'); x.type = 'button'; x.className = 'link'; x.textContent = '×'; x.title = '關閉提示';
  x.onclick = () => { t.note = null; renderNote(t); }; box.appendChild(x);
}

function setMode(mode) {
  const t = activeTab(); if (!t) return;
  if (mode === 'diff') t.diff = null;  // 每次切到差異都重新讀，避免顯示舊的結果
  if (mode === 'edit' || mode === 'split') {
    if (!t.data.editable) { t.note = {kind: 'warn', text: t.data.readonly_reason || '這個檔案不能在 App 內編輯'}; renderNote(t); return; }
    if (t.data.review_status === 'APPROVED' && !t.approvedOk) {
      t.note = {kind: 'warn', approve: mode, text: '這是已核准（APPROVED）的文件，修改後通常需要重新審查。'}; renderNote(t); return;
    }
  }
  t.mode = mode; renderDoc();
}

function closeTab(i) {
  const st = docState[current], t = st.tabs[i];
  if (isDirty(t) && !confirm(`「${t.data.name}」有未儲存的修改，關閉後修改會遺失。仍要關閉？`)) return;
  st.tabs.splice(i, 1);
  if (st.active >= i) st.active = Math.max(0, st.active - 1);
  if (!st.tabs.length) st.active = -1;
  renderDoc();
}
function closeAllDocs() {
  const st = docState[current]; if (!st?.tabs.length) return;
  const dirty = dirtyTabs(current);
  const msg = `關閉全部 ${st.tabs.length} 份文件？` + (dirty.length ? `\n\n下列文件有未儲存的修改，關閉後會遺失：\n${dirty.map(t => '・' + t.rel).join('\n')}` : '\n\n（之後想看可以從連結再開啟；只想回到進度等分頁請按「收合」）');
  if (!confirm(msg)) return;
  st.tabs = []; st.active = -1; renderDoc();
}

// ---- 差異與確認對話框 ----
function diffDialog({title, msg, diff, buttons}) {
  return new Promise(resolve => {
    const dlg = $('diffDlg');
    $('dfTitle').textContent = title; $('dfMsg').textContent = msg || ''; $('dfMsg').hidden = !msg;
    const pre = $('dfDiff'); pre.innerHTML = ''; pre.hidden = diff === undefined;
    for (const line of (diff || '（沒有差異）').split('\n')) {
      const d = document.createElement('div'); d.textContent = line || ' ';
      if (/^\+(?!\+\+)/.test(line)) d.className = 'add'; else if (/^-(?!--)/.test(line)) d.className = 'del'; else if (/^@@/.test(line)) d.className = 'hunk';
      pre.appendChild(d);
    }
    const acts = $('dfActs'); acts.innerHTML = '';
    for (const b of buttons) {
      const el = document.createElement('button'); el.type = 'button'; el.textContent = b.label;
      if (b.primary) el.className = 'primary'; if (b.danger) el.className = 'danger';
      el.onclick = () => { dlg.onclose = null; dlg.close(); resolve(b.value); };
      acts.appendChild(el);
    }
    dlg.onclose = () => resolve(null);
    dlg.showModal();
  });
}

async function reloadTab(t, keepMode = true) {
  const data = await api().read_file(current, t.rel);
  if (data.error) { alert(data.error); return false; }
  Object.assign(t, {data, draft: null}); if (!keepMode) t.mode = 'preview';
  return true;
}

async function saveDoc(force) {
  const path = current, t = activeTab();
  if (!t || !t.data.editable) return;
  if (!isDirty(t)) { t.note = {text: '沒有需要儲存的修改。'}; renderNote(t); return; }
  if (chatOf(path).busy && S.settings.allow_write &&
      !confirm('AI 正在處理這個專案，而且已允許它修改檔案。你的修改和 AI 的修改可能互相覆蓋。\n\n仍要儲存？')) return;
  if (!force) {
    const df = await api().diff_file(path, t.rel, t.draft);
    if (df.error) { alert(df.error); return; }
    const notes = [];
    if (t.data.mixed_eol) notes.push(`這個檔案原本混用兩種換行，儲存後統一為 ${t.data.eol.toUpperCase()}。`);
    notes.push(`會保留原本的編碼（${t.data.encoding_label}${t.data.bom ? '，含 BOM' : ''}）與換行（${t.data.eol.toUpperCase()}），並把目前的版本備份起來，可以「復原上一版」。App 不會幫你提交（commit）。`);
    const ok = await diffDialog({title: `儲存 ${t.rel}？`, msg: notes.join('\n'), diff: df.diff,
      buttons: [{label: '取消', value: null}, {label: '儲存', value: 'save', primary: true}]});
    if (ok !== 'save') return;
  }
  const r = await api().save_file(path, t.rel, t.draft, t.data.sha, !!force);
  if (r.conflict) return conflictFlow(t, r);
  if (r.error) { alert(r.error); return; }
  const diff = r.diff;
  if (!await reloadTab(t)) return;
  t.lastSave = r.unchanged ? t.lastSave : {diff, backup: r.backup};
  t.note = {kind: 'ok', text: r.unchanged ? '內容和檔案相同，沒有寫入。' : '已儲存（儲存前的版本已備份）。可以「復原上一版」，或「請 AI 檢查這次修改」。'};
  renderDoc();
  if (path === current && !r.unchanged) { notice(path, `已儲存 ${t.rel}（尚未提交到 git）。`); loadStatus(true); loadGit(); }
}

async function conflictFlow(t, r) {
  for (;;) {
    const v = await diffDialog({title: '檔案在你開啟後被改過了',
      msg: `${t.rel} 在你開啟之後，被 AI、git pull 或其他程式修改過。為了不蓋掉別人的修改，這次沒有儲存。`,
      buttons: [{label: '取消', value: null}, {label: '比較差異', value: 'diff'},
                {label: '重新載入（放棄我的修改）', value: 'reload'}, {label: '仍要覆蓋', value: 'force', danger: true}]});
    if (v === 'diff') {
      const df = await api().diff_file(current, t.rel, t.draft);
      await diffDialog({title: '目前檔案（−）與你的修改（＋）的差異', diff: df.diff || '', buttons: [{label: '返回', value: 'back', primary: true}]});
      continue;
    }
    if (v === 'reload') { if (await reloadTab(t)) { t.note = {kind: 'warn', text: '已重新載入目前的檔案內容，你剛才的修改已放棄。'}; renderDoc(); } return; }
    if (v === 'force') return saveDoc(true);
    t.note = {kind: 'warn', text: '尚未儲存：檔案已被其他程式修改。可以再按「儲存」重新選擇處理方式。'}; renderNote(t);
    return;
  }
}

async function undoDoc() {
  const path = current, t = activeTab(); if (!t?.lastSave?.backup) return;
  if (isDirty(t) && !confirm('目前有未儲存的修改，復原後會遺失。仍要復原？')) return;
  if (!confirm(`把 ${t.rel} 復原成上一次儲存前的內容？\n（目前的內容也會先備份，可以再復原回來）`)) return;
  const r = await api().restore_backup(path, t.rel, t.data.sha, false);
  if (r.conflict) { alert('檔案在你儲存之後又被其他程式改過，為了不蓋掉那些修改，沒有復原。請重新載入後再確認。'); return; }
  if (r.error) { alert(r.error); return; }
  await reloadTab(t);
  t.lastSave = {diff: r.diff, backup: null}; t.note = {kind: 'ok', text: '已復原上一版（復原前的內容也已備份）。'};
  renderDoc(); notice(path, `已把 ${t.rel} 復原成上一版（尚未提交到 git）。`); loadStatus(true); loadGit();
}

function reviewDoc() {
  const t = activeTab(); if (!t?.lastSave?.diff) return;
  let diff = t.lastSave.diff; const MAX = 8000;
  if (diff.length > MAX) diff = diff.slice(0, MAX) + '\n…（差異太長，後面省略；完整內容請直接讀檔案）';
  send(`我剛才在 ADF Desktop 修改了 \`${t.rel}\`，請幫我檢查這次修改：有沒有和其他規格、規則或追溯關係不一致的地方、需要同步修改哪些文件、是否需要重新審查。只說明與建議，先不要修改檔案。\n\n\`\`\`diff\n${diff}\n\`\`\``);
}

$('docMode').querySelectorAll('button').forEach(b => b.onclick = () => setMode(b.dataset.mode));
$('docClose').onclick = closeAllDocs;
$('docHide').onclick = () => showTab(lastPanelTab);
$('docTabBtn').onclick = () => { const st = docState[current]; if (st?.tabs.length) { st.collapsed = false; renderDoc(); } };
$('docWide').onclick = () => { const w = $('doc').classList.toggle('wide'); $('docWide').textContent = w ? '縮小' : '放大'; };
$('docSys').onclick = async () => { const t = activeTab(); if (!t) return; const x = await api().open_with_system(current, t.rel); if (!x.ok) blockedFile(current, t.rel, x.error); };
$('docReveal').onclick = () => { const t = activeTab(); if (t) api().reveal_in_folder(current, t.rel); };
$('docSave').onclick = () => saveDoc(false);
$('docUndo').onclick = undoDoc;
$('docReview').onclick = reviewDoc;

// ---------- 右側面板：寬度、展開（設計 13.14.2） ----------
const PANEL_MIN = 320, PANEL_SIDE = 240, PANEL_CHAT_MIN = 360;
const panelMax = () => Math.max(PANEL_MIN, innerWidth - PANEL_SIDE - PANEL_CHAT_MIN);
const clampPanel = w => Math.max(PANEL_MIN, Math.min(panelMax(), Math.round(Number.isFinite(Number(w)) && w !== null && w !== '' ? Number(w) : 390)));
let panelW = 390;  // 想要的寬度（視窗太小時只是暫時縮小顯示，不改掉偏好）
function applyPanelWidth(w, remember = true) { if (remember) { const n = Number(w); panelW = Number.isFinite(n) && w !== null && w !== '' ? Math.max(PANEL_MIN, Math.min(2000, Math.round(n))) : 390; } document.documentElement.style.setProperty('--panel-w', clampPanel(panelW) + 'px'); }
addEventListener('resize', () => applyPanelWidth(panelW, false));
(() => {
  const h = $('panelResize');
  h.onpointerdown = ev => {
    if (ev.button !== 0) return;
    ev.preventDefault(); try { h.setPointerCapture(ev.pointerId); } catch (_) { /* 沒有真實指標（自動測試） */ } h.classList.add('drag');
    h.onpointermove = e => applyPanelWidth(clampPanel(innerWidth - e.clientX));
    const end = async e => {
      h.onpointermove = h.onpointerup = h.onpointercancel = null; h.classList.remove('drag');
      try { h.releasePointerCapture(e.pointerId); } catch (_) { /* 已釋放 */ }
      await saveSettings({panel_width: clampPanel(panelW)});
    };
    h.onpointerup = end; h.onpointercancel = end;
  };
})();
function setPanelWide(on) {
  document.body.classList.toggle('panel-wide', on);
  $('panelExpand').textContent = on ? '⤡ 還原' : '⤢ 展開';
  $('panelExpand').title = on ? '還原右側面板寬度（Esc）' : '展開右側面板，佔滿對話區（Esc 還原）';
}
$('panelExpand').onclick = () => setPanelWide(!document.body.classList.contains('panel-wide'));
document.addEventListener('keydown', ev => {
  // 不搶其他 Esc：對話框開著、Skill 選單（輸入框已處理並 preventDefault）時不動作
  if (ev.key !== 'Escape' || ev.defaultPrevented || ev.isComposing || ev.keyCode === 229 || !document.body.classList.contains('panel-wide')) return;
  if (document.querySelector('dialog[open]') || !$('skillMenu').hidden) return;
  setPanelWide(false);
});

// ---------- 帶入對話（只改輸入框，不送出；設計 13.14.3） ----------
const BRING_LABEL = {'?': '新增', A: '新增', C: '新增', D: '刪除'};
function bringFilesText(files) {
  return '請協助處理下列檔案（目前的修改見 git diff）：\n' + files.map(f => `- @${f.rel}（${BRING_LABEL[f.code] || '修改'}）`).join('\n');
}
function bringToChat(text) {
  if (!current) return;
  if (document.body.classList.contains('panel-wide')) setPanelWide(false);
  if ($('doc').classList.contains('wide')) $('docWide').click();
  const i = $('input'), old = i.value.replace(/\s+$/, '');
  i.value = old ? old + '\n\n' + text : text;
  skillMenuClose(); i.focus(); i.setSelectionRange(i.value.length, i.value.length); i.scrollTop = i.scrollHeight;
}
const BRING_QUOTE_MAX = 4000;
function docSelectionRange(t) {  // → {text, from, to}（行號 1 起算；算不出來時 from 為 null）；沒有選取回 null
  const full = String(t.draft ?? t.data.text ?? '').replace(/\r\n?/g, '\n');
  const ta = $('docBody').querySelector('textarea.doc-edit');
  const lineAt = pos => full.slice(0, pos).split('\n').length;
  if (ta && document.activeElement === ta && ta.selectionStart !== ta.selectionEnd) {
    const text = ta.value.slice(ta.selectionStart, ta.selectionEnd).replace(/\r\n?/g, '\n');
    return {text, from: lineAt(ta.selectionStart), to: lineAt(ta.selectionEnd - (text.endsWith('\n') ? 1 : 0))};
  }
  const sel = getSelection();
  if (!sel || sel.isCollapsed || !$('docBody').contains(sel.anchorNode) || !$('docBody').contains(sel.focusNode)) return null;
  let text = (sel.toString() || (sel.rangeCount ? sel.getRangeAt(0).toString() : '')).replace(/\r\n?/g, '\n').replace(/\n+$/, '');
  const rowOf = n => { const e = n.nodeType === 1 ? n : n.parentElement; return e && e.closest('.ln'); };
  const a = rowOf(sel.anchorNode), b = rowOf(sel.focusNode);
  if (a && b) {  // 原始內容檢視：每行一列，直接用列的行號；跨多行時引用整行
    let x = +a.dataset.n, y = +b.dataset.n, yOff = sel.focusOffset;  // 三擊整行：焦點落在下一列開頭，不算那一列
    if (x > y) { [x, y] = [y, x]; yOff = sel.anchorOffset; }
    if (x !== y && yOff === 0) y -= 1;
    if (x !== y || !text.trim()) text = full.split('\n').slice(x - 1, y).join('\n');
    return text.trim() ? {text, from: x, to: y} : null;
  }
  if (!text.trim()) return null;
  const idx = full.indexOf(text);
  if (idx < 0 || idx !== full.lastIndexOf(text)) return {text, from: null, to: null};  // 找不到或重複出現：不給行號
  return {text, from: lineAt(idx), to: lineAt(idx + text.length)};
}
function docBringText(t) {
  const mark = t.data.deleted ? '（已刪除）' : '';
  const r = docSelectionRange(t);
  if (!r) return `@${t.rel}${mark}`;
  const lines = r.from == null ? '' : (r.from === r.to ? ` 第 ${r.from} 行` : ` 第 ${r.from}～${r.to} 行`);
  if (r.text.length > BRING_QUOTE_MAX) return `@${t.rel}${mark}${lines}`;
  return `@${t.rel}${mark}${lines}：\n${quoteOf(r.text)}`;
}
$('docBring').onmousedown = ev => ev.preventDefault();  // 按鈕不要清掉文字選取
$('docBring').onclick = () => { const t = activeTab(); if (t) bringToChat(docBringText(t)); };

$('docAsk').onclick = () => {
  const t = activeTab(); if (!t) return;
  send(`請用白話說明 \`${t.rel}\` 這份文件：它是什麼、重點內容，以及和目前進度的關係。`);
};
document.addEventListener('keydown', ev => {
  if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && ev.key.toLowerCase() === 's') {
    const t = activeTab();
    if (t && !$('doc').hidden && t.data.editable) { ev.preventDefault(); saveDoc(false); }
  }
});
document.addEventListener('click', ev => {
  const a = ev.target.closest('a[href]'); if (a) ev.preventDefault();  // 保險：App 視窗不跟著任何連結導覽
  const l = ev.target.closest('.lnk'); if (l && l.dataset.link) { ev.preventDefault(); openLink(l); }
});

// ---------- 補充詞（設計 12.3）----------
// 內容一律以 textContent 顯示；存在 ~/.adf-desktop/clips/，用在回應時才隨回應寫入專案。
const clipsCache = {};
const CLIP_SOURCE = {selection: '選取文字', message: '整則訊息', adf_terms: 'ADF 說法', option: '建議選項'};
const fmtShort = iso => { if (!iso) return ''; const d = new Date(iso);
  return `${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };
const clipLabel = x => x.title || x.text.replace(/\s+/g, ' ').slice(0, 30) + (x.text.length > 30 ? '…' : '');
const quoteOf = t => t.split('\n').map(l => '> ' + l).join('\n');
let respQuotes = [], respClipFor = null, clipCtx = null;  // clipCtx: {path, clip（新增）或 id（編輯）}

async function loadClips(path = current) {
  if (!path) return;
  clipsCache[path] = await api().clips_list(path);
  if (path === current) renderClips();
}

function detectModule(texts, mods) {  // 與 clips.detect_module 相同：整個詞相符，第一段文字裡最早出現的
  for (const t of texts) {
    let best = null;
    for (const m of mods) {
      const re = new RegExp(`(?<![\\w-])${m.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?![\\w-])`); const h = re.exec(t || '');
      if (h && (!best || h.index < best[0])) best = [h.index, m];
    }
    if (best) return best[1];
  }
  return '';
}

// 每則 AI 訊息：滑過出現「存成補充詞」；「📘 對應的 ADF 說法」區塊旁有「存」
function clipControls(d, path) {
  const meta = () => ({agent: d.dataset.agent || S.settings.agent, question: d.dataset.q || ''});
  const all = document.createElement('button'); all.type = 'button'; all.className = 'clip-all'; all.textContent = '存成補充詞';
  all.title = '把整則回覆存成補充詞'; all.onclick = () => openClip(path, {text: d.dataset.raw, source: 'message', ...meta()});
  d.appendChild(all);
  const head = [...d.querySelectorAll('p, h2, h3, h4, h5')].find(x => x.textContent.trim().startsWith('📘'));
  if (!head) return;
  const parts = [head.textContent.trim()];
  for (let n = head.nextElementSibling; n && /^(UL|OL|TABLE|BLOCKQUOTE)$/.test(n.tagName); n = n.nextElementSibling)
    parts.push(n.tagName === 'UL' || n.tagName === 'OL' ? [...n.children].map(li => '- ' + li.textContent.trim()).join('\n') : n.innerText.trim());
  const b = document.createElement('button'); b.type = 'button'; b.className = 'clip-mini'; b.textContent = '存';
  b.title = '把「對應的 ADF 說法」存成補充詞';
  b.onclick = () => openClip(path, {text: parts.join('\n'), source: 'adf_terms', title: 'ADF 說法', ...meta()});
  head.appendChild(b);
}

// 選取 AI 訊息中的文字 → 浮出「＋ 存成補充詞」
let selClip = null;
function rangeText(rg) {  // WebKit 對跨表格儲存格的選取 sel.toString() 可能是空字串：用畫面上的文字（保留儲存格的 Tab 與換行）
  const box = document.createElement('div'); box.style.cssText = 'position:fixed;left:-9999px;top:0;white-space:pre-wrap';
  box.appendChild(rg.cloneContents()); document.body.appendChild(box);
  const t = box.innerText; box.remove(); return t;
}
function checkSelection() {
  const sel = window.getSelection(), btn = $('clipSel');
  const text = sel && !sel.isCollapsed && sel.rangeCount ? (sel.toString() || rangeText(sel.getRangeAt(0))).trim() : '';
  const anc = text && sel.rangeCount ? sel.getRangeAt(0).commonAncestorContainer : null;
  const msg = anc && (anc.nodeType === 1 ? anc : anc.parentElement).closest('.msg.bot');
  if (!msg || msg.classList.contains('noclip') || !current) { btn.hidden = true; selClip = null; return; }
  selClip = {path: current, text, source: 'selection', agent: msg.dataset.agent || S.settings.agent, question: msg.dataset.q || ''};
  const r = sel.getRangeAt(0).getBoundingClientRect();
  btn.hidden = false;
  btn.style.left = Math.max(8, Math.min(r.right - btn.offsetWidth, innerWidth - btn.offsetWidth - 8)) + 'px';
  btn.style.top = (r.bottom + 6 + btn.offsetHeight > innerHeight ? Math.max(8, r.top - btn.offsetHeight - 6) : r.bottom + 6) + 'px';
}
document.addEventListener('mouseup', ev => { if (ev.target.id !== 'clipSel') setTimeout(checkSelection, 0); });
document.addEventListener('keyup', ev => { if (ev.shiftKey || ev.key === 'Shift') checkSelection(); });
$('chats').addEventListener('scroll', () => { $('clipSel').hidden = true; }, true);
$('clipSel').addEventListener('mousedown', ev => ev.preventDefault());  // 不讓點擊清掉選取
$('clipSel').onclick = () => { $('clipSel').hidden = true; if (selClip) openClip(selClip.path, selClip); };

function fillModuleSelect(sel, mods, value, auto) {
  sel.innerHTML = ''; sel.add(new Option(auto ? '（沒有偵測到，不指定）' : '不指定', ''));
  mods.forEach(m => sel.add(new Option(m, m)));
  sel.value = mods.includes(value) ? value : '';
}

function openClip(path, clip) {
  const editing = !!clip.id, p = S.projects.find(x => x.path === path) || {};
  clipCtx = {path, clip};
  $('clipHead').textContent = editing ? '編輯補充詞' : '存成補充詞';
  $('clipSave').textContent = editing ? '儲存' : '存下';
  $('clipText').textContent = clip.text;
  const mod = editing ? clip.module : detectModule([clip.text, clip.question], p.modules || []);
  fillModuleSelect($('clipModule'), p.modules || [], mod, !editing);
  if (mod && !editing) $('clipModule').options[$('clipModule').selectedIndex].text = `${mod}（自動偵測）`;
  $('clipTitle').value = clip.title || ''; $('clipPin').checked = !!clip.pinned;
  $('clipMeta').textContent = `來源：${agentLabel(clip.agent)}${clip.time ? '・' + fmtShort(clip.time) : '・現在'}・${CLIP_SOURCE[clip.source] || ''}` +
    (clip.question ? `・提問：「${clip.question.replace(/\s+/g, ' ').slice(0, 60)}${clip.question.length > 60 ? '…' : ''}」` : '');
  $('clipDlg').returnValue = ''; $('clipDlg').showModal(); $('clipTitle').focus();
}
$('clipDlg').onclose = async () => {
  const ctx = clipCtx; clipCtx = null;
  if (!ctx || $('clipDlg').returnValue !== 'ok') return;
  const fields = {title: $('clipTitle').value, pinned: $('clipPin').checked, module: $('clipModule').value};
  const r = ctx.clip.id ? await api().clips_update(ctx.path, ctx.clip.id, fields)
    : await api().clips_add(ctx.path, {...ctx.clip, ...fields});
  if (r.error) { alert(r.error); return; }
  window.getSelection()?.removeAllRanges();
  if (!ctx.clip.id) notice(ctx.path, `已存成補充詞「${clipLabel(r.clip)}」${r.clip.module ? `（${r.clip.module}）` : ''}，可在右側「補充詞」分頁使用。`);
  await loadClips(ctx.path);
};

function renderClips() {
  const items = clipsCache[current] || [], q = $('cSearch').value.trim().toLowerCase(), box = $('cList');
  $('clipCount').textContent = items.length || '';
  box.innerHTML = '';
  if (!items.length) { box.innerHTML = '<p class="mute">還沒有補充詞。</p>'; return; }
  const list = items.filter(x => !q || [x.text, x.title, x.module, x.question].some(v => (v || '').toLowerCase().includes(q)));
  if (!list.length) { box.innerHTML = '<p class="mute">沒有符合的補充詞。</p>'; return; }
  const groups = new Map();
  for (const x of list) { if (!groups.has(x.module || '')) groups.set(x.module || '', []); groups.get(x.module || '').push(x); }
  const order = [...groups.keys()].sort((a, b) => (!a) - (!b) || groups.get(b).some(x => x.pinned) - groups.get(a).some(x => x.pinned) || a.localeCompare(b));
  for (const g of order) {
    const h = document.createElement('div'); h.className = 'cgroup'; h.textContent = g || '未指定 Module'; box.appendChild(h);
    const rows = groups.get(g).sort((a, b) => b.pinned - a.pinned || b.time.localeCompare(a.time));
    for (const x of rows) box.appendChild(clipCard(x));
  }
}

function clipCard(x) {
  const path = current, d = document.createElement('div'); d.className = 'clip' + (x.pinned ? ' pinned' : ''); d.dataset.id = x.id;
  d.innerHTML = `<div class="ch"><b class="ct"></b><span class="tag gray"></span><button type="button" class="pin link"></button></div>
    <div class="cx" title="點一下展開／收合"></div><div class="cm mute"></div>
    <div class="btnrow"><button type="button" class="ins">插入對話</button><button type="button" class="cont">用這段繼續問</button><button type="button" class="ed">編輯</button><button type="button" class="del danger">刪除</button></div>`;
  d.querySelector('.ct').textContent = clipLabel(x); d.querySelector('.ct').title = x.title || '';
  d.querySelector('.tag').textContent = CLIP_SOURCE[x.source] || x.source;
  const pin = d.querySelector('.pin'); pin.textContent = '📌'; pin.title = x.pinned ? '取消釘選' : '釘選（置頂、不會被自動刪除）';
  const cx = d.querySelector('.cx'); cx.textContent = x.text; cx.onclick = ev => { if (!ev.target.closest('.lnk')) cx.classList.toggle('open'); };
  d.querySelector('.cm').textContent = `${agentLabel(x.agent)}・${fmtShort(x.time)}` + (x.question ? `・提問：${x.question}` : '');
  pin.onclick = async () => { const r = await api().clips_update(path, x.id, {pinned: !x.pinned}); if (r.error) alert(r.error); loadClips(path); };
  d.querySelector('.ins').onclick = () => insertInput(quoteOf(x.text));
  d.querySelector('.cont').onclick = () => insertInput(quoteOf(x.text) + '\n\n請依這段內容，');
  d.querySelector('.ed').onclick = () => openClip(path, x);
  d.querySelector('.del').onclick = async () => {
    if (!confirm(`刪除補充詞「${clipLabel(x)}」？`)) return;
    await api().clips_remove(path, x.id); loadClips(path);
  };
  markTerms(cx); linkify(cx, path);
  return d;
}
$('cSearch').oninput = renderClips;

function insertInput(text) {
  const el = $('input'), cur = el.value.replace(/\s+$/, '');
  el.value = (cur ? cur + '\n\n' : '') + text; el.focus(); el.setSelectionRange(el.value.length, el.value.length); el.scrollTop = 1e9;
}

// 「回應待確認事項」對話框：補充說明欄上方列出補充詞（同 Module 優先），插入時標註出處
function renderRespClips() {
  const items = clipsCache[current] || [], it = respClipFor, q = $('respClipQ').value.trim().toLowerCase();
  $('respClips').hidden = !items.length;
  const list = items.filter(x => !q || [x.text, x.title, x.module].some(v => (v || '').toLowerCase().includes(q)))
    .sort((a, b) => (b.module === it?.module) - (a.module === it?.module) || b.pinned - a.pinned || b.time.localeCompare(a.time));
  const box = $('respClipList'); box.innerHTML = '';
  if (!list.length) { box.innerHTML = '<span class="mute">沒有符合的補充詞。</span>'; return; }
  for (const x of list) {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'rc' + (x.module && x.module === it?.module ? ' same' : '');
    b.innerHTML = '<b></b><span></span>'; b.querySelector('b').textContent = (x.pinned ? '📌 ' : '') + clipLabel(x);
    b.querySelector('span').textContent = x.text.replace(/\s+/g, ' ');
    if (x.module) { const t = document.createElement('i'); t.className = 'tag gray'; t.textContent = x.module; b.appendChild(t); }
    b.title = x.text;
    b.onclick = () => {
      const mark = `（摘自 AI 回覆，${fmtShort(x.time)}）`, ta = $('respNote');
      const s = ta.selectionStart ?? ta.value.length, e = ta.selectionEnd ?? s;
      const before = ta.value.slice(0, s), add = (before && !/\s$/.test(before) ? '\n' : '') + x.text + mark;
      ta.value = before + add + ta.value.slice(e); ta.focus(); ta.setSelectionRange(s + add.length, s + add.length);
      respQuotes.push({source: 'ai', agent: x.agent, time: x.time, mark: x.text + mark});
    };
    box.appendChild(b);
  }
}
$('respClipQ').oninput = renderRespClips;

// 新對話：帶入已釘選的補充詞作為背景（在下一則訊息前附上）
function backgroundOf(pinned) {
  let text = '以下是我先前從 AI 回覆存下並釘選的補充詞，請當作這次對話的背景；內容可能已過時，與專案現況不符時請指出。\n';
  pinned.forEach((x, i) => {
    const part = `\n### ${i + 1}. ${clipLabel(x)}（${x.module ? 'Module：' + x.module + '，' : ''}${fmtShort(x.time)} 摘自 ${agentLabel(x.agent)}）\n${quoteOf(x.text)}\n`;
    if (text.length + part.length <= 6000) text += part;
  });
  return {text, n: pinned.length, titles: pinned.map(clipLabel)};
}
function backgroundNotice(path, bg) {
  const n = addEl(path, 'notice', `下一則訊息會附上 ${bg.n} 則釘選補充詞作為背景：${bg.titles.join('、')}。`);
  const b = document.createElement('button'); b.type = 'button'; b.className = 'link'; b.textContent = '不要帶入';
  b.onclick = () => { chatOf(path).background = null; n.textContent = '已取消帶入釘選補充詞。'; };
  n.append(' ', b);
}

// ---------- 詞彙 ----------
const glossaries = {};
async function loadGlossary() {
  const path = current;
  if (!glossaries[path]) glossaries[path] = await api().glossary(path);
  if (path !== current) return;
  buildTermIndex(glossaries[path].terms || []); renderGlossary();
}
function renderGlossary() {
  const g = glossaries[current] || {terms: [], categories: {}}, q = $('gSearch').value.trim().toLowerCase();
  const list = $('gList'); list.innerHTML = '';
  if (!g.terms.length) { list.innerHTML = '<p class="mute">此專案沒有安裝 adf-tech，沒有詞彙表。</p>'; return; }
  for (const [cat, label] of Object.entries(g.categories)) {
    const items = g.terms.filter(t => t.category === cat && (!q || (t.term + t.short + t.detail).toLowerCase().includes(q)));
    if (!items.length) continue;
    const h = document.createElement('div'); h.className = 'gcat'; h.textContent = label; list.appendChild(h);
    for (const t of items) {
      const d = document.createElement('div'); d.className = 'gterm'; d.dataset.term = t.term;
      d.innerHTML = '<b></b> <button class="link">問 AI</button><p class="s"></p><p class="mute d"></p>';
      d.querySelector('b').textContent = t.term; d.querySelector('.s').textContent = t.short; d.querySelector('.d').textContent = t.detail;
      d.querySelector('button').onclick = () => send(`請用白話解釋 ADF 的「${t.term}」，並用這個專案的實際例子說明我什麼時候會遇到它。`);
      list.appendChild(d);
    }
  }
}
function showTerm(term) {
  showTab('glossary'); $('gSearch').value = ''; renderGlossary();
  const el = [...document.querySelectorAll('.gterm')].find(x => x.dataset.term === term);
  if (el) { el.classList.add('hl'); el.scrollIntoView({block: 'center'}); setTimeout(() => el.classList.remove('hl'), 2000); }
}

// ---------- 介面事件 ----------
function showTab(name) {
  lastPanelTab = name;
  document.querySelectorAll('.tabs button[data-tab]').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('on', t.id === 'tab-' + name));
  if (name === 'tickets' && current && (TK.path !== current || !TK.ctx)) loadTickets();
  const st = current && docState[current];
  if (st?.tabs.length && !st.collapsed) { st.collapsed = true; renderDoc(); }  // 文件收合成分頁列的「文件」，不關閉
}
document.querySelectorAll('.tabs button[data-tab]').forEach(b => b.onclick = () => showTab(b.dataset.tab));
document.addEventListener('click', ev => { const t = ev.target.closest('.term'); if (t) showTerm(t.dataset.term); });
$('gSearch').oninput = renderGlossary;
$('form').onsubmit = ev => { ev.preventDefault(); const v = $('input').value; if (v.trim() && !chats[current]?.busy) { $('input').value = ''; send(v); } };
$('input').onkeydown = ev => { if (skillKey(ev)) return; if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); $('form').requestSubmit(); } };
$('tkSyncMode').onchange = async () => {
  await saveSettings({ticket_sync: $('tkSyncMode').value});
  if (TK.ctx && TK.path === current) tkSyncCheck(false); else $('tkSyncMode').value = S.settings.ticket_sync || 'preview';
};
$('userName').onchange = async () => { await saveSettings({user_name: $('userName').value.trim()}); markNeedName(); loadQuick(); };
$('role').onchange = async () => {
  await saveSettings({role: $('role').value}); markNeedName(); fillStyles(); fillApproval(); refreshRoleHint(); if (current) { refreshSkillBtn(); await loadSkills(current); } skillMenuClose(); quickHint(''); loadQuick();
  for (const k in versionCache) if (versionCache[k]) { const dev = S.settings.role === 'dev'; versionCache[k].can_run = dev; versionCache[k].can_install = dev && !!versionCache[k].install_target; }  // 畫面提示；後端仍會檢查角色
  if (current) loadVersion(current);
  if (current && !S.settings.chat_style) notice(current, `對話方式依角色改為「${roleStyle().name}」（下一則訊息生效）。`);
};
$('agent').onchange = async () => {
  await saveSettings({agent: $('agent').value}); fillModels(); refreshRoleHint();
  if (current) notice(current, `已切換到 ${agentLabel($('agent').value)}。新的 AI 看不到前面的對話內容，需要的話請把重點再說一次。`);
  const st = await refreshAgent($('agent').value, true);
  if (st.status !== 'ok') showLogin(st.id);
};
$('model').onchange = async () => {
  const models = {...(S.settings.models || {}), [$('agent').value]: $('model').value.trim()};
  await saveSettings({models}); if (current) notice(current, `模型：${$('model').value.trim() || '預設'}（下一則訊息開始使用新的對話）`);
};
$('allowWrite').onchange = async () => {
  await saveSettings({allow_write: $('allowWrite').checked});
  const ask = effectiveApproval() === 'ask' ? '每次修改仍會先詢問你' : '依「AI 操作授權」設定，修改檔案會直接進行（危險操作仍會先問你）';
  if (current) notice(current, $('allowWrite').checked ? `已允許 AI 修改檔案：${ask}。` : '已切回唯讀：AI 只能讀取，不會修改專案檔案。');
};
$('approval').onchange = async () => {
  await saveSettings({approval_mode: $('approval').value}); fillApproval();
  if (current) notice(current, `AI 操作授權：${$('approval').selectedOptions[0].text}。${APPROVAL_TEXT[effectiveApproval()]}（下一個操作開始生效）`);
};
$('btnNew').onclick = async () => {
  if (!current || chats[current]?.busy) return;
  const path = current, pinned = (clipsCache[path] || []).filter(x => x.pinned);
  let bg = null;
  if (pinned.length) {
    const list = $('newBgList'); list.innerHTML = '';
    pinned.forEach(x => { const li = document.createElement('li'); li.textContent = clipLabel(x) + (x.module ? `（${x.module}）` : ''); list.appendChild(li); });
    $('newDlg').returnValue = ''; $('newDlg').showModal();
    const ok = await new Promise(r => { $('newDlg').onclose = () => r($('newDlg').returnValue === 'ok'); });
    if (!ok) return;
    if ($('newBg').checked) bg = backgroundOf(pinned);
  }
  await api().new_conversation(path); const c = chatOf(path); c.el.innerHTML = ''; c.log = []; c.background = bg; c.ticket = null;
  welcome(S.projects.find(x => x.path === path));
  if (bg) backgroundNotice(path, bg);
};
$('btnStop').onclick = () => current && api().stop(current);
$('btnExport').onclick = async () => {
  if (!current) return;
  const c = chatOf(current), p = S.projects.find(x => x.path === current);
  const body = `# ${p.name} 討論紀錄\n\n- 參與者：${S.settings.user_name || '未設定'}（${S.roles[S.settings.role]}）\n- AI：${$('agent').selectedOptions[0].text}\n\n` +
    c.log.map(x => `### ${x.who}\n\n${x.text}`).join('\n\n');
  const r = await api().save_discussion(current, body); notice(current, `已匯出：${r.file}`);
};
$('btnAdd').onclick = async () => {
  const r = await api().add_project(); if (r.cancelled) return; if (r.error) return alert(r.error);
  if (!S.projects.find(x => x.path === r.path)) S.projects.push(r);
  selectProject(r.path);
};
$('btnClone').onclick = () => {
  $('cloneParent').value = S.settings.workspace; $('cloneLog').hidden = true; $('cloneGo').disabled = false; $('cloneDlg').showModal();
};
$('cloneBrowse').onclick = async () => { const f = await api().choose_folder(); if (f) $('cloneParent').value = f; };
$('cloneUrl').oninput = () => { $('cloneName').placeholder = ($('cloneUrl').value.trim().replace(/\/+$/, '').split(/[/:]/).pop() || '').replace(/\.git$/, '') || '預設取 repository 名稱'; };
$('cloneForm').onsubmit = async ev => {
  if (ev.submitter?.value !== 'go') return;
  ev.preventDefault();
  $('cloneGo').disabled = true; $('cloneLog').hidden = false; $('cloneLog').textContent = 'Clone 中，請稍候…';
  const r = await api().clone_project($('cloneUrl').value, $('cloneParent').value, $('cloneName').value);
  if (!r.ok) { $('cloneLog').textContent = '⚠ ' + r.error; $('cloneGo').disabled = false; return; }
  $('cloneDlg').close(); S.projects.push(r.project); S.settings.workspace = r.path.replace(/[/\\][^/\\]+$/, '');
  selectProject(r.path); notice(r.path, `已從 ${$('cloneUrl').value} clone 到 ${r.path}`);
};
// ---------- GitLab：取得專案、連線設定、推送（設計 13.10）----------
const GL = {st: null, items: [], page: 1, next: false, seq: 0, clone: null, timer: null, deb: null};
const glAuthKind = k => k === 'unauthorized' || k === 'not_connected';
const glErr = t => { $('glErr').hidden = !t; $('glErr').textContent = t ? '⚠ ' + t : ''; };
const glHost = u => { try { return new URL(u).host; } catch { return u || ''; } };
function ago(iso) {
  const d = Math.floor((Date.now() - new Date(iso).getTime()) / 864e5);
  if (!(d >= 0)) return '';
  return (d < 1 ? '今天' : d < 7 ? `${d} 天前` : d < 30 ? `${Math.floor(d / 7)} 週前` : d < 365 ? `${Math.floor(d / 30)} 個月前` : `${Math.floor(d / 365)} 年前`) + ' 更新';
}
async function glStatus() {
  const st = GL.st = await api().gitlab_status();
  $('btnGitlab').disabled = st.git_ok === false;
  $('btnGitlab').title = st.git_ok === false ? '需要 git 2.31 以上，請 IT 更新 git' : '從公司的 GitLab 選專案下載';
  const box = $('glSide'); box.innerHTML = '';
  const text = st.invalid ? 'GitLab token 已失效或被撤銷，請重新設定' : st.expired ? `GitLab token 已在 ${st.expires_at} 到期，請重新建立` : st.expires_soon ? `GitLab token 將在 ${st.expires_at} 到期，請重新建立` : '';
  box.hidden = !text;
  if (text) {
    box.append(text); const b = document.createElement('button'); b.textContent = '重新設定'; b.onclick = () => openGitlab(true);
    box.append(document.createElement('br'), b);
  }
  return st;
}
function glShow(conn) {
  $('glConn').hidden = !conn; $('glList').hidden = conn;
  if (conn) {
    const st = GL.st;
    $('glUrl').value = st.url || ''; $('glUrl').readOnly = st.source === 'env'; $('glUrlNote').hidden = st.source !== 'env';
    $('glToken').value = ''; $('glTestOut').hidden = true; $('glDisconnect').disabled = !st.connected;
  } else {
    const u = GL.st.user || {};
    $('glWho').textContent = `已連線：${u.name || u.username || ''}（${glHost(GL.st.url)}）`;
    $('glParent').value = S.settings.workspace || ''; $('glSearch').value = ''; glLoad(true);
  }
}
async function openGitlab(forceConn, err) {
  await glStatus(); glErr(err || '');
  if (!$('gitlabDlg').open) $('gitlabDlg').showModal();
  glShow(forceConn || !GL.st.connected || GL.st.invalid);
}
async function glApplyUrl() {  // 位址有改才儲存；回傳是否可以繼續
  glErr('');
  if (GL.st.source !== 'env' && $('glUrl').value.trim() !== (GL.st.url || '')) {
    const r = await api().gitlab_set_url($('glUrl').value.trim());
    if (r.error) { glErr(r.error); return false; }
    GL.st = r.status;
  }
  if (!GL.st.url) { glErr('請先填入 GitLab 位址'); return false; }
  return true;
}
function glAuthLost(r) {  // 失效或尚未連線：切到連線區塊
  if (!glAuthKind(r.kind)) return false;
  glStatus().then(() => { glShow(true); glErr(r.error); });
  return true;
}
async function glLoad(reset) {
  const seq = ++GL.seq, page = reset ? 1 : GL.page + 1;
  if (reset) { GL.items = []; $('glRows').textContent = '讀取中…'; }
  $('glMore').hidden = true; glErr('');
  let r;
  try { r = await api().gitlab_projects($('glSearch').value.trim(), page); } catch (e) { r = {error: `讀取失敗：${e}`}; }
  if (seq !== GL.seq) return;
  if (r.error) { if (reset) $('glRows').textContent = ''; else $('glMore').hidden = !GL.next; if (!glAuthLost(r)) glErr(r.error); return; }
  GL.page = page; GL.next = !!r.next_page; GL.items.push(...r.items); glRows();
}
function glRows() {
  const box = $('glRows'); box.innerHTML = '';
  if (!GL.items.length) box.textContent = '沒有符合的專案';
  for (const it of GL.items) {
    const row = document.createElement('div'); row.className = 'gl-row'; row.dataset.id = it.id; row.title = it.description || '';
    row.innerHTML = '<span class="nm"><b></b><small></small></span><span class="when"></span><span class="act"></span>';
    row.querySelector('b').textContent = it.name; row.querySelector('small').textContent = it.namespace;
    row.querySelector('.when').textContent = ago(it.last_activity_at);
    const act = row.querySelector('.act'), b = document.createElement('button');
    if (GL.clone && GL.clone.id === it.id) {
      row.querySelector('.when').innerHTML = '取得中… <span class="sec"></span> 秒'; glSec();
      b.textContent = '取消'; b.onclick = () => { GL.clone.cancelled = true; b.disabled = true; api().gitlab_clone_cancel(GL.clone.job); };
    } else if (it.local_path) {
      b.className = 'added'; b.textContent = '✓ 已加入'; b.onclick = () => glOpen(it.local_path);
    } else { b.textContent = '取得'; b.disabled = !!(GL.clone || GL.starting); b.onclick = () => glGet(it); }
    act.appendChild(b); box.appendChild(row);
  }
  $('glMore').hidden = !GL.next;
}
function glSec() { const e = document.querySelector('#glRows .sec'); if (e && GL.clone) e.textContent = Math.floor((Date.now() - GL.clone.t0) / 1000); }
async function glOpen(path, proj) {
  let p = proj || S.projects.find(x => x.path === path);
  if (!p) { p = await api().gitlab_add_existing(path); if (p.error) return glErr(p.error); }
  if (!S.projects.find(x => x.path === p.path)) S.projects.push(p);
  if ($('gitlabDlg').open) $('gitlabDlg').close();
  selectProject(p.path); return p;
}
function glReport(r, name) {  // 取得結束的結果：對話框開著顯示在裡面，關著就顯示在目前專案的通知（或提示框）
  if ($('gitlabDlg').open) { if (!glAuthLost(r)) glErr(r.error || '取得失敗'); return; }
  const t = `⚠ 從 GitLab 取得${name}失敗：${r.error || '取得失敗'}`;
  if (glAuthKind(r.kind)) openGitlab(true, r.error); else if (current) notice(current, t); else alert(t);
}
async function glGet(it) {
  if (GL.clone || GL.starting) return;
  GL.starting = true; glRows(); glErr('');
  try {
    let r;
    try { r = await api().gitlab_clone(it.http_url, $('glParent').value.trim(), ''); } catch (e) { r = {error: `取得失敗：${e}`}; }
    if (r.error) { if (!glAuthLost(r)) glErr(r.error); return; }
    if (r.exists === 'same') {
      if (confirm(`這個專案已經在 ${r.path}，直接加入 App？`)) await glOpen(r.path);
      return;
    }
    if (r.exists) return glErr(`資料夾已存在：${r.path}，請換資料夾或位置`);
    GL.clone = {id: it.id, job: r.job, t0: Date.now(), name: it.name, busy: false};
    GL.timer = setInterval(glPoll, 1000);
  } finally { GL.starting = false; glRows(); }
}
async function glPoll() {
  const c = GL.clone; if (!c) return clearInterval(GL.timer);
  glSec(); if (c.busy) return; c.busy = true;
  let r;
  try { r = await api().gitlab_clone_poll(c.job); }
  catch (e) { r = {done: true, ok: false, error: `取得失敗：${e}`}; }
  finally { c.busy = false; }
  if (!r.done) return;
  clearInterval(GL.timer); GL.clone = null; glRows();
  if (r.ok) { const p = await glOpen(r.project.path, r.project); if (p) notice(p.path, `已從 GitLab 取得${c.name}`); return; }
  if (!c.cancelled) glReport(r, c.name);
}
$('btnGitlab').onclick = () => openGitlab(false);
$('glClose').onclick = () => $('gitlabDlg').close();
$('gitlabDlg').onclose = () => { $('glToken').value = ''; glStatus(); };
$('glRefresh').onclick = () => glLoad(true);
$('glMore').onclick = () => glLoad(false);
$('glSettings').onclick = () => { glErr(''); glShow(true); };
$('glBrowse').onclick = async () => { const f = await api().choose_folder(); if (f) $('glParent').value = f; };
$('glSearch').oninput = () => { clearTimeout(GL.deb); GL.deb = setTimeout(() => glLoad(true), 400); };
$('glTokenPage').onclick = async () => { if (await glApplyUrl()) api().open_external(GL.st.token_page); };
$('glConnect').onclick = async () => {
  if (!await glApplyUrl()) return;
  const b = $('glConnect'); b.disabled = true;
  try {
    const r = await api().gitlab_connect($('glToken').value);
    if (r.error) { $('glToken').value = ''; return glErr(r.error); }
    $('glToken').value = ''; await glStatus(); glShow(false); todoLoad(true);
  } catch (e) {
    $('glToken').value = ''; glErr(`連線失敗：${e?.message || e}`);
  } finally {
    b.disabled = false;
  }
};
$('glTest').onclick = async () => {
  if (!await glApplyUrl()) return;
  const out = $('glTestOut'); out.hidden = false; out.textContent = '測試中…';
  const r = await api().gitlab_test(); out.innerHTML = '';
  for (const s of r.steps || []) {
    const d = document.createElement('div'); d.className = s.ok ? 'ok' : 'bad';
    d.textContent = `${s.ok ? '✓' : '✗'} ${s.step}${s.detail ? '：' + s.detail : ''}`; out.appendChild(d);
  }
};
$('glDisconnect').onclick = async () => { TODO.gen++; TODO.again = false; await api().gitlab_disconnect(); TODO.configured = false; TODO.count = 0; TODO.unread = 0; TODO.groups = []; TODO.errors = []; todoPaint(); await glStatus(); glErr(''); glShow(true); };

let pushPath = null;
async function openPush(path) {
  pushPath = path; const body = $('pushBody'), go = $('pushGo'); $('pushFollow').hidden = true; $('pushFollow').innerHTML = ''; $('pushCancel').textContent = '取消';
  body.textContent = '檢查中…'; go.hidden = true; go.disabled = false; go.textContent = '推送'; $('pushDlg').showModal();
  const r = await api().git_push_preview(path);
  if (!r.ok) return pushFail(r);
  body.innerHTML = '';
  const line = (label, text) => { const d = document.createElement('div'); d.textContent = label + text; body.appendChild(d); return d; };
  line('分支：', r.branch);
  line('遠端：', r.remote).className = 'rm';
  if (r.first_push) line('', '第一次推送這個分支，GitLab 上會建立同名的新分支。');
  const ul = document.createElement('ul');
  for (const c of r.commits || []) {
    const li = document.createElement('li'); li.textContent = c.subject + ' ';
    const sm = document.createElement('small'); sm.textContent = `${c.hash}・${c.author}・${(c.time || '').slice(0, 10)}`; li.appendChild(sm); ul.appendChild(li);
  }
  body.appendChild(ul);
  if (r.more) line('', `還有 ${r.more} 筆`);
  if (r.dirty) line('', '未提交的變更不會推送');
  go.hidden = false;
  go.onclick = async () => {
    go.disabled = true; go.textContent = '推送中…';
    const x = await api().git_push(path);
    if (!x.ok) return pushFail(x);
    notice(path, `已推送 ${x.count} 個提交到 GitLab`); refreshGitNag(path); if (path === current) loadGit();
    if ((x.refs || []).length) return pushFollow(path, x);
    $('pushDlg').close();
  };
}
function pushFail(r) {
  if (glAuthKind(r.kind)) { $('pushDlg').close(); openGitlab(true, r.error); return; }
  $('pushGo').hidden = true; const body = $('pushBody'); body.textContent = '⚠ ' + (r.error || '無法推送');
  if (r.detail) { const d = document.createElement('details'), pre = document.createElement('pre'); d.innerHTML = '<summary>詳細</summary>'; pre.textContent = r.detail; d.appendChild(pre); body.appendChild(d); }
}
$('pushCancel').onclick = () => $('pushDlg').close();
// 推送後：這次提交訊息中 Refs #n 的議題單與建議的下一步（設計 13.14.4）；按鈕只開啟既有的處理表單，送出才寫入 GitLab
async function pushFollow(path, x) {
  const body = $('pushBody'), box = $('pushFollow'); $('pushGo').hidden = true; $('pushCancel').textContent = '關閉';
  body.textContent = `✓ 已推送 ${x.count} 個提交到 GitLab`;
  box.innerHTML = ''; box.hidden = false; box.append(tkEl('div', 'mute', '讀取相關議題單…'));
  let r; try { r = await api().push_followups(path, x.refs); } catch (e) { r = {error: `讀取失敗：${e}`}; }
  box.innerHTML = '';
  if (r.error) { box.append(tkEl('div', 'gl-err', '⚠ ' + r.error)); return; }
  if (!(r.items || []).length) { box.hidden = true; return; }
  box.append(tkEl('h4', '', '這次推送提到的議題單'));
  const text = `已推送 ${x.branch || ''} 的 ${x.count} 個提交：${(x.pushed || []).map(c => c.short).join('、')}`;
  const ctx = {role: S.settings.role, statuses: TK_STATUSES, web_url: ''};
  for (const it of r.items) {
    const d = tkEl('div', 'pf-item'); d.dataset.iid = it.iid;
    d.append(tkEl('div', '', `#${it.iid} ${it.title}`), tkEl('div', 'mute', `目前狀態：${it.status_text}`));
    const row = tkEl('div', 'btnrow');
    for (const a of it.actions || []) {
      const b = tkBtn(a.name, () => tkOpenAt(path, it.iid, ctx, null, {keepText: text, actionId: a.id}), 'tk-actb'); b.dataset.act = a.id; row.append(b);
    }
    row.append(tkBtn('查看', () => tkOpenAt(path, it.iid, ctx)));
    d.append(row); box.append(d);
  }
}
// ---------- 收件匣（設計 13.7.3、13.18；原「我的待辦」）----------
// 依角色分組；未讀 = 單的 updated_at 比上次看過時新（後端 inbox.json）。點一列開詳細視窗（後端同時記為已讀）。
const TODO = {groups: [], unread: 0, count: 0, errors: [], stale: false, last: 0, loading: false, configured: false, gen: 0, again: false};
const TODO_FOCUS_MS = 3 * 60 * 1000, TODO_BLUR_MS = 10 * 60 * 1000;
async function todoLoad(force) {
  if (TODO.loading) { if (force) TODO.again = true; return; } if (!force && Date.now() - TODO.last < 60000) return;
  TODO.loading = true; const gen = TODO.gen;
  let r; try { r = await api().inbox(); } catch (e) { r = {error: String(e)}; } finally { TODO.loading = false; }
  if (TODO.again) { TODO.again = false; setTimeout(() => todoLoad(true), 0); }
  if (gen !== TODO.gen) return;  // 中斷連線後才回來的舊結果不採用
  TODO.last = Date.now();
  if (r.error) { TODO.stale = true; if (r.unauthorized) glStatus(); }  // 失敗：保留上次的結果，改灰色，不跳視窗；token 失效時更新側邊的「重新設定」提示
  else { TODO.configured = !!r.configured; TODO.groups = r.groups || []; TODO.unread = r.unread || 0; TODO.count = r.count || 0; TODO.errors = r.errors || []; TODO.stale = false; }
  todoPaint();
}
function todoRecount() {  // 本機標為已讀後重算（同一張單可能出現在多個分組）
  const keys = new Set();
  for (const g of TODO.groups) { g.unread = g.items.filter(x => x.unread).length; g.items.forEach(x => { if (x.unread) keys.add(x.key); }); }
  TODO.unread = keys.size;
}
function todoPaint() {
  const b = $('btnTodo'); b.hidden = !TODO.configured; $('btnCross').hidden = !TODO.configured; $('btnStats').hidden = !TODO.configured;
  $('todoN').textContent = String(TODO.unread); $('todoN').hidden = TODO.unread <= 0; b.classList.toggle('stale', TODO.stale);
  b.title = TODO.stale ? '上次查詢失敗，顯示的是先前的結果' : `議題單收件匣：${TODO.count} 張，未讀 ${TODO.unread} 張`;
  if ($('todoDlg').open) todoList();
}
function todoList() {
  const box = $('todoList'); box.innerHTML = '';
  const notes = [...(TODO.stale ? ['上次查詢失敗，顯示的是先前的結果。'] : []), ...TODO.errors.map(e => '⚠ ' + e)];
  $('todoNote').hidden = !notes.length; $('todoNote').textContent = notes.join('\n');
  $('todoAllRead').disabled = !TODO.unread;
  $('todoSum').textContent = `共 ${TODO.count} 張${TODO.unread ? `・未讀 ${TODO.unread} 張` : ''}`;
  for (const g of TODO.groups) {
    const sec = tkEl('section', 'todo-g'); sec.dataset.group = g.key;
    const h = tkEl('h4', '', g.name); h.append(tkEl('span', 'todo-cnt', String(g.items.length)));
    if (g.unread) h.append(tkEl('span', 'todo-new', `未讀 ${g.unread}`));
    sec.append(h);
    if (!g.items.length) sec.append(tkEl('p', 'mute todo-empty', '目前沒有議題單'));
    for (const it of g.items) {
      const b = tkEl('button', 'todo-row' + (it.unread ? ' unread' : '') + (it.unconfirmed ? ' unconfirmed' : '')); b.type = 'button';
      b.dataset.iid = it.iid; b.dataset.pid = it.project_id; b.dataset.key = it.key;
      const t1 = tkEl('div', 't1'), t2 = tkEl('div', 't2 mute'), proj = it.project_path || '專案 ' + it.project_id;
      const title = tkEl('span', 'todo-name', it.title); title.title = it.title;
      const st = tkEl('span', 'todo-st', it.status_text + (it.state === 'closed' ? '（已關閉）' : '')); st.dataset.st = it.status || '';
      t1.append(title);
      if (it.unconfirmed) t1.append(tkEl('span', 'todo-st', '尚未確認'));
      t1.append(st);
      const where = tkEl('span', 'todo-proj', proj); where.title = proj;
      t2.append(where, tkEl('span', 'todo-iid', `#${it.iid}`), tkEl('span', 'todo-time', fmtTime(it.updated_at)));
      if (it.unread) { const dot = tkEl('span', 'todo-dot'); dot.setAttribute('role', 'img'); dot.setAttribute('aria-label', '未讀'); b.append(dot); }
      b.append(t1, t2);
      if (it.unconfirmed) b.title = '這張單還沒確認，確認後才能開始處理';
      b.onclick = () => {
        for (const x of TODO.groups.flatMap(gg => gg.items)) if (x.key === it.key) x.unread = false;
        todoRecount(); todoPaint();
        $('todoDlg').close(); tkOpenAt(it.local_path || `gitlab:${it.project_id}`, it.iid, null);  // 本機專案優先（設計 13.20）
      };
      sec.append(b);
    }
    box.append(sec);
  }
}
$('btnTodo').onclick = () => { todoList(); $('todoDlg').showModal(); todoLoad(false); };
$('todoClose').onclick = () => $('todoDlg').close();
$('todoAllRead').onclick = async () => {
  const items = TODO.groups.flatMap(g => g.items).filter(x => x.unread).map(x => ({key: x.key, updated_at: x.updated_at}));
  if (!items.length) return;
  let r; try { r = await api().inbox_seen(items); } catch (e) { r = {ok: false}; }
  if (!r.ok) return;
  for (const x of TODO.groups.flatMap(g => g.items)) x.unread = false;
  todoRecount(); todoPaint();
};
// 視窗有焦點時每 3 分鐘、沒有焦點時每 10 分鐘查一次；切回 App 時（距上次超過 1 分鐘）立即查
setInterval(() => { if (Date.now() - TODO.last >= (document.hasFocus() ? TODO_FOCUS_MS : TODO_BLUR_MS)) todoLoad(true); }, 30 * 1000);
window.addEventListener('focus', () => todoLoad(false));

// ---------- 議題單（設計 13.11.2–13.11.3）----------
// 只處理帶 adf::ticket 的議題（依 adf-status 分欄的「ADF 議題單」）；只用看板名稱找「ADF 議題單」，不使用也不更動其他看板。
// GitLab 來的文字（標題、說明、留言、人名）一律 textContent；說明與留言先跳脫再轉 markdown。
const TK = {path: null, ctx: null, data: null, seq: 0, loading: false, sending: false, files: [], filterType: '', q: '', note: null, openMenu: false};
const TK_MAX_FILES = 10;
// 看板（設計 13.24）：單一專案 TKP 與跨專案 TKX 共用卡片、選取與批次處理；key 是「開啟路徑#單號」
const TKP = {id: 'p', selecting: false, sel: new Map(),
  ctx: () => TK.ctx, target: () => TK.path, project: () => TK.path, key: k => `${TK.path}#${k.iid}`,
  cards: () => (TK.data?.columns || []).flatMap(c => c.cards.map(k => ({k, col: c.key}))),
  bar: () => $('tkBatch'), selBtn: () => $('tkSelect'), render: () => tkRender(), reload: () => tkBoard()};
const TKX = {id: 'x', selecting: false, sel: new Map(), data: null, seq: 0, loading: false, projs: null, type: '', late: false, q: '', showOpenClosed: false,
  ctx: k => TKX.ctxOf(k.project_path), target: k => k.target, project: k => k.project_path, key: k => `${k.target}#${k.iid}`,
  cards: () => (TKX.data?.columns || []).flatMap(c => c.cards.map(k => ({k, col: c.key}))),
  bar: () => $('tkxBatch'), selBtn: () => $('tkxSelect'), render: () => tkxRender(), reload: () => tkxLoad()};
const TK_BATCH_MAX = 50;
const TK_BATCH = [  // 批次動作（設計 13.24）：act 是 ticket_act 的動作；指派與留言只要單未關閉
  {id: 'confirm', name: '確認', act: 'confirm', comment: 'optional'},
  {id: 'need_info', name: '退回補充', act: 'need_info', comment: 'required'},
  {id: 'reject', name: '不處理', act: 'reject', comment: 'required'},
  {id: 'assign', name: '指派給…', comment: 'none'},
  {id: 'comment', name: '留言', comment: 'required'}];
const fmtSize = n => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? Math.round(n / 1024) + ' KB' : n + ' B';
const tkEl = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
const tkNo = (iid, ctx) => { const p = ctx?.config?.ticket_prefix; return p ? `${p}-${iid}` : `#${iid}`; };  // 單號（設定單的前綴）
const TK_OPEN_STATUS = ['new', 'need-info', 'confirmed', 'in-progress', 'waiting'];
function tkLate(k, key, now, ctx) {  // 未完成的單的逾期天數，否則 0（設計 13.23）：期望完成日 → 子類處理天數 → 類型處理天數
  now = now ?? Date.now();
  if (k.anomaly || !TK_OPEN_STATUS.includes(key)) return 0;
  if (k.due) {  // 期望完成日當天還不算逾期（本地時間）
    const [y, m, d] = k.due.split('-').map(Number), end = new Date(y, m - 1, d + 1).getTime();
    return isNaN(end) || now < end ? 0 : Math.floor((now - end) / 86400000) + 1;
  }
  const cfg = (ctx || TK.ctx)?.config || {}, days = (k.subtype && cfg.due_days_subtype?.[k.subtype]) || cfg.due_days?.[k.type], t = Date.parse(k.created_at || '');
  if (!days || isNaN(t)) return 0;
  const age = Math.floor((now - t) / 86400000);
  return age > days ? age - days : 0;
}
const tkProxyName = q => q ? (q.org || q.via_name || q.name || '') : '';  // 看板卡片的「代：…」
const tkBtn = (text, fn, cls) => { const b = tkEl('button', cls, text); b.type = 'button'; b.onclick = fn; return b; };

function tkReset() { TKP.selecting = false; TKP.sel.clear(); TK.path = null; TK.ctx = null; TK.data = null; TK.note = null; TK.seq++; $('tab-tickets').innerHTML = ''; }
function tkProblem(box, r) {  // 無法讀取：說明原因（未連線或失效時附「連線設定」）
  box.innerHTML = '';
  const m = tkEl('p', 'gl-err', '⚠ ' + (r.error || '無法讀取議題單')); box.append(m);
  const row = tkEl('div', 'btnrow');
  if (glAuthKind(r.kind)) row.append(tkBtn('連線設定', () => openGitlab(true, r.error), 'primary'));
  row.append(tkBtn('重新讀取', () => loadTickets())); box.append(row);
}
async function loadTickets() {
  const path = current, box = $('tab-tickets');
  if (!path) { box.innerHTML = ''; box.append(tkEl('p', 'mute', '請先選擇專案')); return; }
  const seq = ++TK.seq; TK.path = path;
  box.innerHTML = ''; box.append(tkEl('p', 'mute', '讀取議題單中…'));
  let ctx; try { ctx = await api().ticket_context(path); } catch (e) { ctx = {error: `讀取失敗：${e}`, kind: 'error'}; }
  if (seq !== TK.seq) return;
  if (ctx.error) { tkProblem(box, ctx); return; }
  TK.ctx = ctx; TK.data = null; tkShell(box); await tkBoard(seq);
}
function tkShell(box) {
  box.innerHTML = '';
  const top = tkEl('div', 'tk-top');
  top.append(tkBtn('＋ 提出需求', openTicketForm, 'primary'));
  const re = tkBtn('重新整理', () => { TK.note = null; tkBoard(null, true); }); re.id = 'tkRe'; top.append(re);
  const time = tkEl('span', 'mute', ''); time.id = 'tkTime'; top.append(time);
  const pick = tkBtn('選取', () => tkSelectMode(TKP, !TKP.selecting)); pick.id = 'tkSelect'; pick.className = 'tk-set'; top.append(pick);
  const set = tkBtn('設定 ▾', () => { $('tkMenu').hidden = !$('tkMenu').hidden; }); set.id = 'tkSet'; set.className = 'tk-set';
  top.append(set); box.append(top);
  const menu = tkEl('div', 'tk-menu'); menu.id = 'tkMenu'; menu.hidden = true;
  const item = (label, hint, fn) => { const d = tkEl('div', 'tk-mi'); d.append(tkBtn(label, () => { menu.hidden = true; fn(); }), tkEl('small', 'mute', hint)); return d; };
  menu.append(item('建立議題單標籤', '在這個 GitLab 專案建立 adf::ticket 等標籤，已存在的略過（需要 Maintainer 權限）', tkSetupLabels),
              item('議題單設定', '單號前綴與各類型的處理天數，存在這個 GitLab 專案的設定單（機密 Issue）', openTicketConfig),
              item('在 GitLab 建立「ADF 議題單」看板', '只新增這個名為「ADF 議題單」的看板（依 adf-status 標籤分欄）；只用看板名稱找「ADF 議題單」，不使用也不更動其他看板', tkSetupBoard));
  box.append(menu);
  const fl = tkEl('div', 'tk-filter'), sel = tkEl('select'); sel.id = 'tkType'; sel.add(new Option('全部類型', ''));
  for (const [k, n] of Object.entries(TK.ctx.types)) sel.add(new Option(n, k));
  sel.value = TK.filterType; sel.onchange = () => { TK.filterType = sel.value; tkRender(); };
  const q = tkEl('input'); q.id = 'tkQ'; q.placeholder = '搜尋單號、標題、提出人'; q.value = TK.q; q.oninput = () => { TK.q = q.value; tkRender(); };
  fl.append(sel, q); box.append(fl);
  const note = tkEl('div', 'tk-note'); note.id = 'tkNote'; note.hidden = true; box.append(note);
  const sync = tkEl('div', 'tk-sync'); sync.id = 'tkSync'; sync.hidden = true; box.append(sync);
  const bar = tkEl('div', 'tk-batch'); bar.id = 'tkBatch'; bar.hidden = true; box.append(bar);
  const b = tkEl('div', 'tk-board'); b.id = 'tkBoard'; box.append(b);
}
TK.reads = 0; TK.checkRead = 0;  // 第幾次讀取看板；最近一次「讀完要檢查回填」的是第幾次
// fresh：重新產生本機 ADF 報告（處理中／排隊中，設計 13.19）；noSync：只重讀看板，不再檢查回填（自動回填寫入後用）
async function tkBoard(seq, fresh, noSync) {
  const path = TK.path, my = ++TK.reads; seq = seq || TK.seq; TK.loading = true; if (!noSync) TK.checkRead = my;
  if ($('tkRe')) { $('tkRe').disabled = true; $('tkRe').textContent = '讀取中…'; }
  let r; try { r = await api().ticket_board(path, !!fresh); } catch (e) { r = {error: `讀取失敗：${e}`, kind: 'error'}; }
  const last = my === TK.reads; if (last) TK.loading = false;
  if (seq !== TK.seq || path !== TK.path || !$('tkBoard')) return;
  if (last) {  // 讀取期間又開始新的讀取：畫面以新的為準
    $('tkRe').disabled = false; $('tkRe').textContent = '重新整理';
    if (r.error) { TK.data = null; tkProblem($('tkBoard'), r); return; }
    TK.data = r; tkRender();
  }
  if (!r.error && my === TK.checkRead) tkSyncCheck(!!fresh);  // 被「只重讀」蓋過時，原本要做的檢查仍要做
}
// ---- 議題單進度回填（設計 13.21）----
const TKS = {seq: 0, picked: new Map(), open: false, data: null, errs: [], hold: false};  // errs：回填失敗的訊息，重讀看板後仍顯示一次
function tkSyncLines(it) {  // 一張單要寫的事件：[{id, text}]（狀態變更放最後）
  return [...it.events.map(e => ({id: e.id, text: e.text})), ...(it.status ? [{id: it.status.id, text: it.status.text}] : [])];
}
async function tkSyncCheck(fresh) {
  const path = TK.path, seq = ++TKS.seq; if (!path) return;
  const hold = TKS.hold; TKS.hold = false; if (!hold) TKS.errs = [];
  let r; try { r = await api().ticket_sync_check(path, !!fresh); } catch (e) { return; }
  if (path !== TK.path || !$('tkSync')) return;
  if (seq === TKS.seq) {  // 檢查失敗不打擾看板（看板自己會顯示連線問題）
    TKS.data = r.error ? null : r;
    TKS.picked = new Map(); for (const it of r.items || []) TKS.picked.set(it.iid, new Set(tkSyncLines(it).map(x => x.id)));
    tkSyncRender();
  }
  // 自動回填改了單（失敗的也可能寫了一部分）：重讀看板讓卡片換欄；提示留著，也不再檢查一次
  if (r.state === 'applied' && ((r.items || []).length || (r.errors || []).length)) await tkBoard(null, false, true);
}
function tkSyncRender() {
  const box = $('tkSync'); if (!box) return; box.innerHTML = ''; box.className = 'tk-sync'; box.hidden = true;
  const r = TKS.data; if (!r) return;
  const warn = (text) => { box.className = 'tk-sync warn'; box.hidden = false; box.append(tkEl('div', '', text)); };
  if (r.state === 'blocked') { if (r.reason) warn(r.reason); return; }
  const items = r.items || [], errs = r.errors || [];
  const n = items.reduce((a, it) => a + tkSyncLines(it).length, 0);
  if (r.state === 'applied') {
    box.hidden = false; box.append(tkEl('div', '', `已回填 ${n} 項進度`));
    if (n || errs.length) box.append(tkBtn(TKS.open ? '收起' : '查看', () => { TKS.open = !TKS.open; tkSyncRender(); }, 'link'));
    if (TKS.open) tkSyncList(box, items, false);
  } else if (r.state === 'preview' && items.length) {
    box.hidden = false; box.append(tkEl('div', '', `有 ${n} 項進度可回填 GitLab`));
    box.append(tkBtn(TKS.open ? '收起' : '查看', () => { TKS.open = !TKS.open; tkSyncRender(); }, 'link'));
    if (TKS.open) tkSyncList(box, items, true);
  }
  for (const e of errs) { box.hidden = false; box.append(tkEl('div', 'err', '⚠ ' + (e.error || `#${e.iid} 回填失敗`))); }
  for (const m of TKS.errs) { box.hidden = false; box.append(tkEl('div', 'err', '⚠ ' + m)); }
}
function tkSyncList(box, items, pickable) {
  for (const it of items) {
    box.append(tkEl('div', 'tk-sync-t', `${tkNo(it.iid, TK.ctx)} ${it.title || ''}`));
    const set = TKS.picked.get(it.iid);
    for (const x of tkSyncLines(it)) {
      const l = tkEl('label'); const c = document.createElement('input'); c.type = 'checkbox'; c.checked = !pickable || !!set?.has(x.id); c.disabled = !pickable;
      const tied = it.status?.needs?.length ? [it.status.id, ...it.status.needs] : [];  // 狀態變更和造成它的事件：一起勾、一起取消
      c.dataset.id = x.id;
      c.onchange = () => {
        for (const id of tied.includes(x.id) ? tied : [x.id]) c.checked ? set.add(id) : set.delete(id);
        if (!tied.includes(x.id)) { tkSyncBtns(); return; }
        tkSyncRender(); [...document.querySelectorAll('#tkSync input')].find(i => i.dataset.id === x.id)?.focus();
      };
      l.append(c, tkEl('span', '', x.text)); if (pickable) box.append(l); else box.append(tkEl('div', 'mute', '・' + x.text));
    }
  }
  if (!pickable) return;
  const row = tkEl('div', 'btnrow'); row.id = 'tkSyncRow';
  const go = tkBtn('回填', tkSyncApply, 'primary'); go.id = 'tkSyncGo';
  row.append(go, tkBtn('這次略過', tkSyncSkip)); box.append(row); tkSyncBtns();
}
function tkSyncBtns() { const g = $('tkSyncGo'); if (g) g.disabled = ![...TKS.picked.values()].some(s => s.size); }
async function tkSyncApply() {
  const path = TK.path, items = (TKS.data?.items || []).map(it => ({iid: it.iid, ids: [...(TKS.picked.get(it.iid) || [])], seen_updated_at: it.updated_at})).filter(x => x.ids.length);
  if (!items.length) return;
  $('tkSyncGo').disabled = true; $('tkSyncGo').textContent = '回填中…';
  let r; try { r = await api().ticket_sync_apply(path, items); } catch (e) { r = {error: `${e}`}; }
  if (path !== TK.path) return;
  const bad = r.error ? [r.error] : (r.results || []).filter(x => !x.ok).map(x => x.error || `#${x.iid} 回填失敗`);
  TKS.errs = bad; TKS.hold = true;
  await tkBoard(null, false);  // 重讀看板並再檢查一次；失敗訊息保留顯示
}
async function tkSyncSkip() {
  const path = TK.path, ids = (TKS.data?.items || []).flatMap(it => tkSyncLines(it).map(x => x.id));
  try { await api().ticket_sync_skip(path, ids); } catch (e) { /* 略過失敗只是下次再提示 */ }
  TKS.data = null; tkSyncRender();
}
function tkNote(lines, link) {  // 頁面上方的訊息列：每項一行；link = {text, fn}
  const n = $('tkNote'); if (!n) return;
  n.innerHTML = ''; n.hidden = !lines.length && !link;
  for (const l of lines) n.append(tkEl('div', '', l));
  if (link) n.append(tkBtn(link.text, link.fn, 'link'));
}
function tkCardMatch(c) {
  if (TK.filterType && c.type !== TK.filterType) return false;
  const q = TK.q.trim().toLowerCase(); if (!q) return true;
  return [`#${c.iid}`, tkNo(c.iid, TK.ctx), c.title, c.author, c.assignee, c.subtype_name, c.requester?.name, c.requester?.org, ...(c.modules || [])].some(x => String(x || '').toLowerCase().includes(q));
}
function tkRender() {
  const d = TK.data, board = $('tkBoard'); if (!d || !board) return;
  tkSyncSel(TKP); tkBatchBar(TKP);
  $('tkTime').textContent = d.fetched_at ? '最後讀取 ' + fmtTime(d.fetched_at) : '';
  const cp = TK.ctx?.config_problem ? ['⚠ 議題單設定：' + TK.ctx.config_problem] : [];
  if (d.modules?.problem) cp.push('⚠ ' + d.modules.problem);
  if (TK.note) tkNote(TK.note.lines, TK.note.link); else tkNote([...cp, ...(d.truncated ? ['只顯示最近更新的 500 張'] : [])], cp.length ? {text: '議題單設定', fn: openTicketConfig} : null);
  if (TK.note && d.truncated) $('tkNote').append(tkEl('div', '', '只顯示最近更新的 500 張'));
  board.innerHTML = '';
  for (const col of d.columns) {
    const cards = col.cards.filter(tkCardMatch);
    const c = tkEl('div', 'tk-col'); c.dataset.key = col.key;
    const h = tkEl('div', 'tk-colh'); h.append(tkEl('b', '', col.name), tkEl('span', 'count soft', String(cards.length))); c.append(h);
    const list = tkEl('div', 'tk-cards');
    if (!cards.length) list.append(tkEl('div', 'tk-empty mute', col.cards.length ? '沒有符合的議題' : '（沒有議題）'));
    for (const k of cards) list.append(tkCard(k, col.key, TKP));
    c.append(list); board.append(c);
  }
}
function tkCard(k, key, view) {  // view：看板（單一專案 TKP 或跨專案 TKX），提供各卡片的專案設定、開啟路徑與選取狀態
  view = view || TKP;
  const ctx = view.ctx(k), sel = view.selecting, picked = sel && view.sel.has(view.key(k));
  const d = tkEl('div', 'tk-card' + (k.anomaly ? ' anomaly' : '') + (picked ? ' sel' : '')); d.tabIndex = 0; d.setAttribute('role', 'button'); d.dataset.iid = k.iid;
  if (k.project_path) d.dataset.project = k.project_path;
  const top = tkEl('div', 'tk-c1');
  if (sel) { const cb = tkEl('input', 'tk-chk'); cb.type = 'checkbox'; cb.checked = picked; cb.tabIndex = -1; top.append(cb); }
  if (k.project_name) { const t = tkEl('span', 'tag tk-proj', k.project_name); t.title = k.project_path; top.append(t); }
  top.append(tkEl('span', 'tk-iid', tkNo(k.iid, ctx)), tkEl('span', 'tag tk-type ' + (k.type || 'none'), k.type_name + (k.subtype_name ? '・' + k.subtype_name : '')));
  if (k.due) { const [, m, dd] = k.due.split('-'); const t = tkEl('span', 'tag tk-due', `期望 ${Number(m)}/${Number(dd)}`); t.title = `期望完成日 ${k.due}`; top.append(t); }
  if (k.requester) { const t = tkEl('span', 'tag tk-proxy-tag', `代：${tkProxyName(k.requester)}`); t.title = '外部人員提出（PM 代填）'; top.append(t); }
  if (k.anomaly) top.append(tkEl('span', 'tag BLOCKED', '異常關閉'));
  if (k.open_closed) top.append(tkEl('span', 'tag gray', 'Issue 未關閉'));
  const late = tkLate(k, key, undefined, ctx); if (late) top.append(tkEl('span', 'tag tk-late', `逾期 ${late} 天`));
  d.append(top, tkEl('div', 'tk-c2', k.title));
  if (k.reason) d.append(tkEl('div', 'tk-reason', k.reason));
  for (const t of k.label_note || []) d.append(tkEl('div', 'tk-reason tk-multi', t));  // 互斥標籤有多個值（設計 13.22）
  const mods = k.modules || [];
  if (mods.length) {
    const m = tkEl('div', 'tk-mods');
    for (const x of mods.slice(0, 2)) m.append(tkEl('span', 'tag tk-mod', x));
    if (mods.length > 2) { const more = tkEl('span', 'tag gray', `+${mods.length - 2}`); more.title = mods.slice(2).join('、'); m.append(more); }
    d.append(m);
  }
  for (const l of tkFlowLines(k.flow, ctx)) d.append(l);
  d.append(tkEl('div', 'tk-c3 mute', `提出人：${k.author || '未知'}・負責人：${k.assignee}`), tkEl('div', 'tk-c3 mute', fmtTime(k.updated_at)));
  const go = () => { if (view.selecting) tkToggle(view, k, key); else if (view.target(k)) tkOpenAt(view.target(k), k.iid, ctx); };
  d.onclick = go;
  d.onkeydown = ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); go(); } };
  return d;
}
function tkFlowLines(f, ctx) {  // 本機 ADF 的處理情形（設計 13.19）：處理中、排隊中、本機找不到的 Module
  if (!f) return [];
  const out = [];
  for (const w of f.working || []) {
    const e = tkEl('div', 'tk-fl work', `處理中：${w.module} ${w.work_item}（${w.finished ? '各階段已完成' : (w.stage || '進行中')}）`);
    e.dataset.flow = 'working'; out.push(e);
  }
  for (const q of f.queued || []) {
    const e = tkEl('div', 'tk-fl queue', `排隊中（${q.module} 正在處理 ${q.work_item}／${tkNo(q.iid, ctx)}）`);
    e.dataset.flow = 'queued'; out.push(e);
  }
  if ((f.missing || []).length) {
    const e = tkEl('div', 'tk-fl miss', `本機找不到 Module：${f.missing.join('、')}`);
    e.title = '可能在別的分支，或還沒有建立這個 Module'; e.dataset.flow = 'missing'; out.push(e);
  }
  return out;
}
function tkLabelLines(results) {
  const T = {created: '已建立', exists: '已存在（略過）', forbidden: '沒有權限建立'};
  return results.map(x => `${x.name}：${T[x.result] || x.result}`);
}
let tkSettingUp = false;  // 建立標籤／看板進行中：防連按（避免建出兩個「ADF 議題單」看板）
async function tkSetupLabels() {
  if (tkSettingUp) return; tkSettingUp = true;
  const path = TK.path; tkNote(['建立標籤中…']);
  let r; try { r = await api().ticket_setup_labels(path); } catch (e) { r = {error: `失敗：${e}`, kind: 'error'}; } finally { tkSettingUp = false; }
  if (path !== TK.path) return;
  if (r.error) { tkNote(['⚠ ' + r.error], glAuthKind(r.kind) ? {text: '連線設定', fn: () => openGitlab(true, r.error)} : null); return; }
  const lines = tkLabelLines(r.results || []), made = (r.results || []).filter(x => x.result === 'created').length, bad = (r.results || []).filter(x => x.result === 'forbidden').length;
  TK.note = {lines: [`建立議題單標籤：新增 ${made} 個${bad ? `，${bad} 個沒有權限` : ''}`, ...lines]}; tkRender();
}
async function tkSetupBoard() {
  if (tkSettingUp) return; tkSettingUp = true;
  const path = TK.path; tkNote(['建立「ADF 議題單」看板中…']);
  let r; try { r = await api().ticket_setup_board(path); } catch (e) { r = {error: `失敗：${e}`, kind: 'error'}; } finally { tkSettingUp = false; }
  if (path !== TK.path) return;
  if (r.error) { tkNote(['⚠ ' + r.error], glAuthKind(r.kind) ? {text: '連線設定', fn: () => openGitlab(true, r.error)} : null); return; }
  const added = r.added || [];
  TK.note = {lines: [added.length ? `「ADF 議題單」看板已建立，新增 ${added.length} 個欄位：` : '「ADF 議題單」看板的欄位已齊全，沒有新增', ...added]}; tkRender();
}

// ---------- 選取與批次處理（設計 13.24）----------
function tkSelectMode(view, on) {
  view.selecting = on; if (!on) view.sel.clear();
  view.render();
}
function tkToggle(view, k, col) {
  const key = view.key(k);
  if (view.sel.has(key)) view.sel.delete(key);
  else if (view.sel.size < TK_BATCH_MAX) view.sel.set(key, {k, col});
  view.render();
}
function tkSyncSel(view) {  // 重讀看板後：選取的單換成新讀到的資料（updated_at、可用動作），不在了就移除
  if (!view.sel.size) return;
  const now = new Map(view.cards().map(x => [view.key(x.k), x]));
  for (const key of [...view.sel.keys()]) { if (now.has(key)) view.sel.set(key, now.get(key)); else view.sel.delete(key); }
}
function tkBatchCan(b, x, view) {
  if (b.act) return (x.k.actions || []).includes(b.act);
  return x.k.state !== 'closed' && !!view.target(x.k);
}
function tkBatchBar(view) {
  const bar = view.bar(), btn = view.selBtn(); if (!bar) return;
  if (btn) btn.textContent = view.selecting ? '結束選取' : '選取';
  bar.innerHTML = ''; bar.hidden = !view.selecting; if (!view.selecting) return;
  const items = [...view.sel.values()], n = items.length;
  bar.append(tkEl('b', '', `已選 ${n} 張`), tkEl('span', 'mute', `（一次最多 ${TK_BATCH_MAX} 張）`));
  for (const b of TK_BATCH) {
    const bad = items.filter(x => !tkBatchCan(b, x, view)).length;
    const multi = b.id === 'assign' && new Set(items.map(x => view.project(x.k))).size > 1;
    const e = tkBtn(b.name, () => tkBatchOpen(view, b)); e.dataset.batch = b.id;
    e.disabled = !n || bad > 0 || multi;
    e.title = !n ? '請先勾選議題單' : multi ? '指派只能用在同一個專案的單（成員清單依專案而不同）' : bad ? `有 ${bad} 張不能做「${b.name}」` : '';
    bar.append(e);
  }
  bar.append(tkBtn('全部取消勾選', () => { view.sel.clear(); view.render(); }, 'link'));
}
const TKB = {view: null, b: null, running: false, stop: false, assignee: null, items: []};
function tkbErr(t) { $('tkbErr').hidden = !t; $('tkbErr').textContent = t ? '⚠ ' + t : ''; }
function tkbState() {
  const b = TKB.b; if (!b) return;
  const text = $('tkbComment')?.value || '';
  $('tkbGo').disabled = TKB.running || (b.comment === 'required' && !text.trim()) || text.length > 10000 || (b.id === 'assign' && !TKB.assignee);
}
function tkBatchOpen(view, b) {
  const items = [...view.sel.values()]; if (!items.length || items.length > TK_BATCH_MAX) return;
  Object.assign(TKB, {view, b, running: false, stop: false, assignee: null, items});
  $('tkbTitle').textContent = `批次：${b.name}（${items.length} 張）`;
  $('tkbInfo').textContent = '依序逐張送出；每張先確認沒有被別人改過，改過的跳過、不覆蓋。前面成功的單不會因為後面失敗而撤銷。';
  const f = $('tkbForm'); f.innerHTML = ''; f.disabled = false;
  if (b.id === 'assign') {
    const who = tkEl('div', 'tk-assrow', '負責人：（尚未選擇）'); who.id = 'tkbWho';
    f.append(who, tkPicker(m => { TKB.assignee = m; who.textContent = `負責人：${m.name}（@${m.username}）`; tkbState(); }, () => TKB.view.target(TKB.items[0].k)));
  } else {
    const l = tkEl('label', '', b.comment === 'required' ? '留言（必填，每張單送同一段）' : '留言（選填，每張單送同一段）');
    const ta = tkEl('textarea'); ta.id = 'tkbComment'; ta.rows = 4; ta.maxLength = 10000; ta.oninput = tkbState; l.append(ta); f.append(l);
  }
  const ul = $('tkbResults'); ul.innerHTML = ''; ul.hidden = false;
  for (const x of items) { const li = tkEl('li', 'wait', `${tkBatchName(view, x.k)}　${x.k.title}`); ul.append(li); }
  tkbErr(''); $('tkbGo').hidden = false; $('tkbGo').textContent = '執行'; $('tkbStop').hidden = true; $('tkbCancel').textContent = '取消'; $('tkbCancel').disabled = false;
  tkbState(); $('tkBatchDlg').showModal();
}
const tkBatchName = (view, k) => (k.project_name ? k.project_name + ' ' : '') + tkNo(k.iid, view.ctx(k));
function tkbResult(r) {  // ticket_act／assign／comment 的回應 → [樣式, 文字]
  if (!r.error) return r.note_error ? ['skip', '狀態已改，留言沒有送出'] : ['ok', '成功'];
  if (r.kind === 'conflict') return ['skip', '被別人改過，已跳過'];
  if (r.kind === 'invalid_action') return ['skip', '狀態已不能做這個動作，已跳過'];
  if (r.kind === 'forbidden') return ['bad', '權限不足'];
  return ['bad', r.error || '失敗'];
}
$('tkbGo').onclick = async () => {
  const {view, b, items} = TKB; if (TKB.running || !b || $('tkbGo').disabled) return;
  const text = $('tkbComment')?.value || '', who = TKB.assignee;
  TKB.running = true; TKB.stop = false; $('tkbForm').disabled = true; $('tkbGo').hidden = true; $('tkbStop').hidden = false; $('tkbStop').disabled = false;
  $('tkbCancel').disabled = true; tkbErr('');
  const lis = [...$('tkbResults').children], failed = new Set();
  let i = 0;
  for (; i < items.length; i++) {
    if (TKB.stop) break;
    const {k} = items[i], path = view.target(k), li = lis[i];
    li.className = 'wait'; li.textContent = `${tkBatchName(view, k)}　送出中…`;
    let r;
    try {
      r = b.act ? await api().ticket_act(path, k.iid, b.act, k.updated_at || '', text, null, null)
        : b.id === 'assign' ? await api().ticket_assign(path, k.iid, who.id)
        : await api().ticket_comment(path, k.iid, text);
    } catch (e) { r = {error: `送出失敗：${e}`, kind: 'error'}; }
    const [cls, msg] = tkbResult(r);
    li.className = cls; li.textContent = `${tkBatchName(view, k)}　${k.title}：${msg}`;
    if (cls !== 'ok') failed.add(view.key(k));
    if (r.kind === 'unauthorized') { tkbErr(r.error); i++; break; }
  }
  for (let j = i; j < items.length; j++) { lis[j].className = 'wait'; lis[j].textContent = `${tkBatchName(view, items[j].k)}　${items[j].k.title}：未執行`; failed.add(view.key(items[j].k)); }
  TKB.running = false; $('tkbStop').hidden = true; $('tkbCancel').disabled = false; $('tkbCancel').textContent = '關閉';
  const ok = items.length - failed.size;
  $('tkbInfo').textContent = `完成：成功 ${ok} 張` + (failed.size ? `，其他 ${failed.size} 張維持勾選，可以再試` : '');
  for (const key of [...view.sel.keys()]) if (!failed.has(key)) view.sel.delete(key);  // 成功的取消勾選，失敗的保留
  view.reload(); todoLoad(true);
};
$('tkbStop').onclick = () => { TKB.stop = true; $('tkbStop').disabled = true; $('tkbStop').textContent = '停止中…'; };
$('tkbCancel').onclick = () => { if (!TKB.running) { if (TK.pickClear) { TK.pickClear(); TK.pickClear = null; } $('tkBatchDlg').close(); } };
$('tkBatchDlg').addEventListener('cancel', ev => { if (TKB.running) ev.preventDefault(); });
$('tkBatchDlg').addEventListener('close', () => { $('tkbStop').textContent = '停止'; });

// ---------- 跨專案看板（設計 13.24）----------
TKX.ctxOf = path => {
  const p = (TKX.data?.projects || []).find(x => x.path === path);
  return {role: S.settings.role, statuses: TK_STATUSES, web_url: '', types: TKX.data?.types || TK_TYPES, config: p?.config || {}};
};
function tkxMatch(k, col) {
  if (TKX.projs && !TKX.projs.has(k.project_path)) return false;
  if (TKX.type && k.type !== TKX.type) return false;
  if (TKX.late && !tkLate(k, col, undefined, TKX.ctxOf(k.project_path))) return false;
  if (TKX.showOpenClosed && !k.open_closed) return false;
  const q = TKX.q.trim().toLowerCase(); if (!q) return true;
  return [`#${k.iid}`, tkNo(k.iid, TKX.ctxOf(k.project_path)), k.title, k.author, k.assignee, k.project_path, k.subtype_name,
          k.requester?.name, k.requester?.org, k.from_name, ...(k.modules || [])].some(x => String(x || '').toLowerCase().includes(q));
}
function tkxProjects() {  // 專案多選：預設全部（TKX.projs = null）
  const box = $('tkxProjs'); box.innerHTML = '';
  const ps = TKX.data?.projects || [];
  for (const p of ps) {
    const l = tkEl('label', 'toggle'), cb = document.createElement('input'); cb.type = 'checkbox'; cb.dataset.path = p.path;
    cb.checked = !TKX.projs || TKX.projs.has(p.path);
    cb.onchange = () => {
      const on = [...box.querySelectorAll('input')].filter(x => x.checked).map(x => x.dataset.path);
      TKX.projs = on.length === ps.length ? null : new Set(on); tkxRender();
    };
    l.title = p.path; l.append(cb, document.createTextNode(` ${p.name}（${p.count}）`)); box.append(l);
  }
}
function tkxRender() {
  const d = TKX.data, board = $('tkxBoard'); if (!d || !board) return;
  tkSyncSel(TKX); tkBatchBar(TKX);
  const n = TKX.projs ? TKX.projs.size : (d.projects || []).length;
  $('tkxProjSum').textContent = TKX.projs ? `專案（${n} / ${(d.projects || []).length}）` : `專案（全部 ${n} 個）`;
  const note = $('tkxNote'); note.innerHTML = '';
  const lines = [...(d.errors || []).map(x => '⚠ ' + x), ...(d.notes || [])];
  for (const l of lines) note.append(tkEl('div', '', l));
  const oc = d.columns.filter(c => ['closed', 'rejected'].includes(c.key)).flatMap(c => c.cards).length;
  if (oc) note.append(tkBtn(TKX.showOpenClosed ? '顯示全部的單' : `有 ${oc} 張已結案或不處理但 Issue 未關閉，只看這些`, () => { TKX.showOpenClosed = !TKX.showOpenClosed; tkxRender(); }, 'link'));
  if (!(d.projects || []).length && !(d.errors || []).length) note.append(tkEl('div', '', '沒有加入 App、而且在這台 GitLab 上的專案'));
  note.hidden = !note.childElementCount;
  board.innerHTML = '';
  for (const col of d.columns) {
    if (['closed', 'rejected'].includes(col.key) && !TKX.showOpenClosed) continue;  // 只讀未關閉的單：這兩欄只有異常單
    const cards = col.cards.filter(k => tkxMatch(k, col.key));
    const c = tkEl('div', 'tk-col'); c.dataset.key = col.key;
    const h = tkEl('div', 'tk-colh'); h.append(tkEl('b', '', col.name), tkEl('span', 'count soft', String(cards.length))); c.append(h);
    const list = tkEl('div', 'tk-cards');
    if (!cards.length) list.append(tkEl('div', 'tk-empty mute', col.cards.length ? '沒有符合的議題' : '（沒有議題）'));
    for (const k of cards) list.append(tkCard(k, col.key, TKX));
    c.append(list); board.append(c);
  }
}
async function tkxLoad() {
  const my = ++TKX.seq; TKX.loading = true;
  $('tkxRe').disabled = true; $('tkxRe').textContent = '讀取中…';
  if (!TKX.data) { $('tkxBoard').innerHTML = ''; $('tkxBoard').append(tkEl('p', 'mute', '讀取所有專案的議題單中…')); }
  let r; try { r = await api().ticket_cross_board(); } catch (e) { r = {error: `讀取失敗：${e}`, kind: 'error'}; }
  if (my !== TKX.seq) return;
  TKX.loading = false; $('tkxRe').disabled = false; $('tkxRe').textContent = '重新整理';
  if (r.error) {
    TKX.data = null; const b = $('tkxBoard'); b.innerHTML = ''; b.append(tkEl('p', 'gl-err', '⚠ ' + r.error));
    if (glAuthKind(r.kind)) b.append(tkBtn('連線設定', () => openGitlab(true, r.error), 'primary'));
    $('tkxBatch').hidden = true; return;
  }
  TKX.data = r;
  if (TKX.projs) TKX.projs = new Set([...TKX.projs].filter(p => r.projects.some(x => x.path === p)));
  $('tkxTime').textContent = r.fetched_at ? '最後讀取 ' + fmtTime(r.fetched_at) : '';
  const t = $('tkxType'), cur = t.value; t.innerHTML = ''; t.add(new Option('全部類型', ''));
  for (const [k, n] of Object.entries(r.types || TK_TYPES)) t.add(new Option(n, k));
  t.value = TKX.type || cur; TKX.type = t.value;  // 議題統計帶入的類型（選項重建後才能選）
  tkxProjects(); tkxRender();
}
$('btnCross').onclick = () => { $('tkCrossDlg').showModal(); tkxLoad(); };
$('tkxRe').onclick = () => { if (!TKX.loading) tkxLoad(); };
$('tkxSelect').onclick = () => tkSelectMode(TKX, !TKX.selecting);
$('tkxType').onchange = () => { TKX.type = $('tkxType').value; tkxRender(); };
$('tkxLate').onchange = () => { TKX.late = $('tkxLate').checked; tkxRender(); };
$('tkxQ').oninput = () => { TKX.q = $('tkxQ').value; tkxRender(); };
$('tkxClose').onclick = () => $('tkCrossDlg').close();
$('tkCrossDlg').addEventListener('close', () => { TKX.selecting = false; TKX.sel.clear(); });

// ---------- 議題統計（設計 13.25）：背景統計，畫面每 400ms 查一次進度；點數字開跨專案看板並帶入篩選 ----------
const TS = {job: null, timer: null, data: null, all: [], projs: null, deb: null, busy: false};
const tsNum = (n, fn) => { const b = tkBtn(String(n), n ? fn : () => {}, 'ts-num' + (n ? '' : ' zero')); if (!n) b.disabled = true; return b; };
const tsDay = v => v === null || v === undefined ? '—' : `${v.toFixed(1)} 天`;
function tsOpen() { $('tkStatsDlg').showModal(); tsRun(); }
async function tsStop() {  // 停掉目前的統計（不等結果）
  clearInterval(TS.timer); TS.timer = null;
  if (TS.job && TS.busy) { try { await api().ticket_stats_cancel(TS.job); } catch (e) { /* 已結束 */ } }
  TS.busy = false;
}
async function tsRun() {
  await tsStop();
  const days = Number($('tsDays').value) || 90;
  const projects = TS.projs ? [...TS.projs] : null;
  $('tsExport').disabled = true; $('tsRe').disabled = true;
  tsProg('準備中…', 0, 0);
  let r; try { r = await api().ticket_stats_start(days, projects); } catch (e) { r = {error: `統計失敗：${e}`, kind: 'error'}; }
  if (r.error) { $('tsRe').disabled = false; return tsFail(r); }
  TS.job = r.job; TS.all = r.all_projects || []; TS.busy = true; tsProjects();
  const job = r.job;
  TS.timer = setInterval(async () => {
    if (TS.job !== job || TS.polling) return; TS.polling = true;
    let p; try { p = await api().ticket_stats_poll(job); } catch (e) { p = {done: true, error: `統計失敗：${e}`, kind: 'error'}; }
    finally { TS.polling = false; }
    if (TS.job !== job) return;
    if (!p.done) return tsProg(p.phase === 'events' ? `讀取處理紀錄 ${p.n} / ${p.total}` : `讀取議題單：專案 ${p.n} / ${p.total}`, p.n, p.total);
    clearInterval(TS.timer); TS.timer = null; TS.busy = false; $('tsRe').disabled = false; $('tsProg').hidden = true;
    if (p.cancelled) { if (!TS.data) { $('tsBody').innerHTML = ''; $('tsBody').append(tkEl('p', 'mute', '已取消統計')); } return; }
    if (p.error) return tsFail(p);
    TS.data = p; $('tsExport').disabled = false; tsRender();
  }, 400);
}
function tsProg(text, n, total) {
  $('tsProg').hidden = false; $('tsProgText').textContent = text;
  const bar = $('tsProgBar'); if (total) { bar.max = total; bar.value = n; } else bar.removeAttribute('value');
}
function tsFail(r) {
  $('tsProg').hidden = true; TS.data = null; const b = $('tsBody'); b.innerHTML = ''; b.append(tkEl('p', 'gl-err', '⚠ ' + r.error));
  if (glAuthKind(r.kind)) b.append(tkBtn('連線設定', () => { $('tkStatsDlg').close(); openGitlab(true, r.error); }, 'primary'));
}
function tsProjects() {  // 專案多選：預設全部（TS.projs = null）；改選後稍等再重新統計
  const box = $('tsProjs'); box.innerHTML = '';
  if (TS.projs) TS.projs = new Set([...TS.projs].filter(p => TS.all.includes(p)));
  for (const p of TS.all) {
    const l = tkEl('label', 'toggle'), cb = document.createElement('input'); cb.type = 'checkbox'; cb.dataset.path = p;
    cb.checked = !TS.projs || TS.projs.has(p);
    cb.onchange = () => {
      const on = [...box.querySelectorAll('input')].filter(x => x.checked).map(x => x.dataset.path);
      TS.projs = on.length === TS.all.length ? null : new Set(on); tsProjSum();
      clearTimeout(TS.deb); TS.deb = setTimeout(tsRun, 600);
    };
    l.title = p; l.append(cb, document.createTextNode(' ' + p.split('/').pop())); box.append(l);
  }
  tsProjSum();
}
function tsProjSum() { $('tsProjSum').textContent = TS.projs ? `專案（${TS.projs.size} / ${TS.all.length}）` : `專案（全部 ${TS.all.length} 個）`; }
function tsBoard(f) {  // 開跨專案看板並帶入篩選：{project, type, late, q}
  const projs = f.project ? new Set([f.project]) : (TS.projs ? new Set(TS.projs) : null);
  $('tkStatsDlg').close();
  TKX.projs = projs; TKX.type = f.type || ''; TKX.late = !!f.late; TKX.q = f.q || ''; TKX.showOpenClosed = false;
  $('tkxLate').checked = TKX.late; $('tkxQ').value = TKX.q; $('tkxType').value = TKX.type;
  $('tkCrossDlg').showModal(); tkxLoad();
}
function tsTable(title, list, filt) {  // 目前狀況的一個維度：名稱｜張數｜逾期（數字可以點）
  const sec = tkEl('div'), t = tkEl('table', 'ts-tbl'), box = tkEl('div', 'ts-box');
  sec.dataset.dim = title;
  const h = t.createTHead().insertRow(); ['', '張數', '逾期'].forEach((x, i) => h.append(tkEl('th', '', i ? x : title)));
  const body = t.createTBody();
  for (const x of list) {
    const tr = body.insertRow(); tr.dataset.key = x.key;
    tr.insertCell().textContent = x.name;
    tr.insertCell().append(tsNum(x.count, () => tsBoard(filt(x))));
    tr.insertCell().append(tsNum(x.late, () => tsBoard({...filt(x), late: true})));
  }
  if (!list.length) body.insertRow().insertCell().textContent = '（沒有未關閉的單）';
  box.append(t); sec.append(box); return sec;
}
function tsChart(trend) {  // 每週新增與結案：分組長條圖（一個 y 軸、細長條、頂端圓角），滑過顯示該週數字
  const W = 720, H = 220, L = 32, R = 8, T = 10, B = 26, pw = W - L - R, ph = H - T - B;
  const max = Math.max(1, ...trend.flatMap(w => [w.created, w.closed]));
  const step = Math.max(1, Math.ceil(max / 4)), top = step * Math.ceil(max / step);
  const ns = 'http://www.w3.org/2000/svg', el = (tag, a) => { const e = document.createElementNS(ns, tag); for (const k in a) e.setAttribute(k, a[k]); return e; };
  const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': '每週新增與結案張數'});
  for (let v = 0; v <= top; v += step) {
    const y = T + ph - ph * v / top;
    svg.append(el('line', {x1: L, x2: W - R, y1: y, y2: y, class: 'grid'}));
    const tx = el('text', {x: L - 6, y: y + 4, 'text-anchor': 'end', class: 'axis'}); tx.textContent = String(v); svg.append(tx);
  }
  const n = trend.length || 1, slot = pw / n, bw = Math.max(2, Math.min(18, (slot - 6) / 2 - 1));
  const bar = (x, v, cls) => {
    if (!v) return;
    const h = ph * v / top, y = T + ph - h, r = Math.min(4, bw / 2, h);
    svg.append(el('path', {class: cls, d: `M${x},${T + ph}V${y + r}Q${x},${y} ${x + r},${y}H${x + bw - r}Q${x + bw},${y} ${x + bw},${y + r}V${T + ph}Z`}));
  };
  const every = Math.ceil(n / 12), tip = $('tsTip');
  trend.forEach((w, i) => {
    const cx = L + slot * i + slot / 2;
    bar(cx - bw - 1, w.created, 's1'); bar(cx + 1, w.closed, 's2');  // 兩條之間 2px 間隔
    if (i % every === 0) { const t = el('text', {x: cx, y: H - 8, 'text-anchor': 'middle', class: 'axis'}); const [, m, d] = w.week.split('-'); t.textContent = `${+m}/${+d}`; svg.append(t); }
    const hit = el('rect', {x: L + slot * i, y: T, width: slot, height: ph, class: 'hit'});
    hit.onmousemove = ev => { tip.hidden = false; tip.textContent = `${w.week} 起的一週：新增 ${w.created}、結案 ${w.closed}`; tip.style.left = ev.clientX + 12 + 'px'; tip.style.top = ev.clientY + 12 + 'px'; };
    hit.onmouseleave = () => { tip.hidden = true; };
    svg.append(hit);
  });
  return svg;
}
function tsRender() {
  const d = TS.data, body = $('tsBody'); if (!d) return;
  body.innerHTML = '';
  $('tsTime').textContent = `${d.days} 天（${fmtTime(d.start)} 起）・讀取 ${fmtTime(d.fetched_at)}`;
  const note = $('tsNote'); note.innerHTML = '';
  for (const l of [...(d.errors || []).map(x => '⚠ ' + x), ...(d.notes || [])]) note.append(tkEl('div', '', l));
  if (!(d.projects || []).length && !(d.errors || []).length) note.append(tkEl('div', '', '沒有加入 App、而且在這台 GitLab 上的專案'));
  note.hidden = !note.childElementCount;
  const cur = d.current;
  // 目前狀況
  const s1 = tkEl('section'); s1.append(tkEl('h4', '', '目前狀況（未關閉的單）'));
  const hero = tkEl('div', 'ts-hero');
  const tile = (n, label, f, id) => { const b = tkEl('button', 'ts-tile'); b.type = 'button'; b.id = id; b.append(tkEl('b', '', String(n)), tkEl('span', '', label)); b.onclick = () => tsBoard(f); return b; };
  hero.append(tile(cur.total, '未關閉', {}, 'tsTotal'), tile(cur.late, '逾期', {late: true}, 'tsLate'));
  s1.append(hero);
  const grid = tkEl('div', 'ts-grid');
  grid.append(
    tsTable('狀態', cur.by_status, () => ({})),
    tsTable('類型', cur.by_type, x => { const [t, sub] = x.key.split('/'); return {type: t, q: sub ? x.name.split('／').pop() : ''}; }),
    tsTable('來源', cur.by_from, x => ({q: x.key ? x.name : ''})),
    tsTable('負責人', cur.by_assignee, x => ({q: x.name})),
    tsTable('Module', cur.by_module, x => ({q: x.key})),
    tsTable('專案', cur.by_project, x => ({project: x.key})));
  s1.append(grid, tkEl('p', 'mute small', '狀態欄位的數字會開啟看板（看板依狀態分欄）；負責人、來源、Module 以搜尋文字帶入看板。'));
  // 每週趨勢
  const s2 = tkEl('section'); s2.append(tkEl('h4', '', '每週新增與結案'));
  const tr = tkEl('div', 'ts-trend'), ch = tkEl('div', 'ts-chart');
  const lg = tkEl('div', 'ts-legend');
  for (const [cls, name] of [['--series-1', '新增'], ['--series-2', '結案']]) { const s = tkEl('span'), i = tkEl('i'); i.style.background = `var(${cls})`; s.append(i, document.createTextNode(name)); lg.append(s); }
  ch.append(lg, tsChart(d.trend));
  const tb = tkEl('div', 'ts-box'), tt = tkEl('table', 'ts-tbl'); tt.id = 'tsTrendTbl';
  const th = tt.createTHead().insertRow(); ['週（週一起）', '新增', '結案'].forEach(x => th.append(tkEl('th', '', x)));
  const tbody = tt.createTBody();
  for (const w of [...d.trend].reverse()) { const r = tbody.insertRow(); [w.week, w.created, w.closed].forEach(v => { r.insertCell().textContent = String(v); }); }
  tb.append(tt); tr.append(ch, tb); s2.append(tr);
  // 處理時間
  const s3 = tkEl('section'); s3.append(tkEl('h4', '', '處理時間（期間內建立的單，日曆天）'));
  const pt = tkEl('table', 'ts-tbl'); pt.id = 'tsPhaseTbl';
  const ph = pt.createTHead().insertRow(); ph.append(tkEl('th', '', '階段'));
  for (const p of d.phases) ph.append(tkEl('th', '', `${p.type_name}（${p.count} 張）`));
  const pb = pt.createTBody();
  (d.phases[0]?.stages || []).forEach((s, i) => {
    const r = pb.insertRow(); r.insertCell().textContent = s.name;
    for (const p of d.phases) { const x = p.stages[i]; r.insertCell().textContent = x.count ? `中位 ${tsDay(x.median)}・平均 ${tsDay(x.mean)}（${x.count}）` : '—'; }
  });
  const pw = tkEl('div', 'ts-wide'); pw.append(pt); s3.append(pw);
  const ev = d.events || {}, extra = [];
  if (ev.failed) extra.push(`${ev.failed} 張讀不到處理紀錄，沒有算進時間`);
  if (d.rejected) extra.push(`${d.rejected} 張不處理的單沒有算`);
  s3.append(tkEl('p', 'mute small', ['確認＝建立→第一次確認；開工＝第一次確認→第一次處理中；處理＝第一次處理中→最後一次完成；驗收＝最後一次完成→結案。', ...extra].join(' ')));
  // 停留時間
  const s4 = tkEl('section'); s4.append(tkEl('h4', '', '各狀態停留時間'));
  const dt = tkEl('table', 'ts-tbl'); dt.id = 'tsDwellTbl';
  const dh = dt.createTHead().insertRow(); ['狀態', '張數', '中位數', '平均'].forEach(x => dh.append(tkEl('th', '', x)));
  const db = dt.createTBody();
  for (const x of d.dwell) { const r = db.insertRow(); [x.name, String(x.count), tsDay(x.median), tsDay(x.mean)].forEach(v => { r.insertCell().textContent = v; }); }
  const dw = tkEl('div', 'ts-wide'); dw.style.maxWidth = '520px'; dw.append(dt); s4.append(dw);
  body.append(s1, s2, s3, s4);
}
async function tsExport() {
  if (!TS.job) return;
  $('tsExport').disabled = true;
  let r; try { r = await api().ticket_stats_export(TS.job); } catch (e) { r = {error: `匯出失敗：${e}`}; }
  $('tsExport').disabled = false;
  if (r.cancelled) return;
  const note = $('tsNote'); note.hidden = false;
  note.prepend(tkEl('div', r.ok ? 'ts-exported' : 'gl-err', r.ok ? `已匯出：${r.files.join('、')}` : '⚠ ' + r.error));
}
$('btnStats').onclick = tsOpen;
$('tsDays').onchange = () => tsRun();
$('tsRe').onclick = () => tsRun();
$('tsCancel').onclick = async () => { if (TS.job) { $('tsProgText').textContent = '取消中…'; try { await api().ticket_stats_cancel(TS.job); } catch (e) { /* 已結束 */ } } };
$('tsExport').onclick = tsExport;
$('tsClose').onclick = () => $('tkStatsDlg').close();
$('tkStatsDlg').addEventListener('close', () => { clearTimeout(TS.deb); tsStop(); $('tsProg').hidden = true; $('tsTip').hidden = true; $('tsRe').disabled = false; });

// 議題單設定（設計 13.16）：設定用 Issue；存檔前重新讀取，被別人改過就重新載入
const TKC = {path: null, cur: null, seq: 0, saving: false};
const TKC_DAYS = {bug: 'tkcBug', feature: 'tkcFeature', other: 'tkcOther'};
function tkcErr(text) { $('tkcErr').hidden = !text; $('tkcErr').textContent = text ? '⚠ ' + text : ''; }
function tkcValues() {
  const due = {}; for (const [k, id] of Object.entries(TKC_DAYS)) due[k] = Number($(id).value);
  const sub = {}; for (const el of document.querySelectorAll('#tkcSubDays input')) if (el.value.trim() !== '') sub[el.dataset.sub] = Number(el.value);
  return {ticket_prefix: $('tkcPrefix').value.trim(), due_days: due, due_days_subtype: sub};
}
function tkcSubtypes() {  // 內建表單的子類（同一個 id 可能出現在多個類型）→ [{id, label}]
  const out = new Map();
  for (const [kind, f] of Object.entries(TK.ctx?.forms || {})) for (const x of f.subtypes || []) {
    const e = out.get(x.id) || {id: x.id, names: []}; e.names.push(`${(TK.ctx.types || TK_TYPES)[kind]}・${x.label}`); out.set(x.id, e);
  }
  return [...out.values()].map(e => ({id: e.id, label: e.names.join('、')}));
}
function tkcCheck() {  // 畫面先檢查一次（後端仍會再檢查）；回錯誤文字或 ''
  const v = tkcValues();
  if (v.ticket_prefix && !/^[A-Za-z][A-Za-z0-9]{0,9}$/.test(v.ticket_prefix)) return '單號前綴只能是英文字母開頭的英文或數字，最多 10 個字';
  if (Object.values(v.due_days).some(n => !Number.isInteger(n) || n < 1 || n > 365)) return '處理天數要是 1 到 365 的整數';
  if (Object.values(v.due_days_subtype).some(n => !Number.isInteger(n) || n < 1 || n > 365)) return '子類處理天數要是 1 到 365 的整數，或留空沿用類型的天數';
  return '';
}
const TK_ADF_IDS = ['REQ', 'BR', 'FS', 'TC', 'AC', 'DEC', 'WI'];  // ADF 自己的 ID 開頭（設計 13.20）
function tkcState() {
  const bad = TKC.cur ? tkcCheck() : '', px = $('tkcPrefix').value.trim(), clash = TK_ADF_IDS.includes(px.toUpperCase());
  $('tkcPrefixWarn').hidden = !clash;
  $('tkcPrefixWarn').textContent = clash ? `單號前綴「${px}」與 ADF 的 ID 開頭（${px.toUpperCase()}-）相同，Work Item 對應可能誤判；建議改用其他前綴` : '';
  $('tkcSave').disabled = !TKC.cur || TKC.cur.readonly || TKC.saving || !!bad;
  if (TKC.cur && !TKC.cur.readonly && !TKC.saving) tkcErr(bad);
}
function tkcFill(r, warn) {
  TKC.cur = {iid: r.iid ?? null, updated_at: r.updated_at || '', readonly: false};
  const c = r.config || {};
  $('tkcPrefix').value = c.ticket_prefix || '';
  for (const [k, id] of Object.entries(TKC_DAYS)) $(id).value = (c.due_days || {})[k] ?? '';
  const box = $('tkcSubDays'), subs = tkcSubtypes(), cur = c.due_days_subtype || {}; box.innerHTML = '';
  for (const x of subs) {
    const l = tkEl('label', '', `${x.label}（${x.id}）`), inp = tkEl('input'); inp.type = 'number'; inp.min = 1; inp.max = 365; inp.step = 1;
    inp.dataset.sub = x.id; inp.value = cur[x.id] ?? ''; inp.placeholder = '沿用類型'; inp.addEventListener('input', tkcState); l.append(inp); box.append(l);
  }
  const other = Object.entries(cur).filter(([k]) => !subs.some(x => x.id === k));  // 表單沒有的子類：沿用設定單上的值
  $('tkcSub').hidden = !other.length; $('tkcSub').textContent = other.length ? '其他子類（表單沒有，沿用設定單上的值）：' + other.map(([k, v]) => `${k} ${v} 天`).join('、') : '';
  $('tkcInfo').textContent = r.iid ? `設定單 #${r.iid}` + (r.updated_at ? `・最後修改 ${fmtTime(r.updated_at)}` : '') : '此專案尚未設定議題單，目前使用 App 內建預設；按「儲存」會建立設定單';
  const w = [warn, r.problem, r.iid ? r.notice : null].filter(Boolean);
  $('tkcWarn').hidden = !w.length; $('tkcWarn').textContent = w.join('\n');
  $('tkcOpen').hidden = !r.web_url; $('tkcOpen').onclick = () => api().open_external(r.web_url);
  $('tkcFs').disabled = false; tkcState();
}
async function tkcLoad(warn) {
  const path = TKC.path, my = ++TKC.seq; TKC.cur = null;
  $('tkcInfo').textContent = '讀取中…'; $('tkcWarn').hidden = true; $('tkcFs').disabled = true; $('tkcOpen').hidden = true; tkcErr(''); tkcState();
  let r; try { r = await api().ticket_config(path); } catch (e) { r = {error: `讀取失敗：${e}`, kind: 'error'}; }
  if (my !== TKC.seq || path !== TKC.path || !$('tkCfgDlg').open) return;
  if (r.error) { $('tkcInfo').textContent = ''; tkcErr(r.error); return; }
  tkcFill(r, warn);
}
function openTicketConfig() {
  if (!TK.path) return;
  TKC.path = TK.path; TKC.saving = false; $('tkCfgDlg').showModal(); tkcLoad();
}
for (const id of ['tkcPrefix', ...Object.values(TKC_DAYS)]) $(id).addEventListener('input', tkcState);
$('tkcCancel').onclick = () => { if (!TKC.saving) $('tkCfgDlg').close(); };
$('tkCfgDlg').addEventListener('cancel', ev => { if (TKC.saving) ev.preventDefault(); });
$('tkcSave').onclick = async () => {
  if (!TKC.cur || TKC.saving || tkcCheck()) return;
  const path = TKC.path, cur = TKC.cur; TKC.saving = true; $('tkcFs').disabled = true; $('tkcSave').textContent = '儲存中…'; tkcState();
  let r; try { r = await api().ticket_config_save(path, tkcValues(), cur.iid, cur.updated_at); } catch (e) { r = {error: `儲存失敗：${e}`, kind: 'error'}; }
  TKC.saving = false; $('tkcSave').textContent = '儲存';
  if (path !== TKC.path || !$('tkCfgDlg').open) return;
  if (r.error) {
    if (r.kind === 'conflict') { tkcLoad(r.error); return; }
    $('tkcFs').disabled = false;
    if (r.kind === 'readonly') { TKC.cur.readonly = true; $('tkcFs').disabled = true; }
    tkcErr(r.error); $('tkcSave').disabled = TKC.cur.readonly;
    return;
  }
  $('tkCfgDlg').close();
  if (TK.path === path && TK.ctx) { TK.ctx = {...TK.ctx, config: r.config, config_problem: r.problem || null}; }
  TK.note = {lines: [r.created ? `已建立議題單設定（設定單 #${r.iid}）` + (r.locked === false ? '；沒有權限鎖定討論，請 Maintainer 在 GitLab 鎖定' : '') : '議題單設定已儲存']};
  tkRender();
};

// 提出需求
// 提出需求的表單（設計 13.23）：類型 → 子類與欄位；角色是 PM 時可以代外部人員提出
const tkForm = k => TK.ctx?.forms?.[k] || null;
function tkFormFields(kind) {  // 依類型產生欄位；換類型時同 id 的欄位保留已填的內容
  const box = $('tkFields'), keep = {};
  for (const el of box.querySelectorAll('[data-fid]')) keep[el.dataset.fid] = el.value;
  box.innerHTML = '';
  const f = tkForm(kind), sub = $('tkSubtype'); sub.innerHTML = ''; $('tkSubBox').hidden = !f;
  if (!f) return;
  for (const x of f.subtypes) sub.add(new Option(x.label, x.id));
  sub.value = f.subtypes[0].id;
  for (const x of f.fields) {
    let el;
    if (x.type === 'text') { el = tkEl('textarea'); el.rows = 6; el.maxLength = 20000; }
    else if (x.type === 'select') { el = tkEl('select'); el.add(new Option(x.required ? '請選擇' : '（不填）', '')); for (const o of x.options || []) el.add(new Option(o.label, o.id)); }
    else { el = tkEl('input'); el.type = {date: 'date', datetime: 'datetime-local'}[x.type] || 'text'; if (x.type === 'line') el.maxLength = 200; el.autocomplete = 'off'; }
    el.id = 'tkF_' + x.id; el.dataset.fid = x.id; el.dataset.req = x.required ? '1' : ''; el.value = keep[x.id] ?? '';
    el.addEventListener('input', tkFormState); el.addEventListener('change', tkFormState);
    const l = tkEl('label', '', `${x.label}（${x.required ? '必填' : '選填'}）`); l.append(el); box.append(l);
  }
}
function tkFormValues() {
  const fields = {}; for (const el of $('tkFields').querySelectorAll('[data-fid]')) fields[el.dataset.fid] = el.value;
  const v = {subtype: $('tkSubtype').value, fields, confidential: false};
  if ($('tkProxy').checked) {
    v.requester = {name: $('tkReqName').value.trim(), org: $('tkReqOrg').value.trim(), contact: $('tkReqContact').value.trim(), via: $('tkReqVia').value};
    v.confidential = $('tkConf').checked;
  }
  return v;
}
function tkFormOk() {
  const f = TK.files, proxy = $('tkProxy').checked;
  return !TK.sending && !TK.adfBusy && (!TK.adf || TK.adf.ok()) && !!$('tkKind').value && !!$('tkSubtype').value && !!$('tkTitle').value.trim() && f.length <= TK_MAX_FILES
    && ![...$('tkFields').querySelectorAll('[data-fid]')].some(el => el.dataset.req && !el.value.trim())
    && (!proxy || (!!$('tkReqName').value.trim() && !!$('tkReqVia').value))
    && !f.some(x => x.too_big) && !f.some(x => x.in_project && !x.confirmed);
}
function tkFormState() { $('tkSend').disabled = !tkFormOk(); tkAdfRowState(); }
// 整理成 ADF 說法（設計 13.26.2）：角色 PM、SA，需求或問題單，必填欄位都填了才能按
function tkAdfRowState() {
  const role = S.settings?.role ?? TK.ctx?.role, show = ['pm', 'sa'].includes(role) && ['feature', 'bug'].includes($('tkKind').value);
  $('tkAdfRow').hidden = !show;
  if (!show && (TK.adf || TK.adfBusy)) { tkAiCancel(); tkAdfDrop(); return; }
  const reqOk = ![...$('tkFields').querySelectorAll('[data-fid]')].some(el => el.dataset.req && !el.value.trim());
  $('tkAdfBtn').disabled = TK.sending || !!TK.adfBusy || !reqOk || !$('tkTitle').value.trim();
}
function tkAdfDrop() {  // 不採用：收起區塊；改過標題的話換回原本的標題
  TK.adfSeq = (TK.adfSeq || 0) + 1; TK.adfBusy = false;
  if (TK.adf?.restoreTitle) TK.adf.restoreTitle();
  TK.adf = null; const box = $('tkAdfBox'); box.innerHTML = ''; box.hidden = true;
  $('tkSend').disabled = !tkFormOk();
}
$('tkAdfBtn').onclick = async () => {
  if ($('tkAdfBtn').disabled) return;
  const box = $('tkAdfBox'), path = TK.path, my = TK.adfSeq = (TK.adfSeq || 0) + 1;
  const prev = TK.adf ? {...TK.adf.value(), local: TK.adf.local, title: TK.adf.title} : null;
  if (TK.adf?.restoreTitle) TK.adf.restoreTitle();
  TK.adf = null; TK.adfBusy = true; tkFormState();
  box.hidden = false; box.innerHTML = '';
  const st = tkEl('span', '', '整理資料中…'); st.id = 'tkAdfStatus';
  const line = tkEl('div', 'tk-ai-st'); line.append(st, tkBtn('取消', tkAiCancel)); line.lastChild.id = 'tkAdfCancel';
  box.append(tkEl('h4', '', 'ADF 說法（AI 建議）'), line);
  const r = await tkAiJob(() => api().ticket_assist_adf(path, {mode: 'form', kind: $('tkKind').value, title: $('tkTitle').value.trim(), form: tkFormValues()}),
                          t => { st.textContent = t; }, () => my === TK.adfSeq && $('tkNewDlg').open);
  if (my !== TK.adfSeq || !$('tkNewDlg').open) return;
  TK.adfBusy = false; box.innerHTML = '';
  const fail = r.error ? '⚠ ' + r.error : r.cancelled ? '已取消' : '';
  if (fail && !prev) { box.append(tkEl('div', r.error ? 'gl-err' : 'mute', fail)); const c = tkBtn('關閉', tkAdfDrop); c.id = 'tkAdfDrop'; box.append(c); tkFormState(); return; }
  const res = fail ? tkAdfKeepRes(prev) : r.result, local = fail ? prev.local : r.local_modules;
  const head = tkEl('div', 'tk-adf-head'), drop = tkBtn('不採用', tkAdfDrop); drop.id = 'tkAdfDrop';
  head.append(tkEl('h4', '', 'ADF 說法（AI 建議，可修改）'), drop); box.append(head);
  if (fail) box.append(tkEl('div', r.error ? 'gl-err' : 'mute', fail + '（保留上一次的結果）'));
  if (!fail && r.modules_problem) box.append(tkEl('div', 'tk-reason', `讀不到本機 ADF 報告（${r.modules_problem}），Module 只能自己輸入`));
  TK.adf = tkAdfPanel(box, res, local, {type: $('tkKind').value, titleInput: $('tkTitle'), onChange: tkFormState});
  if (TK.adf) box.append(tkEl('div', 'mute', '按「送出」時，這段會以「ADF 說法（含 AI 整理，你的名字確認）」寫在說明最後；外部的原文不會改。勾選的 Module 會加上標籤。'));
  else { const c = tkBtn('關閉', tkAdfDrop); c.id = 'tkAdfDrop'; box.append(c); }
  tkFormState();
};
function tkFileList() {
  const ul = $('tkFiles'); ul.innerHTML = '';
  for (const f of TK.files) {
    const li = tkEl('li', 'tk-file' + (f.too_big ? ' bad' : ''));
    const row = tkEl('div', 'tk-frow'); row.append(tkEl('span', 'tk-fn', f.name), tkEl('span', 'mute', fmtSize(f.size)),
      tkBtn('移除', () => { TK.files = TK.files.filter(x => x.path !== f.path); tkFileList(); }));
    li.append(row);
    if (f.too_big) li.append(tkEl('div', 'tk-fwarn', '超過 10 MB，無法附上，請移除'));
    if (f.in_project) {
      const lb = tkEl('label', 'toggle'), cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = !!f.confirmed;
      cb.onchange = () => { f.confirmed = cb.checked; tkFormState(); };
      lb.append(cb, document.createTextNode(' 這是專案內的檔案（可能是程式碼），確定要附上嗎？')); li.append(lb);
    }
    ul.append(li);
  }
  if (TK.files.length > TK_MAX_FILES) { const w = tkEl('li', 'tk-fwarn', `附件最多 ${TK_MAX_FILES} 個，請移除 ${TK.files.length - TK_MAX_FILES} 個`); ul.append(w); }
  tkFormState();
}
function tkFormErr(r) {
  const e = $('tkErr'); e.hidden = !r; e.innerHTML = ''; if (!r) return;
  e.append(document.createTextNode('⚠ ' + (r.error || '送出失敗')));
  if (glAuthKind(r.kind)) { e.append(document.createElement('br'), tkBtn('連線設定', () => openGitlab(true, r.error))); }
}
function openTicketForm() {
  if (!TK.ctx) return;
  const k = $('tkKind'); k.innerHTML = ''; k.add(new Option('請選擇類型', ''));
  for (const [v, n] of Object.entries(TK.ctx.types)) k.add(new Option(n, v));
  k.value = ''; $('tkTitle').value = ''; $('tkFields').innerHTML = ''; tkFormFields('');
  tkAiCancel(); TK.adf = null; tkAdfDrop();
  const pm = (S.settings?.role ?? TK.ctx.role) === 'pm', via = $('tkReqVia');  // 目前的角色（看板讀取後可能改過角色）
  $('tkProxyBox').hidden = !pm;
  via.innerHTML = ''; via.add(new Option('請選擇來源', ''));
  for (const [v, n] of Object.entries(TK.ctx.external || {})) via.add(new Option(n, v));
  $('tkProxy').checked = false; $('tkReq').hidden = true; TK.confTouched = false;
  for (const id of ['tkReqName', 'tkReqOrg', 'tkReqContact']) $(id).value = '';
  via.value = ''; $('tkConf').checked = false;
  TK.files = []; tkFormErr(null); tkFileList();
  $('tkNewDlg').showModal(); $('tkTitle').focus();
}
$('tkKind').onchange = () => { tkFormFields($('tkKind').value); tkFormState(); }; $('tkTitle').oninput = tkFormState;
$('tkSubtype').onchange = tkFormState;
$('tkProxy').onchange = () => { $('tkReq').hidden = !$('tkProxy').checked; tkFormState(); };
for (const id of ['tkReqName', 'tkReqOrg']) $(id).oninput = tkFormState;
$('tkReqVia').onchange = tkFormState;
$('tkReqContact').oninput = () => { if (!TK.confTouched) $('tkConf').checked = !!$('tkReqContact').value.trim(); tkFormState(); };  // 有聯絡方式時預設機密，PM 動過就不再自動改
$('tkConf').onchange = () => { TK.confTouched = true; };
$('tkCancel').onclick = () => { if (!TK.sending) $('tkNewDlg').close(); };
$('tkNewDlg').addEventListener('cancel', ev => { if (TK.sending) ev.preventDefault(); });
$('tkNewDlg').addEventListener('close', () => { tkAiCancel(); TK.adf = null; tkAdfDrop(); });  // 清掉區塊：詳細視窗的同一組欄位 id 才不會重複
$('tkAddFile').onclick = async () => {
  if (TK.sending) return;
  let r; try { r = await api().ticket_pick_files(TK.path); } catch (e) { return tkFormErr({error: `無法開啟檔案選擇視窗：${e}`}); }
  for (const f of r.files || []) if (!TK.files.some(x => x.path === f.path)) TK.files.push({...f, confirmed: false});
  tkFileList();
};
$('tkSend').onclick = async () => {
  if (TK.sending || !tkFormOk()) return;
  const path = TK.path, title = $('tkTitle').value.trim();
  TK.sending = true; $('tkSend').disabled = true; $('tkSend').textContent = '送出中…'; $('tkCancel').disabled = true; $('tkAddFile').disabled = true; tkFormErr(null);
  let r;
  try { r = await api().ticket_create(path, $('tkKind').value, title, '', TK.files.map(f => f.path), tkFormValues(), TK.adf ? TK.adf.value() : null); }
  catch (e) { r = {error: `送出失敗：${e}`, kind: 'error'}; }
  finally { TK.sending = false; $('tkSend').textContent = '送出'; $('tkCancel').disabled = false; $('tkAddFile').disabled = false; }
  if (r.error) { tkFormErr(r); tkFormState(); return; }  // 失敗：保留表單內容，可以再送
  $('tkNewDlg').close(); TK.files = [];
  if (path !== TK.path) return;
  const url = r.web_url;
  TK.note = {lines: [`已送出，單號 #${r.iid}` + (r.confidential ? '（機密 Issue）' : '')], link: url ? {text: '在 GitLab 開啟', fn: () => api().open_external(url)} : null};
  if (TK.data) tkRender(); tkBoard();
};

// 詳細視窗
function tkResolve(href, web) {
  try {
    const base = (web || '').replace(/\/$/, ''); if (!base) return /^https?:\/\//i.test(href) ? href : null;
    const u = href.startsWith('/uploads/') ? new URL(base + href) : new URL(href, base + '/');
    return /^https?:$/.test(u.protocol) ? u.href : null;
  } catch { return null; }
}
function tkMarkdown(el, text, web) {  // 先跳脫（md 內部）再轉 markdown；連結與圖片一律交給外部瀏覽器，不載入遠端內容
  el.innerHTML = md(text || '');
  el.querySelectorAll('a.lnk-c').forEach(a => {
    const url = tkResolve(a.dataset.href || '', web); a.removeAttribute('data-href'); a.classList.add('lnk');
    if (url) { a.title = url; a.onclick = ev => { ev.preventDefault(); api().open_external(url); }; } else a.classList.add('blocked');
  });
  el.querySelectorAll('img.mdimg').forEach(img => {
    const url = tkResolve(img.dataset.src || '', web), a = tkEl('a', 'lnk' + (url ? '' : ' blocked'), `🖼 ${img.alt || '圖片'}（在瀏覽器開啟）`);
    if (url) { a.title = url; a.onclick = ev => { ev.preventDefault(); api().open_external(url); }; }
    img.replaceWith(a);
  });
}
TK.dseq = 0; TK.cur = null; TK.dpath = null; TK.dctx = null;
const TK_STATUSES = [['new', '待確認'], ['need-info', '退回補充'], ['confirmed', '已確認'], ['in-progress', '處理中'], ['waiting', '等待'], ['done', '待驗收'], ['closed', '已結案'], ['rejected', '不處理']].map(([key, name]) => ({key, name}));
const TK_TYPES = {feature: '需求', bug: '問題', other: '其他'};  // 從收件匣開啟時沒有專案的 ticket_context
// target 可以是本機專案路徑，或「gitlab:<專案編號>」（收件匣裡不在專案清單的單）；ctx 沒有時用目前角色與固定的狀態名稱
function tkOpenAt(target, iid, ctx, msg, opts) {
  TK.dpath = target; TK.dctx = ctx || {role: S.settings.role, statuses: TK_STATUSES, web_url: ''};
  return openTicket(iid, msg, opts);
}
async function openTicket(iid, msg, opts) {  // msg = {text, bad}：重讀後顯示在動作列上方；opts.noteText = 留言沒送出的文字（開啟只送留言的留言框）
  const path = TK.dpath; if (!path) return;
  const my = ++TK.dseq; TK.cur = null;
  $('tkdTitle').textContent = `${tkNo(iid, TK.dctx)} 讀取中…`; $('tkdMeta').innerHTML = ''; document.getElementById('tkdInfo')?.remove(); $('tkdBody').innerHTML = ''; $('tkdNotes').innerHTML = '';
  $('tkdActs').innerHTML = ''; tkdCloseForm(); tkdShowMsg(null); $('tkdFlow').innerHTML = ''; $('tkdFlow').hidden = true;
  $('tkdOpen').hidden = true; $('tkdChat').hidden = true; if (!$('tkDetailDlg').open) $('tkDetailDlg').showModal();
  let r; try { r = await api().ticket_detail(path, iid); } catch (e) { r = {error: `讀取失敗：${e}`, kind: 'error'}; }
  if (!$('tkDetailDlg').open || path !== TK.dpath || my !== TK.dseq) return;
  const kept = opts ? (opts.keepText || opts.noteText || '') : '', editKeep = opts?.editKeep, modKeep = opts?.modKeep, startKeep = opts?.startKeep, adfKeep = opts?.adfKeep;
  if (r.error) {  // 重讀失敗：仍顯示原本的訊息，並保留使用者打的字（唯讀框可複製）
    $('tkdTitle').textContent = tkNo(iid, TK.dctx); const p = tkEl('p', 'gl-err', '⚠ ' + r.error); $('tkdBody').append(p);
    tkdShowMsg(msg);
    if (editKeep) tkdKeepBox(editKeep.desc, '重新讀取失敗，你剛才編輯的說明在下面，可以複製：');
    else if (kept) tkdKeepBox(kept, '重新讀取失敗，你剛才打的留言在下面，可以複製：');
    return;
  }
  TK.cur = {iid: r.iid, r};
  const web = (TK.dctx?.web_url || r.web_url || '').replace(/\/-\/issues\/\d+.*$/, '');
  $('tkdTitle').textContent = `${tkNo(r.iid, TK.dctx)} ${r.title}`;
  const meta = $('tkdMeta'), stName = (TK.dctx?.statuses || []).find(x => x.key === r.status)?.name || '狀態不明';
  meta.append(tkEl('span', 'tag tk-st', stName), tkEl('span', 'tag ' + (r.state === 'closed' ? 'gray' : 'READY') + ' tk-gl', r.state === 'closed' ? 'GitLab 已關閉' : 'GitLab 開啟中'));
  if (r.anomaly) meta.append(tkEl('span', 'tag BLOCKED', '異常關閉'));
  if (r.open_closed) meta.append(tkEl('span', 'tag gray', 'Issue 未關閉'));
  if (r.subtype_name) meta.append(tkEl('span', 'tag tk-sub', `子類：${r.subtype_name}`));
  meta.append(tkEl('span', 'tk-who mute', `負責人：${r.assignee ? (r.assignee.name || r.assignee.username) : '未指派'}・提出人：${r.author || '未知'}` + (r.requester ? '（代填）' : '')));
  const extra = r.label_extra || [];
  for (const l of r.raw_labels || r.labels || []) {
    const t = tkEl('span', 'tag ' + (l.startsWith('adf-module:') && !l.startsWith('adf-module::') ? 'tk-mod' : 'gray') + (extra.includes(l) ? ' tk-extra' : ''), l);
    if (extra.includes(l)) t.title = '多餘的值，清理時會移除';
    meta.append(t);
  }
  const info = tkdInfo(r); if (info) meta.after(info);
  const fl = $('tkdFlow'), lines = tkFlowLines(r.flow, TK.dctx);
  if ((r.label_note || []).length) lines.push(tkdMultiLine(r));
  if (r.modules_problem) lines.push(tkEl('div', 'tk-fl miss', '⚠ ' + r.modules_problem));
  fl.append(...lines); fl.hidden = !lines.length;
  tkMarkdown($('tkdBody'), r.description, web);
  if (!r.description) $('tkdBody').append(tkEl('p', 'mute', '（沒有說明）'));
  const notes = $('tkdNotes'); notes.append(tkEl('h4', '', `留言（${(r.notes || []).length}）`));
  if (r.last_sync) notes.append(tkEl('div', 'mute', `最後同步：${fmtTime(r.last_sync.at)}，${r.last_sync.author || '未知'}的 App`));
  for (const n of r.notes || []) {
    const d = tkEl('div', 'tk-note-i'); d.append(tkEl('div', 'mute', `${n.author || '未知'}・${fmtTime(n.created_at)}`));
    const b = tkEl('div', 'tk-nb'); tkMarkdown(b, n.body, web); d.append(b); notes.append(d);
  }
  if (!(r.notes || []).length) notes.append(tkEl('p', 'mute', '（沒有留言）'));
  if (r.web_url) { $('tkdOpen').hidden = false; $('tkdOpen').onclick = () => api().open_external(r.web_url); }
  const remote = path.startsWith('gitlab:');  // 不在 App 專案清單的單：沒有本機專案可以對話（設計 13.15）
  $('tkdChat').hidden = false; $('tkdChat').disabled = remote;
  $('tkdChat').title = remote ? '這個專案不在 App 的專案清單，無法在對話中討論' : '把這張單的內容帶進 AI 對話（下一則訊息附上，不會自動送出）';
  tkdActions(r); tkdShowMsg(msg);
  if (startKeep) {  // 開始處理時衝突或狀態已變：還能開始處理就帶回剛才的選擇，否則留言放在唯讀框
    const a = (r.actions || []).find(x => x.id === 'start');
    if (a && r.adf_ready && skillAllowed('adf-develop')) tkdOpenForm('start', a, startKeep);
    else if (startKeep.comment) tkdKeepBox(startKeep.comment, '這張單已不能開始處理，你剛才打的留言在下面，可以複製：');
  } else if (adfKeep) {  // 寫入 ADF 說法時衝突或狀態已變：還能寫就帶回剛才確認到一半的內容（不再呼叫 AI），否則描述放在唯讀框
    if (r.editable) tkdOpenForm('adf', null, {...adfKeep, local: r.local_modules ?? adfKeep.local});
    else tkdKeepBox(adfKeep.summary, '這張單已不能寫入 ADF 說法，你剛才整理的描述在下面，可以複製：');
  } else if (modKeep) {  // Module 衝突或狀態已變：還能改就帶回剛才的勾選
    if (r.module_editable) tkdOpenForm('modules', null, modKeep);
  } else if (editKeep) {  // 編輯時衝突或狀態已變：還能編輯就帶回剛才的內容，否則把說明放在唯讀框
    if (r.editable) tkdOpenForm('edit', null, editKeep); else tkdKeepBox(editKeep.desc, '這張單已不能在 App 編輯內容，你剛才編輯的說明在下面，可以複製：');
  } else if (opts && opts.noteText !== undefined) tkdOpenForm('comment', null, opts.noteText);
  else if (kept) {  // 衝突／狀態已改後重讀：同一個動作還在就帶回該動作的表單，否則改成留言框或唯讀框
    const a = opts.actionId && (r.actions || []).find(x => x.id === opts.actionId);
    if (a) tkdOpenForm('action', a, kept);
    else if (r.state !== 'closed') tkdOpenForm('comment', null, kept);
    else tkdKeepBox(kept, 'Issue 已關閉，你剛才打的留言在下面，可以複製：');
  }
}
function tkdInfo(r) {  // 外部提出人與短值欄位（期望完成日、發生時間…，設計 13.23）
  document.getElementById('tkdInfo')?.remove();
  const q = r.requester, rows = [];
  if (q) rows.push(`外部提出人：${q.name}` + (q.org ? `（${q.org}）` : '') + `・來源：${q.via_name || q.via || '未知'}` + (q.contact ? `・聯絡方式：${q.contact}` : ''));
  for (const f of r.form_fields || []) rows.push(`${f.label}：${f.value}`);
  if (!rows.length) return null;
  const box = tkEl('div', 'tk-info'); box.id = 'tkdInfo';
  for (const t of rows) box.append(tkEl('div', '', t));
  return box;
}
function tkdMultiLine(r) {  // 互斥標籤有多個值（設計 13.22）：以最近加上的為準，下次在 App 更新時移除其他值，或「現在清理」
  const box = tkEl('div', 'tk-fl miss tk-multi'); box.id = 'tkdMulti';
  box.append(document.createTextNode('⚠ ' + r.label_note.join('；') + `。下次在 App 更新這張單時會移除：${(r.label_extra || []).join('、')}`));
  const err = tkEl('div', 'gl-err'); err.hidden = true;
  let send = null;
  send = tkBtn('現在清理', () => {
    if (send.disabled) return;
    tkdSubmit((p, i) => api().ticket_clean_labels(p, i, r.updated_at), {err, send, refresh: () => { send.disabled = TK.sending; }, board: true, label: '現在清理',
      onOk: (x, path) => { if (path === TK.dpath) openTicket(r.iid, {text: x.changed ? `已移除多餘的標籤：${(x.removed || []).join('、')}` : (x.message || '沒有變更')}); }});
  }, 'link'); send.id = 'tkdClean';
  box.append(' ', send, err);
  return box;
}
$('tkdClose').onclick = () => { if (!TK.sending) $('tkDetailDlg').close(); };
// 在對話中討論（設計 13.15）：重新讀取 → 關閉視窗 → 切到該專案 → 下一則訊息附上資料區塊；不自動送出
$('tkdChat').onclick = async () => {
  const path = TK.dpath, iid = TK.cur?.iid, my = TK.dseq;
  if (!path || !iid || TK.sending || path.startsWith('gitlab:')) return;
  $('tkdChat').disabled = true;
  let r; try { r = await api().ticket_chat_context(path, iid); } catch (e) { r = {error: `讀取失敗：${e}`}; }
  $('tkdChat').disabled = false;
  if (!$('tkDetailDlg').open || path !== TK.dpath || my !== TK.dseq) return;
  if (r.error) { tkdShowMsg({text: '⚠ ' + r.error, bad: true, auth: r.kind === 'unauthorized'}); return; }
  if (!S.projects.some(p => p.path === path)) { tkdShowMsg({text: '⚠ 這個專案不在 App 的專案清單，無法在對話中討論', bad: true}); return; }
  $('tkDetailDlg').close();
  if (current !== path) { await selectProject(path); if (current !== path) return; }
  const c = chatOf(path); c.ticket = {text: r.text, iid: r.iid, title: r.title};
  ticketNotice(path, c.ticket);
  if (!$('input').value.trim()) bringToChat(`請協助我處理議題單 #${r.iid}：`); else $('input').focus();
};
function ticketNotice(path, tk) {
  const n = addEl(path, 'notice', `下一則訊息會附上議題單 #${tk.iid}（${tk.title}）的內容。`);
  const b = document.createElement('button'); b.type = 'button'; b.className = 'link'; b.textContent = '不要帶入';
  b.onclick = () => { const c = chatOf(path); if (c.ticket === tk) c.ticket = null; n.textContent = `已取消帶入議題單 #${tk.iid}。`; };
  n.append(' ', b);
}
$('tkDetailDlg').addEventListener('cancel', ev => { if (TK.sending) ev.preventDefault(); });
$('tkDetailDlg').addEventListener('close', () => { if (TK.adfBusy || TK.aiJob) { TK.adfSeq++; TK.adfBusy = false; tkAiCancel(); } });

// 詳細視窗的處理按鈕（設計 13.12.3）：動作按鈕、留言框、指派。所有寫入都由按鈕觸發；GitLab 來的文字一律 textContent。
const TK_FIRST = {pm: ['confirm', 'need_info', 'reject', 'resubmit', 'accept'], sa: ['confirm', 'need_info', 'reject', 'resubmit', 'accept'],
                  dev: ['start', 'wait', 'finish', 'resume']};
function tkSortActs(acts) {  // 角色只決定排列：pm／sa 確認類在前、dev 處理類在前，其餘照原順序
  const first = TK_FIRST[TK.dctx?.role] || [], rank = a => first.includes(a.id) ? 0 : 1;
  return acts.map((a, i) => [a, i]).sort((x, y) => rank(x[0]) - rank(y[0]) || x[1] - y[1]).map(x => x[0]);
}
function tkdShowMsg(m) {
  const e = $('tkdMsg'); e.innerHTML = ''; e.hidden = !m; if (!m) return;
  e.className = m.bad ? 'gl-err' : 'tk-ok'; e.append(document.createTextNode(m.text));
  if (m.auth) e.append(document.createElement('br'), tkBtn('連線設定', () => openGitlab(true, m.text)));
}
function tkdActions(r) {
  const row = $('tkdActs'); row.innerHTML = '';
  const ai = r.adf_ready && skillAllowed('adf-develop') && !TK.dpath.startsWith('gitlab:');  // 開始處理 → 交給 adf-develop（設計 13.20）
  for (const a of tkSortActs(r.actions || [])) {
    const b = tkBtn(a.name, () => a.id === 'start' && ai ? tkdOpenForm('start', a) : tkdOpenForm('action', a), 'tk-actb'); b.dataset.act = a.id; row.append(b);
  }
  let first = true;  // 第一個非動作按鈕靠右
  const side = b => { if (first) { b.style.marginLeft = 'auto'; first = false; } row.append(b); };
  if (r.editable) { const e = tkBtn('編輯內容…', () => tkdOpenForm('edit')); e.id = 'tkdEditBtn'; side(e); }
  if (r.module_editable) { const m = tkBtn('Module…', () => tkdOpenForm('modules')); m.id = 'tkdModBtn'; side(m); }
  const role = S.settings?.role ?? TK.dctx?.role;  // 整理成 ADF 說法、給外部的回覆（設計 13.26）
  if (r.editable && ['pm', 'sa'].includes(role) && ['feature', 'bug'].includes(r.type) && !TK.dpath.startsWith('gitlab:')) {
    const a = tkBtn('整理成 ADF 說法…', () => tkdOpenForm('adf')); a.id = 'tkdAdfBtn'; side(a);
  }
  if (role === 'pm') { const x = tkBtn('給外部的回覆…', () => tkdOpenForm('reply')); x.id = 'tkdReplyBtn'; side(x); }
  if (r.state !== 'closed') {
    const g = tkBtn('指派…', () => tkdOpenForm('assign')), c = tkBtn('留言…', () => tkdOpenForm('comment'));
    g.id = 'tkdAssignBtn'; c.id = 'tkdCommentBtn'; side(g); row.append(c);
  }
}
function tkdCloseForm() { if (TK.pickClear) { TK.pickClear(); TK.pickClear = null; } if (TK.adfBusy || TK.aiJob) { TK.adfSeq++; TK.adfBusy = false; tkAiCancel(); } const f = $('tkdForm'); f.innerHTML = ''; f.hidden = true; }
function tkdKeepBox(text, hint) {  // 留言送不出去時，把文字放在唯讀框讓使用者複製
  const box = $('tkdForm'); box.innerHTML = ''; box.hidden = false;
  const ta = tkEl('textarea'); ta.id = 'tkdKept'; ta.readOnly = true; ta.rows = 4; ta.value = text;
  box.append(tkEl('div', 'mute', hint), ta, tkBtn('關閉', tkdCloseForm));
}
function tkPicker(onPick, getPath) {  // 可搜尋的成員清單：輸入停 300ms 再查；getPath 預設是詳細視窗的專案
  getPath = getPath || (() => TK.dpath);
  const box = tkEl('div', 'tk-pick'), q = tkEl('input'), st = tkEl('div', 'mute tk-pst'), list = tkEl('div', 'tk-plist');
  q.placeholder = '搜尋姓名或帳號'; q.className = 'tk-pq';
  let timer = 0, seq = 0;
  const load = async () => {
    const mine = ++seq, path = getPath(); st.textContent = '搜尋中…';
    let r; try { r = await api().ticket_members(path, q.value.trim()); } catch (e) { r = {error: `讀取失敗：${e}`}; }
    if (mine !== seq || path !== getPath()) return;
    list.innerHTML = '';
    if (r.error) { st.textContent = '⚠ ' + r.error; return; }
    st.textContent = (r.members || []).length ? '' : '沒有符合的成員';
    for (const m of r.members || []) { const b = tkBtn(`${m.name}（@${m.username}）`, () => onPick(m), 'tk-mem'); b.dataset.id = m.id; list.append(b); }
  };
  q.oninput = () => { clearTimeout(timer); timer = setTimeout(load, 300); };
  TK.pickClear = () => { clearTimeout(timer); seq++; };
  box.append(q, st, list); load(); return box;
}
function tkdEditForm(box, r, keep) {  // 編輯內容（設計 13.17）：標題、類型、說明；keep = 衝突重讀前使用者打的內容
  box.append(tkEl('h4', '', '編輯內容'));
  if (r.block_missing) box.append(tkEl('div', 'tk-reason', '說明最後的程式資料區塊讀不到（可能在 GitLab 網頁上改過），儲存時會依標籤重建。'));
  const err = tkEl('div', 'gl-err'); err.hidden = true;
  const sel = tkEl('select'); sel.id = 'tkdEditKind'; sel.add(new Option('請選擇類型', ''));
  for (const [k, n] of Object.entries(TK.dctx?.types || TK_TYPES)) sel.add(new Option(n, k));
  const title = tkEl('input'); title.id = 'tkdEditTitle'; title.maxLength = 255; title.autocomplete = 'off';
  const ta = tkEl('textarea'); ta.id = 'tkdEditDesc'; ta.rows = 10; ta.maxLength = 50000;
  sel.value = keep ? keep.kind : (r.type || ''); title.value = keep ? keep.title : r.title; ta.value = keep ? keep.desc : (r.description || '');
  const lab = (t, el) => { const l = tkEl('label', '', t); l.append(el); return l; };
  const subWarn = tkEl('div', 'tk-reason', `改了類型會清除子類「${r.subtype_name || r.subtype || ''}」（舊子類屬於原本的類型）`); subWarn.id = 'tkdSubWarn'; subWarn.hidden = true;
  box.append(lab('類型', sel), subWarn, lab('標題（必填，最多 255 字）', title), lab('說明', ta),
             tkEl('div', 'mute', '附件連結請保留在說明中；要加新附件請到 GitLab 上傳。按「儲存」才會寫到 GitLab，修改紀錄留在 GitLab 的說明歷史。'));
  let send = null;
  const refresh = () => { send.disabled = TK.sending || !sel.value || !title.value.trim(); subWarn.hidden = !r.subtype || !sel.value || sel.value === r.type; };
  send = tkBtn('儲存', () => {
    if (send.disabled) return;
    const v = {kind: sel.value, title: title.value, desc: ta.value};
    tkdSubmit((p, i) => api().ticket_edit(p, i, v.title, v.kind, v.desc, r.updated_at), {err, send, refresh, edit: v, board: true, label: '儲存'});
  }, 'primary'); send.id = 'tkdSend';
  sel.onchange = refresh; title.oninput = refresh;
  const cancel = tkBtn('取消', () => { if (!TK.sending) tkdCloseForm(); }); cancel.id = 'tkdCancel';
  const row = tkEl('div', 'btnrow'); row.append(send, cancel); box.append(row, err); refresh(); title.focus();
}
function tkdModForm(box, r, keep) {  // Module 標籤（設計 13.19）：勾選本機報告的 Module，或輸入 ID；keep = 衝突重讀前的勾選
  box.append(tkEl('h4', '', 'Module'));
  const local = r.local_modules, chosen = new Set(keep || r.modules || []);
  box.append(tkEl('div', 'mute', local ? '勾選這張單牽涉的 Module（來自本機專案的 ADF 報告），也可以輸入 ID 加入。' : '本機沒有這個專案的 ADF 報告，請直接輸入 Module ID。'));
  const list = tkEl('div', 'tk-modlist'); list.id = 'tkdModList';
  const err = tkEl('div', 'gl-err'); err.hidden = true;
  let send = null;
  const same = () => { const a = [...chosen].sort(), b = [...(r.modules || [])].sort(); return a.length === b.length && a.every((x, i) => x === b[i]); };
  const refresh = () => { if (send) send.disabled = TK.sending || same(); };
  const paint = () => {
    list.innerHTML = '';
    const ids = [...new Set([...(local || []), ...(r.modules || []), ...chosen])];
    if (!ids.length) list.append(tkEl('div', 'mute', '（沒有 Module）'));
    for (const id of ids) {
      const l = tkEl('label'), cb = tkEl('input'); cb.type = 'checkbox'; cb.value = id; cb.checked = chosen.has(id);
      cb.onchange = () => { if (cb.checked) chosen.add(id); else chosen.delete(id); refresh(); };
      l.append(cb, document.createTextNode(id));
      if (local && !local.includes(id)) l.append(tkEl('span', 'mute', '（本機專案找不到這個 Module）'));
      list.append(l);
    }
    refresh();
  };
  const inp = tkEl('input'); inp.id = 'tkdModNew'; inp.placeholder = 'Module ID'; inp.maxLength = 64; inp.autocomplete = 'off';
  const hint = tkEl('div', 'mute');
  const add = tkBtn('加入', () => {
    const v = inp.value.trim(); hint.textContent = '';
    if (!/^[A-Za-z0-9._-]{1,64}$/.test(v)) { hint.textContent = 'Module ID 只能用英文、數字與 . _ -，最多 64 字'; return; }
    if (local && !local.includes(v)) hint.textContent = `本機專案找不到 Module「${v}」，仍會加上標籤`;
    chosen.add(v); inp.value = ''; paint();
  }); add.id = 'tkdModAdd';
  inp.onkeydown = ev => { if (ev.key === 'Enter') { ev.preventDefault(); add.click(); } };
  const ar = tkEl('div', 'tk-modadd'); ar.append(inp, add);
  send = tkBtn('儲存', () => {
    if (send.disabled) return;
    const v = [...chosen];
    tkdSubmit((p, i) => api().ticket_modules(p, i, v, r.updated_at), {err, send, refresh, mods: v, board: true, label: '儲存'});
  }, 'primary'); send.id = 'tkdSend';
  const cancel = tkBtn('取消', () => { if (!TK.sending) tkdCloseForm(); }); cancel.id = 'tkdCancel';
  const row = tkEl('div', 'btnrow'); row.append(send, cancel);
  box.append(list, ar, hint, row, err); paint();
}
// 開始處理 → 交給 adf-develop（設計 13.20）：選 Module 與工作類型；按下後寫回 GitLab，再把說明與單的內容帶進對話（不送出）
const TK_WORK = [['CHANGE/BUGFIX', '修改既有 Module（CHANGE／BUGFIX）'], ['CHANGE/FEATURE', '修改既有 Module（CHANGE／FEATURE）'],
                 ['NEW/FEATURE', '新的 Module（NEW／FEATURE）'], ['none', '不建立 Work Item（只改狀態並帶進對話討論）']];
function tkStartPlan(type, exists) {  // 與 tickets.start_plan 相同的預選表
  if (type !== 'bug' && type !== 'feature') return {work: 'none', hint: ''};
  if (!exists) return {work: 'NEW/FEATURE', hint: type === 'bug' ? '問題單通常是修改既有 Module' : ''};
  return {work: type === 'bug' ? 'CHANGE/BUGFIX' : 'CHANGE/FEATURE', hint: ''};
}
function tkAdfWorkFor(r, m) {  // 單上的 ADF 說法（結構區塊的 adf）有建議這個 Module 時，回它的工作類型
  const a = r.adf; if (!a || !m || !(a.modules || []).includes(m)) return null;
  const v = `${a.kind}/${a.intent}`; return TK_WORK.some(x => x[0] === v) ? v : null;
}
function tkdStartForm(box, r, keep) {  // keep = 衝突重讀前的選擇 {mod, newId, work, touched, comment}
  box.append(tkEl('h4', '', '開始處理'));
  const local = r.local_modules || [], mmap = r.module_map || {};
  const err = tkEl('div', 'gl-err'); err.hidden = true;
  const mod = tkEl('select'); mod.id = 'tkdStartMod'; mod.add(new Option('請選擇 Module', ''));
  for (const id of local) mod.add(new Option(id, id));
  mod.add(new Option('新的 Module…', '__new'));
  const nid = tkEl('input'); nid.id = 'tkdStartNew'; nid.placeholder = '新的 Module ID'; nid.maxLength = 64; nid.autocomplete = 'off';
  const work = tkEl('select'); work.id = 'tkdStartKind';
  for (const [v, n] of TK_WORK) work.add(new Option(n, v));
  const hint = tkEl('div', 'tk-reason'); hint.id = 'tkdStartHint'; hint.hidden = true;
  const ta = tkEl('textarea'); ta.id = 'tkdText'; ta.rows = 3; ta.maxLength = 10000;
  let touched = !!keep?.touched;
  const first = (r.modules || [])[0];
  if (keep) { mod.value = keep.mod; nid.value = keep.newId || ''; work.value = keep.work; ta.value = keep.comment || ''; }
  else if (first) { if (local.includes(first)) mod.value = first; else { mod.value = '__new'; nid.value = first; } }
  const lab = (t, el) => { const l = tkEl('label', '', t); l.append(el); return l; };
  const nidRow = lab('新的 Module ID（英文、數字與 . _ -）', nid);
  let send = null;
  const moduleId = () => mod.value === '__new' ? nid.value.trim() : mod.value;
  const refresh = () => {
    const m = moduleId(), isNew = mod.value === '__new', mm = m && !isNew ? mmap[m] : null;
    nidRow.hidden = !isNew;
    const cont = mm && mm.iid === r.iid && !mm.finished && mm.work_item ? mm.work_item : '';
    const fromAdf = !touched && !cont ? tkAdfWorkFor(r, m) : null;  // 依「ADF 說法」預選（設計 13.26.2）
    if (!touched && !cont) work.value = fromAdf || tkStartPlan(r.type, !!m && !isNew).work;
    work.disabled = !!cont;
    const lines = [];
    if (fromAdf) lines.push('工作類型依單上的「ADF 說法」預選');
    if (cont) lines.push(`${m} 已在處理這張單（${cont}），會接續目前的 Work Item`);
    else if (mm && mm.iid && mm.iid !== r.iid && !mm.finished) lines.push(`${m} 目前的 Work Item 是 ${mm.work_item}（${tkNo(mm.iid, TK.dctx)}），尚未結案。先完成 ${tkNo(mm.iid, TK.dctx)}，或改選別的 Module`);
    if (!cont && r.type === 'bug' && isNew && work.value === 'NEW/FEATURE') lines.push('問題單通常是修改既有 Module');
    if (!cont && isNew && work.value.startsWith('CHANGE/') && m) lines.push(`Module「${m}」在本機找不到，CHANGE 需要既有的 Module`);
    hint.hidden = !lines.length; hint.textContent = lines.join('\n'); hint.dataset.cont = cont;
    const okId = /^[A-Za-z0-9._-]{1,64}$/.test(m || '');
    const need = work.value !== 'none' || !!cont || !!m;  // 建立 Work Item 時一定要有 Module；不建立時 Module 可不填
    if (send) send.disabled = TK.sending || (need && !okId);
  };
  mod.onchange = () => { refresh(); if (mod.value === '__new') nid.focus(); };
  nid.oninput = refresh; work.onchange = () => { touched = true; refresh(); };
  box.append(lab('Module', mod), nidRow, lab('工作類型', work), hint,
             tkEl('div', 'mute', '按「開始處理」會把狀態改成處理中、沒有負責人時指派給你、加上 Module 標籤並留言，再把給 adf-develop 的說明與單的內容帶進對話；按送出才會開始。'),
             lab('留言（選填）', ta));
  send = tkBtn('開始處理', () => {
    if (send.disabled) return;
    const m = moduleId() || null, [kind, intent] = work.value === 'none' ? [null, null] : work.value.split('/');  // 接續與否由後端依本機報告判斷
    const keepNow = {mod: mod.value, newId: nid.value, work: work.value, touched, comment: ta.value};
    tkdSubmit((p, i) => api().ticket_start(p, i, r.updated_at, m, kind, intent, ta.value),
              {err, send, refresh, start: keepNow, text: ta.value, actionId: 'start', board: true, label: '開始處理', onOk: tkStartChat});
  }, 'primary'); send.id = 'tkdSend';
  const cancel = tkBtn('取消', () => { if (!TK.sending) tkdCloseForm(); }); cancel.id = 'tkdCancel';
  const row = tkEl('div', 'btnrow'); row.append(send, cancel); box.append(row, err); refresh();
}
async function tkStartChat(r, path) {  // 開始處理成功：切到該專案，輸入框放 adf-develop 的說明，下一則訊息附上單的內容
  const iid = r.iid;
  $('tkDetailDlg').close();
  if (current !== path) { await selectProject(path); }
  if (current !== path) { tkOpenAt(path, iid, TK.dctx, {text: '已開始處理；沒有切換專案，可以用「在對話中討論」把這張單帶進對話'}); return; }
  notice(path, `已開始處理議題單 #${iid}${r.title ? `（${r.title}）` : ''}。`);
  if (r.note_error) notice(path, '⚠ ' + r.note_error);
  if (r.chat_error) notice(path, '⚠ ' + r.chat_error);
  if (r.text) { const c = chatOf(path); c.ticket = {text: r.text, iid, title: r.title}; ticketNotice(path, c.ticket); }
  if (document.body.classList.contains('panel-wide')) setPanelWide(false);
  if ($('doc').classList.contains('wide')) $('docWide').click();
  const i = $('input'), old = i.value.trim();  // 說明放最前面（/ 要在開頭），原本打的字接在後面
  i.value = old ? r.prompt + '\n\n' + old : r.prompt;
  skillMenuClose(); i.focus(); i.setSelectionRange(i.value.length, i.value.length); i.scrollTop = i.scrollHeight;
}
function tkdOpenForm(kind, act, preText) {  // kind: action | assign | comment | edit | modules
  const r = TK.cur?.r; if (!r || TK.sending) return;
  if (TK.pickClear) { TK.pickClear(); TK.pickClear = null; }
  const box = $('tkdForm'); box.innerHTML = ''; box.hidden = false;
  if (kind === 'edit') { tkdEditForm(box, r, preText); box.scrollIntoView({block: 'nearest'}); return; }
  if (kind === 'modules') { tkdModForm(box, r, preText); box.scrollIntoView({block: 'nearest'}); return; }
  if (kind === 'start') { tkdStartForm(box, r, preText); box.scrollIntoView({block: 'nearest'}); return; }
  if (kind === 'adf') { tkdAdfForm(box, r, preText); box.scrollIntoView({block: 'nearest'}); return; }
  if (kind === 'reply') { tkdReplyForm(box, r); box.scrollIntoView({block: 'nearest'}); return; }
  const req = kind === 'comment' || (kind === 'action' && act.comment === 'required');
  box.append(tkEl('h4', '', kind === 'assign' ? '指派負責人' : kind === 'comment' ? '留言' : act.name));
  const err = tkEl('div', 'gl-err'); err.hidden = true;
  const st = {toStatus: '', assignee: null}; let ta = null, send = null;
  const closedHint = kind === 'comment' && r.state === 'closed';
  const refresh = () => { if (send) send.disabled = TK.sending || closedHint || (req && !ta.value.trim()) || (act?.id === 'fix_status' && !st.toStatus); };
  const cancel = tkBtn('取消', () => { if (!TK.sending) tkdCloseForm(); }); cancel.id = 'tkdCancel';
  if (kind === 'assign') {
    box.append(tkPicker(m => tkdSubmit((p, i) => api().ticket_assign(p, i, m.id), {err, board: true})));
    const row = tkEl('div', 'btnrow');
    if (r.assignee) { const un = tkBtn('取消指派', () => tkdSubmit((p, i) => api().ticket_assign(p, i, null), {err, board: true})); un.id = 'tkdUnassign'; row.append(un); }
    row.append(cancel); box.append(row, err);
  } else {
    if (act?.id === 'fix_status') {
      const sel = tkEl('select'); sel.id = 'tkdToStatus'; sel.add(new Option('請選擇新的狀態', ''));
      for (const s of TK.dctx?.statuses || []) sel.add(new Option(s.name, s.key));
      sel.onchange = () => { st.toStatus = sel.value; refresh(); }; box.append(tkEl('label', '', '修正成'), sel);
    }
    if (act?.id === 'confirm') {
      const who = tkEl('span', 'mute', '不指定（保留目前的負責人）'), clr = tkBtn('清除', () => { st.assignee = null; who.textContent = '不指定（保留目前的負責人）'; }, 'link');
      const row = tkEl('div', 'tk-assrow'); row.append(tkEl('span', '', '負責人（選填）：'), who, clr); box.append(row);
      box.append(tkPicker(m => { st.assignee = m; who.textContent = `${m.name}（@${m.username}）`; }));
    }
    if (act?.id === 'start') box.append(tkEl('div', 'mute', TK.dpath.startsWith('gitlab:') ? '這個專案不在 App 的專案清單，無法交給 AI；這裡只會把狀態改成處理中。'
      : TK.cur.r.adf_ready ? '交給 AI 開發（adf-develop）由工程師或 SA 進行；這裡只會把狀態改成處理中。'
      : '這個專案沒有安裝 ADF，這裡只會把狀態改成處理中。'));
    if (closedHint) {
      const h = tkEl('div', 'gl-err', 'Issue 已關閉，留言請到 GitLab 補上（下面的文字可以複製）。');
      if (r.web_url) h.append(document.createElement('br'), tkBtn('在 GitLab 開啟', () => api().open_external(r.web_url), 'link'));
      box.append(h);
    }
    box.append(tkEl('label', '', kind === 'comment' || act.comment === 'required' ? '留言（必填）' : '留言（選填）'));
    ta = tkEl('textarea'); ta.id = 'tkdText'; ta.rows = 4; ta.maxLength = 10000; ta.value = preText || ''; ta.oninput = refresh; box.append(ta);
    send = tkBtn('送出', () => {
      if (send.disabled) return;
      if (kind === 'comment') return tkdSubmit((p, i) => api().ticket_comment(p, i, ta.value), {err, send, refresh, text: ta.value});
      const a = act.id;
      tkdSubmit((p, i) => api().ticket_act(p, i, a, r.updated_at, ta.value, a === 'confirm' ? (st.assignee ? st.assignee.id : null) : null, a === 'fix_status' ? st.toStatus : null),
                {err, send, refresh, text: ta.value, actionId: a, board: true});
    }, 'primary'); send.id = 'tkdSend';
    const row = tkEl('div', 'btnrow'); row.append(send, cancel); box.append(row, err); refresh();
    if (preText !== undefined && preText !== null) ta.focus();
  }
  box.scrollIntoView({block: 'nearest'});
}
async function tkdSubmit(call, ui) {
  if (TK.sending || !TK.cur) return;
  const path = TK.dpath, iid = TK.cur.iid;
  TK.sending = true; $('tkdFs').disabled = true; ui.err.hidden = true; if (ui.send) ui.send.textContent = (ui.label || '送出') + '中…';
  let r; try { r = await call(path, iid); } catch (e) { r = {error: `送出失敗：${e}`, kind: 'error'}; }
  finally { TK.sending = false; $('tkdFs').disabled = false; if (ui.send) { ui.send.textContent = ui.label || '送出'; ui.refresh(); } }
  if (path !== TK.dpath || !$('tkDetailDlg').open || TK.cur?.iid !== iid) return;
  if (r.error) {
    if (['conflict', 'invalid_action', 'not_ticket', 'not_found'].includes(r.kind)) { tkdCloseForm(); return openTicket(iid, {text: '⚠ ' + r.error, bad: true}, {keepText: ui.text || '', actionId: ui.actionId, editKeep: ui.edit, modKeep: ui.mods, startKeep: ui.start, adfKeep: ui.adf}); }
    ui.err.hidden = false; ui.err.innerHTML = ''; ui.err.append(document.createTextNode('⚠ ' + r.error));  // 其他錯誤：保留文字，可以再送
    if (glAuthKind(r.kind)) ui.err.append(document.createElement('br'), tkBtn('連線設定', () => openGitlab(true, r.error)));
    return;
  }
  tkdCloseForm();
  if (ui.board && TK.dpath === TK.path) tkBoard();
  if ($('tkCrossDlg').open) tkxLoad();
  todoLoad(true);
  if (ui.onOk) return ui.onOk(r, path);
  if (r.note_error) return openTicket(iid, {text: '⚠ ' + r.note_error, bad: true, auth: !!r.unauthorized}, {noteText: ui.text || ''});  // 狀態已改：留言留在框內，改為只送留言
  openTicket(iid, {text: r.changed === false ? '內容沒有變更' : r.subtype_cleared ? '已完成；類型改了，子類已清除' : '已完成'});
}

// ---------- 整理成 ADF 說法、給外部的回覆（設計 13.26）----------
const TK_AI_PHASE = {prepare: '整理資料中…', ai: 'AI 整理中…'};
TK.aiJob = null; TK.aiStarting = false; TK.aiStop = false; TK.adf = null; TK.adfBusy = false; TK.adfSeq = 0;
async function tkAiJob(start, status, isCurrent) {  // 一次性 AI 呼叫：開始後輪詢；isCurrent() 變成 false 就取消。回最後的結果
  TK.aiStarting = true; TK.aiStop = false;  // 還沒拿到 job 前按「取消」：記下來，拿到 job 就取消
  let r; try { r = await start(); } catch (e) { r = {error: `無法呼叫 AI：${e}`}; } finally { TK.aiStarting = false; }
  if (r.error) return r;
  const job = r.job; TK.aiJob = job;
  if (TK.aiStop) { TK.aiStop = false; api().ticket_assist_cancel(job); }
  try {
    for (;;) {
      await new Promise(res => setTimeout(res, 400));
      if (!isCurrent()) { api().ticket_assist_cancel(job); return {cancelled: true, stale: true}; }
      let p; try { p = await api().ticket_assist_poll(job); } catch (e) { return {error: `讀取 AI 結果失敗：${e}`}; }
      if (p.done) return p;
      status(`${TK_AI_PHASE[p.phase] || 'AI 整理中…'}（${r.agent || 'AI'}）`);
    }
  } finally { if (TK.aiJob === job) TK.aiJob = null; }
}
function tkAiCancel() { if (TK.aiJob) api().ticket_assist_cancel(TK.aiJob); else if (TK.aiStarting) TK.aiStop = true; }
const TK_ADF_WORK = [['CHANGE/BUGFIX', '修改既有 Module（CHANGE／BUGFIX）'], ['CHANGE/FEATURE', '修改既有 Module（CHANGE／FEATURE）'],
                     ['NEW/FEATURE', '新的 Module（NEW／FEATURE）'], ['NEW/BUGFIX', '新的 Module（NEW／BUGFIX）']];
const tkAdfKeepRes = v => ({title: v.title || '', summary: v.summary, modules: (v.modules || []).map(id => ({id, reason: ''})), unknown_modules: [],
                            new_module: null, kind: v.kind, intent: v.intent, questions: v.questions || []});
// AI 的建議（assist.parse_adf 的結果）→ 可修改的區塊；回 {value(), ok(), local, title, restoreTitle} 或 null（AI 沒照格式回覆）
function tkAdfPanel(box, res, local, opts) {
  if (res.raw !== undefined) {
    box.append(tkEl('div', 'gl-err', 'AI 沒有照格式回覆，可以再試一次，或參考下面的原文自己整理。'));
    const ta = tkEl('textarea'); ta.id = 'tkAdfRaw'; ta.readOnly = true; ta.rows = 6; ta.value = res.raw; box.append(ta);
    return null;
  }
  const lab = (t, el) => { const l = tkEl('label', '', t); l.append(el); return l; };
  const out = {local, title: res.title || '', restoreTitle: null};
  const ti = opts.titleInput;
  if (ti && res.title && res.title !== ti.value.trim()) {  // 預設不取代原標題，勾選才換（設計 13.26.5 第 3 點）
    const l = tkEl('label', 'toggle'), cb = tkEl('input'); cb.type = 'checkbox'; cb.id = 'tkAdfUseTitle';
    let orig = ti.value;
    out.restoreTitle = () => { if (cb.checked && ti.value === res.title) ti.value = orig; };
    cb.onchange = () => { if (cb.checked) { orig = ti.value; ti.value = res.title; } else if (ti.value === res.title) ti.value = orig; opts.onChange(); };
    l.append(cb, document.createTextNode(' 改用建議的標題：' + res.title)); box.append(l);
  }
  const sum = tkEl('textarea'); sum.id = 'tkAdfSummary'; sum.rows = 5; sum.maxLength = 4000; sum.value = res.summary || '';
  box.append(lab('整理後的描述（給工程師看，必填）', sum));
  const chosen = new Set((res.modules || []).map(m => m.id)), why = Object.fromEntries((res.modules || []).map(m => [m.id, m.reason]));
  const list = tkEl('div', 'tk-modlist tk-adf-mods'); list.id = 'tkAdfMods';
  const ids = [...new Set([...(local || []), ...chosen, ...(res.new_module ? [res.new_module] : [])])];
  for (const id of ids) {
    const l = tkEl('label'), cb = tkEl('input'); cb.type = 'checkbox'; cb.value = id; cb.checked = chosen.has(id);
    cb.onchange = () => { if (cb.checked) chosen.add(id); else chosen.delete(id); opts.onChange(); };
    l.append(cb, document.createTextNode(id));
    if (id === res.new_module) l.append(tkEl('span', 'tk-reason', 'AI 建議新建的 Module'));
    else if (local && !local.includes(id)) l.append(tkEl('span', 'mute', '（本機專案找不到這個 Module）'));
    if (why[id]) l.append(tkEl('span', 'tk-adf-why', why[id]));
    list.append(l);
  }
  if (!ids.length) list.append(tkEl('div', 'mute', local ? '（這個專案還沒有 Module）' : '（本機沒有這個專案的 ADF 報告）'));
  box.append(tkEl('div', '', 'Module（勾選的會加上 adf-module: 標籤）'), list);
  if ((res.unknown_modules || []).length) box.append(tkEl('div', 'tk-reason', `AI 提到、本機找不到的 Module：${res.unknown_modules.join('、')}（沒有加入）`));
  const work = tkEl('select'); work.id = 'tkAdfWork';
  for (const [v, n] of TK_ADF_WORK) work.add(new Option(n, v));
  const pre = res.kind && res.intent ? `${res.kind}/${res.intent}` : '';
  work.value = TK_ADF_WORK.some(x => x[0] === pre) ? pre : (opts.type === 'bug' ? 'CHANGE/BUGFIX' : 'CHANGE/FEATURE');
  box.append(lab('工作類型', work));
  const qs = tkEl('textarea'); qs.id = 'tkAdfQs'; qs.rows = 3; qs.value = (res.questions || []).join('\n');
  box.append(lab('待釐清事項（一行一則，最多 10 則，每則 200 字內；可以拿去問提出人）', qs));
  const qerr = tkEl('div', 'tk-reason'); qerr.hidden = true; box.append(qerr);
  const lines = () => qs.value.split('\n').map(x => x.trim()).filter(Boolean);
  out.value = () => { const [kind, intent] = work.value.split('/'); return {summary: sum.value.trim(), modules: [...chosen], kind, intent, questions: lines()}; };
  out.ok = () => {
    const q = lines(), bad = q.length > 10 ? '待釐清事項最多 10 則' : q.some(x => x.length > 200) ? '待釐清事項每則不可超過 200 字' : '';
    qerr.hidden = !bad; qerr.textContent = bad;
    return !!sum.value.trim() && !bad;
  };
  sum.oninput = opts.onChange; work.onchange = opts.onChange; qs.oninput = opts.onChange;
  return out;
}
function tkdAdfForm(box, r, keep) {  // 詳細視窗的「整理成 ADF 說法」：keep = 衝突重讀前確認到一半的內容（不再呼叫 AI）
  const head = tkEl('div', 'tk-adf-head'); head.append(tkEl('h4', '', '整理成 ADF 說法')); box.append(head);
  const body = tkEl('div', 'tk-form'); body.style.border = '0'; body.style.padding = '0'; body.style.margin = '0';
  const err = tkEl('div', 'gl-err'); err.hidden = true;
  let panel = null, send = null, again = null, my = 0;
  const refresh = () => { if (send) send.disabled = TK.sending || TK.adfBusy || !panel || !panel.ok(); if (again) again.disabled = TK.sending || TK.adfBusy; };
  const show = (res, local, note) => {
    body.innerHTML = '';
    if (note) body.append(note);
    panel = tkAdfPanel(body, res, local, {type: r.type, onChange: refresh});
    if (panel) body.append(tkEl('div', 'mute', '按「寫入單」會把這段以「ADF 說法（含 AI 整理，你的名字確認）」放在說明最後（再整理一次時取代同一段），原文不改；勾選的 Module 加上標籤。'));
    refresh();
  };
  const run = async () => {
    const prev = panel ? {...panel.value(), local: panel.local} : null;
    my = TK.adfSeq = (TK.adfSeq || 0) + 1; TK.adfBusy = true; panel = null; refresh();
    body.innerHTML = '';
    const st = tkEl('span', '', '整理資料中…'); st.id = 'tkAdfStatus';
    const line = tkEl('div', 'tk-ai-st'); line.append(st, tkBtn('取消', tkAiCancel)); line.lastChild.id = 'tkAdfCancel'; body.append(line);
    const res = await tkAiJob(() => api().ticket_assist_adf(TK.dpath, {mode: 'ticket', iid: r.iid}), t => { st.textContent = t; },
                              () => my === TK.adfSeq && body.isConnected && TK.cur?.iid === r.iid);
    if (my !== TK.adfSeq || !body.isConnected) return;
    TK.adfBusy = false;
    if (res.ok) return show(res.result, res.local_modules, res.modules_problem ? tkEl('div', 'tk-reason', `讀不到本機 ADF 報告（${res.modules_problem}），Module 只能自己輸入`) : null);
    const msg = tkEl('div', res.error ? 'gl-err' : 'mute', res.error ? '⚠ ' + res.error : '已取消');
    if (prev) return show(tkAdfKeepRes(prev), prev.local, msg);
    body.innerHTML = ''; body.append(msg); refresh();
  };
  send = tkBtn('寫入單', () => {
    if (send.disabled || !panel) return;
    const v = panel.value();
    tkdSubmit((p, i) => api().ticket_adf_apply(p, i, r.updated_at, v), {err, send, refresh, adf: {...v, local: panel.local}, board: true, label: '寫入單'});
  }, 'primary'); send.id = 'tkdSend';
  again = tkBtn('重新整理', run); again.id = 'tkdAdfAgain';
  const cancel = tkBtn('取消', () => { if (TK.sending) return; TK.adfSeq++; TK.adfBusy = false; tkAiCancel(); tkdCloseForm(); }); cancel.id = 'tkdCancel';
  const row = tkEl('div', 'btnrow'); row.append(send, again, cancel);
  box.append(body, row, err);
  if (keep) show(tkAdfKeepRes(keep), keep.local); else run();
}
function tkdReplyForm(box, r) {  // 給外部的回覆（設計 13.26.3）：範本 → 可選 AI 改寫 → 規則檢查 → 複製（App 不寄出）
  box.append(tkEl('h4', '', '給外部的回覆'));
  const path = TK.dpath, iid = r.iid;
  const st = tkEl('div', 'mute', '讀取單的資料中…'); box.append(st);
  const cancel = tkBtn('關閉', () => { if (TK.sending) return; TK.adfSeq++; TK.adfBusy = false; tkAiCancel(); tkdCloseForm(); }); cancel.id = 'tkdCancel';
  const alive = () => box.isConnected && TK.dpath === path && TK.cur?.iid === iid;
  (async () => {
    let f; try { f = await api().ticket_reply_facts(path, iid); } catch (e) { f = {error: `讀取失敗：${e}`}; }
    if (!alive()) return;
    st.remove();
    if (f.error) { box.append(tkEl('div', 'gl-err', '⚠ ' + f.error), cancel); return; }
    const lab = (t, el) => { const l = tkEl('label', '', t); l.append(el); return l; };
    const kind = tkEl('select'); kind.id = 'tkrKind'; for (const k of f.kinds) kind.add(new Option(k.name, k.id)); kind.value = f.default_kind;
    const eta = tkEl('input'); eta.type = 'date'; eta.id = 'tkrEta';
    const tone = tkEl('select'); tone.id = 'tkrTone'; for (const k of f.tones) tone.add(new Option(k.name, k.id));
    const note = tkEl('textarea'); note.id = 'tkrNote'; note.rows = 2; note.maxLength = 1000;
    const opts = tkEl('div', 'tkr-opts'); opts.append(lab('回覆類型', kind), lab('預計日期（選填；AI 不會自己估）', eta), lab('語氣', tone));
    box.append(opts, lab('補充說明（選填，例如要對方補的資料、不處理的原因）', note));
    const tpl = tkBtn('重新產生範本', () => regen(true)); tpl.id = 'tkrTpl';
    const ai = tkBtn('用 AI 改寫', () => rewrite()); ai.id = 'tkrAi';
    const stop = tkBtn('取消', tkAiCancel); stop.id = 'tkrAiCancel'; stop.hidden = true;
    const status = tkEl('span', 'mute'); status.id = 'tkrStatus';
    const tools = tkEl('div', 'tk-ai-st'); tools.append(tpl, ai, stop, status); box.append(tools);
    const text = tkEl('textarea'); text.id = 'tkrText'; text.rows = 10; text.maxLength = 6000;
    box.append(lab('回覆內容（可以直接修改）', text));
    const preview = tkEl('div', 'tkr-preview'); preview.id = 'tkrPreview';
    const marks = tkEl('ul', 'tkr-marks'); marks.id = 'tkrMarks';
    const ackL = tkEl('label', 'toggle'), ack = tkEl('input'); ack.type = 'checkbox'; ack.id = 'tkrAck';
    ackL.append(ack, document.createTextNode(' 我看過標示的內容，確定可以給外部')); ackL.hidden = true;
    const logL = tkEl('label', 'toggle'), log = tkEl('input'); log.type = 'checkbox'; log.id = 'tkrLog';
    logL.append(log, document.createTextNode(' 在單上留言記錄這次回覆（留言是內部成員看得到的）'));
    const copy = tkBtn('複製', () => doCopy(), 'primary'); copy.id = 'tkrCopy';
    const done = tkEl('div', 'tkr-ok'); done.id = 'tkrDone'; done.hidden = true;
    const err = tkEl('div', 'gl-err'); err.hidden = true;
    const row = tkEl('div', 'btnrow'); row.append(copy, cancel);
    box.append(tkEl('div', 'mute', '檢查結果（黃色是警告，藍色是內部用語提醒）：'), preview, marks, ackL, logL, row, done, err,
               tkEl('div', 'mute', 'App 不會寄給外部；請複製後自己貼到郵件或通訊軟體。'));
    let edited = false, warn = 0, timer = 0, cseq = 0, busy = false;
    const state = () => {
      ackL.hidden = !warn;
      copy.disabled = busy || TK.sending || !text.value.trim() || (warn > 0 && !ack.checked);
      ai.disabled = busy || !text.value.trim(); tpl.disabled = busy; text.readOnly = busy;
      for (const el of [kind, eta, tone, note]) el.disabled = busy;
    };
    const check = async () => {
      const mine = ++cseq, t = text.value;
      let c; try { c = await api().ticket_reply_check(t, f.check_words || [], f.allow_words || []); } catch { c = {marks: []}; }
      if (mine !== cseq || !alive()) return;
      const ms = c.marks || []; warn = ms.filter(m => m.level === 'warn').length;
      preview.innerHTML = ''; marks.innerHTML = '';
      let at = 0;
      for (const m of ms) {
        if (m.start > at) preview.append(document.createTextNode(t.slice(at, m.start)));
        const mk = tkEl('mark', m.level, t.slice(m.start, m.end)); mk.title = m.reason; preview.append(mk); at = m.end;
        marks.append(tkEl('li', m.level, `第 ${m.line} 行：「${m.text.length > 40 ? m.text.slice(0, 40) + '…' : m.text}」（${m.reason}${m.level === 'hint' ? '，提醒' : ''}）`));
      }
      if (at < t.length) preview.append(document.createTextNode(t.slice(at)));
      if (!t) preview.append(tkEl('span', 'mute', '（沒有內容）'));
      if (!ms.length && t) marks.append(tkEl('li', 'tkr-ok', '沒有發現疑似內部資訊'));
      preview.dataset.warn = String(warn); state();
    };
    const changed = () => { ack.checked = false; done.hidden = true; clearTimeout(timer); timer = setTimeout(check, 250); state(); };
    const args = () => [f.facts, kind.value, eta.value, note.value, tone.value];
    const regen = async force => {
      if (edited && !force) { status.textContent = '選項改了；按「重新產生範本」更新內容（會取代目前的文字）'; return; }
      let t; try { t = await api().ticket_reply_template(...args()); } catch (e) { t = {error: String(e)}; }
      if (!alive()) return;
      err.hidden = !t.error; err.textContent = t.error ? '⚠ ' + t.error : '';
      if (t.error) return;
      text.value = t.text; edited = false; status.textContent = '已產生範本（未使用 AI）'; changed();
    };
    const rewrite = async () => {
      if (busy) return;
      busy = true; stop.hidden = false; err.hidden = true; state();
      const my = TK.adfSeq = (TK.adfSeq || 0) + 1;
      const res = await tkAiJob(() => api().ticket_assist_reply(...args(), text.value), t2 => { status.textContent = t2; }, () => my === TK.adfSeq && alive());
      if (my !== TK.adfSeq || !alive()) return;
      busy = false; stop.hidden = true;
      if (res.ok) { text.value = res.text; edited = true; status.textContent = 'AI 已改寫，請檢查標示的內容再複製'; changed(); }
      else { status.textContent = res.cancelled ? '已取消，內容沒有改變' : ''; if (res.error) { err.hidden = false; err.textContent = '⚠ ' + res.error; } state(); }
    };
    const doCopy = async () => {
      if (copy.disabled) return;
      const t = text.value; err.hidden = true;
      TK.lastCopied = t; fallbackCopy(t, () => {});
      done.hidden = false; done.textContent = '已複製到剪貼簿';
      if (log.checked) {
        busy = true; state();
        let lr; try { lr = await api().ticket_reply_log(path, iid, t, f.facts.requester); } catch (e) { lr = {error: `留言失敗：${e}`}; }
        busy = false; if (!alive()) return; state();
        if (lr.error) { err.hidden = false; err.textContent = '⚠ 已複製，但留言沒有送出：' + lr.error; return; }
        log.checked = false; done.textContent = '已複製到剪貼簿，並在單上留言記錄';
        if (TK.dpath === TK.path) tkBoard();
      }
    };
    text.oninput = () => { edited = true; status.textContent = ''; changed(); };
    ack.onchange = state;
    for (const el of [kind, eta, tone]) el.onchange = () => regen(false);
    note.oninput = () => { clearTimeout(note._t); note._t = setTimeout(() => regen(false), 300); };
    state(); regen(true);
  })();
}

// ---------- AI 登入狀態與引導 ----------
const agentStatus = {};
let loginCtx = null;  // {id, pending: {text, project}}
const BADGE = {ok: '● 已登入', logged_out: '● 未登入（點此登入）', error: '● 無法使用', checking: '● 檢查中', not_installed: '● 未安裝'};
const OPT_SUFFIX = {logged_out: '（未登入）', error: '（無法使用）'};
const agentLabel = id => (S.agents.find(a => a.id === id) || {}).label || id;

async function refreshAgent(id, refresh) {
  if (id === $('agent').value) paintBadge({status: 'checking'});
  const st = await api().agent_status(id, !!refresh);
  agentStatus[id] = st;
  const opt = [...$('agent').options].find(o => o.value === id);
  const a = S.agents.find(x => x.id === id);
  if (opt && a?.available) opt.text = a.label + (OPT_SUFFIX[st.status] || '');
  if (id === $('agent').value) paintBadge(st);
  return st;
}
function paintBadge(st) {
  const b = $('agentBadge'); b.className = 'badge ' + st.status; b.textContent = BADGE[st.status] || st.status;
  b.title = st.detail || '';
}
async function checkAllAgents() {
  const ids = S.agents.filter(a => a.available).map(a => a.id);
  const cur = $('agent').value;
  await Promise.all(ids.map(id => refreshAgent(id, false).then(st => {
    if (id === cur && st.status !== 'ok' && current)
      loginNoticeCard(current, st);
  })));
}
function loginNoticeCard(path, st) {
  const c = addEl(path, 'card', '', `<h4></h4><p class="mute" style="margin:0 0 6px"></p>`);
  c.querySelector('h4').textContent = `目前選的 AI「${st.label}」${st.status === 'logged_out' ? '尚未登入' : '目前無法使用'}`;
  c.querySelector('p').textContent = '登入後就能用它對話；也可以先改用其他 AI，或先看右側不需要 AI 的進度與待確認事項。';
  const b = document.createElement('button'); b.className = 'primary'; b.textContent = '查看登入方式';
  b.onclick = () => showLogin(st.id); c.appendChild(b);
}

async function showLogin(id, pending, recheck) {
  const st = recheck || !agentStatus[id] ? await refreshAgent(id, true) : agentStatus[id];
  if (st.status === 'ok' && !pending) return;
  loginCtx = {id, pending: pending && pending.text ? pending : null};
  $('lgTitle').textContent = st.status === 'error' ? `${st.label} 目前無法使用` : `${st.label} 尚未登入`;
  $('lgWhy').textContent = st.detail ? `AI 回報：${st.detail}` : '';
  $('lgWhy').hidden = !st.detail;
  $('lgPending').hidden = !loginCtx.pending;
  if (loginCtx.pending) $('lgPending').textContent = `剛才的訊息「${loginCtx.pending.text.slice(0, 60)}${loginCtx.pending.text.length > 60 ? '…' : ''}」還沒送出，登入成功後可以一鍵重新送出。`;
  $('lgSteps').innerHTML = ''; (st.login_steps || []).forEach(t => { const li = document.createElement('li'); li.textContent = t; $('lgSteps').appendChild(li); });
  $('lgCmd').textContent = st.login_command || '（這個 AI 沒有設定登入指令，請依它的說明登入）';
  $('lgOpen').disabled = !st.login_command; $('lgCopy').disabled = !st.login_command;
  $('lgResult').hidden = true;
  $('lgAltText').textContent = st.alt || '請工程師確認這台電腦已安裝並登入這個 AI 的命令列工具。';
  const alt = $('lgAlt'); alt.innerHTML = '';
  const others = S.agents.filter(a => a.id !== id && a.kind !== 'mock' && agentStatus[a.id]?.status === 'ok');
  for (const a of others) {
    const b = document.createElement('button'); b.textContent = `改用 ${a.label}`;
    b.onclick = () => switchAgent(a.id); alt.appendChild(b);
  }
  if (!others.length) alt.innerHTML = '<span class="mute">目前沒有其他已登入的 AI。</span>';
  if (!$('loginDlg').open) $('loginDlg').showModal();
}

async function switchAgent(id) {
  $('agent').value = id; await saveSettings({agent: id}); fillModels(); refreshRoleHint(); paintBadge(agentStatus[id] || {status: 'checking'});
  if (current) notice(current, `已改用 ${agentLabel(id)}。`);
  finishLogin();
}
function finishLogin() {
  const p = loginCtx?.pending; $('loginDlg').close(); loginCtx = null;
  if (p && p.project === current) {
    if (confirm(`要用 ${agentLabel($('agent').value)} 重新送出剛才的訊息嗎？\n\n${p.text.slice(0, 200)}`)) send(p.text);
  }
}

async function recheckLogin() {
  if (!loginCtx) return;
  $('lgCheck').disabled = true; $('lgResult').hidden = false; $('lgResult').className = 'result'; $('lgResult').textContent = '檢查中…';
  const st = await refreshAgent(loginCtx.id, true);
  $('lgCheck').disabled = false;
  if (st.status === 'ok') {
    $('lgResult').className = 'result ok'; $('lgResult').textContent = `登入成功：${st.detail || st.label}`;
    if (current) notice(current, `${st.label} 已登入，可以開始對話。`);
    setTimeout(finishLogin, 900);
  } else {
    $('lgResult').className = 'result bad';
    $('lgResult').textContent = st.status === 'logged_out'
      ? '還沒偵測到登入。請確認終端機裡的登入流程已經完成（瀏覽器按了允許、終端機顯示成功）後再檢查一次。'
      : `仍無法使用：${st.detail || ''}。這可能是帳號類型或權限問題，建議改用方案二或方案四。`;
  }
}

function copyText(text) {
  const done = () => { $('lgCopy').textContent = '已複製'; setTimeout(() => $('lgCopy').textContent = '複製指令', 1500); };
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
  fallbackCopy(text, done);
}
function fallbackCopy(text, done) {
  const t = document.createElement('textarea'); t.value = text; document.body.appendChild(t); t.select();
  try { document.execCommand('copy'); done(); } finally { t.remove(); }
}

$('agentBadge').onclick = () => showLogin($('agent').value, null, true).then(() => {
  if (agentStatus[$('agent').value]?.status === 'ok' && current) notice(current, `${agentLabel($('agent').value)} 已登入：${agentStatus[$('agent').value].detail || ''}`);
});
$('lgOpen').onclick = async () => {
  const r = await api().open_login(loginCtx.id);
  $('lgResult').hidden = false;
  $('lgResult').className = 'result ' + (r.ok ? '' : 'bad');
  $('lgResult').textContent = r.ok ? '已開啟終端機。請在終端機和瀏覽器完成登入，回到這裡後會自動重新檢查（也可以按「重新檢查」）。'
    : `無法自動開啟終端機（${r.error || ''}）。請自己開啟終端機，貼上上面的指令執行。`;
  loginCtx.waiting = true;
};
$('lgCheck').onclick = recheckLogin;
$('lgCopy').onclick = () => copyText($('lgCmd').textContent);
$('lgMock').onclick = () => switchAgent('mock');
$('lgClose').onclick = () => { $('loginDlg').close(); loginCtx = null; };
$('lgHelp').onclick = () => {
  const st = agentStatus[loginCtx.id] || {};
  const msg = `我在 ADF Desktop 使用 ${st.label} 時無法登入，想請你協助。\n- 狀態：${BADGE[st.status] || st.status}\n- AI 回報：${st.detail || '（無）'}\n- 登入指令：${st.login_command || '（無）'}\n- 我照「在終端機登入」做過：（是／否）`;
  fallbackCopy(msg, () => { $('lgHelp').textContent = '已複製，可以貼給工程師或 IT'; setTimeout(() => $('lgHelp').textContent = '複製求助訊息', 2500); });
};
// 從終端機登入完回到 App 時自動重新檢查
window.addEventListener('focus', () => { if (loginCtx?.waiting && $('loginDlg').open) recheckLogin(); });
// init() 在 quick.js 的最後呼叫
