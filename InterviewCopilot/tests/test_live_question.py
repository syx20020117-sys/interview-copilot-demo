"""Offline checks of the shared microphone and both routes to F2."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx

from interview_copilot.app import AudioInput, create_app


async def fake_answer(*_args):
    yield "示例回答"


class LiveQuestionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("interview_copilot.app.intelligence.stream_answer", fake_answer))
        self.hotkey = self.enterContext(patch("interview_copilot.app.AnswerHotkey"))
        self.hotkey.return_value.start.return_value = True
        self.app = create_app(Path(directory), "test-live")
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.c = self.app.state.controller
        self.c.store.secrets["deepseek_key"] = "unused"
        self.c.audio = Mock()
        self.c.audio.status.return_value = {"listening": True, "device_id": 2}
        self.c.audio.request_cut.return_value = False
        self.answers = self.c.session["answers"]
        self.transcripts = self.c.session["transcripts"]
        origin = "http://127.0.0.1:8765"
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=origin,
            headers={"Origin": origin}, cookies={"interview_session": "test-live"},
        ))

    async def start(self, *, auto=False, microphone=True):
        self.c.store.state["settings"]["auto_answer"] = auto
        result = await self.client.post("/api/audio/start", json={"device_id": 2, "microphone": microphone})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.c.snapshot()["capabilities"]["audio_status"]["microphone"], microphone)

    async def test_background_start_uses_live_device_once_and_stops_on_disconnect(self):
        self.c.start_hotkey = Mock()
        self.c.start_hotkey.start.return_value = True
        ws = object()
        self.c.clients[ws] = asyncio.Queue()
        old = AudioInput(device_id=2, microphone=True)
        await self.c.set_start_input(ws, old)
        await self.c.set_start_input(ws, AudioInput(device_id=3, microphone=True))
        await self.c.start_audio(old, shortcut=True)
        self.c.audio.start.assert_not_called()
        await asyncio.gather(self.c.hotkey_start(), self.c.hotkey_start())
        await self.c.hotkey_start()
        self.c.audio.start.assert_called_once_with(3, microphone=True)
        status = self.c.snapshot()["capabilities"]["audio_status"]
        self.assertTrue(status["global_alt_q"] and status["global_f2"])
        self.c.audio.stop.assert_not_called()
        await self.client.post("/api/audio/stop")
        self.assertTrue(self.c.global_alt_q)
        self.assertFalse(self.c.global_f2)
        self.c.clients.pop(ws)
        await self.c.set_start_input(ws, None)
        self.c.start_hotkey.stop.assert_called_once()
        self.assertFalse(self.c.global_alt_q)
        await self.c.hotkey_start()
        self.c.audio.start.assert_called_once()

    async def preview(self, text, item_id=None):
        await self.c.audio_event({"type": "transcript_partial", "text": text, "item_id": item_id}, self.c.audio_epoch)

    async def f2(self):
        return await self.client.post("/api/answer/current")

    async def start_tracking(self, microphone=False, auto=True, engine="ready"):
        self.c.store.state["settings"]["auto_answer"] = auto
        model = Mock()
        with patch("interview_copilot.speakers.speaker_engine", return_value=engine), \
             patch("interview_copilot.speakers.load_cached_extractor", return_value=model):
            result = await self.client.post("/api/audio/start",
                json={"device_id": 2, "microphone": microphone, "speaker_tracking": True})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.c.audio.configure.call_args.args[0]["speaker_tracking"], engine != "unavailable")
        return model

    async def mark(self, index, role):
        result = await self.client.post("/api/transcript/role",
            json={"id": self.transcripts[index]["id"], "role": role})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["items"]

    async def say(self, text, **extra):
        await self.c.transcript({"text": text, "_speaker_pcm": b"\x80\x01" * 32000, **extra})

    async def hold_first_answer(self):
        started, release = asyncio.Event(), asyncio.Event()
        requests = []

        async def stream(settings, secrets, messages):
            requests.append(messages)
            yield "开头"
            if len(requests) == 1:
                started.set()
                await release.wait()
            yield "结尾"

        self.enterContext(patch("interview_copilot.app.intelligence.stream_answer", stream))
        await self.c.transcript({"text": "请介绍你的项目。"})
        self.assertEqual((await self.f2()).status_code, 200)
        await asyncio.wait_for(started.wait(), 1)
        return release, requests

    async def test_multiple_finals_and_live_preview_submit_once_in_order(self):
        await self.start_tracking(auto=False, engine="unavailable")
        await self.c.transcript({"text": "我想问你三个问题。"})
        await self.c.transcript({"text": "第一，项目的难点是什么？"})
        await self.c.transcript({"text": "嗯，好的。"})
        await self.c.transcript({"text": "第二，你怎么解决的？"})
        await self.c.transcript({"text": "我主要做后端。"})
        parts = ["第一，项目的难点是什么？", "第二，你怎么解决的？"]
        self.assertEqual(self.c.snapshot()["live_questions"]["pending"], parts)
        await self.preview("第三，效果如何", "third")
        self.assertEqual((await self.f2()).status_code, 200)
        await self.c.transcript({"text": "第三，效果如何？", "item_id": "third"})
        self.assertEqual((await self.f2()).status_code, 400)
        self.assertEqual([a["question"] for a in self.answers], ["\n".join(parts + ["第三，效果如何"])])
        self.assertEqual(self.c.live_questions(), {"pending": [], "queued": []})

    async def test_announced_list_allows_longer_pauses_but_not_after_last_item(self):
        self.enterContext(patch("interview_copilot.app.FOLLOW_UP_DELAY", .02))
        self.enterContext(patch("interview_copilot.app.QUESTION_LIST_DELAY", 2))
        await self.start_tracking(engine="unavailable")
        await self.c.transcript({"text": "我想问你三个问题。"})
        self.assertEqual((await self.f2()).status_code, 400)
        await self.c.transcript({"text": "你的项目是什么？"})
        await asyncio.sleep(.08)
        self.assertFalse(self.answers)
        await self.c.transcript({"text": "怎么设计的？有什么风险？"})
        await asyncio.wait_for(self.c.auto_task, 1)
        self.assertEqual([a["question"] for a in self.answers], ["你的项目是什么？\n怎么设计的？有什么风险？"])
        self.assertFalse(self.c.live.awaiting_more)

    async def test_incomplete_list_eventually_answers_and_f2_can_submit_early(self):
        self.enterContext(patch("interview_copilot.app.QUESTION_LIST_DELAY", .04))
        await self.start_tracking(engine="unavailable")
        await self.c.transcript({"text": "我有两个问题。第一，为什么选择 Redis？"})
        self.assertTrue(self.c.live.awaiting_more)
        await asyncio.wait_for(self.c.auto_task, 1)
        await self.c.transcript({"text": "I have two questions. What was your role?"})
        self.assertTrue(self.c.live.awaiting_more)
        self.assertEqual((await self.f2()).status_code, 200)
        await asyncio.wait_for(self.c.answer_task, 1)
        self.assertEqual(len(self.answers), 2)

    async def test_enabling_auto_uses_pending_and_waits_for_unfinished_follow_up(self):
        self.enterContext(patch("interview_copilot.app.FOLLOW_UP_DELAY", .02))
        await self.start_tracking(auto=False, engine="unavailable")
        await self.c.transcript({"text": "项目规模多大？"})
        await self.client.post("/api/settings", json={"auto_answer": True})
        self.assertIsNotNone(self.c.auto_task)
        await self.c.transcript({"text": "你们怎么", "continuation": True})
        await asyncio.sleep(.07)
        self.assertFalse(self.answers)
        await self.c.transcript({"text": "处理高并发？"})
        await asyncio.wait_for(self.c.auto_task, 1)
        self.assertEqual([a["question"] for a in self.answers], ["项目规模多大？\n你们怎么 处理高并发？"])

    async def test_auto_waits_for_follow_up_final_and_uses_corrected_words(self):
        self.enterContext(patch("interview_copilot.app.FOLLOW_UP_DELAY", .02))
        await self.start_tracking(engine="unavailable")
        await self.c.transcript({"text": "你负责什么？", "item_id": "one"})
        await self.preview("你如何做压测", "two")
        await asyncio.sleep(.07)
        self.assertFalse(self.answers)
        await self.c.transcript({"text": "你如何做性能测试？", "item_id": "two"})
        await self.c.transcript({"text": "那结果怎么样？"})
        await asyncio.wait_for(self.c.auto_task, 1)
        self.assertEqual([a["question"] for a in self.answers],
                         ["你负责什么？\n你如何做性能测试？\n那结果怎么样？"])

    async def test_auto_follow_ups_and_f2_wait_without_interrupting_previous_answer(self):
        self.enterContext(patch("interview_copilot.app.FOLLOW_UP_DELAY", .02))
        await self.start_tracking(engine="unavailable")
        release, requests = await self.hold_first_answer()
        await self.c.transcript({"text": "项目的瓶颈是什么？"})
        await self.c.transcript({"text": "你怎么优化的？"})
        await self.c.auto_task
        await self.c.transcript({"text": "我主要负责后端。"})
        await self.c.transcript({"text": "后来效果如何？"})
        self.assertEqual((await self.f2()).json(), {"queued": True})
        self.assertEqual((await self.f2()).status_code, 400)
        queued = ["项目的瓶颈是什么？\n你怎么优化的？", "后来效果如何？"]
        self.assertEqual((await self.client.get("/api/state")).json()["live_questions"]["queued"], queued)
        self.assertEqual([a["status"] for a in self.answers], ["streaming"])
        release.set()
        await asyncio.wait_for(self.c.answer_task, 1)
        self.assertEqual([a["question"] for a in self.answers], ["请介绍你的项目。", *queued])
        self.assertTrue(all(a["status"] == "done" and a["text"] == "额，开头结尾" for a in self.answers))
        self.assertEqual(json.loads(requests[2][-1]["content"])["当前问题"], queued[1])
        self.assertTrue(any("开头结尾" in msg["content"] for msg in requests[1][:-1]))
        self.assertEqual(self.c.live_questions()["queued"], [])

    async def test_role_change_and_skipping_pending_do_not_discard_other_speakers(self):
        await self.start_tracking(auto=False, engine="unavailable")
        release, _ = await self.hold_first_answer()
        await self.c.transcript({"text": "如何设计索引？"})
        await self.c.transcript({"text": "怎么证明有效？"})
        await self.f2()
        await self.mark(1, "candidate")
        await self.c.transcript({"text": "你还做过什么？"})
        await self.client.post("/api/answer/skip-pending")
        self.assertEqual(self.c.live_questions(), {"queued": ["怎么证明有效？"], "pending": []})
        self.assertEqual(len(self.transcripts), 4)
        release.set()
        await asyncio.wait_for(self.c.answer_task, 1)
        self.assertEqual([a["question"] for a in self.answers], ["请介绍你的项目。", "怎么证明有效？"])

    async def test_stop_generation_clears_both_pending_and_queued(self):
        await self.start_tracking(auto=False, engine="unavailable")
        await self.hold_first_answer()
        await self.c.transcript({"text": "为什么？"})
        await self.f2()
        await self.c.transcript({"text": "还有其他例子吗？"})
        await self.client.post("/api/answer/stop")
        self.assertEqual(self.c.live_questions(), {"queued": [], "pending": []})
        self.assertEqual([a["status"] for a in self.answers], ["cancelled"])

    async def test_disable_auto_drops_only_automatic_queue_entries(self):
        self.enterContext(patch("interview_copilot.app.FOLLOW_UP_DELAY", .02))
        await self.start_tracking(engine="unavailable")
        release, _ = await self.hold_first_answer()
        await self.c.transcript({"text": "为什么离职？"})
        await self.c.auto_task
        await self.c.transcript({"text": "还有其他例子吗？"})
        await self.f2()
        await self.client.post("/api/settings", json={"auto_answer": False})
        self.assertEqual(self.c.live_questions()["queued"], ["还有其他例子吗？"])
        release.set()
        await asyncio.wait_for(self.c.answer_task, 1)
        self.assertEqual(len(self.answers), 2)

    async def test_long_round_splits_between_questions_without_losing_the_first(self):
        await self.start_tracking(auto=False, engine="unavailable")
        questions = [f"第{i}问，如何处理{'缓存' * 240}失效？" for i in range(1, 20)]
        for question in questions:
            await self.c.transcript({"text": question})
        await self.f2()
        await asyncio.wait_for(self.c.answer_task, 1)
        self.assertEqual(len(self.answers), 2)
        self.assertTrue(all(len(a["question"]) <= 8000 for a in self.answers))
        self.assertEqual("\n".join(a["question"] for a in self.answers), "\n".join(questions))

    async def test_first_person_reply_breaks_weak_match_but_followups_keep_their_number(self):
        model = await self.start_tracking(auto=False)
        model.compute.side_effect = [[1, 0], [.6, .8], [1, 0], [1, 0], [.6, .8]]
        await self.say("你负责什么工作？")
        await self.say("我主要负责订单服务。")
        await self.say("你是怎么处理超时的？")
        await self.say("如何验证结果？")
        await self.say("我们做了压力测试。")
        self.assertEqual([t["speaker_number"] for t in self.transcripts], [1, 2, 1, 1, 2])
        self.assertEqual([t["role"] for t in self.transcripts],
                         ["interviewer", "candidate", "interviewer", "interviewer", "candidate"])
        self.assertEqual(self.c.live_questions()["pending"],
                         ["你负责什么工作？", "你是怎么处理超时的？", "如何验证结果？"])

    async def test_voice_matching_gates_questions_on_playback_and_never_persists_audio(self):
        model = await self.start_tracking()
        model.compute.side_effect = [[1, 0], [0, 1], [1, 0], [0, 1], [1, 0]]
        queue = self.c.clients[Mock()] = asyncio.Queue()
        await self.say("你好。", item_id="first")
        await self.say("我主要负责数据库开发。")
        await self.say("你做过哪些项目？我做过支付系统。")
        await self.say("那你是怎么做的？")  # Same voice as the candidate.
        await self.say("好的，谢谢。")
        await self.c.auto_task
        self.assertEqual([a["question"] for a in self.answers], ["你做过哪些项目？"])
        self.assertEqual([t["speaker_id"] for t in self.transcripts], [1, 2, 1, 2, 1])
        self.assertEqual([t["role"] for t in self.transcripts],
                         ["interviewer", "candidate", "interviewer", "candidate", "interviewer"])
        self.assertNotIn("question", self.transcripts[3])
        self.assertNotIn("question", self.transcripts[4])
        self.assertEqual((await self.f2()).status_code, 400)
        self.assertEqual(self.c.store.load_session()["transcripts"], self.transcripts)
        self.assertNotIn("_speaker_pcm", (await self.client.get("/api/state")).text)
        events = [queue.get_nowait() for _ in range(queue.qsize())]
        self.assertTrue(any(e["type"] == "transcript_update" for e in events))
        self.assertNotIn("_speaker_pcm", str(events))
        exported = (await self.client.get("/api/session/export")).text
        self.assertIn("说话人 1 · 面试官", exported)
        self.assertIn("说话人 2 · 用户语音 · 推测", exported)

    async def test_user_speech_survives_role_correction_archive_and_reset(self):
        model = await self.start_tracking(microphone=True, auto=False)
        model.compute.side_effect = [[1, 0], [0, 1], [0, 1]]
        await self.say("请介绍一下自己。")
        await self.say("我主要负责数据库开发。")
        await self.say("还维护过两个项目。")
        session_id = self.c.session["id"]
        async def overlay():
            return (await self.client.get("/api/overlay/state")).json()["user_text"]
        self.assertEqual(await overlay(), "还维护过两个项目。")
        await self.mark(1, "interviewer")
        self.assertEqual(await overlay(), "")
        await self.mark(1, "candidate")
        exported = (await self.client.get("/api/session/export")).text
        self.assertEqual(exported.count("用户语音 · 手动"), 2)
        self.assertLess(exported.index("我主要负责"), exported.index("还维护过"))
        self.assertEqual(await overlay(), "还维护过两个项目。")
        (await self.client.post("/api/session/new")).raise_for_status()
        self.assertEqual(await overlay(), "")
        archive = (await self.client.get("/api/sessions/" + session_id)).json()
        self.assertEqual(archive["transcripts"], self.transcripts)
        self.assertEqual(archive["answers"], [])

    async def test_role_change_removes_only_that_speakers_pending_question(self):
        model = await self.start_tracking(microphone=True)
        model.compute.side_effect = [[1, 0], [0, 1], [1, 0], [1, 0]]
        await self.say("为什么离职？")
        await self.say("如何处理异常？")
        await self.mark(0, "candidate")
        await self.say("你怎么做的？")
        await self.c.auto_task
        self.assertEqual([a["question"] for a in self.answers], ["如何处理异常？"])
        self.assertEqual(self.transcripts[-1]["role_source"], "manual")
        self.assertEqual(self.transcripts[-1]["role"], "candidate")
        restored = await self.mark(2, "auto")
        self.assertEqual([t["role"] for t in restored], ["interviewer", "interviewer"])
        await self.say("为什么？")
        timer = self.c.auto_task
        changed = await self.mark(0, "candidate")
        self.assertEqual(len(changed), 3)
        self.assertTrue(timer.cancelled())
        self.assertEqual((await self.f2()).status_code, 400)
        self.assertEqual(len(self.answers), 1)

    async def test_voice_reset_cannot_reassign_a_previous_run(self):
        model = await self.start_tracking(auto=False)
        model.compute.return_value = [1, 0]
        await self.say("请介绍一下自己。")
        await self.mark(0, "candidate")
        await self.client.post("/api/audio/stop")
        self.assertIsNone(self.c.matcher)
        self.assertEqual(self.c.voiceprint_status()["speaker_count"], 0)
        model = await self.start_tracking(auto=False)
        model.compute.return_value = [1, 0]
        await self.say("请介绍一下自己。")
        self.assertEqual(self.transcripts[1]["speaker_id"], 2)
        self.assertEqual([t["speaker_number"] for t in self.transcripts], [1, 1])
        self.assertEqual(self.c.voiceprint_status()["speaker_count"], 1)
        self.assertEqual(self.transcripts[1]["role"], "interviewer")
        exported = (await self.client.get("/api/session/export")).text
        self.assertEqual(exported.count("说话人 1 ·"), 2)
        self.assertNotIn("说话人 2", exported)
        await self.mark(0, "interviewer")
        self.assertEqual(self.transcripts[1]["role_source"], "voice")
        self.assertEqual((await self.f2()).status_code, 200)
        self.assertEqual(len(self.answers), 1)

    async def test_four_person_limit_keeps_transcripts_manual_answer_and_returning_speakers(self):
        model = await self.start_tracking()
        queue = self.c.clients[Mock()] = asyncio.Queue()
        vectors = [[int(i == j) for j in range(5)] for i in range(5)]
        model.compute.side_effect = [*vectors, vectors[0]]
        for _ in range(4):
            await self.say("你好。")
        await self.say("你们怎么做回归测试？")
        self.assertEqual([t.get("speaker_number") for t in self.transcripts], [1, 2, 3, 4, None])
        self.assertNotIn("speaker_id", self.transcripts[-1])
        self.assertTrue(self.transcripts[-1]["speaker_uncertain"])
        self.assertIsNone(self.c.auto_task)
        self.assertEqual((await self.f2()).status_code, 200)
        await self.c.answer_task
        self.assertEqual(self.answers[0]["question"], "你们怎么做回归测试？")
        await self.say("你好。")
        self.assertEqual(self.transcripts[-1]["speaker_number"], 1)
        self.assertEqual(len(self.transcripts), 6)
        self.assertEqual(self.c.store.load_session()["transcripts"], self.transcripts)
        status = self.c.snapshot()["capabilities"]["voiceprint"]
        self.assertEqual((status["speaker_count"], status["speaker_limit"]), (4, 4))
        events = [queue.get_nowait() for _ in range(queue.qsize())]
        self.assertEqual([e["speaker_count"] for e in events if e["type"] == "voiceprint"], [1, 2, 3, 4])

    async def test_old_numbers_do_not_change_or_leak_into_new_listening_runs(self):
        old = {"id": "old", "text": "你好。", "role": "candidate", "role_source": "manual", "speaker_id": 23}
        self.transcripts.append(old.copy())
        for _ in range(8):
            model = await self.start_tracking(auto=False)
            model.compute.return_value = [1, 0]
            await self.say("请介绍一下自己。")
            await self.client.post("/api/audio/stop")
        self.assertEqual([t["speaker_number"] for t in self.transcripts[1:]], [1] * 8)
        self.assertEqual(len(await self.mark(1, "candidate")), 1)
        self.assertEqual(self.transcripts[0], old)
        self.assertEqual(self.transcripts[-1]["role"], "interviewer")
        exported = (await self.client.get("/api/session/export")).text
        self.assertIn("说话人 23 · 用户语音 · 手动", exported)
        self.assertEqual(exported.count("说话人 1 ·"), 8)
        self.assertNotIn("说话人 24", exported)

    async def test_text_fallback_and_correction_scope_without_matching_audio(self):
        await self.start_tracking(engine="unavailable")
        self.assertEqual(self.c.speaker_mode, "text")
        await self.c.transcript({"text": "我主要做后端开发。"})
        await self.c.transcript({"text": "谢谢。"})
        self.assertIsNone(self.c.auto_task)
        await self.c.transcript({"text": "请自我介绍。"})
        self.assertEqual(len(await self.mark(2, "candidate")), 1)
        self.assertEqual(self.transcripts[0]["role_source"], "text")
        self.assertNotIn("speaker_id", self.transcripts[2])
        self.assertEqual((await self.f2()).status_code, 400)
        self.assertEqual((await self.client.post("/api/transcript/role",
            json={"id": "missing", "role": "auto"})).status_code, 404)
        self.assertEqual((await self.client.post("/api/transcript/role",
            json={"id": self.transcripts[0]["id"], "role": "invalid"})).status_code, 422)
        self.assertEqual((await self.client.post("/api/settings", json={"speaker_tracking": False})).status_code, 409)

    async def test_failing_model_does_not_stop_transcription(self):
        with patch("interview_copilot.speakers.download_extractor", side_effect=RuntimeError("private details")):
            await self.start_tracking(engine="download")
            await self.c.speaker_task
        self.assertEqual(self.c.speaker_mode, "text")
        self.assertNotIn("private details", str(self.c.snapshot()))
        await self.say("你会怎么优化？")
        await self.c.auto_task
        self.assertEqual(self.answers[0]["question"], "你会怎么优化？")
        self.assertTrue(self.c.session["listening"])

    async def test_forced_cut_does_not_join_non_interviewer_speech(self):
        model = await self.start_tracking()
        model.compute.side_effect = [[1, 0], [0, 1]]
        await self.say("你如何做压测？", continuation=True)
        await self.say("我在测试环境模拟并发。")
        await self.c.auto_task
        self.assertEqual([a["question"] for a in self.answers], ["你如何做压测？"])

    async def test_uncertain_short_voice_keeps_f2_but_skips_auto_answer(self):
        await self.start_tracking()
        await self.c.transcript({"text": "为什么？", "_speaker_pcm": b"\x80\x01" * 4000})
        self.assertEqual(self.transcripts[0]["role"], "unknown")
        self.assertIsNone(self.c.auto_task)
        await self.mark(0, "interviewer")
        self.assertEqual(self.transcripts[0]["question"], "为什么？")
        await self.mark(0, "auto")
        self.assertEqual(self.transcripts[0]["role"], "unknown")
        self.assertEqual((await self.f2()).status_code, 200)
        self.assertEqual(self.answers[0]["question"], "为什么？")

    async def test_correcting_latest_rejected_prompt_only_enables_manual_submission(self):
        model = await self.start_tracking()
        model.compute.return_value = [1, 0]
        await self.say("我先确认一下设备。")
        await self.say("请介绍一下项目。")
        self.assertIsNone(self.c.auto_task)
        self.assertEqual((await self.f2()).status_code, 400)
        await self.mark(1, "interviewer")
        self.assertIsNone(self.c.auto_task)
        self.assertEqual((await self.f2()).status_code, 200)
        self.assertEqual(self.answers[0]["question"], "请介绍一下项目。")
        await self.mark(0, "candidate")
        await self.mark(0, "interviewer")
        self.assertEqual((await self.f2()).status_code, 400)

    async def test_stop_cancels_model_preparation(self):
        waiting = asyncio.Event()
        async def load(_):
            await waiting.wait()
        with patch("interview_copilot.speakers.download_extractor", load):
            await self.start_tracking(engine="download")
            task = self.c.speaker_task
            self.assertEqual(self.c.speaker_mode, "loading")
            await self.client.post("/api/audio/stop")
            self.assertTrue(task.cancelled())
            self.assertEqual(self.c.speaker_mode, "off")
            self.assertIsNone(self.c.matcher)

    async def test_mic_auto_answers_question_only_and_keeps_raw_turns(self):
        await self.start(auto=True)
        await self.c.transcript({"text": "我们当时主要做中间件。"})
        await self.c.transcript({"text": "好的，嗯嗯。"})
        self.assertIsNone(self.c.auto_task)
        mixed = "那你们怎么优化的？我先做了压测。"
        await self.c.transcript({"text": mixed})
        await self.c.transcript({"text": "我主要负责后端。"})
        await self.c.auto_task
        self.assertEqual([t["role"] for t in self.transcripts], ["candidate", "unknown", "interviewer", "candidate"])
        self.assertEqual(self.transcripts[2]["text"], mixed)
        self.assertEqual(self.transcripts[2]["question"], "那你们怎么优化的？")
        self.assertEqual([a["question"] for a in self.answers], ["那你们怎么优化的？"])
        await self.c.transcript({"text": "为什么"})
        await self.c.auto_task
        self.assertEqual(self.answers[-1]["question"], "为什么")

    async def test_f2_uses_latest_prompt_even_with_auto_off_and_skips_acknowledgments(self):
        self.assertEqual((await self.f2()).status_code, 409)
        await self.start()
        for text in ("嗯嗯", "我先解释一下。"):
            await self.c.transcript({"text": text})
            self.assertEqual((await self.f2()).status_code, 400)
        for text in ("请介绍自己", "你是如何做测试的", "好的。", "我一般用单元测试。"):
            await self.c.transcript({"text": text})
        response = await self.f2()
        self.assertEqual(response.json()["id"], self.answers[0]["id"])
        self.assertEqual(self.answers[0]["question"], "你是如何做测试的")
        self.assertEqual((await self.f2()).status_code, 400)
        self.assertTrue(self.c.session["listening"])
        await self.c.transcript({"text": "缓存穿透"})
        self.assertEqual((await self.f2()).status_code, 200)
        self.assertEqual(self.answers[-1]["question"], "缓存穿透")

    async def test_f2_consumes_realtime_preview_once_and_keeps_next_item(self):
        await self.start(auto=True)
        await self.preview("请介绍自己", "first")
        self.assertIsNone(self.c.auto_task)
        self.assertFalse(self.transcripts)
        self.assertEqual((await self.f2()).status_code, 200)
        await self.preview("请介绍一下自己", "first")
        self.assertEqual((await self.f2()).status_code, 400)
        await self.preview("为什么离职", "second")
        await self.c.transcript({"text": "请简单介绍一下自己。", "item_id": "first"})
        self.assertIsNone(self.c.auto_task)
        self.assertEqual((await self.f2()).status_code, 200)
        await self.c.transcript({"text": "为什么离职？", "item_id": "second"})
        self.assertEqual([a["question"] for a in self.answers], ["请介绍自己", "为什么离职"])
        self.assertEqual(len(self.transcripts), 2)
        self.assertNotIn("item_id", self.transcripts[0])
        self.assertIsNone(self.c.auto_task)

    async def test_global_and_browser_f2_racing_the_auto_timer_emit_one_answer(self):
        await self.start(auto=True)
        await self.c.transcript({"text": "请你介绍一下项目"})
        timer = self.c.auto_task
        await self.preview("其中的难点是什么")
        await asyncio.to_thread(self.hotkey.call_args.args[0])
        await self.f2()
        await self.c.transcript({"text": "其中的难点是什么？"})
        self.assertTrue(timer.cancelled())
        self.assertEqual([a["question"] for a in self.answers], ["请你介绍一下项目 其中的难点是什么"])
        self.assertIsNone(self.c.auto_task)

    async def test_cuts_chunked_audio_once_and_waits_for_complete_text(self):
        await self.start(auto=True)
        await self.c.transcript({"text": "如果用户量翻倍", "continuation": True})
        self.c.audio.request_cut.return_value = True
        for _ in range(2):
            self.assertEqual((await self.f2()).json(), {"pending": True})
        self.c.audio.request_cut.assert_called_once()
        await self.c.transcript({"text": "你怎么保证稳定性"})
        self.assertIsNone(self.c.auto_task)
        self.assertFalse(self.answers)
        await self.c.transcript({"text": "", "endpoint": True, "manual_cut": True})
        self.assertEqual([a["question"] for a in self.answers], ["如果用户量翻倍 你怎么保证稳定性"])
        self.assertTrue(self.c.session["listening"])

    async def test_manual_cut_without_words_releases_next_question(self):
        await self.start()
        self.c.audio.request_cut.return_value = True
        await self.f2()
        await self.c.transcript({"text": "", "endpoint": True, "manual_cut": True})
        self.assertFalse(self.answers)
        self.assertFalse(self.c.live.cutting)
        self.c.audio.request_cut.return_value = False
        await self.c.transcript({"text": "请介绍下自己"})
        self.assertEqual((await self.f2()).status_code, 200)

    async def test_non_mic_keeps_playback_behavior_and_explicit_stop_releases_key(self):
        await self.start(auto=True, microphone=False)
        await self.c.transcript({"text": "我们当时主要做中间件。"})
        await self.c.auto_task
        self.assertEqual(len(self.answers), 1)
        self.assertNotIn("role", self.transcripts[0])
        self.c.audio.start.assert_called_once_with(2)
        await self.preview("如何处理超时")
        epoch = self.c.audio_epoch
        await self.client.post("/api/audio/stop")
        self.hotkey.return_value.stop.assert_called_once()
        await self.start()
        await self.c.transcript({"text": "旧话题"}, epoch)
        self.assertEqual((await self.f2()).status_code, 400)
        await self.c.transcript({"text": "请介绍新项目"})
        await self.c.hotkey_answer(epoch)
        self.assertEqual(len(self.answers), 1)

    async def test_no_key_retains_question_and_audio_error_cleans_up(self):
        await self.start()
        self.c.store.secrets.clear()
        await self.preview("你为什么来这里")
        self.assertIn("DeepSeek", (await self.f2()).json()["detail"])
        self.c.store.secrets["deepseek_key"] = "unused"
        self.assertEqual((await self.f2()).status_code, 200)
        await self.c.audio_event({"type": "status", "component": "audio", "state": "error"}, self.c.audio_epoch)
        self.hotkey.return_value.stop.assert_called_once()
        self.assertFalse(self.c.session["listening"])
        self.assertFalse(self.c.global_f2)
