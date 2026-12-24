"""建立測試帳號、token 與專案（可重複執行）。結果寫到 .local/accounts.json（不進 git）。

角色：guest／reporter／developer／maintainer 各一個帳號；每次執行都換新 token。
專案：adf-test/empty-<角色>（沒有標籤，測補建標籤）、adf-test/ready（標籤由 Maintainer 建好）。
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCAL = HERE / ".local"
os.environ["ADF_DESKTOP_CA_FILE"] = str(LOCAL / "ca.pem")
sys.path.insert(0, str(HERE.parent.parent))
from adf_desktop import gitlab, tickets  # noqa: E402

BASE = "https://localhost:8443"
LEVEL = {"guest": 10, "reporter": 20, "developer": 30, "maintainer": 40}
EXP = (date.today() + timedelta(days=60)).isoformat()


def root_token(acc: dict) -> str:
    tok = acc.get("root")
    if tok:
        try:
            gitlab.api(BASE, tok, "GET", "/user")
            return tok
        except gitlab.GitLabError:
            pass
    tok = "glpat-" + secrets.token_hex(16)
    ruby = ("t=User.find_by_username('root').personal_access_tokens.build(name:'seed',scopes:['api'],"
            f"expires_at:Date.parse('{EXP}'));t.set_token(STDIN.read.strip);t.save!")
    subprocess.run(["docker", "exec", "-i", "adf-gitlab", "gitlab-rails", "runner", ruby],
                   input=tok, text=True, check=True, timeout=300)
    return tok


def main() -> None:
    path = LOCAL / "accounts.json"
    acc = json.loads(path.read_text()) if path.exists() else {}
    root = acc["root"] = root_token(acc)

    def save():
        path.write_text(json.dumps(acc, indent=2))
        path.chmod(0o600)

    save()

    def call(method, p, body=None, params=None):
        return gitlab.api(BASE, root, method, p, params, body, timeout=60)[0]

    users = acc.setdefault("users", {})
    for r in LEVEL:
        name = f"t-{r}"
        found = call("GET", "/users", params={"username": name})
        if found:
            uid = found[0]["id"]
        else:
            pw = secrets.token_urlsafe(18)
            uid = call("POST", "/users", {"username": name, "name": f"測試 {r}", "email": f"{name}@example.test",
                                          "password": pw, "skip_confirmation": True})["id"]
            users[r] = {"password": pw}
        t = call("POST", f"/users/{uid}/personal_access_tokens", {"name": "adf", "scopes": ["api"], "expires_at": EXP})
        users.setdefault(r, {}).update({"id": uid, "username": name, "token": t["token"]})
        save()
    g = next((x for x in call("GET", "/groups", params={"search": "adf-test"}) if x["path"] == "adf-test"), None) \
        or call("POST", "/groups", {"name": "adf-test", "path": "adf-test", "visibility": "private"})
    have = {m["id"] for m in call("GET", f"/groups/{g['id']}/members")}
    for r, lv in LEVEL.items():
        if users[r]["id"] not in have:
            call("POST", f"/groups/{g['id']}/members", {"user_id": users[r]["id"], "access_level": lv})
    exist = {p["path"] for p in call("GET", f"/groups/{g['id']}/projects", params={"per_page": 100})}
    for n in [f"empty-{r}" for r in LEVEL] + ["ready"]:
        if n not in exist:
            call("POST", "/projects", {"name": n, "path": n, "namespace_id": g["id"], "visibility": "private",
                                       "initialize_with_readme": True})
    tickets.ensure_labels(BASE, users["maintainer"]["token"], "adf-test/ready", [x["name"] for x in tickets.all_labels()])
    save()
    print("完成：", ", ".join(u["username"] for u in users.values()), "｜GitLab", call("GET", "/version")["version"])


if __name__ == "__main__":
    main()
