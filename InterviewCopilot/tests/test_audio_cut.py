"""Manual endpoint tests with synthetic audio and simulated ASR."""
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
import wave

from interview_copilot.audio import AudioService, EnergySegmenter, SpeechChunk, _Run
from tests.test_audio import FakeManager, RATE, silence, tone
from tests.test_qwen_audio_pipeline import CaptureModule


class ManualCutTests(unittest.TestCase):
    def setUp(self):
        self.results = []
        self.done = threading.Event()
        self.follow_up = threading.Event()

        def receive(event):
            self.results.append(event)
            if event.get("manual_cut"):
                self.done.set()
            elif self.done.is_set():
                self.follow_up.set()

        self.audio = AudioService(Path("unused"), lambda event: None, receive)
        self.addCleanup(self.audio.close)

    def make_run(self, provider="cloud"):
        run = _Run({"asr_provider": provider}, {}, FakeManager.devices[0])
        run.detector = EnergySegmenter(RATE, 1)
        self.audio._run = run
        return run

    def start_worker(self, run):
        run.asr_thread = threading.Thread(target=self.audio._recognize, args=(run,))
        run.asr_thread.start()

    @contextmanager
    def start_mic(self):
        module, voiced = CaptureModule(), threading.Event()
        self.audio.emit = lambda event: voiced.set() if event.get("value", 0) > 0 else None
        self.audio.configure({"asr_provider": "local", "silence_ms": 2000}, {})
        with patch.object(self.audio, "_pyaudio", return_value=module), \
                patch("interview_copilot.audio.sys.platform", "win32"), \
                patch.object(self.audio, "_get_model", return_value=object()), \
                patch.object(self.audio, "_transcribe_local", return_value="为什么") as recognize:
            self.audio.start(2, microphone=True)
            self.assertTrue(module.opened.wait(2))
            try:
                yield module.stream.callback, voiced, recognize
            finally:
                self.audio.stop()

    def test_idle_silence_and_realtime_do_not_schedule_a_cut(self):
        self.assertFalse(self.audio.request_cut())
        run = self.make_run()
        run.detector.feed(silence(300))
        self.assertFalse(self.audio.request_cut())
        run.settings["asr_provider"] = "qwen"
        run.detector.feed(tone(400))
        self.assertFalse(self.audio.request_cut())
        self.assertTrue(run.segments.empty())

    def test_mic_cut_recognizes_short_question_without_waiting_for_silence(self):
        with self.start_mic() as (callback, voiced, recognize):
            callback(tone(200), 3200, {}, 0)
            self.assertTrue(voiced.wait(2))
            self.assertTrue(self.audio.request_cut())
            self.assertTrue(self.done.wait(1))
            self.assertEqual([item["text"] for item in self.results], ["为什么", ""])
            self.assertEqual(self.results[-1], {"text": "", "endpoint": True, "manual_cut": True})
            self.assertFalse(self.audio.request_cut())
            self.assertTrue(self.audio.status()["listening"])
            recognize.assert_called_once()

    def test_cut_waits_for_in_flight_asr_but_excludes_later_speech(self):
        run = self.make_run()
        run.segments.put(tone(400))
        entered, release = threading.Event(), threading.Event()

        def transcribe(wav, current):
            if not entered.is_set():
                entered.set()
                release.wait(2)
                return "第一题"
            return "下一题"

        with patch.object(self.audio, "_transcribe_cloud", side_effect=transcribe):
            self.start_worker(run)
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.audio.request_cut())
            run.segments.put(tone(500))
            self.assertTrue(self.audio.request_cut())
            self.assertFalse(self.done.is_set())
            release.set()
            self.assertTrue(self.follow_up.wait(2))
            self.assertEqual([item["text"] for item in self.results], ["第一题", "", "下一题"])
            self.assertTrue(self.results[1]["manual_cut"])

    def test_cut_includes_every_callback_before_keypress_only_once(self):
        with self.start_mic() as (callback, voiced, recognize):
            callback(tone(400), 6400, {}, 0)
            self.assertTrue(voiced.wait(2))
            # Reproduce a hotkey arriving before the capture thread can
            # process the last 150 ms. It must not leak into a second cut.
            with self.audio._lock:
                for _ in range(5):
                    callback(tone(30), 480, {}, 0)
                self.assertTrue(self.audio.request_cut())
                self.assertTrue(self.audio.request_cut())
            self.assertTrue(self.done.wait(2))
            with wave.open(BytesIO(recognize.call_args.args[1])) as wav:
                self.assertEqual(wav.readframes(wav.getnframes()), tone(400) + tone(30) * 5)
            with self.audio._lock:
                callback(silence(30), 480, {}, 0)
                self.assertFalse(self.audio.request_cut())
            recognize.assert_called_once()

    def test_immediate_cut_before_first_frame_processed_separates_next_speaker(self):
        with self.start_mic() as (callback, _, recognize):
            with self.audio._lock:
                callback(tone(400), 6400, {}, 0)
                self.assertTrue(self.audio.request_cut())
                callback(tone(300), 4800, {}, 0)
            self.assertTrue(self.done.wait(2))
            with wave.open(BytesIO(recognize.call_args.args[1])) as wav:
                self.assertEqual(wav.readframes(wav.getnframes()), tone(400))
            self.done.clear()
            self.assertTrue(self.audio.request_cut())
            self.assertTrue(self.done.wait(2))
            with wave.open(BytesIO(recognize.call_args.args[1])) as wav:
                self.assertEqual(wav.readframes(wav.getnframes()), tone(300))
            self.assertFalse(self.audio.request_cut())

    def test_deferred_cut_below_threshold_resolves_without_upload(self):
        with self.start_mic() as (callback, _, recognize):
            with self.audio._lock:
                callback(tone(30, amplitude=1), 480, {}, 0)
                self.assertTrue(self.audio.request_cut())
            self.assertTrue(self.done.wait(2))
            self.assertFalse(self.audio.request_cut())
            recognize.assert_not_called()

    def test_full_queue_preserves_previous_slices_and_unrecognized_tail(self):
        run = self.make_run()
        for _ in range(2):
            self.audio._queue_segment(run, SpeechChunk(tone(400), continuation=True))
        run.detector.feed(tone(100))
        self.assertTrue(self.audio.request_cut())
        self.audio._queue_segment(run, tone(500))
        self.assertEqual(run.dropped_segments, 1)
        with patch.object(self.audio, "_transcribe_cloud", side_effect=["前半句", "后半句", ""]):
            self.start_worker(run)
            self.assertTrue(self.done.wait(2))
        self.assertEqual([item["text"] for item in self.results if item["text"]], ["前半句", "后半句"])
        self.assertTrue(self.results[-1]["manual_cut"])
        self.assertFalse(self.audio.request_cut())

    def test_cut_counts_queued_endpoint_but_not_previous_dropped_segment(self):
        run = self.make_run()
        self.audio._queue_segment(run, tone(500))
        self.audio._queue_segment(run, SpeechChunk(tone(400), continuation=True))
        self.audio._queue_segment(run, SpeechChunk(b"", endpoint=True))
        self.assertEqual(run.dropped_segments, 1)
        self.assertTrue(self.audio.request_cut())
        with patch.object(self.audio, "_transcribe_cloud", return_value="请介绍一下") as recognize:
            self.start_worker(run)
            self.assertTrue(self.done.wait(2))
            recognize.assert_called_once()
        self.assertEqual(len(self.results), 3)
        self.assertTrue(self.results[0]["continuation"])
        self.assertTrue(self.results[1]["endpoint"])
        self.assertTrue(self.results[2]["manual_cut"])

    def test_stop_discards_pending_cut(self):
        run = self.make_run()
        run.detector.feed(tone(400))
        self.assertTrue(self.audio.request_cut())
        self.audio.stop()
        self.assertFalse(self.audio.request_cut())
        self.assertTrue(run.segments.empty())
        self.assertFalse(self.results)
