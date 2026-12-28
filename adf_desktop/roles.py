"""角色 → Skill 對照（設計 13.3，roles.json）。只有對照表列出的角色（pm、sa）受限，其他角色 Skill 全部可用。

這是分工提示，不是權限控管：沒列出的 Skill 檔案仍可用讀檔工具讀到。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

DATA = json.loads((Path(__file__).parent / "roles.json").read_text("utf-8"))
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # SDK 的 skills 名單不接受萬用字元與空白，不合法會在連線時失敗


def role_skills(role: str | None) -> dict | None:
    """這個角色的 {primary, available, handoff}；不受限的角色回 None。"""
    return DATA["roles"].get(role or "")


def allowed(role: str | None, skill: str) -> bool:
    """只限制 adf- 開頭的官方 Skill；專案自己的其他 Skill 不受影響。對照表沒有的新 Skill 視為工程師專用。"""
    r = role_skills(role)
    name = str(skill or "").strip().lstrip("/")
    return not r or not name.startswith("adf-") or name in r["primary"] or name in r["available"]


def owner_text(skill: str) -> str:
    """這個 Skill 由誰負責（給轉交說明用）。"""
    return "SA 或工程師" if allowed("sa", skill) else "工程師"


def deny_reason(role: str | None, skill: str) -> str:
    """不屬於這個角色時的說明；可以使用時回空字串。"""
    if allowed(role, skill):
        return ""
    name = str(skill).strip().lstrip("/")
    return f"這一步（{name}）由{owner_text(name)}負責：{role_skills(role)['handoff']}"


def sdk_skills(role: str | None, project: str):
    """ClaudeAgentOptions.skills：不受限的角色為 "all"，否則是專案中這個角色可用的 Skill 名單。"""
    if not role_skills(role):
        return "all"
    try:
        names = sorted(d.name for d in (Path(project) / ".claude/skills").iterdir() if (d / "SKILL.md").is_file())
    except OSError:
        return []
    return [n for n in names if _NAME.fullmatch(n) and allowed(role, n)]


def unassigned(names) -> list[str]:
    """專案有、但對照表還沒有分配角色的 ADF Skill（專案的 ADF 比對照新）。"""
    return sorted(n for n in names if n.startswith("adf-") and n not in DATA["adf_skills"])
