"""測試用的假 ACP agent：照劇本送出文字、權限請求與提問，並把收到的回應寫到 FAKE_ACP_LOG。"""
import json
import os
import sys

sys.stdin.reconfigure(encoding="utf-8")  # ACP 固定用 UTF-8；Windows 的預設是系統編碼
sys.stdout.reconfigure(encoding="utf-8")
LOG = os.environ.get("FAKE_ACP_LOG", "fake_acp.log")
log = []
next_id = 1000


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)


def ask_permission(sid, tool_call):
    global next_id
    next_id += 1
    send({"jsonrpc": "2.0", "id": next_id, "method": "session/request_permission", "params": {
        "sessionId": sid, "toolCall": tool_call,
        "options": [{"optionId": "a", "kind": "allow_once", "name": "Allow"},
                    {"optionId": "r", "kind": "reject_once", "name": "Reject"}]}})
    while True:
        msg = read()
        if msg.get("id") == next_id:
            return msg["result"]["outcome"].get("optionId")
        log.append({"unexpected": msg})


def update(sid, u):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": u}})


while True:
    msg = read()
    m, mid, p = msg.get("method"), msg.get("id"), msg.get("params", {})
    log.append({"method": m, "params": p})
    if m == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentInfo": {"name": "fake"}}})
    elif m == "session/new" and os.path.exists(os.environ.get("FAKE_ACP_AUTH", "/nonexistent")):
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": "Authentication required"}})
    elif m == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "s1", "modes": {
            "currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "plan"}]}}})
    elif m in ("session/set_mode", "session/set_model"):
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif m == "session/prompt":
        sid = p["sessionId"]
        update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "你好，"}})
        update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "這是測試。"}})
        results = {
            "push": ask_permission(sid, {"kind": "execute", "title": "git push --force", "rawInput": {"command": "git push --force origin main"}}),
            "ls": ask_permission(sid, {"kind": "execute", "title": "ls", "rawInput": {"command": "ls modules | head"}}),
            "edit": ask_permission(sid, {"kind": "edit", "title": "Edit notes.md", "locations": [{"path": "modules/a/notes.md"}]}),
        }
        log.append({"permissions": results})
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": "q1", "title": "ask_question", "kind": "other",
                     "rawInput": {"questions": [{"question": "Work Type？", "options": [
                         {"label": "NEW", "description": "全新"}, "CHANGE"]}]}})
        # 先寫記錄再回覆：測試收到結果後會立刻讀
        with open(LOG, "w", encoding="utf-8") as f:
            json.dump(log, f, ensure_ascii=False)
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
