const $ = id => document.getElementById(id);
const STATE_TEXT = {idle: '待命中', thinking: '思考中…', working: '查資料／執行工具中…', asking: '等待你的確認', error: '發生錯誤'};
const PROJECT_STATE = {installed: v => 'ADF v' + v, legacy: () => '舊版痕跡（需升級）', not_installed: () => '尚未安裝 ADF', missing: () => '找不到資料夾'};
const LEVEL_TEXT = {BLOCKED: '阻擋', ERROR: '錯誤', HUMAN: '待人確認', WARN: '提醒'};
const TOOL_TEXT = {Bash: '執行指令', Write: '建立／覆寫檔案', Edit: '修改檔案', MultiEdit: '修改檔案', edit: '修改檔案', delete: '刪除檔案', move: '搬移檔案'};
let S = null, current = null, chats = {}, statusCache = {};
const api = () => window.pywebview.api;

// ---------- 啟動 ----------
async function init() {
  await new Promise(r => window.pywebview?.api ? r() : window.addEventListener('pywebviewready', r));
  S = await api().init_state();
  $('env').innerText = `Node.js：${S.env.node ? '已安裝' : '未安裝（進度功能需要）'}\nGit：${S.env.git ? '已安裝' : '未安裝'}\nClaude 計費：${S.env.billing}`;
  for (const [k, v] of Object.entries(S.roles)) $('role').add(new Option(v, k));
  $('role').value = S.settings.role; $('userName').value = S.settings.user_name || '';
  markNeedName();
  for (const a of S.agents) {
    const o = new Option(a.label + (a.available ? '' : '（未安裝）'), a.id); o.disabled = !a.available; o.title = a.available ? '' : a.hint || '';
    $('agent').add(o);
  }
  const usable = S.agents.find(a => a.id === S.settings.agent && a.available) || S.agents.find(a => a.available);
  $('agent').value = usable.id; if (usable.id !== S.settings.agent) await saveSettings({agent: usable.id});
  fillModels(); $('allowWrite').checked = !!S.settings.allow_write;
  for (const q of S.quick) {
    const b = document.createElement('button'); b.textContent = q.label; b.dataset.quick = q.label;
    b.onclick = () => q.send ? send(q.text) : ($('input').value = q.text, $('input').focus());
    $('quick').appendChild(b);
  }
  renderProjects();
  if (S.projects.length) selectProject(S.projects[0].path);
}

async function saveSettings(changes) { S.settings = await api().save_settings(changes); }
function markNeedName() { $('userName').classList.toggle('need', !$('userName').value.trim()); }
function fillModels() {
  const a = S.agents.find(x => x.id === $('agent').value) || {};
  $('modelList').innerHTML = ''; (a.models || []).forEach(m => $('modelList').append(new Option(m, m)));
  $('model').value = (S.settings.models || {})[a.id] || '';
}

// ---------- 專案 ----------
function renderProjects() {
  $('projects').innerHTML = '';
  for (const p of S.projects) {
    const d = document.createElement('div'); d.className = 'proj' + (p.path === current ? ' on' : '') + (chats[p.path]?.busy ? ' busy' : '');
    d.dataset.path = p.path;
    d.innerHTML = `<span class="n"></span><span class="dot" title="AI 處理中"></span><small></small><button class="rm" title="從清單移除（不會刪除檔案）">×</button>`;
    d.querySelector('.n').textContent = p.name;
    d.querySelector('small').textContent = (PROJECT_STATE[p.state] || (() => p.state))(p.version) + (p.modules?.length ? `・${p.modules.length} 個 Module` : '');
    d.title = p.path;
    d.onclick = () => selectProject(p.path);
    d.querySelector('.rm').onclick = async ev => {
      ev.stopPropagation(); if (!confirm(`從清單移除「${p.name}」？（不會刪除電腦上的檔案）`)) return;
      await api().remove_project(p.path); S.projects = S.projects.filter(x => x.path !== p.path);
      if (current === p.path) { current = null; $('title').innerText = '請選擇或加入專案'; }
      renderProjects();
    };
    $('projects').appendChild(d);
  }
}

function chatOf(path) {
  if (!chats[path]) {
    const el = document.createElement('div'); el.className = 'chat'; $('chats').appendChild(el);
    chats[path] = {el, botMsg: null, busy: false, state: 'idle', log: []};
  }
  return chats[path];
}

async function selectProject(path) {
  current = path; renderProjects();
  const p = S.projects.find(x => x.path === path);
  $('title').innerText = p.name;
  document.querySelectorAll('.chat').forEach(c => c.classList.remove('on'));
  const c = chatOf(path); c.el.classList.add('on'); setState(c.state);
  if (!c.el.childElementCount) welcome(p);
  loadGlossary(); loadStatus(); loadGit();
}

