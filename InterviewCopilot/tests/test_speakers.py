"""Offline regression checks. No microphone, model download, or account needed."""
from array import array
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx

from interview_copilot import speakers


class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.matcher = speakers.SpeakerMatcher(self.model, 3)

    def sample(self, vector, seconds=2):
        self.model.compute.return_value = vector
        pcm = array("h", [600, -600] * int(seconds * 8000)).tobytes()
        return self.matcher.identify(pcm)

    def test_alternating_voices_and_short_replies(self):
        self.assertIsNone(self.sample([1, 0], .5))
        self.assertEqual(self.sample([10, 0]), 3)
        self.assertEqual(self.sample([0, 5]), 4)
        self.assertEqual(self.sample([5, 1]), 3)
        self.assertEqual(self.sample([0, 3], .5), 4)
        self.assertIsNone(self.sample([1, 1.05]))  # Ambiguous between both voices.
        self.assertEqual(len(self.matcher.voices), 2)

    def test_preview_identifies_known_voices_without_learning_or_numbering(self):
        pcm = array("h", [600, -600] * 16000).tobytes()
        self.assertIsNone(self.matcher.preview_identify(pcm))
        self.matcher = speakers.SpeakerMatcher(self.model, 3, [1, 0, 0])
        self.assertEqual(self.sample([0, 1, 0]), 4)
        state = (self.matcher.voices.copy(), self.matcher._last_confirmed.copy(),
                 self.matcher.numbers.copy(), self.matcher.next_id)
        for vector, expected in (([1, 0, 0], 3), ([0, .9, .1], 4),
                                 ([0, 0, 1], None), ([1, 1, 0], None),
                                 ([.65, 0, .76], None), ([0, .5, .86], None)):
            with self.subTest(vector=vector):
                self.model.compute.return_value = vector
                self.assertEqual(self.matcher.preview_identify(pcm), expected)
        self.model.compute.return_value = [0, 1, 0]
        self.assertIsNone(self.matcher.preview_identify(pcm[:16000]))
        self.assertIsNone(self.matcher.preview_identify(bytes(64000)))
        self.assertEqual(state, (self.matcher.voices, self.matcher._last_confirmed,
                                 self.matcher.numbers, self.matcher.next_id))

    def test_brief_reply_needs_two_distinct_voices_and_a_clear_lead(self):
        self.assertEqual(self.sample([1, 0, 0]), 3)
        self.assertEqual(self.sample([0, 1, 0]), 4)
        original = self.matcher.voices.copy()
        self.assertEqual(self.sample([.5, .1, .86], 1.2), 3)
        self.assertEqual(self.matcher.voices, original)
        self.assertIsNone(self.sample([.5, .1, .86], .5))
        self.assertEqual(self.sample([.5, .1, .86], 2), 5)

    def test_explicit_role_and_strong_match_survive_first_person_speech(self):
        self.assertEqual(self.sample([1, 0]), 3)
        previous = dict(speaker_id=3, role="interviewer", question="你负责什么？", role_source="manual")
        pcm = array("h", [600, -600] * 16000).tobytes()
        self.model.compute.return_value = [.6, .8]
        self.assertEqual(self.matcher.identify(pcm, text="我负责开发。", previous=previous), 3)
        previous["role_source"] = "voice"
        self.assertEqual(self.matcher.identify(pcm, text="你负责什么？", previous=previous), 3)
        self.model.compute.return_value = [1, 0]
        self.assertEqual(self.matcher.identify(pcm, text="我负责开发。", previous=previous), 3)

    def test_many_unrelated_segments_never_create_more_than_four_voices(self):
        samples = [[int(i == j) for j in range(40)] for i in range(40)]
        ids = [self.sample(vector) for vector in samples]
        self.assertEqual(ids, [3, 4, 5, 6] + [None] * 36)
        self.assertEqual(self.matcher.numbers, {3: 1, 4: 2, 5: 3, 6: 4})
        self.assertEqual(len(self.matcher.voices), 4)
        self.assertEqual(self.sample(samples[0]), 3)
        self.assertEqual(self.sample(samples[3], .5), 6)
        self.assertIsNone(self.sample([1, 1] + [0] * 38))

    def test_enrollment_reserves_one_slot_but_counts_only_spoken_voices(self):
        vectors = [[int(i == j) for j in range(5)] for i in range(5)]
        self.matcher = speakers.SpeakerMatcher(self.model, 24, vectors[0])
        self.assertFalse(self.matcher.numbers)
        self.assertEqual([self.sample(v) for v in vectors[1:]], [25, 26, 27, None])
        self.assertEqual(self.matcher.numbers, {25: 1, 26: 2, 27: 3})
        self.assertEqual(self.sample(vectors[0]), self.matcher.self_id)
        self.assertEqual(self.matcher.numbers[24], 4)
        self.assertEqual(len(self.matcher.voices), 4)
        self.assertEqual(self.sample(vectors[1]), 25)
        self.assertIsNone(self.sample(vectors[4]))

    def test_recent_voice_blocks_duplicate_without_forcing_a_role(self):
        self.assertEqual(self.sample([1, 0, 0]), 3)
        self.assertEqual(self.sample([.8, .6, 0]), 3)
        # A shifted sample misses the centroid but resembles the last
        # confirmed turn. It must not train a second centroid or get a role.
        for _ in range(5):
            self.assertIsNone(self.sample([.2, .98, 0]))
        self.assertEqual(self.matcher.numbers, {3: 1})
        self.assertEqual(len(self.matcher.voices), 1)
        self.assertEqual(self.sample([1, 0, 0]), 3)
        self.assertEqual(self.sample([0, 0, 1]), 4)

    def test_no_number_on_silence_short_noise_or_invalid_vector(self):
        self.assertIsNone(self.matcher.identify(b"\0" * 64000))
        self.assertIsNone(self.sample([1, 0], .15))
        self.model.create_stream.assert_not_called()
        self.assertIsNone(self.sample([0, 0]))
        self.assertIsNone(self.sample([1, float("nan")]))
        self.assertFalse(self.matcher.voices)

    def test_introduction_and_speaker_wide_manual_override(self):
        turns = []
        for text in ("你好。", "我是今天的面试官。", "你做过哪些项目？", "谢谢。"):
            item = {"text": text, "id": str(len(turns))}
            speakers.label_turn(item, turns, 2)
            turns.append(item)
        self.assertEqual([t["role"] for t in turns], ["interviewer"] * 4)
        self.assertEqual([t.get("question") for t in turns], [None, None, turns[2]["text"], None])
        speakers.set_role(turns, "1", "candidate")
        self.assertFalse(any("question" in t for t in turns))
        speakers.set_role(turns, "3", "auto")
        self.assertEqual(turns[2]["question"], turns[2]["text"])
        self.assertEqual(turns[0]["role_source"], "voice")

    def test_interviewer_introduction_overrides_weak_self_narration_unless_manually_locked(self):
        history = []
        for text in ("我先确认一下设备。", "我是今天的面试官。", "请介绍一下自己。"):
            item = {"text": text, "id": str(len(history))}
            speakers.label_turn(item, history, 1)
            history.append(item)
        self.assertTrue(all(t["role"] == "interviewer" for t in history))
        speakers.set_role(history, "1", "candidate")
        again = {"id": "3", "text": "我是面试官。"}
        speakers.label_turn(again, history, 1)
        self.assertEqual(again["role"], "candidate")
        speakers.set_role(history, "1", "auto")
        self.assertTrue(all(t["role"] == "interviewer" for t in history))


class ModelCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_verified_model_is_installed_and_no_partial_files_remain(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        destination = root / "models" / speakers.MODEL_NAME
        data = b"model"
        self.enterContext(patch.object(speakers, "MODEL_SIZE", len(data)))
        self.enterContext(patch.object(speakers, "MODEL_SHA256", hashlib.sha256(data).hexdigest()))
        for payload in [b"short", b"too long", data]:
            client = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, content=payload)))
            with patch.object(speakers.httpx, "AsyncClient", return_value=client):
                if payload != data:
                    with self.assertRaises(ValueError):
                        await speakers._download(destination)
                    self.assertFalse(list(destination.parent.iterdir()))
                else:
                    await speakers._download(destination)
                    self.assertEqual(destination.read_bytes(), data)
