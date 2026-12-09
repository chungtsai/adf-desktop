"""專案偵測、進度報表、待確認事項與詞彙表。全部不經 AI、不修改專案。

資料一律來自專案自己安裝的 ADF 工具（report.mjs --json、adf-tech 網站副本），
App 不另抄規則，ADF 升版時跟著專案的版本走。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

SKILL_DIRS = (".claude/skills", ".agents/skills")
MODULE_ROOTS = (".", "adf")
INSTALL = "adf-project-install"


def _run(cmd: list[str], cwd: str | Path | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def detect(path: str | Path) -> dict:
    """依 ADF 規則判斷專案狀態（與 install／update 腳本的判斷一致）。"""
    project = Path(path)
    if not project.is_dir():
        return {"path": str(project), "name": project.name, "state": "missing"}
    skills = next((d for d in SKILL_DIRS if (project / d / INSTALL / "scripts/project.mjs").exists()), None)
    if (project / ".adf/migration.json").exists() and skills:
        state = "installed"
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
    return {"path": str(project), "name": project.name, "state": state, "skills_dir": skills,
            "agent_skill_dirs": [d for d in SKILL_DIRS if (project / d).is_dir()],
            "version": version, "ref": ref, "module_root": module_root, "modules": modules,
            "git": (project / ".git").exists()}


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
            "title": wi.get("title"),
            "percent": prog.get("percent"), "current": current, "stages": stages,
            "review": (m.get("review") or {}).get("status"),
            "verdict": gate.get("verdict"), "verdict_text": VERDICT_TEXT.get(gate.get("verdict"), gate.get("verdict")),
            "next": (m.get("next") or {}).get("skill"), "next_reason": (m.get("next") or {}).get("reason"),
            "summary": m.get("summary") or {},
        })
    return {"totals": data.get("totals", {}), "generated_at": data.get("generated_at"), "modules": modules}


def issues(data: dict) -> list[dict]:
    """需要人知道或決定的事項：結案預檢未通過的 Gate、ERROR／WARN 發現、Blocker、未回答的審查問題。"""
    out: list[dict] = []
    for m in data.get("modules", []):
        mid = m.get("id")
        base = m.get("path")  # Module 資料夾（相對於 Module 根目錄），finding 的 file 相對於它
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
                       encoding="utf-8", errors="replace", timeout=60)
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
    from . import gitops
    rel = gitops.module_dir(info.get("module_root"), module["id"]) + "/manifest.yaml"
    stages = module.get("stages") or []
    if not info.get("git"):
        return {"git": False, "stages": [{**s, "since": None, "local_only": False} for s in stages]}
    commits, texts = gitops.file_history(info["path"], rel)
    keys = [s["key"] for s in stages]
    values = stage_values(info, keys, texts) if texts else []
    head_values = values[0] if values else None
    # HEAD 的 manifest 與工作區內容不同、但節點值相同時仍視為已提交；只有值不同才是 local_only
    return {"git": True, "stages": timeline(stages, commits, values, head_values),
            "commits": len(commits), "shallow": (Path(info["path"]) / ".git" / "shallow").exists()}
