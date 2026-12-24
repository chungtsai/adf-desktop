"""待確認事項的回應紀錄（多方參與）。

存在專案內 .adf-desktop/responses.jsonl（每行一筆、只新增不改寫），提交到 git 後團隊其他人看得到誰在何時
對哪個事項做了什麼回應。這是討論紀錄，不是 ADF 的核准：Review／Stage 的 APPROVED 仍要在 ADF 流程中由
Human 核准者處理。

選填欄位 quotes（設計 12.3）：補充說明中含有從 AI 回覆擷取的補充詞時，記錄 [{"source": "ai", "agent", "time"}]，
讓團隊看得出這段文字是 AI 產生、經回應者採用。舊紀錄沒有此欄，讀取時照常處理。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DECISIONS = {
    "confirmed": "已確認，可以照建議進行",
    "need_dev": "需要工程師處理",
    "need_discuss": "需要再討論",
    "defer": "暫緩，之後再處理",
}
FILE = ".adf-desktop/responses.jsonl"


def load(project: str) -> list[dict]:
    path = Path(project) / FILE
    if not path.exists():
        return []
    out = []
    for line in path.read_text("utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def latest_by_issue(project: str) -> dict[str, list[dict]]:
    by: dict[str, list[dict]] = {}
    for r in load(project):
        by.setdefault(r.get("issue"), []).append(r)
    return by


def clean_quotes(quotes) -> list[dict]:
    out = []
    for q in quotes or []:
        if isinstance(q, dict) and q.get("source", "ai") == "ai":
            out.append({"source": "ai", "agent": str(q.get("agent") or "")[:40], "time": str(q.get("time") or "")[:40]})
    return out[:20]


def add(project: str, issue: dict, decision: str, note: str, author: str, role: str, quotes=None) -> dict:
    if decision not in DECISIONS:
        raise ValueError(f"未知的回應：{decision}")
    if not author.strip():
        raise ValueError("請先在左下角「設定」填寫你的名字，讓團隊知道是誰回應")
    rec = {
        "time": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "issue": issue["key"], "module": issue.get("module"), "code": issue.get("code"),
        "title": issue.get("title"), "decision": decision, "note": note.strip(),
        "author": author.strip(), "role": role,
    }
    if clean_quotes(quotes) and rec["note"]:
        rec["quotes"] = clean_quotes(quotes)
    path = Path(project) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def save_discussion(project: str, markdown: str, author: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = Path(project) / ".adf-desktop/discussions" / f"{stamp}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"<!-- 由 ADF Desktop 匯出，作者：{author or '未設定'} -->\n\n{markdown}", "utf-8")
    return str(path)
