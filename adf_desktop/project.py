"""專案偵測、進度報表、待確認事項與詞彙表。全部不經 AI、不修改專案。

資料一律來自專案自己安裝的 ADF 工具（report.mjs --json、adf-tech 網站副本），
App 不另抄規則，ADF 升版時跟著專案的版本走。
"""
from __future__ import annotations

import hashlib
import json
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

from . import gitops

SKILL_DIRS = (".claude/skills", ".agents/skills")
MODULE_ROOTS = (".", "adf")
INSTALL = "adf-project-install"


def _run(cmd: list[str], cwd: str | Path | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, **gitops.NO_WINDOW)


def _has_adf_skills(project: Path) -> bool:
    """任一 Skill 目錄下有 adf- 開頭的資料夾，或 skills-lock.json 的 skills 有 adf- 開頭的 key。"""
    for d in SKILL_DIRS:
        try:
            if any(c.is_dir() and c.name.startswith("adf-") for c in (project / d).iterdir()):
                return True
        except OSError:
            pass
    try:
        skills = json.loads((project / "skills-lock.json").read_text("utf-8")).get("skills") or {}
        return any(str(k).startswith("adf-") for k in skills)
    except (OSError, ValueError, AttributeError):
        return False


def _parse_frontmatter(text: str) -> dict[str, str]:
    """只解析開頭 --- 區塊的 `key: value`、`>`／`|` 多行區塊（不引入 YAML 套件）。沒有 frontmatter 回 {}。"""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    block: list[str] = []

    def flush():
        if key is not None and block is not None:
            out[key] = " ".join(x for x in block if x)
    in_block = False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if in_block and (line.startswith((" ", "\t")) or not line.strip()):
            block.append(line.strip())
            continue
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not m:
            continue
        if in_block:
            flush()
        key, val = m.group(1), m.group(2).strip()
        if val[:1] in (">", "|"):
            in_block, block = True, []
        else:
            in_block, block = False, []
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            out[key] = val
            key = None
    if in_block:
        flush()
    return out


def list_skills(info: dict) -> list[dict]:
    """專案內 `.claude/skills`、`.agents/skills` 下 adf- 開頭的 Skill：[{name, description}]，依 name 排序；
    同名以 `.claude` 優先；沒有 frontmatter 或讀不到的略過；name 缺少時用資料夾名稱。"""
    root = info.get("path")
    found: dict[str, str] = {}
    if not root:
        return []
    for d in SKILL_DIRS:
        try:
            folders = sorted((Path(root) / d).iterdir())
        except OSError:
            continue
        for f in folders:
            if not f.name.startswith("adf-"):
                continue
            try:
                fm = _parse_frontmatter((f / "SKILL.md").read_text("utf-8", errors="replace"))
            except OSError:
                continue
            if not fm:
                continue
            name = fm.get("name") or f.name
            if name.startswith("adf-") and name not in found:
                found[name] = fm.get("description", "")
    return [{"name": n, "description": found[n]} for n in sorted(found)]


