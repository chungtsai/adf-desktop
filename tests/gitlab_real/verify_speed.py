"""A4：3 個專案各 100 張單，量看板、跨專案看板、收件匣、統計的時間與請求數（先執行 seed_many.py）。"""
import json
import time

from seed import BASE, LOCAL
from adf_desktop import gitlab, inbox, stats, tickets

TOK = json.loads((LOCAL / "accounts.json").read_text())["users"]["reporter"]["token"]
PIDS = [f"adf-test/many-{n}" for n in (1, 2, 3)]
real, calls = gitlab.api, []


def counted(*a, **k):
    calls.append(1)
    return real(*a, **k)


gitlab.api = counted
for name, fn in (("單次 GET /user", lambda: gitlab.api(BASE, TOK, "GET", "/user")),
                 ("看板（100 張）", lambda: tickets.board(BASE, TOK, PIDS[0])),
                 ("跨專案看板（3 專案 300 張）", lambda: tickets.cross_board(BASE, TOK, PIDS)),
                 ("收件匣（PM，3 專案）", lambda: inbox.collect(BASE, TOK, "pm", PIDS)),
                 ("統計（300 張，90 天）", lambda: stats.collect(BASE, TOK, PIDS))):
    calls.clear()
    t = time.time()
    r = fn()
    extra = f"｜total={r.get('total')} errors={r.get('errors')}" if isinstance(r, dict) else ""
    print(f"{name}：{time.time() - t:.1f} 秒，{len(calls)} 次請求{extra}", flush=True)
