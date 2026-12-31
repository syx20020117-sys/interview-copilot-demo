"""Integration checks with no live microphone, cloud calls or model download."""
import asyncio
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import httpx

from interview_copilot import speakers, voiceprint
from interview_copilot.app import create_app


# Alternating loud/soft 100 ms frames, not a real recording.
SAMPLE = (b"\x00\x04" * 1600 + b"\x80\x00" * 1600) * 40


class EnrollmentQualityTests(unittest.TestCase):
    def test_reject_silence_constant_noise_and_inconsistent_voices(self):
        extractor = Mock()
        for pcm in (bytes(256000), b"\x80\x02" * 128000, SAMPLE[:16000]):
            with self.assertRaises(speakers.EnrollmentError):
                speakers.enrollment_vector(extractor, pcm)
        extractor.compute.side_effect = [[1, 0], [0, 1]]
        with self.assertRaises(speakers.EnrollmentError):
            speakers.enrollment_vector(extractor, SAMPLE)

    def test_verification_checks_both_segments_and_live_thresholds(self):
        extractor = Mock(dim=2)
        for expected, scores, passed, labels in (
            ("self", [.9, .8], True, ["match", "match"]),
            ("self", [.9, .65], False, ["match", "uncertain"]),
            ("self", [.9, .58], False, ["match", "different"]),
            ("other", [.4, .5], True, ["different", "different"]),
            ("other", [.4, .65], False, ["different", "uncertain"]),
            ("other", [.4, .9], False, ["different", "match"]),
        ):
            with self.subTest(expected=expected, scores=scores):
                extractor.compute.side_effect = [[s, math.sqrt(1 - s*s)] for s in scores]
                result = speakers.verify_reference(extractor, SAMPLE, [1, 0], expected)
                self.assertEqual(result["passed"], passed)
                self.assertEqual([s["label"] for s in result["segments"]], labels)
                self.assertEqual(result["match_threshold"], speakers.SELF_MATCH)
                self.assertEqual(result["uncertain_threshold"], speakers.SELF_UNCERTAIN)
        with self.assertRaises(speakers.EnrollmentError):
            speakers.verify_reference(extractor, bytes(len(SAMPLE)), [1, 0], "self")

    def test_reference_never_drifts_or_claims_an_ambiguous_speaker(self):
        matcher = speakers.SpeakerMatcher(Mock(), 7, [1, 0])
        for similarity, expected in [(.9, 7), (.65, None), (.58, None)]:
            vector = [similarity, math.sqrt(1 - similarity**2)]
            self.assertEqual(matcher._match(vector, short=False), expected)
        # The last sample is close to the confirmed turn, even though it is
        # below the enrollment threshold. A distinct voice at the same score
        # against the reference should still be able to join the interview.
        self.assertEqual(len(matcher.voices), 1)
        self.assertEqual(matcher._match([.58, -math.sqrt(1 - .58**2)], short=False), 8)
        self.assertEqual(matcher.voices[7], ([1, 0], 1))


