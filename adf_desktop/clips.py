"""補充詞（設計 12.3）：從 AI 回覆擷取的片段，回應待確認事項或繼續工作時直接帶入。

個人工作區，存在 ~/.adf-desktop/clips/<專案路徑雜湊>.json，不進 git；只有被用在回應時，內容才隨回應寫入
專案共用的 responses.jsonl（並以 quotes 欄位註明出自 AI）。沒釘選的最多保留 MAX_UNPINNED 筆，超過刪最舊的。
"""
from __future__ import annotations

import hashlib
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import app_dir, load_json, save_json

MAX_UNPINNED = 200
MAX_TEXT = 8000
MAX_TITLE = 40
MAX_QUESTION = 120
SOURCES = {"selection": "選取文字", "message": "整則訊息", "adf_terms": "對應的 ADF 說法", "option": "建議選項"}
_CONTROL = re.compile(r"</?adf-desktop-[^>]*>", re.I)
_lock = threading.Lock()


def store_file(project: str) -> Path:
    key = hashlib.sha1(str(Path(project).resolve()).encode("utf-8")).hexdigest()[:16]
    return app_dir() / "clips" / f"{key}.json"


def _load(project: str) -> list[dict]:
    data = load_json(store_file(project), {})
    items = data.get("clips") if isinstance(data, dict) else None
    return [c for c in items or [] if isinstance(c, dict) and c.get("id") and c.get("text")]


def _save(project: str, items: list[dict]) -> None:
    save_json(store_file(project), {"project": str(Path(project).resolve()), "clips": items})


def _line(s, limit: int) -> str:
    return re.sub(r"\s+", " ", _CONTROL.sub("", str(s or ""))).strip()[:limit]


def detect_module(texts: list[str], modules: list[str]) -> str:
    """依序在每段文字中找專案的 Module ID（整個詞相符），回傳第一段裡最早出現的那一個。"""
    for text in texts:
        best = None
        for m in modules:
            hit = re.search(rf"(?<![\w-]){re.escape(m)}(?![\w-])", text or "")
            if hit and (best is None or hit.start() < best[0]):
                best = (hit.start(), m)
        if best:
            return best[1]
    return ""


def _trim(items: list[dict]) -> list[dict]:
    """items 為新到舊；沒釘選的超過上限時從最舊的開始刪。"""
    keep, n = [], 0
    for c in items:
        if not c.get("pinned"):
            n += 1
            if n > MAX_UNPINNED:
                continue
        keep.append(c)
    return keep


def list_clips(project: str) -> list[dict]:
    with _lock:
        return _load(project)


def add(project: str, clip: dict, modules: list[str]) -> dict:
    text = _CONTROL.sub("", str(clip.get("text") or "")).strip()
    if not text:
        raise ValueError("沒有內容可以存")
    question = _line(clip.get("question"), MAX_QUESTION)
    module = clip.get("module") if clip.get("module") in modules else detect_module([text, question], modules)
    rec = {
        "id": uuid.uuid4().hex[:12],
        "text": text[:MAX_TEXT],
        "title": _line(clip.get("title"), MAX_TITLE),
        "pinned": bool(clip.get("pinned")),
        "module": module,
        "agent": _line(clip.get("agent"), 40),
        "source": clip.get("source") if clip.get("source") in SOURCES else "selection",
        "question": question,
        "time": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    with _lock:
        items = _trim([rec] + _load(project))
        _save(project, items)
    return rec


def update(project: str, clip_id: str, changes: dict, modules: list[str]) -> dict:
    with _lock:
        items = _load(project)
        rec = next((c for c in items if c["id"] == clip_id), None)
        if not rec:
            raise ValueError("找不到這筆補充詞")
        if "title" in changes:
            rec["title"] = _line(changes["title"], MAX_TITLE)
        if "pinned" in changes:
            rec["pinned"] = bool(changes["pinned"])
        if "module" in changes:
            if changes["module"] and changes["module"] not in modules:
                raise ValueError(f"專案中沒有 Module：{changes['module']}")
            rec["module"] = changes["module"] or ""
        _save(project, _trim(items))
    return rec


def remove(project: str, clip_id: str) -> bool:
    with _lock:
        items = _load(project)
        rest = [c for c in items if c["id"] != clip_id]
        if len(rest) != len(items):
            _save(project, rest)
        return len(rest) != len(items)
