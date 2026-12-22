"""A3（取得專案、拉取、推送、hooks、取消 clone）與 A2（13.21 自動回填）：以 App 的 Api 對本機 GitLab 實際操作。

用法：python verify_flow.py <ADF 範例專案>
只讀範例專案已提交的內容（git archive），所有寫入都在暫存資料夾與本機 GitLab。token 只放記憶體，不寫系統鑰匙圈。
各角色用自己的專案、自己的行程，同時執行。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from seed import BASE, LEVEL, LOCAL

ACC = json.loads((LOCAL / "accounts.json").read_text())
G = {**os.environ, "GIT_SSL_CAINFO": str(LOCAL / "ca.pem"), "GIT_TERMINAL_PROMPT": "0",
     "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
     "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}
MODS = ["admin-auth", "survey-public", "survey-response-admin"]


def git(*a, cwd, env=None):
    return subprocess.run(["git", *a], cwd=cwd, env=env or G, text=True, capture_output=True, check=True).stdout


def owner_env():
    from adf_desktop import gitlab
    return {**G, "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": f"http.{BASE}/.extraHeader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic " + gitlab._basic(ACC["users"]["maintainer"]["token"]),
            "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": ""}


def prepare(role, tmp, sample, kind="flow", internal=False):
    """建立專案、3 張已確認的單，並由 Maintainer 推送範例內容（manifest 標題加上 #單號）。
    internal：放在 Maintainer 個人空間且登入者可讀，非成員讀得到、改不了（測 403）。"""
    from adf_desktop import gitlab, tickets
    root, owner = ACC["root"], ACC["users"]["maintainer"]["token"]
    name = f"{kind}-{role}-{int(time.time())}"
    gid = next(x["id"] for x in gitlab.api(BASE, root, "GET", "/groups", {"search": "adf-test"})[0] if x["path"] == "adf-test")
    where = {"visibility": "internal"} if internal else {"visibility": "private", "namespace_id": gid}
    p = gitlab.api(BASE, owner if internal else root, "POST", "/projects", body={"name": name, "path": name, **where}, timeout=60)[0]
    pid, url = p["path_with_namespace"], p["http_url_to_repo"]
    for t in {owner, ACC["users"][role]["token"]}:  # 成員權限由 GitLab 背景工作更新，剛建立時可能還讀不到
        end = time.time() + 60
        while True:
            try:
                gitlab.api(BASE, t, "GET", f"/projects/{p['id']}")
                break
            except gitlab.GitLabError as e:
                if e.kind != "not_found" or time.time() > end:
                    raise
                time.sleep(0.5)
    iids = [tickets.create(BASE, owner, pid, "feature", f"需求 {m}", "內容", [], "pm", "test")["iid"] for m in MODS]
    tickets.ensure_labels(BASE, owner, pid, [x["name"] for x in tickets.all_labels()])
    for i in iids:
        u = gitlab.api(BASE, owner, "GET", f"/projects/{tickets._pid(pid)}/issues/{i}")[0]["updated_at"]
        tickets.act(BASE, owner, pid, i, "confirm", u, "")

    # Maintainer 準備 repo：範例的已提交內容，manifest 的標題加上 #單號
    src = tmp / "src"
    src.mkdir()
    ar = subprocess.run(["git", "-C", sample, "archive", "HEAD"], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(src)], input=ar, check=True)
    for m, i in zip(MODS, iids):
        f = src / "modules" / m / "manifest.yaml"
        s = f.read_text("utf-8")
        f.write_text(re.sub(r"^  title: (.*)$", lambda x: f'  title: "#{i} {x.group(1)}"', s, count=1, flags=re.M), "utf-8")
    git("init", "-q", "-b", "main", cwd=src)
    git("add", "-A", "-f", cwd=src)
    git("commit", "-qm", "init", cwd=src)
    git("remote", "add", "origin", url, cwd=src)
    git("push", "-q", "-u", "origin", "main", cwd=src, env=owner_env())
    return pid, url, iids, src, owner


def role_main(role: str, sample: str) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"adf-real-{role}-"))
    os.environ["ADF_DESKTOP_HOME"] = str(tmp / "home")
    for k, v in G.items():
        if k.startswith(("GIT_AUTHOR", "GIT_COMMITTER")):
            os.environ[k] = v
    import keyring
    from keyring.backend import KeyringBackend

    class Mem(KeyringBackend):
        priority = 1
        d: dict = {}
        def get_password(self, s, u): return self.d.get((s, u))
        def set_password(self, s, u, p): self.d[(s, u)] = p
        def delete_password(self, s, u): self.d.pop((s, u), None)
    keyring.set_keyring(Mem())
    from adf_desktop import gitlab, gitops, tickets
    from adf_desktop.app import Api
    from adf_desktop.config import Store

    out: dict[str, str] = {}

    def rec(name, cond, detail=""):
        out[name] = "OK" if cond else f"✗ {str(detail)[:110]}"

    pid, url, iids, src, owner = prepare(role, tmp, sample)
    name = pid.rsplit('/', 1)[1]
    api = Api(Store())
    api._store.update_settings({"gitlab_url": BASE, "role": "dev", "name": role})
    c = api.gitlab_connect(ACC["users"][role]["token"])
    rec("連線與 token 檢查", c.get("ok"), c)
    ls = api.gitlab_projects(name)
    rec("列出專案", any(x["path"] == name for x in ls.get("items", [])), ls)

    def clone(sub):
        j = api.gitlab_clone(url, str(tmp / sub))
        if "job" not in j:
            return j
        for _ in range(300):
            r = api.gitlab_clone_poll(j["job"])
            if r.get("done"):
                return r
            time.sleep(0.2)
        return {"error": "逾時"}
    r = clone("w")
    rec("取得專案（clone）", r.get("ok"), r)
    j = api.gitlab_clone(url, str(tmp / "cancel"))
    if "job" in j:
        for _ in range(500):  # 等 git 真的啟動再取消，才會走到 killpg
            if j["job"] in gitops._clone_procs:
                break
            time.sleep(0.002)
        started = j["job"] in gitops._clone_procs
        proc = gitops._clone_procs.get(j["job"])
        api.gitlab_clone_cancel(j["job"])
        for _ in range(100):
            d = api.gitlab_clone_poll(j["job"])
            if d.get("done"):
                break
            time.sleep(0.1)
        rec("取消 clone 並清除", started and d.get("done") and not d.get("ok") and proc.poll() == -9
            and not (tmp / "cancel" / name).exists(), {"started": started, "rc": proc and proc.poll(), **d})
    if not r.get("ok"):
        return out
    w = r["project"]["path"]
    cfg = (Path(w) / ".git" / "config").read_text()
    rec("token 沒有寫進 .git/config", ACC["users"][role]["token"] not in cfg and "Authorization" not in cfg)

    (src / "new.txt").write_text("x")
    git("add", "new.txt", cwd=src); git("commit", "-qm", "second", cwd=src)
    git("push", "-q", cwd=src, env=owner_env())
    # 專案內的 hooks 不可以在帶 token 的 git 執行
    for h in ("pre-push", "post-merge", "reference-transaction"):
        f = Path(w) / ".git" / "hooks" / h
        f.write_text(f"#!/bin/sh\necho x >> '{tmp}/hook-{h}'\n"); f.chmod(0o755)
    pl = api.git_pull(w)
    rec("拉取", pl.get("ok") and (Path(w) / "new.txt").exists(), pl)

    def commit(n):
        env = {**G, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/dev/null"}
        (Path(w) / n).write_text(n)
        git("add", n, cwd=w, env=env); git("commit", "-qm", f"add {n}\n\nRefs #{iids[0]}", cwd=w, env=env)
    commit("a.txt")
    ps = api.git_push(w)
    want = {"guest": "forbidden", "reporter": "forbidden", "developer": "protected", "maintainer": "ok"}[role]
    got = "ok" if ps.get("ok") else ps.get("reason")
    out["推送到受保護的 main"] = f"{'OK' if got == want else '注意'}：{got}｜{(ps.get('error') or '')[:90]}"
    rec("推送被拒後 token 沒有被誤判失效", BASE not in gitlab._invalid, ps)
    gitlab._invalid.discard(BASE)
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "switch", "-qc", "feat"], cwd=w, check=True, capture_output=True)
    commit("b.txt")
    ps = api.git_push(w)
    denied = role == "reporter" and ps.get("reason") == "forbidden"
    out["推送新分支"] = "OK（拒絕並說明沒有權限）" if denied else "OK" if ps.get("ok") and ps.get("refs") == [iids[0]] else f"{ps.get('reason')}｜{(ps.get('error') or '')[:90]}"
    gitlab._invalid.discard(BASE)
    rec("專案 hooks 沒有執行", not list(tmp.glob("hook-*")), [x.name for x in tmp.glob("hook-*")])

    # ── A2：自動回填（回到與遠端一致的 main）
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "switch", "-q", "main"], cwd=w, check=True, capture_output=True)
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "reset", "-q", "--hard", "origin/main"], cwd=w, check=True)
    ck = api.ticket_sync_check(w, True)
    items = ck.get("items") or []
    rec("回填預覽列出 3 張單", ck.get("state") == "preview" and [x["iid"] for x in items] == iids, {k: ck.get(k) for k in ("state", "reason", "error", "errors")} | {"n": len(items)})
    if not items:
        return out
    one, two = items[0], items[1]
    ids = [e["id"] for e in one["events"]] + ([one["status"]["id"]] if one["status"] else [])
    ap = api.ticket_sync_apply(w, [{"iid": one["iid"], "ids": ids, "seen_updated_at": one["updated_at"]}])
    res = (ap.get("results") or [{}])[0]
    det = tickets.detail(BASE, owner, pid, one["iid"])
    if res.get("ok"):
        rec("回填寫入（留言、狀態、Work Item）", det.get("last_sync") and "work_items" in gitlab.api(
            BASE, owner, "GET", f"/projects/{tickets._pid(pid)}/issues/{one['iid']}")[0]["description"]
            and (not one["status"] or det.get("status") != "confirmed"), res)
        ag = api.ticket_sync_check(w, True)
        rec("回填後不重複提示", one["iid"] not in [x["iid"] for x in ag.get("items", [])], ag)
        tickets.comment(BASE, owner, pid, two["iid"], "別人的留言")
        gitlab.api(BASE, owner, "PUT", f"/projects/{tickets._pid(pid)}/issues/{two['iid']}", body={"title": "被別人改過"})
        cf = api.ticket_sync_apply(w, [{"iid": two["iid"], "ids": [e["id"] for e in two["events"]], "seen_updated_at": two["updated_at"]}])
        rec("別人改過時不寫（conflict）", (cf.get("results") or [{}])[0].get("conflict"), cf)
        api.ticket_sync_skip(w, [e["id"] for e in two["events"]] + ([two["status"]["id"]] if two["status"] else []))
        sk = api.ticket_sync_check(w, True)
        rec("略過後不再提示", two["iid"] not in [x["iid"] for x in sk.get("items", [])], sk)
        api._store.update_settings({"ticket_sync": "auto"})
        au = api.ticket_sync_check(w, True)
        rec("自動模式直接寫入", au.get("state") == "applied" and [x["iid"] for x in au["items"]] == [iids[2]] and not au["errors"], au)
        rec("自動模式第二次沒有事做", api.ticket_sync_check(w, True).get("state") == "none")
    else:
        out["回填寫入（留言、狀態、Work Item）"] = f"✗ {res.get('error') or ap.get('error')}"
        left = det["notes"] if isinstance(det.get("notes"), list) else []
        rec("被拒時單上沒有殘留回填", not det.get("last_sync"), len(left))
    return out


def main() -> int:
    sample = str(Path(sys.argv[1]).resolve())
    if len(sys.argv) > 2:
        print(json.dumps(role_main(sys.argv[2], sample), ensure_ascii=False))
        return 0
    ps = {r: subprocess.Popen([sys.executable, __file__, sample, r], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for r in LEVEL}
    res = {}
    for r, p in ps.items():
        o, e = p.communicate(timeout=600)
        try:
            res[r] = json.loads(o.strip().splitlines()[-1])
        except (IndexError, ValueError):
            res[r] = {"腳本錯誤": e.strip()[-600:]}
    keys = list(dict.fromkeys(k for r in reversed(LEVEL) for k in res[r]))
    print("| 操作 | " + " | ".join(LEVEL) + " |\n|---|" + "---|" * len(LEVEL))
    for k in keys:
        print(f"| {k} | " + " | ".join(res[r].get(k, "—") for r in LEVEL) + " |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
