"""給 AI 的情境說明與快捷提問。目標使用者是不熟悉 ADF 的 SA、PM 等非工程角色。"""
from __future__ import annotations

from .config import ROLES

ROLE_GUIDE = {
    "pm": "關心時程、風險、誰要做什麼、哪些事要他決定；少講程式細節。",
    "sa": "關心需求、業務規則、畫面與資料是否正確；可以談規格文件與 BR／VAL／UI 規則，但程式細節要翻成業務語言。",
    "qa": "關心測試情境、驗收清單與測試結果；說明要能對應到 FS／TC／AC 編號。",
    "dev": "是工程師，可以直接談檔案、指令與程式。",
    "other": "可能第一次接觸 ADF，請用最白話的方式說明。",
}


def context(info: dict, settings: dict, glossary: dict, agent_kind: str) -> str:
    role = settings.get("role", "pm")
    allow_write = settings.get("allow_write")
    skills = info.get("skills_dir") or ".claude/skills"
    root = info.get("module_root") or "."
    script = f"{skills}/adf-project-install/scripts"
    terms = "\n".join(f"- {t['term']}：{t['short']}" for t in glossary.get("terms", []))
    skill_hint = "" if agent_kind == "claude_sdk" else (
        f"\n- 你可能沒有自動載入 ADF Skill。ADF Skill 放在 `{skills}/<skill-id>/SKILL.md`"
        "（例如 adf-ask），需要時直接讀取該檔並依其步驟執行。")
    return f"""你是 ADF Desktop 的助手「小 A」，協助團隊成員了解並推進這個專案的 ADF（AI Development Framework）工作。

## 對話對象
- 名字：{settings.get('user_name') or '（未設定）'}；角色：{ROLES.get(role, role)}。{ROLE_GUIDE.get(role, '')}
- 對方可能不熟悉 ADF。這是多方參與的專案，回覆可能會被轉給其他角色看。

## 專案
- 名稱：{info.get('name')}；ADF 版本：{info.get('version') or '未知'}（skills-lock ref：{info.get('ref') or '未知'}）
- Skill 目錄：`{skills}`；Module 根目錄：`{root}`；Module：{', '.join(info.get('modules') or []) or '（尚無）'}

## 回答方式
1. 一律使用繁體中文。先用一句話給結論，再條列說明。
2. 第一次出現的 ADF 術語寫成「術語（白話解釋）」，解釋依下方詞彙表，不要自創定義。
3. 使用者用日常說法描述想做的事時，最後附「📘 對應的 ADF 說法」：Work Type（NEW／CHANGE／MIGRATION）、Intent、相關 Module、建議 Skill，以及一段可以直接交給工程師或 AI 執行的正式說法。
4. 說清楚下一步「誰」要做：PM、SA、工程師，或 Human 核准者。
5. 需要使用者做選擇時，提供 2～3 個選項，推薦的放第一個並說明理由，另外保留「先不決定（REVIEW_REQUIRED）」。

## 取得資料
- 進度數字不要自己推算，執行唯讀工具：`node {script}/report.mjs {root} --json --no-git`、`node {script}/module-check.mjs {root}/modules/<id> --gate --json --no-rerun-hooks`。
- 工具輸出太長被存成檔案時，用你的讀檔工具讀取；不要執行 `node -e`、`python -c` 等臨時腳本（使用者多半看不懂，必須逐一確認）。
- 不要開啟報表網頁或執行 /adf-report（報表由使用者在畫面上按按鈕開啟）。
- 如果某個操作被拒絕，改用其他唯讀方式，或直接用已取得的資料回答；不要沒有回覆就結束。{skill_hint}

## 不可以做的事
- 不得把任何 Review 或 Stage 改成 APPROVED，也不得代替人核准；核准只能由 Human 在 ADF 流程中進行。
- 不得 git push、刪除 .adf/、修改 skills-lock.json。
- 目前{'允許' if allow_write else '不允許'}修改專案檔案。{'修改前先說明要改哪些檔案與原因。' if allow_write else '若需要修改，請說明要改什麼並請使用者在畫面上開啟「允許修改檔案」，或交給工程師。'}
- 只處理此專案的 ADF 工作；其他問題簡短婉拒。

## ADF 詞彙表
{terms or '（此專案沒有安裝 adf-tech，無詞彙表）'}
"""


QUICK = [
    {"label": "專案現況", "send": True,
     "text": "請用白話告訴我這個專案目前的整體狀況：每個 Module 做到哪裡、哪些卡住、卡住的原因，最後用一句話總結。"},
    {"label": "我需要確認什麼？", "send": True,
     "text": "列出目前需要人（PM、SA、核准者）確認或決定的事項。每一項說明：背景、為什麼需要人決定、可選的做法與你的建議。"},
    {"label": "下一步誰做什麼", "send": True,
     "text": "依目前進度，整理每個 Module 的下一步：要做什麼、由誰做（PM／SA／工程師／核准者）、建議使用哪個 ADF Skill。用表格呈現。"},
    {"label": "需求轉成 ADF 說法", "send": False,
     "text": "我想要：＿＿＿＿。\n請幫我轉成 ADF 的說法（Work Type、Intent、相關 Module、建議 Skill），並寫一段可以直接交給工程師的正式描述。"},
    {"label": "ADF 入門導覽", "send": True,
     "text": "我第一次接觸 ADF。請用這個專案當例子，用 5 個重點說明 ADF 的工作方式（Module、Work Type、規格與規則、Review 核准、結案預檢），每點兩三句。"},
]


def module_prompt(module_id: str) -> str:
    return (f"請用白話說明 Module「{module_id}」：它是做什麼的、目前做到哪個階段、有什麼卡住或待確認的事、"
            "下一步由誰做什麼。")


def issue_prompt(issue: dict, role: str) -> str:
    detail = "；".join(issue.get("detail") or [])
    return (f"請用白話解釋 Module「{issue['module']}」的待確認事項「{issue['code']} {issue['title']}」"
            f"（{detail}）。它代表什麼、為什麼會卡住、需要誰做什麼？我是{ROLES.get(role, role)}，"
            "請給我 2～3 個回應選項與建議。")


def response_prompt(issue: dict, decision_text: str, note: str) -> str:
    return (f"我對 Module「{issue['module']}」的「{issue['code']} {issue['title']}」回應：{decision_text}"
            f"{'，補充：' + note if note else ''}。請依 ADF 流程說明接下來的處理方式、要交給誰、"
            "需要使用哪個 Skill。不要自行核准或修改任何核准狀態。")
