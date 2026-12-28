"""A1：以 guest／reporter／developer／maintainer 實際操作議題單，列出各角色的結果。直接呼叫 App 的函式。"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from seed import BASE, LEVEL, LOCAL
from adf_desktop import gitlab, inbox, tickets

ACC = json.loads((LOCAL / "accounts.json").read_text())["users"]
READY = "adf-test/ready"


def run(role: str) -> dict:
    tok, uid = ACC[role]["token"], ACC[role]["id"]
    owner = ACC["maintainer"]["token"]
    out: dict[str, str] = {}

    def step(name, fn):
        try:
            r = fn()
            out[name] = "OK" if r is None or r is True else ("OK" if not isinstance(r, str) else r)
            return r
        except gitlab.GitLabError as e:
            out[name] = f"✗ {e.kind}: {e.message[:60]}"
        except Exception as e:  # noqa: BLE001
            out[name] = f"!! {type(e).__name__}: {e}"

    def new(token, title, files=(), form=None, pid=READY):
        return tickets.create(BASE, token, pid, "bug", title, "說明", list(files), "pm", "test", form)["iid"]

    def upd(iid, token=owner):
        return gitlab.api(BASE, token, "GET", f"/projects/{tickets._pid(READY)}/issues/{iid}")[0]["updated_at"]

    def act(iid, action, **k):
        r = tickets.act(BASE, tok, READY, iid, action, upd(iid), k.pop("comment", "測試留言"), **k)
        return r.get("note_error") or True

    def labels_created():
        rs = {x["result"] for x in tickets.ensure_labels(BASE, tok, f"adf-test/empty-{role}",
                                                         [x["name"] for x in tickets.all_labels()])}
        return True if "forbidden" not in rs else "✗ forbidden"

    step("建立標籤（空專案）", labels_created)
    step("建立看板（空專案）", lambda: tickets.create_board(BASE, tok, f"adf-test/empty-{role}") and True)
    step("提出議題單", lambda: new(tok, f"{role} 提出"))
    step("提出含附件", lambda: new(tok, f"{role} 附件", [("a.txt", b"hello")]))
    step("讀看板", lambda: tickets.board(BASE, tok, READY) and True)
    step("讀 members/all", lambda: bool(tickets.members(BASE, tok, READY, "")) or "✗ 空清單")

    iid = new(owner, f"別人的單 {role}")          # 以下都是操作「別人建立」的單
    step("讀 label event", lambda: tickets.label_events(BASE, tok, READY, iid) is not None or "✗ 讀不到")
    step("編輯別人的內容", lambda: tickets.edit(BASE, tok, READY, iid, "改標題", "feature", "改說明", upd(iid), "test") and True)
    step("加新 Module 標籤", lambda: tickets.set_modules(BASE, tok, READY, iid, [f"mod-{role}-{int(time.time())}"], upd(iid)) and True)
    step("退回補充", lambda: act(iid, "need_info"))
    step("重新送出", lambda: act(iid, "resubmit"))
    step("確認並指派", lambda: act(iid, "confirm", assignee_id=uid if role != "guest" else ACC["developer"]["id"]))
    step("取消指派", lambda: tickets.assign(BASE, tok, READY, iid, None) and True)
    step("開始處理", lambda: act(iid, "start"))
    step("完成", lambda: act(iid, "finish"))
    step("驗收結案（關閉）", lambda: act(iid, "accept"))
    step("重新開啟", lambda: act(iid, "reopen"))
    step("留言", lambda: tickets.comment(BASE, tok, READY, iid, "留言") and True)

    # 寫入後以 Maintainer 讀回，確認真的生效（GitLab 對無權限的欄位可能回 200 但忽略）
    issue = gitlab.api(BASE, owner, "GET", f"/projects/{tickets._pid(READY)}/issues/{iid}")[0]
    st = [x for x in issue["labels"] if x.startswith("adf-status::")]
    out["讀回：標題／狀態／開啟"] = ("OK" if issue["title"] == "改標題" and st == ["adf-status::new"] and issue["state"] == "opened"
                            else f"✗ {issue['title']}｜{st}｜{issue['state']}")

    def conf():
        c = gitlab.api(BASE, owner, "POST", f"/projects/{tickets._pid(READY)}/issues",
                       body={"title": "機密單", "labels": "adf::ticket,adf-status::new", "confidential": True})[0]["iid"]
        return bool(tickets.detail(BASE, tok, READY, c))
    step("看別人的機密單", conf)

    def config():
        c = tickets.read_config(BASE, tok, f"adf-test/empty-{role}")
        r = tickets.save_config(BASE, tok, f"adf-test/empty-{role}", {"ticket_prefix": "REQ", "due_days": tickets.DEFAULT_DUE_DAYS},
                                c["iid"], c["updated_at"])
        return "OK（未鎖定討論）" if r.get("locked") is False else True
    step("自己建立／修改設定單", config)

    def config_other():
        c = tickets.read_config(BASE, owner, READY)
        if c["iid"] is None:
            raise RuntimeError("缺少 Maintainer 的設定單")
        c = tickets.read_config(BASE, tok, READY)
        if c["iid"] is None:
            return "✗ 看不到設定單（機密）"
        tickets.save_config(BASE, tok, READY, {"ticket_prefix": "REQ", "due_days": tickets.DEFAULT_DUE_DAYS}, c["iid"], c["updated_at"])
        return True
    out["_config_other"] = config_other  # 共用同一張設定單，等平行部分結束後逐一執行

    def box():
        r = inbox.collect(BASE, tok, "pm", [READY])
        return True if not r.get("errors") else f"✗ {r['errors']}"
    step("收件匣（PM）", box)
    return out


def main() -> int:
    owner = ACC["maintainer"]["token"]
    c = tickets.read_config(BASE, owner, READY)
    if c["iid"] is None:
        tickets.save_config(BASE, owner, READY, {"ticket_prefix": "REQ", "due_days": tickets.DEFAULT_DUE_DAYS}, None, "")
    with ThreadPoolExecutor(4) as ex:
        res = dict(zip(LEVEL, ex.map(run, LEVEL)))
    for o in res.values():
        fn = o.pop("_config_other")
        try:
            r = fn()
            o["改別人的設定單"] = "OK" if r is True else r
        except gitlab.GitLabError as e:
            o["改別人的設定單"] = f"✗ {e.kind}: {e.message[:60]}"
    print("| 操作 | " + " | ".join(LEVEL) + " |\n|---|" + "---|" * len(LEVEL))
    for k in res["maintainer"]:
        print(f"| {k} | " + " | ".join(res[r].get(k, "—") for r in LEVEL) + " |")
    return 1 if any(v != "OK" for v in res["maintainer"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
