"""個人 Skill 補充包（設計 13.4）：~/.adf-desktop/packs/<pack-id>/，採 Claude Code plugin 結構，跨專案使用，不進專案與 git。

  .claude-plugin/plugin.json     name、version、description（匯入時重寫，只留這三項）
  skills/<skill>/SKILL.md        可附其他檔案
  adf-desktop.json               選填：roles（匯入時的預設適用角色）、quick（快捷按鈕）、snippets（常用文字），格式同 13.5

補充包只能提供說明文字與附檔，不能帶會自動執行或放寬授權的設定（hook、MCP、allowed-tools、!`指令` 等）。
匯入時檢查一次，每次交給 AI 前再檢查一次（檔案可能在匯入後被改過），不符合的不載入。
"""
from __future__ import annotations

import io
import json
import re
import shutil
import stat
import tempfile
import threading
import zipfile
from pathlib import Path, PurePosixPath

from . import project as proj, quick
from .config import ROLES, app_dir

MAX_SKILL = 64 * 1024
MAX_TOTAL = 2 * 1024 * 1024
MAX_FILES = 500
MANIFEST = ".claude-plugin/plugin.json"
EXTRA = "adf-desktop.json"
_PACK_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_SKILL_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
_IGNORE = {".ds_store", "thumbs.db", "desktop.ini", "__macosx", "__pycache__", ".git"}
# 會自動執行、常駐或加進 PATH 的元件：明確拒絕（其他不認得的檔案只是不複製）
_FORBIDDEN = {"hooks", ".mcp.json", ".lsp.json", "agents", "commands", "monitors", "bin", "workflows",
              "output-styles", "themes", "settings.json"}
_MANIFEST_KEYS = {"$schema", "name", "displayname", "version", "description", "author", "homepage", "repository",
                  "license", "keywords", "metadata", "icon", "documentationurl", "supporturl", "privacypolicyurl",
                  "termsofserviceurl"}
_FM_KEYS = {"name", "description", "when_to_use", "argument-hint", "arguments", "disable-model-invocation",
            "user-invocable", "metadata", "license", "compatibility", "version", "author", "tags", "paths"}
_INLINE_SHELL = re.compile(r"!`|^[ \t>]*(`{3,}|~{3,})[ \t]*!", re.M)
_lock = threading.RLock()


def packs_dir() -> Path:
    return app_dir() / "packs"


# ---- 讀取來源：{相對路徑: 內容} ----
class PackError(ValueError):
    """來源不能使用；args[0] 是原因清單。"""

    def __init__(self, *problems: str):
        super().__init__(list(problems))


def _top_level(names) -> tuple[list[str], list[str]]:
    """最上層的名稱分成 (拒絕, 不複製)。"""
    bad, skip = [], []
    for n in sorted(set(names)):
        low = n.lower()
        if low in _FORBIDDEN:
            bad.append(n)
        elif low not in _IGNORE and n not in (".claude-plugin", "skills", EXTRA):
            skip.append(n)
    return bad, skip


