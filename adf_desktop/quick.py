"""快捷按鈕與常用文字（設計 13.5）：格式檢查、合併與個人調整。

來源由下往上疊：App 內建（quick.json）→ 團隊的遠端內容（13.6，remote_quick.py）→ 補充包（13.4）→ 個人。
合併以 id 為單位。個人的按鈕調整存在 settings.json 的 quick，自己寫的常用文字存在 ~/.adf-desktop/snippets.json。

action（開啟 App 的畫面）只有內建按鈕可以用；其他來源的只有文字。
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path

from .config import ROLES, app_dir, load_json, save_json

LABEL_MAX, DESC_MAX, TEXT_MAX, ITEMS_MAX = 40, 80, 4000, 200
OWN_MAX = 300
FILE_MAX = 4 * 1024 * 1024  # 匯入檔（300 筆 × 4000 字的 UTF-8 約 3.6 MB）
NEEDS = ("module", "portfolio")
ACTIONS = ("portfolio", "ticket_proxy", "ticket_new", "ticket_reply")
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_CONTROL = re.compile(r"</?\s*adf-desktop-[^>]*>", re.I)
_lock = threading.RLock()


def strip_control(text: str) -> str:
    """去掉 <adf-desktop-*> 控制標籤；反覆去除，避免刪掉中間後又拼出一個。"""
    while (out := _CONTROL.sub("", text)) != text:
        text = out
    return text


# ---- 格式檢查（內建、遠端、補充包、匯入共用）----
def _str(x: dict, key: str, limit: int, at: str, required: bool = True, line: bool = True) -> str:
    v = x.get(key, "")
    if not isinstance(v, str):
        raise ValueError(f"{at}.{key} 要是文字")
    v = strip_control(v).replace("\r\n", "\n")
    v = re.sub(r"\s+", " ", v).strip() if line else v.strip()
    if required and not v:
        raise ValueError(f"{at}.{key} 必填")
    if len(v) > limit:
        raise ValueError(f"{at}.{key} 最多 {limit} 字")
    return v


def _bool(x: dict, key: str, at: str) -> bool:
    v = x.get(key, False)
    if not isinstance(v, bool):
        raise ValueError(f"{at}.{key} 要是 true 或 false")
    return v


def check_items(kind: str, items, where: str, limit: int = ITEMS_MAX, builtin: bool = False, need_desc: bool = True) -> list[dict]:
    """檢查 quick 或 snippets 清單，回傳只含已知欄位的內容；不合格拋 ValueError（訊息指出位置）。"""
    if not isinstance(items, list):
        raise ValueError(f"{where} 要是清單")
    if len(items) > limit:
        raise ValueError(f"{where} 最多 {limit} 筆")
    out, seen = [], set()
    for i, x in enumerate(items):
        at = f"{where}[{i}]"
        if not isinstance(x, dict):
            raise ValueError(f"{at} 不是物件")
        if not isinstance(x.get("id"), str) or not _ID.fullmatch(x["id"]):
            raise ValueError(f"{at}.id 只能用小寫英數與 - _，最多 64 字")
        if x["id"] in seen:
            raise ValueError(f"{at}.id 重複（{x['id']}）")
        seen.add(x["id"])
        roles = x.get("roles", [])
        if not isinstance(roles, list) or any(not isinstance(r, str) or r not in ROLES for r in roles):
            raise ValueError(f"{at}.roles 只能是 {'、'.join(ROLES)}")
        item = {"id": x["id"], "roles": list(dict.fromkeys(roles))}
        if kind == "snippets":
            item |= {"title": _str(x, "title", LABEL_MAX, at), "text": _str(x, "text", TEXT_MAX, at, line=False),
                     "pinned": _bool(x, "pinned", at)}
        else:
            action = x.get("action", "") if builtin else ""
            if action and action not in ACTIONS:
                raise ValueError(f"{at}.action 不正確")
            needs = x.get("needs") or ""
            if needs not in ("", *NEEDS):
                raise ValueError(f"{at}.needs 只能是 {'、'.join(NEEDS)}")
            item |= {"label": _str(x, "label", LABEL_MAX, at), "desc": _str(x, "desc", DESC_MAX, at, need_desc),
                     "text": _str(x, "text", TEXT_MAX, at, not action, line=False), "send": _bool(x, "send", at),
                     "needs": needs, "action": action}
        out.append(item)
    return out


def _builtin() -> dict:
    d = json.loads((Path(__file__).parent / "quick.json").read_text("utf-8"))
    return {k: check_items(k, d[k], k, builtin=True) for k in ("quick", "snippets")}


BUILTIN = _builtin()


# ---- 合併 ----
def merged(kind: str, remote: dict | None = None) -> list[dict]:
    """內建＋遠端：同 id 由遠端取代（位置不變），新的加在後面，disabled 停用內建的。"""
    off = set((remote or {}).get("disabled") or [])
    items = [{**x, "source": "builtin", "key": x["id"]} for x in BUILTIN[kind] if f"{kind}:{x['id']}" not in off]
    for x in (remote or {}).get(kind) or []:
        new = {**x, "source": "remote", "key": x["id"]}
        if kind == "quick":
            new["send"] = False  # 遠端按鈕一律先放進輸入框，使用者看過才送（13.6）
        i = next((i for i, y in enumerate(items) if y["key"] == x["id"]), None)
        if i is None:
            items.append(new)
        else:
            items[i] = new
    return items


def _for_role(items: list[dict], role: str | None) -> list[dict]:
    return [x for x in items if not x["roles"] or role in x["roles"]]


def _from_packs(kind: str, active: list[dict]) -> list[dict]:
    """active 是 packs.active 的結果：只有啟用且檢查通過的補充包。"""
    return [{**x, "source": "pack", "pack": p["id"], "key": f"pack:{p['id']}:{x['id']}"}
            for p in active for x in p.get(kind) or []]


def conf_of(settings: dict) -> dict:
    """個人的按鈕調整 {hidden, order, custom}；檔案被改壞的部分忽略。"""
    c = settings.get("quick")
    c = c if isinstance(c, dict) else {}
    keys = lambda k: [x for x in c.get(k) or [] if isinstance(x, str)] if isinstance(c.get(k), list) else []  # noqa: E731
    custom = []
    for x in c.get("custom") if isinstance(c.get("custom"), list) else []:
        try:
            custom += check_items("quick", [x], "custom", need_desc=False)
        except ValueError:
            continue
    return {"hidden": keys("hidden"), "order": keys("order"), "custom": custom[:ITEMS_MAX]}


def buttons(settings: dict, active: list[dict], remote: dict | None = None) -> list[dict]:
    """目前角色的所有按鈕（含隱藏的，hidden=True），依個人排序。"""
    conf = conf_of(settings)
    items = _for_role([*merged("quick", remote), *_from_packs("quick", active),
                       *({**x, "source": "own", "key": f"my:{x['id']}"} for x in conf["custom"])], settings.get("role"))
    rank = {k: i for i, k in enumerate(conf["order"])}
    items.sort(key=lambda x: rank.get(x["key"], len(rank)))  # 沒排過的維持原順序，放後面
    return [{**x, "hidden": x["key"] in conf["hidden"]} for x in items]


def save_layout(settings: dict, hidden, order) -> dict:
    """存隱藏與排序。畫面只看得到目前角色的按鈕，其他角色的設定要保留。"""
    conf = conf_of(settings)
    clean = lambda v: list(dict.fromkeys(x for x in v if isinstance(x, str) and len(x) <= 200))[:1000] if isinstance(v, list) else []  # noqa: E731
    order, hidden = clean(order), clean(hidden)
    shown = set(order)
    return {**conf, "order": order + [k for k in conf["order"] if k not in shown],
            "hidden": hidden + [k for k in conf["hidden"] if k not in shown and k not in hidden]}


def save_custom(settings: dict, item: dict) -> dict:
    """新增或更新自訂按鈕（給目前的角色）；不合格拋 ValueError。"""
    conf = conf_of(settings)
    item = item if isinstance(item, dict) else {}
    old = next((x for x in conf["custom"] if x["id"] == item.get("id")), None)
    if not old and len(conf["custom"]) >= ITEMS_MAX:
        raise ValueError(f"自訂按鈕最多 {ITEMS_MAX} 個")
    try:
        new = check_items("quick", [{**item, "id": old["id"] if old else _new_id(),
                                     "roles": old["roles"] if old else [settings.get("role") or "pm"]}], "按鈕", need_desc=False)[0]
    except ValueError as e:
        raise ValueError(_friendly(e)) from None
    return {**conf, "custom": [new if x is old else x for x in conf["custom"]] + ([] if old else [new])}


def remove_custom(settings: dict, item_id: str) -> dict:
    conf = conf_of(settings)
    key = f"my:{item_id}"
    return {"custom": [x for x in conf["custom"] if x["id"] != item_id],
            "hidden": [k for k in conf["hidden"] if k != key], "order": [k for k in conf["order"] if k != key]}


def _new_id() -> str:
    return "u-" + uuid.uuid4().hex[:12]


def _friendly(e: ValueError) -> str:
    """表單的錯誤訊息：欄位代號換成畫面上的名稱。"""
    s = re.sub(r"^\S+?\[\d+\]\.", "", str(e))
    for k, v in (("label", "名稱"), ("title", "標題"), ("desc", "說明"), ("text", "內容")):
        s = re.sub(rf"^{k}\b", v, s)
    return s


# ---- 常用文字 ----
def _file() -> Path:
    return app_dir() / "snippets.json"


def own_snippets() -> list[dict]:
    d = load_json(_file(), {})
    out, seen = [], set()
    for x in d.get("snippets") if isinstance(d, dict) and isinstance(d.get("snippets"), list) else []:
        try:
            item = check_items("snippets", [x], "snippets")[0]
        except ValueError:
            continue
        if item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
    return out[:OWN_MAX]


def _save_own(items: list[dict]) -> None:
    save_json(_file(), {"format": 1, "snippets": items})


def snippets(settings: dict, active: list[dict], remote: dict | None = None) -> list[dict]:
    """目前角色的常用文字：自己寫的（釘選的先）→ 補充包 → 團隊與內建範本。"""
    own = [{**x, "source": "own", "key": f"my:{x['id']}"} for x in own_snippets()]
    own.sort(key=lambda x: not x["pinned"])
    return _for_role([*own, *_from_packs("snippets", active), *merged("snippets", remote)], settings.get("role"))


def save_snippet(item: dict) -> dict:
    with _lock:
        items = own_snippets()
        item = item if isinstance(item, dict) else {}
        old = next((x for x in items if x["id"] == item.get("id")), None)
        if not old and len(items) >= OWN_MAX:
            raise ValueError(f"常用文字最多 {OWN_MAX} 筆，請先刪除不用的")
        try:
            new = check_items("snippets", [{**(old or {}), **item, "id": old["id"] if old else _new_id()}], "常用文字")[0]
        except ValueError as e:
            raise ValueError(_friendly(e)) from None
        _save_own([new if x is old else x for x in items] if old else [new, *items])
        return new


def remove_snippet(item_id: str) -> bool:
    with _lock:
        items = own_snippets()
        rest = [x for x in items if x["id"] != item_id]
        if len(rest) != len(items):
            _save_own(rest)
        return len(rest) != len(items)


def export_snippets(ids, target: str | Path) -> dict:
    want = set(x for x in ids if isinstance(x, str)) if isinstance(ids, list) else set()
    items = [{k: v for k, v in x.items() if k != "pinned"} for x in own_snippets() if x["id"] in want]
    if not items:
        return {"error": "請先勾選要匯出的常用文字（只能匯出自己寫的）"}
    try:
        Path(target).write_text(json.dumps({"format": 1, "snippets": items}, ensure_ascii=False, indent=2) + "\n", "utf-8")
    except OSError as e:
        return {"error": f"無法寫入檔案：{e.strerror or e}"}
    return {"ok": True, "file": str(target), "count": len(items)}


def read_import(source: str | Path) -> list[dict]:
    """讀匯入檔並檢查；不合格拋 ValueError。"""
    try:
        with open(source, "rb") as f:
            raw = f.read(FILE_MAX + 1)
    except OSError as e:
        raise ValueError(f"讀不到檔案：{e.strerror or e}") from None
    if len(raw) > FILE_MAX:
        raise ValueError("檔案超過 4 MB")
    try:
        d = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ValueError("不是正確的 JSON 檔") from None
    if not isinstance(d, dict) or "snippets" not in d:
        raise ValueError("這不是常用文字的匯出檔")
    return check_items("snippets", d["snippets"], "snippets", OWN_MAX)


def import_snippets(incoming: list[dict], overwrite: bool | None = None) -> dict:
    """匯入。有同 id 而內容不同的，overwrite 沒有指定時回 conflicts，不寫入任何一筆。"""
    with _lock:
        items = own_snippets()
        mine = {x["id"]: x for x in items}
        same = lambda a, b: all(a[k] == b[k] for k in ("title", "text", "roles"))  # noqa: E731
        clash = [x for x in incoming if x["id"] in mine and not same(x, mine[x["id"]])]
        if clash and overwrite is None:
            return {"conflicts": [{"title": mine[x["id"]]["title"], "new": x["title"]} for x in clash]}
        new = [{**x, "pinned": False} for x in incoming if x["id"] not in mine]
        if len(items) + len(new) > OWN_MAX:
            return {"error": f"匯入後會超過 {OWN_MAX} 筆，請先刪除不用的"}
        if overwrite:
            repl = {x["id"]: x for x in clash}
            items = [{**repl[x["id"]], "pinned": x["pinned"]} if x["id"] in repl else x for x in items]
        _save_own(new + items)
        return {"ok": True, "added": len(new), "updated": len(clash) if overwrite else 0,
                "skipped": len(incoming) - len(new) - (len(clash) if overwrite else 0)}


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")
