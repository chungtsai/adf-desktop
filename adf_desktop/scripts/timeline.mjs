// 解析 manifest.yaml 各版本的 Stage 原始值（raw），供節點歷程使用。
// 用專案自己安裝的 module-check.mjs 的 parseYaml，與 report.mjs 取 raw 的方式相同（dotted key；物件取 .status），不另抄 YAML 規則。
//   node timeline.mjs <module-check.mjs>   stdin：{"keys": [...], "texts": ["<manifest 內容>", ...]}
//   stdout：[{"<key>": "<raw>"|null, ...} | null（無法解析）, ...]
import {pathToFileURL} from 'node:url';
import fs from 'node:fs';

const {parseYaml} = await import(pathToFileURL(process.argv[2]).href);
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const get = (obj, key) => key.split('.').reduce((o, k) => (o && typeof o === 'object' ? o[k] : undefined), obj);
const out = input.texts.map(text => {
  let m;
  try { m = parseYaml(String(text).replace(/^﻿/, '')); } catch { return null; }
  const row = {};
  for (const key of input.keys) {
    let raw = get(m?.status, key);
    if (raw && typeof raw === 'object') raw = raw.status;
    row[key] = raw ?? null;
  }
  return row;
});
process.stdout.write(JSON.stringify(out));