def _linked(p: Path) -> bool:
    if p.is_symlink():
        return True
    try:  # Path.is_junction 是 Python 3.12 才有；支援 3.11 所以直接看 reparse tag（非 Windows 沒有這個欄位）
        return getattr(p.lstat(), "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _read_folder(root: Path) -> tuple[dict[str, bytes], list[str]]:
    if _linked(root):
        raise PackError("補充包資料夾不可以是捷徑（symlink）")
    try:
        bad, skip = _top_level(p.name for p in root.iterdir())
    except OSError as e:
        raise PackError(f"讀不到資料夾：{e.strerror or e}") from None
    if bad:
        raise PackError(*[_forbidden_text(n) for n in bad])
    files: dict[str, bytes] = {}
    total = 0
    stack = [root / n for n in (".claude-plugin", "skills", EXTRA)]
    while stack:
        p = stack.pop()
        rel = p.relative_to(root).as_posix()
        if p.name.lower() in _IGNORE:
            continue
        if _linked(p):
            raise PackError(f"不接受捷徑（symlink）：{rel}")
        try:
            if p.is_dir():
                stack.extend(p.iterdir())
                continue
            if not p.exists():
                continue
            if not p.is_file():
                raise PackError(f"不是一般檔案：{rel}")
            total += p.stat().st_size
            _limits(total, len(files) + 1)
            files[rel] = p.read_bytes()
        except OSError as e:
            raise PackError(f"讀不到 {rel}：{e.strerror or e}") from None
    return files, skip


def _zip_name(info: zipfile.ZipInfo) -> str:
    """macOS 內建壓縮的中文檔名常沒有標 UTF-8，zipfile 會用 cp437 解成亂碼。"""
    if not info.flag_bits & 0x800:
        try:
            return info.filename.encode("cp437").decode("utf-8")
        except UnicodeError:
            pass
    return info.filename


def _read_zip(path: Path) -> tuple[dict[str, bytes], list[str]]:
    try:
        with zipfile.ZipFile(path) as z:
            entries = []
            for i in z.infolist():
                name = _zip_name(i).replace("\\", "/")
                parts = PurePosixPath(name).parts
                if name.startswith("/") or ".." in parts or any(":" in x for x in parts):
                    raise PackError(f"zip 內有不安全的路徑：{name}")
                if i.is_dir() or any(x.lower() in _IGNORE for x in parts):
                    continue
                entries.append((parts, i))
            tops = {p[0] for p, _ in entries}
            if len(tops) == 1 and not tops & {"skills", ".claude-plugin"} and all(len(p) > 1 for p, _ in entries):
                entries = [(p[1:], i) for p, i in entries]  # 整個資料夾壓縮：去掉外層
            bad, skip = _top_level(p[0] for p, _ in entries)
            if bad:
                raise PackError(*[_forbidden_text(n) for n in bad])
            files: dict[str, bytes] = {}
            seen: set[str] = set()
            total = 0
            for parts, i in entries:
                rel = "/".join(parts)
                if parts[0] in skip:
                    continue
                if stat.S_ISLNK(i.external_attr >> 16):
                    raise PackError(f"不接受捷徑（symlink）：{rel}")
                if i.flag_bits & 0x1:
                    raise PackError("不支援有密碼的 zip")
                if rel.casefold() in seen:
                    raise PackError(f"zip 內有重複的檔名：{rel}")
                seen.add(rel.casefold())
                with z.open(i) as f:  # 標示的大小可能不實：最多讀到上限
                    data = f.read(MAX_TOTAL - total + 1)
                total += len(data)
                _limits(total, len(files) + 1)
                files[rel] = data
            return files, skip
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError) as e:
        raise PackError(f"無法讀取 zip：{e}") from None


def _limits(total: int, count: int) -> None:
    if total > MAX_TOTAL:
        raise PackError("整包超過 2 MB")
    if count > MAX_FILES:
        raise PackError(f"檔案超過 {MAX_FILES} 個")


def _forbidden_text(name: str) -> str:
    return f"不接受 {name}：個人補充包只能有 skills/，不能帶會自動執行的內容或設定"


# ---- 檢查 ----
def _id_problem(kind: str, value: str, pattern: re.Pattern) -> str:
    if not pattern.fullmatch(value or "") or len(value) > 64:
        return f"{kind}「{value}」只能用小寫英文、數字與 -，最多 64 字"
    if value.startswith("adf"):
        return f"{kind}「{value}」不可以用 adf 開頭，避免被誤認為官方 Skill"
    return ""


