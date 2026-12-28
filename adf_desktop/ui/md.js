// 精簡 Markdown 轉 HTML（先跳脫再轉換）與 ADF 詞彙標示。
// 連結只輸出 data-href、圖片只輸出 data-src（不放 href／src），由 app.js 的 linkify 解析後交給 App 處理，App 視窗不會被導走。
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

function mdInline(s) {
  // 行內程式碼先換成佔位符，粗體／斜體／連結才能跨過程式碼（例如 **設定（`a.properties`）**）
  const codes = [];
  const t = String(s).replace(/`([^`]+)`/g, (_, c) => { codes.push(`<code>${esc(c)}</code>`); return `\u0000${codes.length - 1}\u0000`; });
  return esc(t).replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>').replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<i>$2</i>')
    // 網址可以有一層成對括號（例如維基百科 Foo_(bar)）
    .replace(/!\[([^\]]*)\]\(((?:[^()\s]|\([^()\s]*\))+)\)/g, '<img class="mdimg" data-src="$2" alt="$1">')
    .replace(/\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))+)\)/g, '<a class="lnk-c" data-href="$2">$1</a>')
    .replace(/\u0000(\d+)\u0000/g, (_, i) => codes[+i]);
}

function md(src) {
  const lines = String(src).replace(/\r\n/g, '\n').split('\n');
  const out = []; let i = 0, para = [];
  const flush = () => { if (para.length) { out.push(`<p>${para.map(mdInline).join('<br>')}</p>`); para = []; } };
  const cells = l => l.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
  while (i < lines.length) {
    const l = lines[i];
    if (/^```/.test(l)) {
      flush(); const buf = []; i++;
      while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
      out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`); i++; continue;
    }
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      flush(); const head = cells(l); i += 2; const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
      out.push(`<table><tr>${head.map(c => `<th>${mdInline(c)}</th>`).join('')}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${mdInline(c)}</td>`).join('')}</tr>`).join('')}</table>`);
      continue;
    }
    if (/^\s*>/.test(l)) {
      flush(); const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
      out.push(`<blockquote>${md(buf.join('\n'))}</blockquote>`); continue;
    }
    const h = l.match(/^(#{1,4})\s+(.*)/);
    if (h) { flush(); out.push(`<h${h[1].length + 1}>${mdInline(h[2])}</h${h[1].length + 1}>`); i++; continue; }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(l)) {
      flush(); const ordered = /^\s*\d/.test(l); const items = [];
      while (i < lines.length && /^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
        let item = lines[i++].replace(/^\s*([-*+]|\d+[.)])\s+/, '');
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) item += ' ' + lines[i++].trim();
        items.push(`<li>${mdInline(item)}</li>`);
      }
      out.push(ordered ? `<ol>${items.join('')}</ol>` : `<ul>${items.join('')}</ul>`); continue;
    }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(l)) { flush(); out.push('<hr>'); i++; continue; }
    if (!l.trim()) { flush(); i++; continue; }
    para.push(l); i++;
  }
  flush();
  return out.join('');
}

// ---- ADF 詞彙標示：滑過顯示解釋、點一下到「詞彙」分頁 ----
let termIndex = null;  // {regex, map}
function buildTermIndex(terms) {
  const map = new Map(); const pats = [];
  for (const t of terms) {
    for (let k of String(t.term).split(/[／/]/)) {
      k = k.trim(); if (!k) continue;
      if (/^[A-Z]+-\*$/.test(k)) {  // BR-* → BR-001
        const p = k.slice(0, -1); map.set(p, t); pats.push(`${p}\\d{3,}`);
      } else if (/^[A-Za-z][\w.-]{2,}$/.test(k) && !['API', 'applies'].includes(k)) {
        map.set(k, t); pats.push(k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
      }
    }
  }
  pats.sort((a, b) => b.length - a.length);
  termIndex = pats.length ? {regex: new RegExp(`(?<![\\w-])(${pats.join('|')})(?![\\w-])`, 'g'), map} : null;
}
function lookupTerm(word) {
  if (!termIndex) return null;
  return termIndex.map.get(word) || termIndex.map.get(word.replace(/\d+$/, ''));
}
function markTerms(root) {
  if (!termIndex) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = []; while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const n of nodes) {
    if (n.parentElement.closest('.term, pre')) continue;
    const text = n.nodeValue; termIndex.regex.lastIndex = 0;
    if (!termIndex.regex.test(text)) continue;
    termIndex.regex.lastIndex = 0;
    const frag = document.createDocumentFragment(); let last = 0, m;
    while ((m = termIndex.regex.exec(text))) {
      const t = lookupTerm(m[1]); if (!t) continue;
      frag.append(text.slice(last, m.index));
      const s = document.createElement('span'); s.className = 'term'; s.textContent = m[1];
      s.title = `${t.term}：${t.short}\n${t.detail}`; s.dataset.term = t.term;
      frag.append(s); last = m.index + m[1].length;
    }
    frag.append(text.slice(last)); n.replaceWith(frag);
  }
}