function welcome(p) {
  const who = S.settings.user_name ? `${S.settings.user_name}，` : '';
  const text = p.state === 'installed'
    ? `${who}你好！我是小 A，這個專案（${p.name}，ADF v${p.version}）的助手。\n\n` +
      `- 右側「**進度**」與「**待確認**」直接讀專案資料，不經 AI。\n` +
      `- 不熟悉的 ADF 名詞會加上虛線，**滑過**看解釋、**點一下**到詞彙表。\n` +
      `- 想做什麼用自己的話說就好，我會幫你對應成 ADF 的說法，並說明下一步由誰處理。\n\n` +
      `可以先點下方「**專案現況**」或「**ADF 入門導覽**」。`
    : `這個資料夾${PROJECT_STATE[p.state] ? '「' + PROJECT_STATE[p.state](p.version) + '」' : ''}，進度與待確認功能需要已安裝 ADF 的專案。仍然可以問 AI 一般問題。`;
  addBot(p.path, text);
}

// ---------- 對話 ----------
function setState(s) {
  $('robot').setAttribute('class', s); $('status').innerText = STATE_TEXT[s] || s;
  const busy = chats[current]?.busy;
  $('sendBtn').disabled = !!busy; $('btnStop').disabled = !busy;
}
function addEl(path, cls, text, html) {
  const c = chatOf(path); const d = document.createElement('div'); d.className = cls;
  if (html !== undefined) d.innerHTML = html; else d.textContent = text;
  c.el.appendChild(d); c.el.scrollTop = 1e9; return d;
}
function addBot(path, text) {
  const d = addEl(path, 'msg bot', '', md(text)); d.dataset.raw = text; markTerms(d);
  chatOf(path).log.push({who: 'AI', text}); return d;
}
function addUser(path, text) { addEl(path, 'msg user', text); chatOf(path).log.push({who: S.settings.user_name || '我', text}); }
function notice(path, text) { addEl(path, 'notice', text); chatOf(path).log.push({who: '系統', text}); }

async function send(text) {
  if (!current || !text.trim()) return;
  const c = chatOf(current); if (c.busy) return;
  addUser(current, text); c.botMsg = null;
  c.busy = true; renderProjects(); setState('thinking');
  const r = await api().send(current, text);
  if (r.error) { c.busy = false; renderProjects(); notice(current, '⚠ ' + r.error); setState('error'); }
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
  const path = e.project, c = chatOf(path);
  switch (e.type) {
    case 'state':
      c.state = e.state; if (path === current) setState(e.state); break;
    case 'delta':
      if (!c.botMsg) { c.botMsg = addEl(path, 'msg bot', ''); c.botMsg.dataset.raw = ''; }
      c.botMsg.dataset.raw += e.text; renderStreaming(c); break;
    case 'text_end':
      if (c.botMsg) { c.botMsg.innerHTML = md(c.botMsg.dataset.raw); markTerms(c.botMsg); c.log.push({who: 'AI', text: c.botMsg.dataset.raw}); }
      c.botMsg = null; break;
    case 'text': c.botMsg = null; addBot(path, e.text); break;
    case 'tool': if (c.botMsg) window.onAgentEvent({type: 'text_end', project: path}); addEl(path, 'tool', `⚙ ${e.name}：${e.summary}`); break;
    case 'notice': if (c.botMsg) window.onAgentEvent({type: 'text_end', project: path}); notice(path, e.text); break;
    case 'permission': permissionCard(path, e); break;
    case 'question': questionCard(path, e); break;
    case 'result':
      if (c.botMsg) window.onAgentEvent({type: 'text_end', project: path});
      c.busy = false; renderProjects(); if (path === current) setState(c.state);
      if (!e.ok) notice(path, `⚠ ${e.error || '執行失敗'}`);
      else if (e.cost_usd) addEl(path, 'tool', `完成（約 US$${e.cost_usd.toFixed(4)}；使用訂閱登入時算在訂閱額度內）`);
      if (path === current) loadStatus(true);
      break;
  }
};

function permissionCard(path, e) {
  chatOf(path).botMsg = null;
  const c = addEl(path, 'card', '', `<h4>AI 想要${TOOL_TEXT[e.tool] || '執行 ' + esc(e.tool)}，是否允許？</h4><code></code>`);
  c.querySelector('code').textContent = e.summary;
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
    c.classList.add('done'); c.querySelectorAll('button,input').forEach(x => x.disabled = true);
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
    for (const o of q.options || []) {
      const b = document.createElement('button'); b.className = 'opt'; b.dataset.q = q.question; b.dataset.label = o.label;
      b.innerHTML = '<span></span><small></small>'; b.querySelector('span').textContent = o.label; b.querySelector('small').textContent = o.description || '';
      b.onclick = () => pick(o.label); c.appendChild(b);
    }
    const row = document.createElement('div'); row.className = 'row';
    row.innerHTML = '<input placeholder="都不是？輸入自己的回答" style="flex:1"> <button>用這個回答</button>';
    row.style.display = 'flex'; row.style.gap = '6px'; row.style.marginTop = '4px';
    row.querySelector('button').onclick = () => { const v = row.querySelector('input').value.trim(); if (v) pick(v); };
    c.appendChild(row);
  }
}

