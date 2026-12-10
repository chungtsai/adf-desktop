"""離線測試用的假 adf-framework repo 與假的 ADF 專案（設計 12.1 的版本與更新測試）。

  python tests/fake_framework.py <資料夾>   建立假 repo，印出 file:// 網址（給畫面自測的 ADF_FRAMEWORK_REPO）

假 repo 的每個 tag 有自己的 resources.json 與 scripts/update.sh／update.ps1；main 上的 update.sh 一律失敗並印出
FROM-MAIN，用來確認 App 下載的是目標 tag 的腳本。假的 update.sh 只在 --project 指定的資料夾內改 skills-lock.json
（成功時把 ref 改成目標版本），不會碰其他路徑、不連網。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_TERMINAL_PROMPT": "0"}

OK_SH = r"""#!/usr/bin/env bash
set -euo pipefail
PROJECT="."; VERSION=""; YES=""
while [ $# -gt 0 ]; do
  case "$1" in
    --project) PROJECT="$2"; shift 2 ;;
    --version) VERSION="$2"; shift 2 ;;
    --yes) YES=1; shift ;;
    *) echo "[ADF] 停止：未知參數：$1" >&2; exit 2 ;;
  esac
done
[ -n "$YES" ] || { echo "[ADF] 停止：沒有 --yes" >&2; exit 3; }
cd "$PROJECT"
[ -f .adf/migration.json ] || { echo "[ADF] 停止：不是已安裝 ADF 的專案" >&2; exit 4; }
echo "[ADF] FAKE-UPDATE @@TAG@@ args=${VERSION}"
echo "[ADF] 目前版本：$(sed -n 's/.*"ref": "\([^"]*\)".*/\1/p' skills-lock.json | head -1)；目標版本：${VERSION}"
echo "[ADF] 錯誤輸出測試" >&2
sed "s/\"ref\": \"[^\"]*\"/\"ref\": \"${VERSION}\"/" skills-lock.json > skills-lock.json.tmp
mv skills-lock.json.tmp skills-lock.json
echo "[ADF] 完成：ADF → ${VERSION}，已通過 VERIFY。"
"""

FAIL_SH = r"""#!/usr/bin/env bash
echo "[ADF] FAKE-UPDATE @@TAG@@"
echo "[ADF] 更新 ADF 到 @@TAG@@"
echo "[ADF] 還原更新前的 Skill 與 skills-lock.json" >&2
echo "[ADF] 已還原為 舊版，並通過 VERIFY。" >&2
echo "[ADF] 停止：npx skills add 失敗" >&2
exit 1
"""

MAIN_SH = "#!/usr/bin/env bash\necho FROM-MAIN\nexit 99\n"

# 假的 install.sh：FAKE_INSTALL=partial 時只建立 adf-* 後失敗；其餘建立完整安裝。只寫 --project 資料夾。
INSTALL_SH = r"""#!/usr/bin/env bash
set -euo pipefail
PROJECT="."; VERSION=""; YES=""; AGENT=""; COPY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --project) PROJECT="$2"; shift 2 ;;
    --version) VERSION="$2"; shift 2 ;;
    --agent) AGENT="$2"; shift 2 ;;
    --copy) COPY=1; shift ;;
    --yes) YES=1; shift ;;
    *) echo "[ADF] 停止：未知參數：$1" >&2; exit 2 ;;
  esac
done
[ -n "$YES" ] || { echo "[ADF] 停止：沒有 --yes" >&2; exit 3; }
cd "$PROJECT"
echo "[ADF] FAKE-INSTALL @@TAG@@ args=${VERSION} agent=${AGENT} copy=${COPY}"
mkdir -p .claude/skills/adf-ask
echo "x" > .claude/skills/adf-ask/SKILL.md
if [ "${FAKE_INSTALL:-}" = "partial" ]; then
  echo "[ADF] 停止：npx skills add 失敗" >&2
  exit 1