def _check_skill(name: str, data: bytes) -> tuple[dict, list[str]]:
    """檢查一個 SKILL.md，回傳 ({name, description}, 問題)。"""
    where = f"skills/{name}/SKILL.md"
    if len(data) > MAX_SKILL:
        return {"name": name, "description": ""}, [f"{where} 超過 64 KB"]
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return {"name": name, "description": ""}, [f"{where} 不是 UTF-8 文字"]
    out: list[str] = []
    m = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(\n|$)", text, re.S)
    if not m:
        return {"name": name, "description": ""}, [f"{where} 開頭缺少 --- 包住的 name 與 description"]
    if re.search(r"[\r\x0b\x0c\x85\u2028\u2029]", m.group(1)):
        out.append(f"{where} 開頭的設定含有特殊的換行字元")
    # 只接受單純的「key: 值」與縮排的後續行：其他 YAML 寫法可能把 hooks 等設定藏起來
    started = False
    for line in m.group(1).split("\n"):
        if not line.strip() or line.startswith("#"):
            continue
        key = re.match(r"([A-Za-z0-9_-]+):(\s|$)", line)
        if key:
            started = True
            if key.group(1).lower() not in _FM_KEYS:
                out.append(f"{where} 不接受設定「{key.group(1)}」，請移除這一項（個人 Skill 不能改變授權或自動執行）")
        elif not (started and (line[0] in " \t" or line.startswith("- "))):
            out.append(f"{where} 開頭的設定有看不懂的一行：{line[:60]}")
    if _INLINE_SHELL.search(text):
        out.append(f"{where} 不接受 !`指令` 或 ```! 的寫法（載入時就會執行，不經過授權）")
    fm = proj._parse_frontmatter(text)
    desc = _plain(fm.get("description", ""))
    if not desc:
        out.append(f"{where} 缺少 description（AI 靠它判斷什麼時候使用）")
    if fm.get("name") and _plain(fm["name"]) != name:
        out.append(f"{where} 的 name「{_plain(fm['name'])}」要和資料夾名稱「{name}」相同")
    return {"name": name, "description": desc}, out


def _plain(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace('\\"', '"').replace("\\\\", "\\")).strip()


def _json(files: dict[str, bytes], rel: str, problems: list[str]) -> dict:
    try:
        data = json.loads(files[rel].decode("utf-8-sig"))
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    problems.append(f"{rel} 不是正確的 JSON 物件")
    return {}


def check(files: dict[str, bytes]) -> dict:
    """檢查一包的內容：{id, name, version, description, roles, skills: [{name, description}], problems}。"""
    problems: list[str] = []
    meta = {}
    if MANIFEST not in files:
        problems.append(f"缺少 {MANIFEST}")
    else:
        meta = _json(files, MANIFEST, problems)
        for k in meta:
            if k.lower() not in _MANIFEST_KEYS:
                problems.append(f"plugin.json 不接受「{k}」：個人補充包只能有 skills/")
        bad = _id_problem("補充包名稱", str(meta.get("name") or ""), _PACK_ID) if meta else ""
        if bad:
            problems.append(bad)
    extra = _json(files, EXTRA, problems) if EXTRA in files else {}
    want = extra.get("roles")
    mine = {}
    for kind in ("quick", "snippets"):
        try:
            mine[kind] = quick.check_items(kind, extra.get(kind, []), f"{EXTRA} 的 {kind}")
        except ValueError as e:
            mine[kind] = []
            problems.append(str(e))
    skills = []
    for name in sorted({r.split("/")[1] for r in files if r.startswith("skills/") and r.count("/") >= 2}):
        bad = _id_problem("Skill 名稱", name, _SKILL_ID)
        if bad:
            problems.append(bad)
        main = f"skills/{name}/SKILL.md"
        if main not in files:
            problems.append(f"缺少 {main}")
            continue
        info, found = _check_skill(name, files[main])
        skills.append(info)
        problems.extend(found)
    for rel in files:
        parts = rel.split("/")
        if parts[-1].lower() == "skill.md" and rel != "/".join(["skills", *parts[1:2], "SKILL.md"]):
            problems.append(f"SKILL.md 的位置或大小寫不對：{rel}（應為 skills/<名稱>/SKILL.md）")
    if not skills and not any(p.startswith("缺少 skills/") for p in problems):
        problems.append("skills/ 裡沒有任何 Skill（應為 skills/<名稱>/SKILL.md）")
    return {"id": str(meta.get("name") or ""), "version": str(meta.get("version") or "")[:40],
            "description": _plain(str(meta.get("description") or ""))[:300],
            "roles": [r for r in want if isinstance(r, str) and r in ROLES] if isinstance(want, list) else [],
            "skills": skills, **mine, "problems": problems}