// ---------- 進度 ----------
async function loadStatus(quiet) {
  if (!current) return;
  const path = current, box = $('tab-status');
  if (!quiet) box.innerHTML = '<p class="mute">讀取進度中（執行專案的 report.mjs）…</p>';
  const r = await api().project_status(path);
  if (path !== current) return;
  statusCache[path] = r;
  const pi = S.projects.findIndex(x => x.path === path); if (pi >= 0 && r.info) { S.projects[pi] = r.info; renderProjects(); }
  if (r.error) { box.innerHTML = `<p>⚠ </p>`; box.querySelector('p').append(r.error); renderIssues(); return; }
  const t = r.report.totals, v = t.verdicts || {};
  box.innerHTML = `
    <div class="sum"><div><b>${t.percent ?? '—'}%</b><small>整體完成</small></div><div><b>${t.modules}</b><small>Module</small></div>
      <div><b style="color:var(--bad)">${v.BLOCKED || 0}</b><small>被阻擋</small></div><div><b style="color:var(--warn)">${v.HUMAN_REQUIRED || 0}</b><small>待人確認</small></div><div><b style="color:var(--ok)">${v.READY || 0}</b><small>可結案</small></div></div>
    <div class="btnrow"><button id="rpIn">開啟完整報表</button><button id="rpOut">用瀏覽器開啟</button><button id="rpRe">重新整理</button></div>
    <div id="mods"></div><p class="mute">資料時間：${esc(r.report.generated_at ? new Date(r.report.generated_at).toLocaleString('zh-TW', {hour12: false}) : '')}（不建立快照、不修改專案）</p>`;
  for (const m of r.report.modules) {
    const d = document.createElement('div'); d.className = 'mod';
    d.innerHTML = `<div class="top"><span class="name"></span><span class="tag gray"></span><span class="tag ${esc(m.verdict)}">${esc(m.verdict_text || '')}</span></div>
      <div class="mute id"></div><div class="bar"><i style="width:${m.percent || 0}%"></i></div>
      <div class="stages">${m.stages.map(s => `<i class="${esc(s.state)}" title="${esc(s.label)}：${esc(s.state)}"></i>`).join('')}</div>
      <div class="why"></div><div class="btnrow" style="margin:6px 0 0"><button class="ask">問 AI 這個 Module</button><button class="iss">看待確認事項</button></div>`;
    d.querySelector('.name').textContent = m.name || m.id;
    d.querySelector('.tag.gray').textContent = m.work_type + (m.intents.length ? '＋' + m.intents.join('、') : '');
    d.querySelector('.id').textContent = `${m.id}・完成 ${m.percent ?? 0}%・目前：${m.current || '全部完成'}`;
    d.querySelector('.why').textContent = m.next ? `建議下一步：${m.next}（${m.next_reason || ''}）` : '';
    d.querySelector('.ask').onclick = async () => send(await api().module_prompt(m.id));
    d.querySelector('.iss').onclick = () => { showTab('issues'); $('issueFilter').value = m.id; renderIssues(); };
    markTerms(d.querySelector('.why')); markTerms(d.querySelector('.top'));
    $('mods').appendChild(d);
  }
  $('rpIn').onclick = () => openReport(false); $('rpOut').onclick = () => openReport(true); $('rpRe').onclick = () => loadStatus();
  renderIssues();
}
async function openReport(external) {
  notice(current, '正在產生報表網頁（report.mjs --out，離線單檔）…');
  const r = await api().open_report(current, external);
  if (r.error) notice(current, '⚠ 報表產生失敗：' + r.error);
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
      d.querySelector('.resps').appendChild(p);
    }
    d.querySelector('.explain').onclick = async () => send(await api().issue_prompt(it));
    d.querySelector('.reply').onclick = () => respond(it);
    markTerms(d.querySelector('.t')); markTerms(d.querySelector('ul')); markTerms(d.querySelector('.meta'));
    $('issueList').appendChild(d);
  }
}

