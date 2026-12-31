"""Deterministic event order tests. No microphone, ASR service or model requests."""
import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from interview_copilot.app import Controller
from interview_copilot.live_question import LiveQuestion
from interview_copilot.storage import Store


async def fake_stream(*_):
    yield "回答"


class RealtimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("interview_copilot.app.intelligence.stream_answer", fake_stream))
        c = self.c = Controller(Store(Path(root)))
        self.addAsyncCleanup(c.close)
        c.audio = Mock()
        c.audio.request_cut.return_value = False
        c.audio.activity_snapshot.return_value = None
        c.store.state["settings"].update(asr_provider="qwen", auto_answer=True, qwen_quiet_ms=400)
        c.store.secrets["deepseek_key"] = "unused"
        c.live = LiveQuestion(microphone=True)
        c.session["listening"] = True
        self.answers = c.session["answers"]

    def enable_voice(self):
        c = self.c
        c.live = LiveQuestion(microphone=True, speaker_tracking=True)
        c.speaker_mode = "voice"
        c.session["transcripts"].append(dict(id="prior", role="interviewer", speaker_id=2,
                                             role_source="voice", text="我是面试官。"))
        c.matcher = Mock(self_id=1, numbers={1: 1, 2: 2})
        c.matcher.preview_identify.side_effect = lambda sample: sample
        c.matcher.identify.side_effect = lambda sample, **_: sample
        c.audio.preview_pcm.side_effect = lambda item: 2 if item == "a" else 1
        c.audio.recent_pcm.return_value = 1

    async def preview(self, text, item="a", age=0):
        await self.c.audio_event(dict(type="transcript_partial", item_id=item, text=text), self.c.audio_epoch)
        if item in self.c.live.previews:
            self.c.live.previews[item].since -= age

    async def tick(self, silence, **extra):
        await self.c.audio_event(dict(type="speech_activity", silence_ms=silence, **extra), self.c.audio_epoch)

    async def final(self, text, item="a", **extra):
        await self.c.transcript(dict(text=text, provider="qwen", item_id=item, **extra))

    async def wait_voice(self):
        if self.c.voice_task:
            await asyncio.wait_for(self.c.voice_task, 2)

    def questions(self):
        return [a["question"] for a in self.answers]

    async def test_cloud_endpoint_submits_verified_question_over_room_noise(self):
        self.enable_voice()
        await self.tick(0)
        await self.final("嗯，你对电机的这个可靠性测试？", _speaker_pcm=2, speech_endpoint=True)
        self.assertFalse(self.answers)
        await self.final("呃，了解怎么样了？", "b", _speaker_pcm=2, speech_endpoint=True)
        self.assertEqual(len(self.answers), 1)
        self.assertIn("电机", self.questions()[0])
        await self.tick(400)
        self.assertEqual(len(self.answers), 1)

    async def test_mixed_voice_recovers_only_independently_matched_prefix(self):
        self.enable_voice()
        self.c.matcher.identify.side_effect = lambda *_a, **_kw: 1
        self.c.matcher.preview_identify.side_effect = lambda pcm: 2 if pcm.startswith(b"host") else 1
        text = "啊，做过寿命类的测试吗？寿命测试我也做过。"
        await self.final(text, _speaker_pcm=b"host" + bytes(100000), speech_endpoint=True)
        self.assertEqual(self.questions(), ["做过寿命类的测试吗？"])
        self.assertEqual(self.c.session["transcripts"][-1]["role"], "candidate")
        await self.final(text, "b", _speaker_pcm=b"candidate", speech_endpoint=True)
        await self.tick(400)
        self.assertEqual(len(self.answers), 1)

    async def test_unknown_voice_card_never_promotes_voice_or_calls_cloud(self):
        self.enable_voice()
        self.c.matcher.identify.side_effect = lambda *_a, **_kw: None
        self.c.store.state["profiles"][0]["materials"] = "【速答｜浸泡 多久】\n按目标工况确定时间。"
        with patch("interview_copilot.app.intelligence.stream_answer") as stream:
            await self.final("浸泡测试是测多久的？", _speaker_pcm=b"uncertain", speech_endpoint=True)
            await self.c.answer_task
            self.assertEqual(self.answers[0]["text"], "按目标工况确定时间。")
            self.assertEqual(self.c.session["transcripts"][-1]["role"], "unknown")
            await self.final("你怎么做跌落测试？", "c", _speaker_pcm=b"uncertain", speech_endpoint=True)
            await self.tick(400)
            self.assertEqual(len(self.answers), 1)
            stream.assert_not_called()

    async def test_reverse_question_after_interviewer_invitation_not_answered(self):
        self.enable_voice()
        await self.final("我想问一下这边的可靠性测试，目前的重点是哪些产品？",
                         _speaker_pcm=2, speech_endpoint=True)
        await self.tick(400)
        self.assertFalse(self.answers)

    async def test_shortest_configured_pause_releases_stable_preview(self):
        self.c.store.state["settings"]["qwen_quiet_ms"] = 300
        await self.preview("你怎么处理缓存穿透？", age=.25)
        await self.tick(200)
        self.assertFalse(self.answers)
        await self.tick(300)
        self.assertEqual(self.questions(), ["你怎么处理缓存穿透？"])

    async def test_configured_pause_restarts_after_supplement(self):
        self.c.store.state["settings"]["qwen_quiet_ms"] = 1200
        await self.preview("你怎么测抓取力？", age=.3)
        await self.tick(1100)
        await self.tick(0)
        await self.preview("你怎么测抓取力，尤其是", age=.3)
        await self.tick(1500)
        self.assertFalse(self.answers)
        await self.tick(0)
        await self.preview("你怎么测抓取力，尤其是稳定力？", age=.3)
        await self.tick(1100)
        self.assertFalse(self.answers)
        await self.tick(1200)
        self.assertEqual(self.questions(), ["你怎么测抓取力，尤其是稳定力？"])

    async def test_split_request_is_reassembled_before_answering(self):
        await self.final("请介绍一下你最近参与的")
        await self.tick(1000)
        self.assertFalse(self.answers)
        await self.tick(0)
        await self.final("自动化测试项目。", "b")
        await self.tick(400)
        self.assertEqual(self.questions(), ["请介绍一下你最近参与的 自动化测试项目。"])
        await self.c.answer_task
        await self.tick(0)
        await self.final("你之前做过的项目里", "c")
        await self.final("最有挑战性的是什么？", "d")
        await self.tick(400)
        self.assertIn("项目里 最有挑战性", self.questions()[-1])

    async def test_fragment_is_not_shared_across_speakers_or_skip(self):
        self.enable_voice()
        self.c.matcher.numbers[3] = 3
        self.c.audio.recent_pcm.return_value = None
        await self.final("请介绍一下你最近参与的", _speaker_pcm=2)
        await self.final("你怎么排查超时？", "b", _speaker_pcm=3)
        await self.tick(400)
        self.assertEqual(self.questions(), ["你怎么排查超时？"])
        await self.c.answer_task
        await self.final("请介绍一下你最近参与的", "c", _speaker_pcm=2)
        await self.c.cancel_auto()
        await self.final("自动化测试项目。", "d", _speaker_pcm=2)
        self.assertEqual(len(self.answers), 1)

    async def test_short_followup_needs_a_prior_turn_by_the_same_interviewer(self):
        self.enable_voice()
        self.c.audio.recent_pcm.return_value = None
        await self.final("展开说说", _speaker_pcm=2)
        await self.tick(400)
        self.assertFalse(self.answers)
        await self.final("你怎么排查超时？", "b", _speaker_pcm=2)
        await self.c.answer_task
        await self.final("再详细一点", "c", _speaker_pcm=1)
        self.assertEqual(len(self.answers), 1)
        await self.final("展开说说", "d", _speaker_pcm=2)
        self.assertEqual(self.questions(), ["你怎么排查超时？", "展开说说"])

    async def test_longest_configured_pause_applies_to_preview_and_final(self):
        self.c.store.state["settings"]["qwen_quiet_ms"] = 3000
        await self.preview("你怎么排查故障？", age=.25)
        await self.tick(400)
        await self.tick(800)
        self.assertFalse(self.answers)
        await self.final("你怎么排查故障？")
        await self.tick(2900)
        self.assertFalse(self.answers)
        await self.tick(3000)
        self.assertEqual(self.questions(), ["你怎么排查故障？"])

    async def test_late_verified_final_cannot_reuse_a_short_pause(self):
        self.c.store.state["settings"]["qwen_quiet_ms"] = 1200
        self.enable_voice()
        self.c.audio.recent_pcm.return_value = None
        await self.tick(800, packet_seq=9, speech_seq=1)
        await self.tick(0, packet_seq=10, speech_seq=10)
        await self.final("你用过哪些控制器？", _speaker_pcm=2)
        self.assertFalse(self.answers)
        await self.c.finish_question()
        self.assertEqual(self.questions(), ["你用过哪些控制器？"])

    async def test_fourth_quiet_packet_dispatches_once_without_final(self):
        await self.preview("你怎么处理缓存穿透", age=.25)
        for silence in (100, 200, 300):
            await self.tick(silence)
        self.assertFalse(self.answers)
        await self.tick(400)
        self.assertEqual(self.questions(), ["你怎么处理缓存穿透"])
        await self.tick(500)
        await self.preview("你怎么处理缓存击穿？")
        await self.final("你怎么处理缓存击穿？")
        self.assertEqual(len(self.answers), 1)
        self.assertEqual(self.c.session["transcripts"][-1]["text"], "你怎么处理缓存击穿？")
        self.assertIsNone(self.c.auto_task)

    async def test_corrected_preview_and_final_share_identity_and_preserve_raw_turn(self):
        self.c.store.state["settings"]["asr_vocabulary"] = "robotics"
        before = "罗斯库的命令有哪些？"
        after = "ROS 2的命令有哪些？"
        await self.preview(before, age=.25)
        self.assertEqual(self.c.live.partial, after)
        await self.tick(400)
        await self.final(before)
        self.assertEqual(self.questions(), [after])
        turn = self.c.session["transcripts"][-1]
        self.assertEqual(turn["text"], after)
        self.assertEqual(turn["original_text"], before)
        self.assertNotIn("original_text", self.answers[0])

    async def test_reliability_f2_uses_corrected_question_and_retains_raw_final(self):
        self.c.store.state["settings"].update(auto_answer=False, asr_vocabulary="reliability")
        raw = "赛摩和飞摩的产品怎么做可靠性测试？"
        corrected = "赛模和飞模的产品怎么做可靠性测试？"
        await self.preview(raw, age=.3)
        self.assertEqual(self.c.live.partial, corrected)
        await self.c.finish_question()
        await self.final(raw)
        self.assertEqual(self.questions(), [corrected])
        turn = self.c.session["transcripts"][-1]
        self.assertEqual((turn["text"], turn["original_text"]), (corrected, raw))

    async def test_local_alias_f2_is_single_pass_without_automatic_answer(self):
        self.c.store.state["settings"].update(auto_answer=False, asr_aliases="小关节=模组A\n模组A=模组B")
        await self.preview("小关节如何测试？", age=.3)
        await self.c.finish_question()
        await self.final("小关节如何测试？")
        self.assertEqual(self.questions(), ["模组A如何测试？"])
        self.assertEqual(self.c.session["transcripts"][-1]["original_text"], "小关节如何测试？")

    async def test_corrected_candidate_remains_excluded(self):
        self.enable_voice()
        self.c.store.state["settings"]["asr_vocabulary"] = "robotics"
        await self.tick(400)
        await self.final("罗斯库的命令有哪些？", _speaker_pcm=1)
        self.assertFalse(self.answers)
        self.assertEqual(self.c.overlay_snapshot()["user_text"], "ROS 2的命令有哪些？")

    async def test_correction_restarts_only_text_timer(self):
        await self.preview("你怎么处理缓存穿透", age=.25)
        await self.tick(300)
        await self.preview("你怎么处理缓存击穿")
        await self.tick(400)
        self.assertFalse(self.answers)
        self.c.live.previews["a"].since -= .21
        await self.preview("你怎么处理 缓存击穿？")
        self.assertEqual(self.questions(), ["你怎么处理 缓存击穿？"])

    async def test_half_sentence_and_retracted_preview_do_not_submit(self):
        await self.preview("你怎么处理缓存穿透", age=.3)
        await self.preview("你会怎么？")
        await self.tick(500)
        await self.final("你会怎么？")
        self.assertFalse(self.answers)
        await self.final("请介绍一下你负责的项目。", "b")
        self.assertEqual(self.questions(), ["请介绍一下你负责的项目。"])

    async def test_final_uses_silence_already_observed_and_no_timer(self):
        await self.tick(300)
        await self.final("请你做一个自我介绍。")
        self.assertFalse(self.answers)
        self.assertIsNone(self.c.auto_task)
        await self.tick(400)
        self.assertEqual(len(self.answers), 1)
        await self.c.answer_task
        await self.final("你有什么项目经验？", "b")
        self.assertEqual(len(self.answers), 2)

    async def test_resume_waits_for_new_words_and_merges_followup(self):
        await self.preview("你负责什么？", age=.25)
        await self.tick(300)
        await self.tick(0)
        await self.tick(0)
        await self.tick(400)
        self.assertFalse(self.answers)
        await self.preview("你如何", "b")
        await self.final("你负责什么？")
        self.assertFalse(self.answers)
        await self.preview("你如何排查故障？", "b", age=.25)
        await self.tick(500)
        self.assertEqual(self.questions(), ["你负责什么？ 你如何排查故障？"])

    async def test_skip_and_stop_invalidate_pending_without_replaying_final(self):
        await self.preview("你怎么排查故障？", age=.3)
        await self.c.cancel_auto()
        await self.final("你怎么排查故障？")
        await self.tick(400)
        self.assertFalse(self.answers)
        epoch = self.c.audio_epoch
        await self.c.stop_audio()
        await self.c.transcript(dict(text="你负责什么？"), epoch)
        self.assertFalse(self.answers)

    async def test_newer_captured_activity_vetoes_backlogged_silence(self):
        await self.preview("你能介绍一下你的项目吗？", age=.25)
        self.c.audio.activity_snapshot.return_value = dict(packet_seq=9, speech_seq=9, silence_ms=0)
        await self.tick(400, packet_seq=8, speech_seq=1)
        self.assertFalse(self.answers)
        self.assertEqual(self.c.live.silence_ms, 0)

    async def test_self_on_next_item_consumes_only_previous_preview(self):
        self.enable_voice()
        await self.preview("你有没有接触过 EtherCAT？")
        await self.wait_voice()
        await self.preview("我之前参加过比赛", "b")
        await self.tick(0)
        await self.wait_voice()
        self.assertEqual(self.questions(), ["你有没有接触过 EtherCAT？"])
        self.assertEqual(self.c.live.partial_id, "b")
        await self.final("你接触过 EtherCAT 吗？", _speaker_pcm=2)
        self.assertEqual(self.c.live.partial_id, "b")
        await self.final("我之前参加过比赛。", "b", _speaker_pcm=1)
        await self.tick(400)
        self.assertEqual(len(self.answers), 1)

    async def test_self_on_same_item_selects_only_interviewer_prefix(self):
        self.enable_voice()
        await self.preview("你有没有接触过 EtherCAT")
        await self.wait_voice()
        await self.preview("你有没有接触过 EtherCAT我之前参加比赛的时候")
        await self.tick(0)
        await self.wait_voice()
        self.assertEqual(self.questions(), ["你有没有接触过 EtherCAT"])

    async def test_enrolled_self_final_flushes_previous_even_before_silence(self):
        self.enable_voice()
        await self.final("你负责什么？", _speaker_pcm=2)
        await self.final("我是做前端的。", "b", _speaker_pcm=1)
        self.assertEqual(self.questions(), ["你负责什么？"])

    async def test_unknown_preview_voice_retried_and_self_never_submitted(self):
        self.enable_voice()
        self.c.audio.preview_pcm.side_effect = [None, 2, 1]
        await self.preview("你为什么选择 Redis？", age=.3)
        await self.wait_voice()
        await self.tick(400)
        self.assertFalse(self.answers)
        self.c.live.previews["a"].retry_at = 0
        await self.tick(500)
        await self.wait_voice()
        self.assertEqual(len(self.answers), 1)
        await self.preview("你能再说一遍吗？", "b", age=.3)
        await self.wait_voice()
        await self.tick(600)
        self.assertEqual(len(self.answers), 1)

    async def test_f2_silence_and_final_race_only_dispatch_once(self):
        await self.preview("请介绍一下你的项目", age=.3)
        results = await asyncio.gather(self.tick(400), self.c.finish_question(),
                                       self.final("请介绍一下你的项目。"), return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                self.assertIsInstance(result, HTTPException)
                self.assertEqual(result.status_code, 400)
        self.assertEqual(len(self.answers), 1)
        self.assertFalse(self.c.live_queue)

    async def test_voice_inference_does_not_block_skip_or_revive_stale_draft(self):
        self.enable_voice()
        started, release = threading.Event(), threading.Event()

        def blocked(sample):
            started.set()
            release.wait(2)
            return sample

        self.c.matcher.preview_identify.side_effect = blocked
        await self.preview("你如何处理超时？", age=.3)
        self.assertTrue(await asyncio.to_thread(started.wait, 1))
        try:
            async with asyncio.timeout(.5):
                async with self.c.control_lock:
                    await self.c.cancel_auto()
        finally:
            release.set()
        await self.wait_voice()
        await self.tick(400)
        self.assertFalse(self.answers)

    async def test_setup_then_task_and_announced_list(self):
        await self.final("如果给你一个陌生的主站。")
        await self.tick(500)
        self.assertFalse(self.answers)
        await self.preview("你会如何测试？", "b", age=.25)
        await self.tick(600)
        self.assertEqual(self.questions(), ["如果给你一个陌生的主站。 你会如何测试？"])
        await self.c.answer_task
        await self.final("我有两个问题。第一，为什么用 Redis？", "c")
        self.assertEqual(len(self.answers), 1)
        await self.preview("第二，怎么解决超时？", "d", age=.3)
        await self.tick(700)
        self.assertEqual(self.questions()[-1], "我有两个问题。第一，为什么用 Redis？ 第二，怎么解决超时？")

    async def test_unidentified_item_requires_final_and_auto_off_keeps_f2(self):
        await self.preview("你负责什么？", None)
        await self.tick(500)
        self.assertFalse(self.answers)
        await self.final("你负责什么？", None)
        self.assertEqual(len(self.answers), 1)
        await self.c.answer_task
        self.c.store.state["settings"]["auto_answer"] = False
        await self.preview("你怎么解决问题？", "b", age=.3)
        await self.tick(600)
        self.assertEqual(len(self.answers), 1)
        await self.c.finish_question()
        self.assertEqual(len(self.answers), 2)

    async def test_one_noisy_packet_resets_silence_without_requiring_another_word(self):
        await self.preview("你怎么解决超时？", age=.3)
        for silence in (100, 200, 300, 0, 100, 200, 300):
            await self.tick(silence)
        self.assertFalse(self.answers)
        await self.tick(400)
        self.assertEqual(self.questions(), ["你怎么解决超时？"])

    async def test_same_item_final_changes_voice_to_self(self):
        self.enable_voice()
        await self.preview("你负责什么？")
        await self.wait_voice()
        await self.final("你负责什么？我负责伺服驱动。", _speaker_pcm=1)
        self.assertEqual(self.questions(), ["你负责什么？"])
        self.assertEqual(self.c.session["transcripts"][-1]["role"], "candidate")

    async def test_f2_with_previous_unfinalized_item_keeps_reply_visible(self):
        self.enable_voice()
        await self.preview("你负责什么？")
        await self.wait_voice()
        await self.preview("我之前负责驱动", "b")
        await self.c.finish_question()
        self.assertEqual(self.questions(), ["你负责什么？"])
        self.assertEqual(self.c.live.partial_id, "b")
        await self.final("你负责什么？", _speaker_pcm=2)
        await self.tick(400)
        self.assertEqual(len(self.answers), 1)

    async def test_added_question_in_final_queues_only_new_part(self):
        release = asyncio.Event()

        async def stream(*_):
            yield "开始"
            await release.wait()

        self.enterContext(patch("interview_copilot.app.intelligence.stream_answer", stream))
        await self.preview("你负责什么？", age=.25)
        await self.tick(400)
        await self.final("你负责什么？还有，你如何排查超时？")
        await self.tick(500)
        self.assertEqual(len(self.c.live_queue), 1)
        followup = self.c.live_queue[0].text
        self.assertIn("如何排查超时", followup)
        self.assertNotIn("负责什么", followup)
        release.set()
        await self.c.answer_task
        self.assertEqual(self.questions(), ["你负责什么？", followup])

    async def test_manual_role_veto_and_ordinary_candidate_are_not_self_hits(self):
        self.enable_voice()
        self.c.session["transcripts"].append(
            dict(id="other", role="candidate", speaker_id=3, role_source="manual", text="我来回答。"))
        self.c.audio.recent_pcm.return_value = 3
        await self.preview("你怎么排查问题？", age=.25)
        await self.wait_voice()
        await self.tick(0)
        await self.wait_voice()
        self.assertFalse(self.answers)
        await self.c.update_role("prior", "candidate")
        await self.tick(400)
        self.assertFalse(self.answers)

    async def test_dispatch_failure_does_not_retry_every_tick(self):
        from unittest.mock import AsyncMock
        self.c.dispatch_live = AsyncMock(side_effect=RuntimeError("offline"))
        await self.preview("你怎么处理缓存穿透", age=.3)
        for silence in range(400, 1100, 100):
            await self.tick(silence)
        self.c.dispatch_live.assert_awaited_once()
        self.assertTrue(self.c.live.stable_text)

    async def test_long_example_waits_for_object_and_keeps_board_context(self):
        prefix = "关于这个定位板，你在测试工作中有没有涉及到"
        for part in ("像", "像一些检。", "像一些简单的，像拍一些贴片零件啊。", "比如贴片，或者生产线。"):
            await self.preview(prefix + part, age=.6)
            await self.tick(500)
            self.assertFalse(self.answers, part)
        question = prefix + "像一些简单的，像拍一些贴片零件啊，或者生产线这种工作吗？"
        await self.preview(question, age=.25)
        await self.tick(400)
        await self.final(question + "我之前参加过比赛。")
        self.assertEqual(self.questions(), [question.replace("拍一些贴片零件", "焊接贴片元件")])
        self.assertEqual(self.c.session["transcripts"][-1]["text"], question + "我之前参加过比赛。")

    async def test_repeated_known_candidate_closes_verified_question_without_enrollment(self):
        self.enable_voice()
        self.c.matcher.self_id = None
        self.c.session["transcripts"].append(
            dict(id="other", role="candidate", speaker_id=3, role_source="voice", text="我主要负责驱动。"))
        self.c.audio.recent_pcm.return_value = 3
        await self.preview("你是怎么处理报警的？", age=.3)
        await self.wait_voice()
        await self.tick(0, packet_seq=10, speech_seq=10)
        await self.wait_voice()
        self.assertFalse(self.answers)
        self.c.live.next_voice_check = 0
        await self.tick(0, packet_seq=13, speech_seq=10)
        await self.wait_voice()
        self.assertEqual(self.questions(), ["你是怎么处理报警的？"])
        await self.final("你是怎么处理报警的？我会先看日志。", _speaker_pcm=2)
        self.assertEqual(len(self.answers), 1)
        self.assertFalse(any(t.get("self_match") for t in self.c.session["transcripts"]))

    async def test_temporary_candidate_cannot_override_unfinished_list_or_unstable_text(self):
        self.enable_voice()
        await self.preview("你怎么调试？")
        await self.wait_voice()
        await self.c.check_activity(handover=True)
        self.assertFalse(self.answers)
        await self.final("我有两个问题，第一，你怎么调试？", _speaker_pcm=2)
        await self.c.check_activity(handover=True)
        self.assertFalse(self.answers)

    async def test_verified_final_arriving_just_after_pause_can_still_submit(self):
        self.enable_voice()
        self.c.audio.recent_pcm.return_value = None
        await self.tick(400, packet_seq=13, speech_seq=1)
        await self.tick(0, packet_seq=14, speech_seq=14)
        await self.final("你用过哪些控制器？", _speaker_pcm=2)
        self.assertEqual(self.questions(), ["你用过哪些控制器？"])
        await self.tick(400, packet_seq=20, speech_seq=14)
        await self.tick(0, packet_seq=25, speech_seq=21)
        await self.final("有哪些测试方法？", "b", _speaker_pcm=2)
        self.assertEqual(len(self.answers), 1)

    async def test_temporary_match_cannot_preempt_unverified_text_question(self):
        self.enable_voice()
        await self.final("你用过哪些控制器？")
        await self.c.check_activity(handover=True)
        self.assertFalse(self.answers)
        await self.tick(400)
        self.assertEqual(self.questions(), ["你用过哪些控制器？"])

    async def test_unrecognized_vocabulary_echo_is_not_a_topic(self):
        await self.preview("…", age=.4)
        await self.tick(400)
        await self.final("（本段未识别）")
        self.assertFalse(self.answers)
        self.assertFalse(self.c.live.manual_question())

    async def test_playback_f2_does_not_consume_a_masked_vocabulary_echo(self):
        self.c.live = LiveQuestion()
        self.c.store.state["settings"].update(auto_answer=False, asr_vocabulary="reliability")
        await self.preview("…")
        with self.assertRaises(HTTPException) as error:
            await self.c.finish_question()
        self.assertEqual(error.exception.status_code, 400)
        await self.final("盐雾测试怎么做？")
        await self.preview("…", "b")
        await self.c.finish_question()
        self.assertEqual(self.questions(), ["盐雾测试怎么做？"])
        await self.final("你做过老化测试吗？", "b")
        self.assertEqual(self.c.live.manual_question(), "你做过老化测试吗？")

    async def test_protocol_echo_does_not_create_second_answer_but_followup_does(self):
        self.enable_voice()
        await self.tick(400)
        await self.final("那么，粉欧粉或者一个碳粉，这种你有接触过吗？", _speaker_pcm=2)
        await self.c.answer_task
        await self.final("就是像eclipse和can open那这种，你听过吗？啊，can open。", "b", _speaker_pcm=2)
        self.assertEqual(self.questions(), ["那么，CANopen或者EtherCAT，这种你有接触过吗？"])
        await self.final("CANopen 和 EtherCAT 的区别是什么？", "c", _speaker_pcm=2)
        self.assertEqual(len(self.answers), 2)

    async def test_protocol_repetition_after_failure_is_not_suppressed(self):
        self.enable_voice()
        await self.tick(400)
        await self.final("你听过 CANopen 吗？", _speaker_pcm=2)
        await self.c.answer_task
        self.answers[-1]["status"] = "error"
        await self.final("你听过 CANopen 吗？", "b", _speaker_pcm=2)
        self.assertEqual(len(self.answers), 2)

    async def test_protocol_repetition_with_a_filler_and_pause_is_one_question(self):
        self.enable_voice()
        await self.tick(400)
        await self.final("粉欧粉啊，或者一个碳粉这种，你有接触过吗？", _speaker_pcm=2)
        await self.c.answer_task
        await self.final("就是像eclipse和can open那这种，你听过吗？", "b", _speaker_pcm=2)
        self.assertEqual(self.questions(), ["CANopen或者EtherCAT这种，你有接触过吗？"])
        await self.final("那你用过 CANopen 和 EtherCAT 吗？", "c", _speaker_pcm=2)
        self.assertEqual(len(self.answers), 2)