def _write(target: Path, files: dict[str, bytes], info: dict) -> None:
    for rel, data in files.items():
        if rel.startswith(".claude-plugin/"):
            continue  # 只留重寫過的 plugin.json
        p = target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    p = target / MANIFEST
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"name": info["id"], "version": info["version"] or "1.0.0",
                             "description": info["description"]}, ensure_ascii=False, indent=2) + "\n", "utf-8")


# ---- 已安裝的補充包 ----
def _retire(pack_id: str) -> None:
    """移走現有的一包；最後一份留在 packs-old/<id>，誤刪或誤覆蓋時可以找回。"""
    old = app_dir() / "packs-old" / pack_id
    if old.exists():
        shutil.rmtree(old)
    old.parent.mkdir(parents=True, exist_ok=True)
    (packs_dir() / pack_id).rename(old)


def _install(files: dict[str, bytes], info: dict, replace: bool) -> dict:
    with _lock:
        target = packs_dir() / info["id"]
        exists = target.exists() or target.is_symlink()
        if exists and not replace:
            return {"exists": True, "id": info["id"], "version": info["version"], "old_version": load(info["id"])["version"]}
        packs_dir().mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="pack-", dir=app_dir()))
        try:
            _write(tmp, files, info)
            if exists:
                _retire(info["id"])
            tmp.rename(target)
        except OSError as e:
            return {"error": f"無法寫入補充包：{e.strerror or e}"}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return {"ok": True, "id": info["id"], "replaced": exists, "roles": info["roles"], "skills": len(info["skills"])}


def import_from(source: str | Path, replace: bool = False) -> dict:
    """從資料夾或 zip 匯入（只複製允許的檔案）。已有同名的包而沒有指定 replace 時回 exists。"""
    p = Path(source)
    try:
        files, skipped = _read_folder(p) if p.is_dir() else _read_zip(p)
    except PackError as e:
        return {"error": "這個補充包不能匯入", "problems": e.args[0]}
    info = check(files)
    if info["problems"]:
        return {"error": "這個補充包不能匯入", "problems": info["problems"]}
    return {**_install(files, info, replace), "skipped": skipped}


def create(pack_id: str, description: str, skill: str, skill_desc: str, steps: str) -> dict:
    """從範本建立一包（含一個 Skill）。"""
    line = lambda s: re.sub(r"\s+", " ", str(s or "")).strip()  # noqa: E731
    pack_id, skill = line(pack_id), line(skill)
    body = str(steps or "").strip() or "1. 先確認使用者想要的結果。\n2. （在這裡寫下步驟）\n3. 完成後請使用者檢查。"
    md = (f"---\nname: {skill}\ndescription: {json.dumps(line(skill_desc), ensure_ascii=False)}\n---\n\n# {skill}\n\n{body}\n")
    files = {MANIFEST: json.dumps({"name": pack_id, "version": "1.0.0", "description": line(description)},
                                  ensure_ascii=False).encode("utf-8"),
             f"skills/{skill}/SKILL.md": md.encode("utf-8")}
    bad = [x for x in (_id_problem("補充包名稱", pack_id, _PACK_ID), _id_problem("Skill 名稱", skill, _SKILL_ID),
                       "" if line(skill_desc) else "請填寫「什麼時候用」") if x]
    info = check(files) if not bad else {"problems": bad}
    if info["problems"]:
        return {"error": "無法建立", "problems": info["problems"]}
    r = _install(files, info, replace=False)
    return {"error": "無法建立", "problems": [f"已經有叫「{pack_id}」的補充包，請換個名稱"]} if r.get("exists") else r


def load(pack_id: str) -> dict:
    """讀取並檢查一包已安裝的補充包。"""
    path = packs_dir() / pack_id
    try:
        files, unknown = _read_folder(path)
        info = check(files)
        info["problems"] += [f"多了不認得的檔案：{n}" for n in unknown]
        extra = [r for r in files if r.startswith(".claude-plugin/") and r != MANIFEST]
        info["problems"] += [f"多了不認得的檔案：{n}" for n in extra]
        if info["id"] != pack_id and info["id"]:
            info["problems"].append(f"plugin.json 的 name「{info['id']}」和資料夾名稱「{pack_id}」不同")
    except PackError as e:
        info = {"version": "", "description": "", "roles": [], "skills": [], "quick": [], "snippets": [], "problems": e.args[0]}
    return {**info, "id": pack_id, "path": str(path)}


