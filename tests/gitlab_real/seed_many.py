"""A4：建立 adf-test/many-1..3，各 100 張議題單（可重複執行，只補不足的）。"""
import json
from concurrent.futures import ThreadPoolExecutor
from seed import BASE, LOCAL
from adf_desktop import gitlab, tickets

A = json.loads((LOCAL / "accounts.json").read_text())
R, M = A["root"], A["users"]["maintainer"]["token"]
gid = next(x["id"] for x in gitlab.api(BASE, R, "GET", "/groups", {"search": "adf-test"})[0] if x["path"] == "adf-test")
jobs = []
for n in (1, 2, 3):
    pid = f"adf-test/many-{n}"
    try:
        gitlab.api(BASE, R, "GET", f"/projects/{tickets._pid(pid)}")
    except gitlab.GitLabError:
        gitlab.api(BASE, R, "POST", "/projects", body={"name": f"many-{n}", "path": f"many-{n}", "namespace_id": gid,
                                                       "visibility": "private", "initialize_with_readme": True}, timeout=60)
    tickets.ensure_labels(BASE, M, pid, [x["name"] for x in tickets.all_labels()])
    have = len(tickets._paged(BASE, M, f"/projects/{tickets._pid(pid)}/issues", {"per_page": 100, "labels": "adf::ticket"}))
    jobs += [(pid, i) for i in range(have, 100)]


def one(j):
    pid, i = j
    st = ("new", "confirmed", "in-progress", "waiting", "done")[i % 5]
    gitlab.api(BASE, M, "POST", f"/projects/{tickets._pid(pid)}/issues", body={
        "title": f"單 {i}", "description": "x", "labels": f"adf::ticket,adf-type::bug,adf-from::pm,adf-status::{st}"}, timeout=60)


with ThreadPoolExecutor(4) as ex:
    list(ex.map(one, jobs))
print("建立", len(jobs))
