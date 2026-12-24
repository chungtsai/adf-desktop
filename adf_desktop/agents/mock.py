"""不耗額度的模擬 AI：讀真的進度報表，示範白話說明、ADF 詞彙、提問按鈕與權限卡片。用於練習與自動化測試。"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from .. import project as proj, prompts
from .runner import ADF_SCRIPT, AgentRunner, BaseAgent


class MockAgent(BaseAgent):
    kind = "mock"

    async def _stream(self, emit, text: str) -> None:
        for i in range(0, len(text), 8):
            emit({"type": "delta", "text": text[i:i + 8]})
            await asyncio.sleep(0.02)
        emit({"type": "text_end"})

    async def run(self, runner: AgentRunner, text: str, settings: dict) -> None:
        emit = runner.emitter(self.project)
        emit({"type": "state", "state": "thinking"})
        await asyncio.sleep(0.3)
        info = proj.detect(self.project)
        emit({"type": "state", "state": "working"})
        called = re.match(r"/([a-z0-9-]+:[a-z0-9_-]+)(?=\s|$)", text)  # 個人 Skill（設計 13.4）
        emit({"type": "tool", "name": "Skill", "summary": called.group(1) if called else "adf-ask"})
        cmd = f"node {info.get('skills_dir')}/{ADF_SCRIPT}report.mjs {info.get('module_root')} --json --no-git"
        ok, _, _ = await runner.gate(self.project, "Bash", {"command": cmd}, settings)
        emit({"type": "tool", "name": "Bash", "summary": cmd + ("（自動允許：ADF 唯讀工具）" if ok else "（已拒絕）")})
        try:
            data = await asyncio.to_thread(proj.raw_report, info)
            s = proj.summarize(data)
        except Exception as e:  # noqa: BLE001
            await self._stream(emit, f"讀取進度失敗：{e}")
            emit({"type": "result", "ok": False, "cost_usd": 0, "error": str(e)})
            emit({"type": "state", "state": "error"})
            return
        t = s["totals"]
        first = s["modules"][0] if s["modules"] else None
        src = (f"\n\n依據：`{Path(info.get('module_root') or '.', first['path'], 'manifest.yaml').as_posix()}`"
               "，ADF 說明見 https://github.com/chungtsai/adf-framework") if first and first.get("path") else ""
        rows = "\n".join(f"| {m['id']} | {m['percent']}% | {m['verdict_text']} | {m['next'] or '—'} |" for m in s["modules"])
        await self._stream(emit, (
            f"（模擬回覆，對話方式：{prompts.active_style(settings)['name']}）**一句話結論：** {t.get('modules')} 個 Module 整體完成 {t.get('percent')}%，"
            f"有 {t.get('verdicts', {}).get('BLOCKED', 0)} 個被阻擋（Blocked，結案預檢沒過）。\n\n"
            f"| Module | 完成度 | 結案預檢 | 建議 Skill |\n|---|---|---|---|\n{rows}{src}\n\n"
            "📘 **對應的 ADF 說法**\n- **結案預檢（module-check --gate）**：結案前的自動檢查，結論是 READY／HUMAN_REQUIRED／BLOCKED。\n"
            "- **HUMAN_REQUIRED**：工具不能替人判斷，需要人確認。\n\n你想先處理哪一件？"))
        answers = await runner.ask_gui(self.project, {"type": "question", "followup": False, "questions": [{
            "question": "要先處理哪一類事項？", "header": "下一步",
            "options": [
                {"label": "先看被阻擋的 Module（推薦）", "description": "阻擋會讓 Module 無法結案，影響最大"},
                {"label": "先看等待人確認的事項", "description": "通常只需要 PM／SA 做決定"},
                {"label": "先不決定（REVIEW_REQUIRED）", "description": "保留問題，之後再討論"},
            ]}]})
        picked = next(iter(answers.values())) if isinstance(answers, dict) and answers else "（沒有選擇）"
        await self._stream(emit, f"\n\n你選擇了：**{picked}**。我想把這次討論記到 `.adf-desktop/notes.md`。")
        ok, _, reason = await runner.gate(self.project, "Write", {"file_path": f"{self.project}/.adf-desktop/notes.md"}, settings)
        emit({"type": "tool", "name": "Write", "summary": ".adf-desktop/notes.md → " + ("已允許（模擬，未實際寫入）" if ok else f"已拒絕：{reason}")})
        await self._stream(emit, "\n\n" + ("（模擬）已記錄。" if ok else "沒有寫入檔案。你可以在右側「待確認」分頁直接留下回應。"))
        emit({"type": "result", "ok": True, "cost_usd": 0, "error": None})
        emit({"type": "state", "state": "idle"})
