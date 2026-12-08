"""PoC：以 Agent Client Protocol（ACP，JSON-RPC over stdio）驅動任一支援 ACP 的 agent。

驗證 agent 可切換：同一個客戶端可接 `agy acp`、Gemini CLI、Claude／Codex 的 ACP adapter。

用法：
  .venv/Scripts/python poc/acp_probe.py <project-dir> ask|perm|question [--model <id>] [--cmd "agy acp"]
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
import threading
import time
from queue import Queue

PROMPTS = {
    "ask": "請用 adf-ask skill 判斷 modules/order 目前卡在哪裡、下一步是什麼，用繁體中文三行以內回答。",
    "perm": "請在 modules/order/notes.md 寫入一行「PoC 測試」。",
    "perm_edit": "請用你的檔案編輯／寫檔工具（不要用 shell 指令）建立 modules/order/notes.md，內容一行「PoC 測試」。",
    "question": "我要新增功能但還沒決定 Work Type。請向我提問讓我在 NEW 與 CHANGE 之間選擇，收到答案後只回覆我選了什麼。",
}


class AcpClient:
    def __init__(self, cmd: list[str], cwd: str):
        self.proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        self.next_id = 0
        self.waiting: dict[int, Queue] = {}
        self.log: list[str] = []
        self.text = ""
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()

    def _send(self, obj: dict) -> None:
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 600) -> dict:
        self.next_id += 1
        q: Queue = Queue()
        self.waiting[self.next_id] = q
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        msg = q.get(timeout=timeout)
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg.get("result", {})

    def _stderr(self) -> None:
        for line in self.proc.stderr:
            if line.strip():
                self.log.append("[stderr] " + line.rstrip()[:200])

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "id" in msg and "method" not in msg:
                q = self.waiting.pop(msg["id"], None)
                if q:
                    q.put(msg)
            elif msg.get("method") == "session/update":
                self._on_update(msg["params"]["update"])
            elif "id" in msg:  # agent → client 的請求
                self._on_request(msg)

    def _on_update(self, u: dict) -> None:
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            c = u.get("content", {})
            if c.get("type") == "text":
                self.text += c["text"]
                print(c["text"], end="", flush=True)
        elif kind in ("tool_call", "tool_call_update"):
            title = u.get("title") or ""
            if "ask_question" in title or "--raw" in sys.argv:
                print("\n[raw]", json.dumps(u, ensure_ascii=False)[:1500], flush=True)
            print(f"\n[{kind}] {u.get('kind', '')} {title} {u.get('status', '')}".rstrip(), flush=True)
        elif kind not in ("agent_thought_chunk", "available_commands_update"):
            print(f"\n[update] {kind}", flush=True)

    def _on_request(self, msg: dict) -> None:
        method, params = msg["method"], msg.get("params", {})
        if method == "session/request_permission":
            tc = params.get("toolCall", {})
            options = params.get("options", [])
            # 模擬 GUI：寫檔類一律拒絕，其餘允許一次
            is_write = tc.get("kind") in ("edit", "delete", "move") or "notes.md" in json.dumps(tc, ensure_ascii=False)
            want = "reject_once" if is_write else "allow_once"
            pick = next((o for o in options if o.get("kind") == want), options[0] if options else None)
            print(f"\n[permission] kind={tc.get('kind')} title={tc.get('title')} options="
                  f"{[o.get('kind') for o in options]} → {pick and pick.get('kind')}", flush=True)
            self.log.append(f"permission {tc.get('kind')} {tc.get('title')} → {pick and pick.get('kind')}")
            result = {"outcome": {"outcome": "selected", "optionId": pick["optionId"]}} if pick else \
                {"outcome": {"outcome": "cancelled"}}
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        else:
            print(f"\n[request] {method} {json.dumps(params, ensure_ascii=False)[:300]}", flush=True)
            self.log.append(f"request {method}")
            self._send({"jsonrpc": "2.0", "id": msg["id"],
                        "error": {"code": -32601, "message": f"client does not support {method}"}})


def main() -> None:
    args = sys.argv[1:]
    project, case = args[0], args[1]
    model = args[args.index("--model") + 1] if "--model" in args else None
    cmd = shlex.split(args[args.index("--cmd") + 1]) if "--cmd" in args else ["agy", "acp"]
    c = AcpClient(cmd, project)
    start = time.time()
    init = c.request("initialize", {"protocolVersion": 1,
                                    "clientCapabilities": {"fs": {"readTextFile": "--fs" in args, "writeTextFile": "--fs" in args},
                                                           "terminal": False}}, timeout=60)
    print("[initialize]", json.dumps({k: init.get(k) for k in ("protocolVersion", "agentInfo", "agentCapabilities")},
                                     ensure_ascii=False)[:400])
    sess = c.request("session/new", {"cwd": project, "mcpServers": []}, timeout=120)
    sid = sess["sessionId"]
    models = sess.get("models") or {}
    avail = [m.get("modelId") for m in models.get("availableModels", [])]
    print(f"[session] {sid} current_model={models.get('currentModelId')} models={len(avail)} modes="
          f"{[m.get('id') for m in (sess.get('modes') or {}).get('availableModes', [])]}")
    if "--mode" in args:
        mode = args[args.index("--mode") + 1]
        c.request("session/set_mode", {"sessionId": sid, "modeId": mode}, timeout=60)
        print(f"[set_mode] {mode}")
    if model:
        c.request("session/set_model", {"sessionId": sid, "modelId": model}, timeout=60)
        print(f"[set_model] {model}")
    res = c.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": PROMPTS[case]}]})
    print(f"\n[result] stopReason={res.get('stopReason')} elapsed={time.time() - start:.1f}s")
    print("[log]")
    for line in c.log[-15:]:
        print("  ", line)
    c.proc.terminate()


if __name__ == "__main__":
    main()