function respond(it) {
  if (!S.settings.user_name) { alert('請先在左下角填寫你的名字，回應會以名字記錄，讓團隊知道是誰決定的。'); $('userName').focus(); return; }
  $('respIssue').textContent = `${it.module}・${it.code}：${it.title}`;
  $('respChoices').innerHTML = Object.entries(S.decisions).map(([k, v], i) => `<label><input type="radio" name="dec" value="${k}" ${i ? '' : 'checked'}> ${esc(v)}</label>`).join('');
  $('respNote').value = '';
  $('respDlg').onclose = async () => {
    if ($('respDlg').returnValue !== 'ok') return;
    const dec = document.querySelector('input[name=dec]:checked').value, note = $('respNote').value;
    const r = await api().save_response(current, it, dec, note);
    if (r.error) { alert(r.error); return; }
    notice(current, `已記錄回應：${it.module} ${it.code} → ${S.decisions[dec]}（.adf-desktop/responses.jsonl）`);
    it.responses.push(r.record); renderIssues();
    if ($('respAsk').checked) send(r.followup);
  };
  $('respDlg').showModal();
}

// ---------- Git ----------
async function loadGit() {
  const path = current, box = $('tab-git'); box.innerHTML = '<p class="mute">讀取中…</p>';
  const g = await api().git_status(path); if (path !== current) return;
  if (!g.git) { box.innerHTML = '<p class="mute">這個資料夾不是 Git repository。可以用左上角「Clone 專案」從遠端下載。</p>'; return; }
  if (g.error) { box.innerHTML = '<p></p>'; box.querySelector('p').textContent = '⚠ ' + g.error; return; }
  const sync = g.upstream ? (g.behind ? `遠端有 ${g.behind} 個新提交` : '') + (g.ahead ? `${g.behind ? '；' : ''}本機有 ${g.ahead} 個提交還沒推送` : '') || '與遠端一致（以上次檢查為準）' : '沒有追蹤遠端分支';
  box.innerHTML = `<div class="git-kv"><div><span>遠端</span><span class="r"></span></div><div><span>分支</span><span class="b"></span></div>
      <div><span>同步</span><span>${esc(sync)}</span></div><div><span>本機修改</span><span>${g.change_count} 個檔案</span></div></div>
    <div class="btnrow"><button id="gFetch">檢查遠端更新</button><button id="gPull" class="${g.behind ? 'primary' : ''}">拉取最新內容</button></div>
    <p class="mute">「拉取」只做安全的快轉更新；本機有衝突時會停下來，請工程師協助。App 不提供推送（push）。</p>
    ${g.change_count ? `<details><summary>本機修改的檔案（${g.change_count}）</summary><div class="files"></div></details>` : ''}
    <h4 style="margin:12px 0 4px">最近的提交（誰改了什麼）</h4><div id="commits"></div>`;
  box.querySelector('.r').textContent = g.remote || '（無）'; box.querySelector('.b').textContent = g.branch;
  if (g.change_count) box.querySelector('.files').textContent = g.changes.map(c => `${c.code.padEnd(2)} ${c.file}`).join('\n');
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
  document.querySelectorAll('.tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('on', t.id === 'tab-' + name));
}
document.querySelectorAll('.tabs button').forEach(b => b.onclick = () => showTab(b.dataset.tab));
document.addEventListener('click', ev => { const t = ev.target.closest('.term'); if (t) showTerm(t.dataset.term); });
$('gSearch').oninput = renderGlossary;
$('form').onsubmit = ev => { ev.preventDefault(); const v = $('input').value; if (v.trim() && !chats[current]?.busy) { $('input').value = ''; send(v); } };
$('input').onkeydown = ev => { if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); $('form').requestSubmit(); } };
$('userName').onchange = async () => { await saveSettings({user_name: $('userName').value.trim()}); markNeedName(); };
$('role').onchange = () => saveSettings({role: $('role').value});
$('agent').onchange = async () => {
  await saveSettings({agent: $('agent').value}); fillModels();
  if (current) notice(current, `已切換到 ${$('agent').selectedOptions[0].text}。新的 AI 看不到前面的對話內容，需要的話請把重點再說一次。`);
};
$('model').onchange = async () => {
  const models = {...(S.settings.models || {}), [$('agent').value]: $('model').value.trim()};
  await saveSettings({models}); if (current) notice(current, `模型：${$('model').value.trim() || '預設'}（下一則訊息開始使用新的對話）`);
};
$('allowWrite').onchange = async () => {
  await saveSettings({allow_write: $('allowWrite').checked});
  if (current) notice(current, $('allowWrite').checked ? '已允許 AI 修改檔案：每次修改仍會先詢問你。' : '已切回唯讀：AI 只能讀取，不會修改專案檔案。');
};
$('btnNew').onclick = async () => {
  if (!current || chats[current]?.busy) return;
  await api().new_conversation(current); const c = chatOf(current); c.el.innerHTML = ''; c.log = [];
  welcome(S.projects.find(x => x.path === current));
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
init();