def detect(path: str | Path) -> dict:
    """依 ADF 規則判斷專案狀態（與 install／update 腳本的判斷一致）。"""
    project = Path(path)
    if not project.is_dir():
        return {"path": str(project), "name": project.name, "state": "missing"}
    skills = next((d for d in SKILL_DIRS if (project / d / INSTALL / "scripts/project.mjs").exists()), None)
    if (project / ".adf/migration.json").exists() and skills:
        state = "installed"
    elif _has_adf_skills(project):
        state = "partial"  # 安裝到一半（腳本中斷）：有 adf-* Skill 但沒有完整安裝
    elif any((project / p).exists() for p in (".adf", "modules", "standards")):
        state = "legacy"
    else:
        state = "not_installed"
    version = ref = None
    if skills:
        try:
            version = json.loads((project / skills / INSTALL / "references/release.json").read_text("utf-8"))["version"]
        except (OSError, ValueError, KeyError):
            pass
        try:
            lock = json.loads((project / "skills-lock.json").read_text("utf-8"))
            ref = next(iter(lock.get("skills", {}).values()), {}).get("ref")
        except (OSError, ValueError, StopIteration):
            pass
    # Module 根目錄：預設專案根；有些專案把 modules/、standards/ 放在子目錄（例如 adf/）
    module_root = next((d for d in MODULE_ROOTS if (project / d / "modules").is_dir()), None)
    modules = sorted(p.name for p in (project / module_root / "modules").iterdir()
                     if p.is_dir()) if module_root else []
    try:
        git = gitops.is_repo(project)
    except subprocess.TimeoutExpired:  # 一個專案的 git 太慢不能讓整個專案清單失敗
        git = False
    return {"path": str(project), "name": project.name, "state": state, "skills_dir": skills,
            "agent_skill_dirs": [d for d in SKILL_DIRS if (project / d).is_dir()],
            "version": version, "ref": ref, "module_root": module_root, "modules": modules,
            "git": git}


def _script(info: dict, name: str) -> Path:
    return Path(info["path"]) / info["skills_dir"] / INSTALL / "scripts" / name


def raw_report(info: dict) -> dict:
    if info.get("state") != "installed":
        raise RuntimeError({"legacy": "這個專案有舊版 ADF 痕跡，需要先依升級 SOP 處理",
                            "not_installed": "這個專案還沒有安裝 ADF",
                            "missing": "找不到專案資料夾"}.get(info.get("state"), "專案狀態不明"))
    if not info.get("module_root"):
        raise RuntimeError("找不到 modules/ 目錄")
    root = str(Path(info["path"]) / info["module_root"])
    p = _run(["node", str(_script(info, "report.mjs")), root, "--json", "--no-git"], cwd=info["path"])
    if p.returncode not in (0, 1) or not p.stdout.strip().startswith("{"):
        raise RuntimeError((p.stderr or p.stdout)[-800:] or f"report.mjs 結束碼 {p.returncode}")
    return json.loads(p.stdout)


VERDICT_TEXT = {"READY": "可以結案", "HUMAN_REQUIRED": "等待人確認", "BLOCKED": "被阻擋", "FATAL": "檢查失敗"}


def summarize(data: dict) -> dict:
    modules = []
    for m in data.get("modules", []):
        prog = m.get("progress") or {}
        stages = [{"key": s.get("key"), "label": s.get("label"), "state": s.get("state"),
                   "raw": s.get("raw"), "skill": s.get("skill")} for s in prog.get("stages", [])]
        current = next((s["label"] for s in stages if s["key"] == prog.get("current")), prog.get("current"))
        wi = m.get("work_item") or {}
        gate = m.get("gate") or {}
        modules.append({
            "id": m.get("id"), "name": m.get("name"), "path": m.get("path"),
            "current_key": prog.get("current"),
            "work_type": wi.get("type") or m.get("origin"), "intents": wi.get("intents") or [],
            "title": wi.get("title"), "work_item_id": wi.get("id"),
            "percent": prog.get("percent"), "done": prog.get("done"), "total": prog.get("total"),
            "current": current, "stages": stages,
            "review": (m.get("review") or {}).get("status"),
            "verdict": gate.get("verdict"), "verdict_text": VERDICT_TEXT.get(gate.get("verdict"), gate.get("verdict")),
            "next": (m.get("next") or {}).get("skill"), "next_reason": (m.get("next") or {}).get("reason"),
            "summary": m.get("summary") or {},
            # 給議題單回填進度用（設計 13.21）：需要人處理或被阻擋的 Gate、Blocker
            "gates": [{"id": g.get("id"), "name": g.get("name", ""), "state": g.get("state")}
                      for g in gate.get("gates") or [] if isinstance(g, dict) and g.get("state") in ("HUMAN", "BLOCKED")],
            "blockers": [b if isinstance(b, str) else json.dumps(b, ensure_ascii=False) for b in m.get("blockers") or []],
        })
    return {"totals": data.get("totals", {}), "generated_at": data.get("generated_at"), "modules": modules}