@unittest.skipUnless(sys.platform == "win32", "Tests the real Windows DPAPI boundary")
class PersonalVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.record = self.enterContext(patch("interview_copilot.enrollment.record_sample", return_value=SAMPLE))
        self.model = Mock(dim=2)
        self.model.compute.return_value = [1, 0]
        self.enterContext(patch("interview_copilot.speakers.speaker_engine", return_value="ready"))
        self.enterContext(patch("interview_copilot.speakers.load_cached_extractor", return_value=self.model))
        self.enterContext(patch("interview_copilot.app.AnswerHotkey")).return_value.start.return_value = False
        self.body = {"device_id": 2, "microphone": True}
        await self.open_app()

    async def open_app(self):
        app = create_app(self.root, "test-voice")
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.c = app.state.controller
        self.c.audio = Mock()
        self.c.audio.status.return_value = {"listening": self.c.session["listening"]}
        origin = "http://127.0.0.1:8765"
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin, headers={"Origin": origin},
            cookies={"interview_session": "test-voice"}))

    async def start(self, tracking=True):
        self.c.audio.status.return_value = {"listening": True}
        r = await self.client.post("/api/audio/start", json={**self.body, "speaker_tracking": tracking})
        self.assertEqual(r.status_code, 200, r.text)

    async def enroll(self):
        r = await self.client.post("/api/voiceprint", json=self.body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["saved"])

    async def test_reuse_on_new_process_and_profile_filter_first_question_and_allow_override(self):
        await self.enroll()
        self.c.audio.start.assert_not_called()
        self.assertEqual(self.c.session["transcripts"], [])
        self.assertTrue(self.c.voiceprint_status()["saved"])
        profile = self.c.store.save_profile({"name": "另一个岗位"})
        self.c.store.activate(profile["id"])
        await self.c.close()
        await self.open_app()
        await self.start()
        self.assertTrue(self.c.voiceprint_status()["active"])
        self.c.store.state["settings"]["auto_answer"] = True
        await self.c.transcript({"text": "你是怎么实现的？", "_speaker_pcm": SAMPLE})
        first = self.c.session["transcripts"][0]
        self.assertEqual((first["role"], first["role_source"]), ("candidate", "enrolled"))
        self.assertIsNone(self.c.auto_task)
        self.assertFalse(self.c.live.pending)
        self.assertFalse(self.c.live.manual_question())
        self.model.compute.return_value = [0, 1]
        await self.c.transcript({"text": "如何优化接口？", "_speaker_pcm": SAMPLE})
        self.assertEqual(self.c.live.pending, "如何优化接口？")
        await self.c.update_role(first["id"], "interviewer")
        self.assertEqual(first["role_source"], "manual")
        await self.c.update_role(first["id"], "auto")
        self.assertEqual((first["role"], first["role_source"]), ("candidate", "enrolled"))
        self.assertNotIn("vector", json.dumps(self.c.snapshot()))
        self.assertNotIn("_speaker_pcm", (self.root / "current-session.json").read_text("utf-8"))
        self.assertEqual((await self.client.delete("/api/voiceprint")).status_code, 409)
        await self.client.post("/api/audio/stop")
        self.assertEqual((await self.client.delete("/api/voiceprint")).json(), {"saved": False})
        self.assertFalse(voiceprint.exists(self.root))
        await self.start()
        self.assertIsNone(self.c.matcher.self_id)

    async def test_requires_explicit_mic_and_exclusive_capture(self):
        for payload in ({}, {"device_id": 2}, {**self.body, "microphone": False}, {"microphone": True}):
            self.assertEqual((await self.client.post("/api/voiceprint", json=payload)).status_code, 422)
        await self.start()
        self.assertEqual((await self.client.post("/api/voiceprint", json=self.body)).status_code, 409)
        self.record.assert_not_called()

    async def test_independent_verification_preserves_saved_voiceprint(self):
        url = "/api/voiceprint/test"
        body = {**self.body, "expected": "self"}
        self.assertEqual((await self.client.post(url, json=body)).status_code, 400)
        self.record.assert_not_called()
        await self.enroll()
        original = (self.root / "voiceprint.dpapi").read_bytes()
        response = await self.client.post(url, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["passed"])
        self.model.compute.return_value = [0, 1]
        result = await self.client.post(url, json={**body, "expected": "other"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["passed"])
        self.assertFalse((await self.client.post(url, json=body)).json()["passed"])
        self.assertEqual((self.root / "voiceprint.dpapi").read_bytes(), original)
        self.assertEqual(self.c.session["transcripts"], [])
        self.c.audio.start.assert_not_called()
        self.assertEqual(self.record.call_count, 4)
        self.assertEqual((await self.client.post(url, json={**body, "expected": "invalid"})).status_code, 422)
        await self.start()
        self.assertEqual((await self.client.post(url, json=body)).status_code, 409)

    async def test_cancel_verification_leaves_saved_reference_untouched(self):
        await self.enroll()
        original = (self.root / "voiceprint.dpapi").read_bytes()
        entered = threading.Event()

        def block(device_id, cancel):
            entered.set()
            cancel.wait(3)
            return SAMPLE

        self.record.side_effect = block
        task = asyncio.create_task(self.client.post("/api/voiceprint/test", json={**self.body, "expected": "self"}))
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        self.assertEqual((await self.client.delete("/api/voiceprint")).status_code, 409)
        await self.client.post("/api/voiceprint/cancel")
        self.assertEqual((await task).json(), {"cancelled": True})
        self.assertEqual(self.c.voiceprint_status()["phase"], "idle")
        self.assertEqual((self.root / "voiceprint.dpapi").read_bytes(), original)

    async def test_cancel_and_failed_replacement_do_not_overwrite(self):
        await self.enroll()
        self.record.return_value = bytes(len(SAMPLE))
        self.assertEqual((await self.client.post("/api/voiceprint", json=self.body)).status_code, 400)
        entered = threading.Event()

        def block(device_id, cancel):
            entered.set()
            cancel.wait(3)
            return SAMPLE

        self.record.side_effect = block
        task = asyncio.create_task(self.client.post("/api/voiceprint", json=self.body))
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        self.assertEqual(self.c.voiceprint_status()["phase"], "recording")
        self.assertEqual((await self.client.post("/api/audio/start", json=self.body)).status_code, 409)
        self.assertEqual((await self.client.post("/api/voiceprint", json=self.body)).status_code, 409)
        await self.client.post("/api/voiceprint/cancel")
        self.assertTrue((await task).json()["cancelled"])
        self.assertEqual(self.c.voiceprint_status()["phase"], "idle")
        self.assertEqual(voiceprint.load(self.root), [1, 0])

    async def test_disabled_tracking_and_corrupt_file_never_break_interview(self):
        (self.root / "voiceprint.dpapi").write_bytes(b"broken")
        await self.start(tracking=False)
        self.assertIsNone(self.c.matcher)
        await self.client.post("/api/audio/stop")
        await self.start()
        self.assertEqual(self.c.speaker_mode, "voice")
        self.assertFalse(self.c.voiceprint_status()["active"])