fi
mkdir -p .claude/skills/adf-project-install/scripts .adf
echo "console.log('{}')" > .claude/skills/adf-project-install/scripts/project.mjs
echo "{}" > .adf/migration.json
echo "[ADF] 完成：ADF ${VERSION} 已安裝並通過 VERIFY。"
"""

INSTALL_MAIN_SH = "#!/usr/bin/env bash\necho FROM-MAIN\nexit 99\n"

# tag → (相容的 tool_version, 腳本)。格式不符的 tag 用來測試過濾。
TAGS = {
    "v5.8.0": (["5.7.0", "5.8.0"], OK_SH),
    "v5.9.0-beta.4": (["5.8.0", "5.9.0"], OK_SH),
    "v5.9.0-beta.6": (["5.8.0", "5.9.0"], OK_SH),
    "v5.9.0-rc.1": (["5.8.0", "5.9.0"], OK_SH),
    "v5.9.0": (["5.8.0", "5.9.0"], OK_SH),
    "v5.10.0-beta.1": (["5.8.0", "5.9.0", "5.10.0"], FAIL_SH),
    "v6.0.0-beta.1": (["6.0.0"], OK_SH),
    "v5.9": (["5.8.0"], OK_SH),
    "latest": (["5.8.0"], OK_SH),
    "v5.9.0-alpha.1": (["5.8.0"], OK_SH),
    "v5.9.0-beta.0": (["5.8.0"], OK_SH),
}

NOTES = {"v5.9.0", "v5.8.0"}


def git(args: list[str], cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True, text=True).stdout


def make_repo(d: str | Path, tags: dict | None = None) -> str:
    repo = Path(d)
    repo.mkdir(parents=True, exist_ok=True)
    git(["init", "-q", "-b", "main"], repo)
    res = repo / "skills/adf-project-install/references/resources.json"
    res.parent.mkdir(parents=True)
    (repo / "scripts").mkdir()
    for tag, (compat, sh) in (tags or TAGS).items():
        version = tag[1:].split("-")[0] if tag.startswith("v") else "0.0.0"
        res.write_text(json.dumps({"version": version, "compatible_tool_versions": compat}), "utf-8")
        (repo / "scripts/update.sh").write_text(sh.replace("@@TAG@@", tag), "utf-8")
        (repo / "scripts/update.ps1").write_text(f"Write-Host '[ADF] FAKE-UPDATE {tag}'\n", "utf-8")
        (repo / "scripts/install.sh").write_text(INSTALL_SH.replace("@@TAG@@", tag), "utf-8")
        (repo / "scripts/install.ps1").write_text(f"Write-Host '[ADF] FAKE-INSTALL {tag}'\n", "utf-8")
        if tag in NOTES:  # 只有部分版本有版本說明（docs/releases/<主.次>.md）
            notes = repo / "docs/releases" / f"{version.rsplit('.', 1)[0]}.md"
            notes.parent.mkdir(parents=True, exist_ok=True)
            notes.write_text(f"# {tag}\n", "utf-8")
        git(["add", "-A"], repo)
        git(["commit", "-q", "-m", tag], repo)
        git(["tag", tag], repo)
    (repo / "scripts/update.sh").write_text(MAIN_SH, "utf-8")
    (repo / "scripts/install.sh").write_text(INSTALL_MAIN_SH, "utf-8")
    git(["commit", "-q", "-am", "main"], repo)
    return repo.resolve().as_uri()


VERIFY_JS = """import fs from 'node:fs'; import path from 'node:path';
if (process.argv[2] !== 'VERIFY') { console.error('fake project.mjs: only VERIFY'); process.exit(2); }
const root = process.argv[3];
if (fs.existsSync(path.join(root, 'verify-fail.txt'))) {
  console.error('Installation provenance: Installed skill differs from npx lock: adf-ask'); process.exit(1);
}
console.log(JSON.stringify({status: 'verified'}));
"""


def make_project(d: str | Path, ref: str = "v5.9.0-beta.4", tool_version: str = "5.8.0", git_init: bool = True) -> str:
    """最小的「已安裝 ADF」專案：project.mjs 只實作 VERIFY（有 verify-fail.txt 時失敗）。"""
    p = Path(d)
    inst = p / ".claude/skills/adf-project-install"
    (inst / "scripts").mkdir(parents=True)
    (inst / "references").mkdir()
    (inst / "scripts/project.mjs").write_text(VERIFY_JS, "utf-8")
    (inst / "references/release.json").write_text(json.dumps({"version": ref[1:].split("-")[0]}), "utf-8")
    (p / ".adf").mkdir()
    (p / ".adf/migration.json").write_text("{}", "utf-8")
    (p / ".adf/project.yaml").write_text(json.dumps({"tool_version": tool_version}, indent=2), "utf-8")
    (p / "modules").mkdir()
    (p / "skills-lock.json").write_text(json.dumps({"skills": {
        "adf-ask": {"ref": ref}, "adf-project-install": {"ref": ref}}}, indent=2), "utf-8")
    if git_init:
        git(["init", "-q", "-b", "main"], p)
        git(["add", "-A"], p)
        git(["commit", "-q", "-m", "init"], p)
    return str(p.resolve())


if __name__ == "__main__":
    print(make_repo(sys.argv[1]))
