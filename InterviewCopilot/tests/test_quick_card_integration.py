"""Profile library, mixed replies and native overlay. No actual audio or cloud calls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from interview_copilot.app import create_app
from interview_copilot.intelligence import IntelligenceError
from interview_copilot.live_question import LiveQuestion
from interview_copilot.storage import Store


class CardIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = create_app(self.root, "test-token")
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.c = app.state.controller
        base = "http://127.0.0.1:8765"
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=base, headers={"Origin": base},
            cookies={"interview_session": "test-token"}))
        self.pid = self.c.store.active_profile()["id"]
        self.card = dict(question="机械手抓取力怎么测？", aliases="机械手抓力怎么测试？",
                         answer="我会固定手腕。再测稳定力。", cue="固定 → 测力", source="台架记录")
        self.timing = dict(question="机械手响应时间怎么测？", answer="我会先对齐时钟。")
        self.calls = []

        async def model(settings, secrets, messages):
            self.calls.append(messages)
            yield "模型回答。"

        self.enterContext(patch("interview_copilot.app.intelligence.stream_answer", model))

    async def save(self, cards):
        result = await self.client.post("/api/quick-cards", json={"profile_id": self.pid, "cards": cards})
        return result.raise_for_status().json()["cards"]

    async def answer(self, question):
        result = await self.client.post("/api/answer", json={"question": question})
        result.raise_for_status()
        await self.c.answer_task
        return self.c.session["answers"][-1]

    async def test_import_preview_is_local_and_does_not_edit_profile(self):
        old = "【速答｜浸泡 多久|需要 几天 浸泡】\r\n按目标工况确定时间。"
        parsed = await self.client.post("/api/quick-cards/import", json={"text": old})
        cards = parsed.raise_for_status().json()["cards"]
        self.assertTrue(cards[0]["legacy"])
        self.assertFalse(self.c.store.active_profile().get("quick_cards"))
        await self.save(cards)
        preview = await self.client.post("/api/quick-cards/preview", json={
            "profile_id": self.pid, "question": "浸泡测试是测多久的？如何设置转速？"})
        hits = preview.raise_for_status().json()["matches"]
        self.assertEqual([item["card"] for item in hits], [cards[0], None])
        self.assertFalse(self.calls or self.c.session["answers"])
        invalid = await self.client.post("/api/quick-cards/import", json={"text": old + "\n【速答｜缺失正文】"})
        self.assertEqual(invalid.status_code, 422)

    async def test_bad_cards_do_not_overwrite_saved_records(self):
        saved = await self.save([self.card])
        for cards in ([dict(question=" ", answer="甲")], [dict(self.card, answer="")],
                      [self.card, dict(self.card, question=" 机械手抓取力 怎么测")],
                      [dict(self.card, cue="一" * 601)], [self.card] * 301):
            response = await self.client.post("/api/quick-cards", json={"profile_id": self.pid, "cards": cards})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(Store(self.root).active_profile()["quick_cards"], saved)

    async def test_profile_isolation_reedit_and_restart(self):
        saved = await self.save([self.card])
        self.c.store.save_profile({"id": self.pid, "name": "编辑资料后"})
        second = self.c.store.save_profile({"name": "另一岗位"})
        await self.client.post("/api/profiles/active", json={"id": second["id"]})
        for path, body in [("", {"cards": []}), ("/preview", {"question": self.card["question"]})]:
            response = await self.client.post("/api/quick-cards" + path, json={"profile_id": self.pid, **body})
            self.assertEqual(response.status_code, 409)
        response = await self.client.post("/api/answer", json={"question": self.card["question"]})
        self.assertEqual(response.status_code, 400)
        await self.client.post("/api/profiles/active", json={"id": self.pid})
        self.assertEqual(Store(self.root).active_profile()["quick_cards"], saved)
        await self.save([])
        self.assertEqual(Store(self.root).active_profile()["quick_cards"], [])

    async def test_all_hits_without_deepseek_keep_full_text_and_overlay_cue(self):
        await self.save([self.card, self.timing])
        answer = await self.answer("机械手夹持力如何验证？响应时间呢？")
        self.assertEqual(answer["status"], "done")
        self.assertEqual(answer["text"], self.card["answer"] + "\n\n" + self.timing["answer"])
        self.assertEqual(answer["cue"], self.card["cue"] + "\n\n" + self.timing["answer"])
        self.assertFalse(self.calls)
        for path, field in [("history", "history"), ("state", "answer")]:
            value = (await self.client.get("/api/overlay/" + path)).json()[field]
            row = value[-1] if isinstance(value, list) else value
            self.assertEqual(row["cue"], answer["cue"])
            self.assertEqual(row["text"], answer["text"])
            self.assertNotIn("source", row)
        exported = await self.client.get("/api/session/export")
        self.assertIn(self.card["answer"], exported.text)
        self.assertNotIn(self.card["cue"], exported.text)

    async def test_mixed_requests_only_generate_the_missing_question(self):
        await self.save([self.card])
        self.c.store.secrets["deepseek_key"] = "unused"
        reply = await self.answer("机械手抓取力怎么测？测试温度怎么选？")
        self.assertEqual(reply["text"], self.card["answer"] + "\n\n模型回答。")
        self.assertEqual(reply["cue"], self.card["cue"] + "\n\n模型回答。")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(json.loads(self.calls[0][-1]["content"])["当前问题"], "测试温度怎么选？")
        self.assertNotIn(self.card["answer"], str(self.calls[0]))
        self.assertNotIn(self.card["cue"], str(self.calls[0]))
        self.assertIn("本地速答 · 台架记录", reply["sources"])

    async def test_failed_generation_preserves_later_local_answer(self):
        await self.save([self.card])
        self.c.store.secrets["deepseek_key"] = "unused"

        async def failed(*args):
            raise IntelligenceError("模拟断线")
            yield

        with patch("interview_copilot.app.intelligence.stream_answer", failed):
            result = await self.answer("多久标定一次？机械手抓取力怎么测？")
        self.assertEqual(result["status"], "error")
        self.assertTrue(result["text"].endswith(self.card["answer"]))
        self.assertIn("模拟断线", result["error"])

    async def test_auto_and_f2_look_up_saved_cards_without_model_keys(self):
        await self.save([self.card])
        c = self.c
        c.store.state["settings"].update(asr_provider="qwen", auto_answer=True)
        c.session["listening"] = True
        c.live = LiveQuestion(microphone=True)
        await c.transcript(dict(text=self.card["question"], item_id="x"))
        await c.audio_event(dict(type="speech_activity", silence_ms=700), c.audio_epoch)
        self.assertFalse(c.session["answers"])
        await c.audio_event(dict(type="speech_activity", silence_ms=800), c.audio_epoch)
        await c.answer_task
        c.store.state["settings"]["auto_answer"] = False
        await c.transcript(dict(text=self.card["aliases"], item_id="y"))
        await c.finish_question()
        await c.answer_task
        self.assertEqual([a["text"] for a in c.session["answers"]], [self.card["answer"]] * 2)
        self.assertFalse(self.calls)