# ---- 給非工程使用者的下一步說明 ----
RAW_TEXT = {"done": "完成", "passed": "通過", "pending": "未開始", "in_progress": "進行中", "in_review": "審查中",
            "failed": "失敗", "not_applicable": "不適用", "blocked": "阻擋"}


def plain_reason(text: str | None) -> str:
    """report.mjs 的 next.reason 中的英文狀態值與 Stage 換成中文（只換字，不改判斷）。"""
    out = re.sub(r"\s*\bStages?\b\s*", "階段", str(text or ""))
    for k, v in RAW_TEXT.items():
        out = re.sub(rf"(?<![\w-]){k}(?![\w-])", v, out)
    return out


def next_label(m: dict) -> str:
    """下一步的白話名稱：有目前節點就用節點名稱；節點都完成時（report 建議結案預檢）稱為「結案」。"""
    stages = m.get("stages", [])
    cur = next((s for s in stages if s["key"] == m.get("current_key")), None)
    if cur:
        return cur["label"]
    st = next((s for s in stages if s.get("skill") and s.get("skill") == m.get("next")), None)
    return st["label"] if st else ("結案" if m.get("next") else "")


def who_next(m: dict) -> str:
    """下一步由誰做（依結案預檢結論與目前節點狀態，不另判斷 ADF 規則）。"""
    cur = next((s for s in m.get("stages", []) if s["key"] == m.get("current_key")), None)
    if m.get("verdict") == "BLOCKED":
        return "先處理被阻擋的事項（看「待確認」分頁），通常需要工程師"
    if cur and cur["state"] == "review":
        return "等待 Human 審查核准"
    if cur and cur["state"] == "failed":
        return "請工程師找出原因修正後重做"
    if cur:
        return "可以請 AI 或工程師執行"
    if m.get("verdict") == "HUMAN_REQUIRED":
        return "等待 Human 確認後才能結案"
    return "可以請工程師執行結案"


def friendly(summary: dict, info: dict | None = None) -> dict:
    for m in summary.get("modules", []):
        m["next_label"] = next_label(m)
        m["next_reason_text"] = plain_reason(m.get("next_reason"))
        m["who"] = who_next(m)
    return summary


def issues(data: dict, module_root: str | None = ".") -> list[dict]:
    """需要人知道或決定的事項：結案預檢未通過的 Gate、ERROR／WARN 發現、Blocker、未回答的審查問題。"""
    out: list[dict] = []
    for m in data.get("modules", []):
        mid = m.get("id")
        # finding 的 file 相對於 Module 資料夾；report 的 path 相對於 Module 根目錄，換成相對於專案
        base = (Path(module_root or ".") / m["path"]).as_posix() if m.get("path") else None
        for b in m.get("blockers") or []:
            text = b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)
            out.append({"key": f"{mid}:blocker:{text[:60]}", "module": mid, "kind": "blocker", "level": "BLOCKED",
                        "code": "Blocker", "title": "Module 被標記為阻擋", "detail": [text]})
        q = ((m.get("review") or {}).get("questions") or {})
        if q.get("unresolved"):
            out.append({"key": f"{mid}:questions", "module": mid, "kind": "question", "level": "HUMAN",
                        "code": "Q&A", "title": f"有 {q['unresolved']} 個審查問題還沒回答",
                        "detail": ["ADF 在分析時提出的問題，需要有權限的人選擇答案或保留 REVIEW_REQUIRED"]})
        for g in (m.get("gate") or {}).get("gates", []):
            if g.get("state") in ("HUMAN", "BLOCKED"):
                out.append({"key": f"{mid}:{g['id']}", "module": mid, "kind": "gate", "level": g["state"],
                            "code": g["id"], "title": g.get("name", ""), "detail": g.get("reasons") or []})
        for f in m.get("findings") or []:
            if f.get("level") in ("ERROR", "WARN"):
                where = f.get("file") or ""
                if f.get("line"):
                    where += f":{f['line']}"
                out.append({"key": f"{mid}:{f.get('code')}:{where}:{f.get('id') or ''}", "module": mid,
                            "kind": "finding", "level": f["level"], "code": f.get("code"),
                            "title": f.get("message", ""), "detail": [where] if where else [], "file": where,
                            "base": base})
    count: dict[str, int] = {}
    for x in out:
        count[x["key"]] = count.get(x["key"], 0) + 1
    seen: dict[str, int] = {}
    for x in out:  # 同一位置有多筆發現（例如同一行引用了多個不存在的 TC）：只替撞名的加上訊息雜湊，回應紀錄才對得上
        if count[x["key"]] > 1:
            base_key = x["key"] + ":" + hashlib.sha1(str(x.get("title")).encode("utf-8")).hexdigest()[:6]
            seen[base_key] = seen.get(base_key, 0) + 1
            x["key"] = base_key + (f"#{seen[base_key]}" if seen[base_key] > 1 else "")
    order = {"BLOCKED": 0, "ERROR": 1, "HUMAN": 2, "WARN": 3}
    out.sort(key=lambda x: order.get(x["level"], 9))
    return out