def installed() -> list[str]:
    try:
        return sorted(p.name for p in packs_dir().iterdir() if not p.name.startswith(".") and (p.is_dir() or _linked(p)))
    except OSError:
        return []


def remove(pack_id: str) -> dict:
    with _lock:
        if pack_id not in installed():
            return {"error": "找不到這個補充包"}
        try:
            _retire(pack_id)
        except OSError as e:
            return {"error": f"無法刪除：{e.strerror or e}"}
    return {"ok": True}


def export(pack_id: str, target: str | Path) -> dict:
    """匯出成 zip（外層是 <pack-id>/ 資料夾），可以給同事匯入。"""
    if pack_id not in installed():
        return {"error": "找不到這個補充包"}
    info = load(pack_id)
    if info["problems"]:
        return {"error": "檢查沒有通過，不能匯出", "problems": info["problems"]}
    files, _ = _read_folder(Path(info["path"]))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(files):
            z.writestr(f"{pack_id}/{rel}", files[rel])
    try:
        Path(target).write_bytes(buf.getvalue())
    except OSError as e:
        return {"error": f"無法寫入檔案：{e.strerror or e}"}
    return {"ok": True, "file": str(target)}


# ---- 啟用條件（settings.json 的 packs）----
def config_of(settings: dict, pack_id: str) -> dict:
    """這一包的啟用設定；沒有設定過（例如自己把資料夾放進 packs/）時不啟用。"""
    for x in settings.get("packs") or []:
        if isinstance(x, dict) and x.get("id") == pack_id:
            return normalize(x)
    return normalize({"id": pack_id, "enabled": False})


def normalize(x: dict) -> dict:
    roles, projects = x.get("roles"), x.get("projects", "all")
    return {"id": str(x.get("id") or ""), "enabled": x.get("enabled") is True,
            "roles": [r for r in roles if isinstance(r, str) and r in ROLES] if isinstance(roles, list) else [],
            "projects": [str(p) for p in projects] if isinstance(projects, list) else "all"}


def with_config(settings: dict, pack_id: str, changes: dict | None) -> list[dict]:
    """改一包的設定後的 packs 清單；changes 為 None 時移除。"""
    rest = [x for x in settings.get("packs") or [] if isinstance(x, dict) and x.get("id") != pack_id]
    return rest if changes is None else rest + [normalize({**config_of(settings, pack_id), **changes, "id": pack_id})]


def off_reason(conf: dict, role: str | None, project: str | None) -> str:
    """目前的角色與專案不使用這一包的原因；使用中回空字串。"""
    if not conf["enabled"]:
        return "已關閉"
    if conf["roles"] and role not in conf["roles"]:
        return "目前的角色不使用"
    if conf["projects"] != "all" and str(project or "") not in conf["projects"]:
        return "目前的專案不使用"
    return ""


def active(settings: dict, project: str) -> list[dict]:
    """這個角色、這個專案要交給 AI 的補充包：[{id, path, skills}]。檢查沒通過的不載入。"""
    out = []
    for pack_id in installed():
        if off_reason(config_of(settings, pack_id), settings.get("role"), project):
            continue
        info = load(pack_id)
        if not info["problems"]:
            out.append(info)
    return out


def skill_names(packs: list[dict]) -> list[str]:
    return [f"{p['id']}:{s['name']}" for p in packs for s in p["skills"]]


def skill_path(packs: list[dict], name: str) -> str:
    """<pack>:<skill> 的 SKILL.md 絕對路徑；沒有啟用時回空字串。"""
    pack, _, skill = name.partition(":")
    p = next((p for p in packs if p["id"] == pack and any(s["name"] == skill for s in p["skills"])), None)
    return str(Path(p["path"]) / "skills" / skill / "SKILL.md") if p else ""
