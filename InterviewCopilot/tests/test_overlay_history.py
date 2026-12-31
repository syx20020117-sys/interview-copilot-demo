"""Native history, selection and bookmarks with only synthetic session data."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from interview_copilot.app import create_app
from interview_copilot.live_question import LiveQuestion, QuestionBatch
from interview_copilot.overlay_history import history_rows


BASE = "http://127.0.0.1:8765"


def answer(key, question, mode="answer"):
    return {"id": key, "mode": mode, "question": question, "text": "建议回答", "status": "done",
            "at": "2026-01-01T00:00:00", "feedback": {"note": "PRIVATE"}, "sources": ["PRIVATE"]}


async def fake_answer(*args):
    yield "建议回答"


class OverlayHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("interview_copilot.app.intelligence.stream_answer", fake_answer))
        app = create_app(directory, "overlay-test")
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.c = app.state.controller
        self.c.store.secrets["deepseek_key"] = "PRIVATE"
        self.c.store.state["settings"]["auto_answer"] = False
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=BASE,
            headers={"Origin": BASE}, cookies={"interview_session": "overlay-test"},
        ))

    async def state(self):
        return (await self.client.get("/api/overlay/state")).raise_for_status().json()

    async def history(self):
        response = await self.client.get("/api/overlay/history")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("PRIVATE", response.text)
        return response.raise_for_status().json()

    async def test_current_session_only_and_explicit_followups(self):
        self.c.session["answers"] = [
            answer("p", "PRIVATE", "prepare"), answer("a", "请介绍项目。"),
            answer("b", "你刚才提到的指标怎么验证？"), answer("c", "为什么？"),
            answer("d", "为什么选择这家公司？"), answer("r", "PRIVATE", "review"),
        ]
        self.c.session["transcripts"] = [{"role": "candidate", "text": "PRIVATE"}]
        self.c.store.state["profiles"][0]["resume"] = "PRIVATE"
        snapshot, history = await self.state(), await self.history()
        self.assertEqual(snapshot["latest_id"], "d")
        self.assertEqual(history["session_id"], self.c.session["id"])
        self.assertEqual(history["history_revision"], snapshot["history_revision"])
        rows = history["history"]
        self.assertEqual([r["id"] for r in rows], list("abcd"))
        self.assertEqual([r["parent_id"] for r in rows], [None, "a", "b", None])
        self.assertEqual(set(rows[0]), {"id", "question", "text", "status", "error", "at",
                                        "starred", "user_text", "parent_id"})
        self.assertFalse(any(r["starred"] or r["user_text"] for r in rows))

    async def test_selection_changes_only_on_explicit_request_and_not_on_tokens(self):
        self.c.session["answers"] = [answer("a", "第一题"), answer("b", "第二题")]
        before = await self.state()
        with patch.object(self.c.overlay, "open"):
            (await self.client.post("/api/overlay/open", json={"answer_id": "a"})).raise_for_status()
        opened = await self.state()
        self.assertEqual(opened["selection_revision"], before["selection_revision"] + 1)
        self.assertEqual(opened["answer"]["id"], "a")
        self.assertEqual(opened["latest_id"], "b")
        (await self.client.post("/api/overlay/select", json={"id": "b"})).raise_for_status()
        selected = await self.state()
        self.assertEqual(selected["selection_revision"], opened["selection_revision"] + 1)
        self.assertEqual(selected["history_revision"], before["history_revision"])
        await self.c.publish({"type": "answer_start", "id": "b", "mode": "answer"})
        started = await self.state()
        self.assertGreater(started["history_revision"], selected["history_revision"])
        for event in ("answer_delta", "transcript_partial", "level", "status"):
            await self.c.publish({"type": event, "text": "预览"})
        live = await self.state()
        self.assertGreater(live["revision"], started["revision"])
        self.assertEqual(live["history_revision"], started["history_revision"])
        await self.c.publish({"type": "answer_done", "id": "b", "mode": "answer"})
        finished = await self.state()
        self.assertGreater(finished["history_revision"], live["history_revision"])
        self.assertEqual(finished["selection_revision"], selected["selection_revision"])

    async def test_bookmark_persists_and_cannot_cross_sessions(self):
        self.c.session["answers"] = [answer("a", "第一题"), answer("r", "PRIVATE", "review")]
        original = await self.state()
        event = self.c.overlay_changed
        star = {"id": "a", "starred": True}
        result = (await self.client.post("/api/overlay/star", json=star)).raise_for_status().json()
        self.assertTrue(event.is_set())
        self.assertGreater(result["history_revision"], original["history_revision"])
        self.assertTrue((await self.history())["history"][0]["starred"])
        self.assertTrue(self.c.store.load_session()["answers"][0]["starred"])
        self.assertEqual((await self.client.post("/api/overlay/star", json=star)).json(), result)
        (await self.client.post("/api/overlay/star", json={**star, "starred": False})).raise_for_status()
        self.assertFalse(self.c.store.load_session()["answers"][0]["starred"])
        (await self.client.post("/api/overlay/star", json=star)).raise_for_status()
        (await self.client.post("/api/session/new")).raise_for_status()
        reset = await self.state()
        self.assertNotEqual(reset["session_id"], original["session_id"])
        self.assertGreater(reset["history_revision"], result["history_revision"])
        self.assertEqual(reset["selection_revision"], original["selection_revision"])
        self.assertIsNone(reset["latest_id"])
        self.assertEqual((await self.history())["history"], [])
        self.assertEqual((await self.client.post("/api/overlay/star", json=star)).status_code, 404)
        archive = self.c.store.get_session(original["session_id"])
        self.assertTrue(history_rows(archive)[0]["starred"])

    async def test_security_and_failed_write(self):
        self.c.session["answers"] = [answer("a", "题目"), answer("p", "PRIVATE", "prepare")]
        url = "/api/overlay/star"
        star = {"id": "a", "starred": True}
        self.assertEqual((await self.client.post(url, json={**star, "starred": "false"})).status_code, 422)
        self.assertEqual((await self.client.post(url, json={**star, "id": "p"})).status_code, 404)
        self.assertEqual((await self.client.post(url, json=star, headers={"Origin": "https://other.example"})).status_code, 403)
        old = await self.history()
        with patch.object(self.c.store, "save_session", side_effect=OSError("PRIVATE")):
            failed = await self.client.post(url, json=star)
            self.assertEqual(failed.status_code, 500)
            self.assertNotIn("PRIVATE", failed.text)
        self.assertEqual(await self.history(), old)
        self.client.cookies.clear()
        self.assertEqual((await self.client.get("/api/overlay/history")).status_code, 401)
        self.assertEqual((await self.client.post(url, json=star)).status_code, 401)

    async def test_only_corresponding_speech_and_live_role_corrections(self):
        self.c.session["listening"] = True
        self.c.live = LiveQuestion(speaker_tracking=True)
        await self.c.transcript({"text": "我在上一轮说过。"})
        await self.c.start_answer("你负责什么？", "answer", automatic=True)
        await self.c.answer_task
        before = await self.history()
        self.c.live.submitted.append("early")
        await self.c.transcript({"text": "你负责什么？", "item_id": "early"})
        await self.c.transcript({"text": "我负责测试。"})
        turn = self.c.session["transcripts"][-1]
        await self.c.transcript({"text": "我还负责验收。"})
        await self.c.transcript({"text": "如何验证？"})
        await self.c.transcript({"text": "我在另一题的回答。"})
        result = await self.history()
        self.assertGreater(result["history_revision"], before["history_revision"])
        self.assertEqual(result["history"][0]["user_text"], "我负责测试。\n我还负责验收。")
        await self.c.update_role(turn["id"], "interviewer")
        corrected = await self.history()
        self.assertGreater(corrected["history_revision"], result["history_revision"])
        self.assertEqual(corrected["history"][0]["user_text"], "")
        await self.c.update_role(turn["id"], "candidate")
        self.assertEqual((await self.history())["history"], result["history"])

    async def test_manual_queued_and_restarted_listening_do_not_guess_replies(self):
        self.c.session["listening"] = True
        self.c.live = LiveQuestion(speaker_tracking=True)
        release = asyncio.Event()

        async def delayed_answer(*args):
            await release.wait()
            yield "示例"

        with patch("interview_copilot.app.intelligence.stream_answer", delayed_answer):
            await self.c.start_answer("第一题", "answer", automatic=True)
            await self.c.transcript({"text": "我负责测试。"})
            await self.c.dispatch_live(QuestionBatch([([], "第二题")], True, False))
            await self.c.transcript({"text": "我在等待时说的话。"})
            release.set()
            await self.c.answer_task
        await self.c.transcript({"text": "我在排队题生成后说的话。"})
        await self.c.start_answer("打字输入", "answer")
        await self.c.answer_task
        await self.c.transcript({"text": "我在手动题后说的话。"})
        await self.c.start_answer("尚未回答", "answer", automatic=True)
        await self.c.answer_task
        await self.c.clear_listening()
        self.c.session["listening"] = True
        self.c.live = LiveQuestion(speaker_tracking=True)
        await self.c.transcript({"text": "我在重新监听时说的话。"})
        self.assertEqual([r["user_text"] for r in (await self.history())["history"]], ["我负责测试。", "", "", ""])