def export_report(info: dict, out_file: Path) -> Path:
    """匯出離線單檔報表網頁（report.mjs --out，不建立快照、不開瀏覽器）。"""
    out_file.parent.mkdir(parents=True, exist_ok=True)
    root = str(Path(info["path"]) / info["module_root"])
    p = _run(["node", str(_script(info, "report.mjs")), root, "--out", str(out_file), "--no-open"],
             cwd=info["path"], timeout=300)
    if p.returncode != 0 or not out_file.exists():
        raise RuntimeError((p.stderr or p.stdout)[-800:] or "匯出報表失敗")
    return out_file

REPORT_URL = re.compile(r"http://127\.0\.0\.1:\d+/\?t=[^\s#]+(?:#\S*)?")


def open_report_server(info: dict, timeout: float = 30) -> str:
    """執行 report.mjs open --no-open --idle 30，回傳報表網址（可在網頁上按「更新資料」）。

    沿用專案已在執行的伺服器或由 report.mjs 另外啟動；App 不結束伺服器（閒置自動結束）。
    失敗、逾時或沒有網址時 raise RuntimeError，並結束自己啟動的 open 行程。
    """
    if info.get("state") != "installed" or not info.get("module_root"):
        raise RuntimeError("這個專案還沒有安裝 ADF 或找不到 modules/ 目錄")
    root = str(Path(info["path"]) / info["module_root"])
    proc = subprocess.Popen(["node", str(_script(info, "report.mjs")), root, "open", "--no-open", "--idle", "30"],
                            cwd=info["path"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            **gitops.NO_WINDOW)
    lines: queue.Queue = queue.Queue()

    def pump() -> None:
        try:
            for ln in proc.stdout:  # type: ignore[union-attr]
                lines.put(ln)
        finally:
            lines.put(None)
            try:
                proc.stdout.close()  # type: ignore[union-attr]
                proc.wait()  # 只在 open 自己結束後回收；在背景執行緒，不擋呼叫端
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=pump, daemon=True).start()
    seen: list[str] = []

    def redact(text: str) -> str:
        return re.sub(r"([?&]t=)[^\s#&]+", r"\1***", text)

    deadline = time.monotonic() + timeout
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError((redact("".join(seen)[-800:].strip()) + "\n" if seen else "") + f"{timeout:g} 秒內沒有取得報表網址")
            try:
                ln = lines.get(timeout=min(left, 0.5))
            except queue.Empty:
                continue
            if ln is None:  # 輸出結束：行程已結束且沒有網址
                try:
                    code = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    code = None  # 輸出已關閉但行程還在：由外層 kill
                raise RuntimeError(redact("".join(seen)[-800:].strip()) or f"report.mjs 結束碼 {code}，沒有取得報表網址")
            seen.append(ln)
            m = REPORT_URL.search(ln)
            if m:
                return m.group(0)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise


_GLOSSARY_JS = r"""
const s = require('fs').readFileSync(process.argv[1], 'utf8');
const pick = (start, end) => { const a = s.indexOf(start); if (a < 0) return null;
  const b = s.indexOf(end, a); return s.slice(a + start.length - 1, b + end.length - 1); };
const terms = Function('return ' + pick('const terms=[', '\n];'))();
const cats = Function('return (' + pick('const categories={', '};') + ')')();
process.stdout.write(JSON.stringify({categories: cats, terms: terms.map(t => ({term: t[0], category: t[1], short: t[2], detail: t[3]}))}));
"""


def glossary(info: dict) -> dict:
    """讀專案安裝的 adf-tech 教學網站副本中的術語表（與官方操作台同一份資料）。"""
    if not info.get("skills_dir"):
        return {"categories": {}, "terms": []}
    site = Path(info["path"]) / info["skills_dir"] / "adf-tech/assets/site/index.html"
    if not site.exists():
        return {"categories": {}, "terms": []}
    p = _run(["node", "-e", _GLOSSARY_JS, str(site)], timeout=30)
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {"categories": {}, "terms": []}


TIMELINE_JS = Path(__file__).parent / "scripts" / "timeline.mjs"


def stage_values(info: dict, keys: list[str], texts: list[str]) -> list[dict | None]:
    """以專案的 module-check.mjs parseYaml 取各版本 manifest 的 Stage 原始值。"""
    if not texts:
        return []
    p = subprocess.run(["node", str(TIMELINE_JS), str(_script(info, "module-check.mjs"))],
                       input=json.dumps({"keys": keys, "texts": texts}), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, **gitops.NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout)[-800:] or "無法解析 manifest 歷史")
    return json.loads(p.stdout)


def timeline(stages: list[dict], commits: list[dict], values: list[dict | None], head_values: dict | None) -> list[dict]:
    """每個節點目前的原始值最近一次「變成目前值」的提交。

    commits／values 由新到舊。只比對 raw 是否相同，不把 raw 轉成 state（對應規則在 report.mjs）。
    head_values：HEAD 版本的值（None 表示 manifest 尚未提交）；與目前工作區不同時標示 local_only。
    """
    out = []
    for s in stages:
        key, raw = s["key"], s.get("raw")
        row = {**s, "since": None, "local_only": False}
        if raw is not None:
            if head_values is None or head_values.get(key) != raw:
                row["local_only"] = True
            else:
                since = None
                for c, v in zip(commits, values):
                    if v is None:  # 該版本無法解析：略過，不中斷
                        continue
                    if v.get(key) != raw:
                        break
                    since = c
                row["since"] = since
        out.append(row)
    return out


def module_timeline(info: dict, module: dict) -> dict:
    rel = gitops.module_dir(info.get("module_root"), module["id"]) + "/manifest.yaml"
    stages = module.get("stages") or []
    repo = gitops.repo_info(info["path"])
    if repo is None:
        return {"git": False, "stages": [{**s, "since": None, "local_only": False} for s in stages]}
    commits, texts = gitops.file_history(info["path"], rel, boundaries=repo["boundaries"])
    keys = [s["key"] for s in stages]
    values = stage_values(info, keys, texts) if texts else []
    head_values = values[0] if values else None
    # HEAD 的 manifest 與工作區內容不同、但節點值相同時仍視為已提交；只有值不同才是 local_only
    return {"git": True, "stages": timeline(stages, commits, values, head_values),
            "commits": len(commits), "shallow": repo["shallow"]}
