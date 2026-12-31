"""WASAPI-to-realtime lifecycle tests with fake capture and fake cloud service."""
from array import array
import math
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from interview_copilot.audio import (AudioError, AudioService, PCM16StreamConverter,
                                     RealtimeActivity, _read_realtime_loopback, _Run)
from interview_copilot import windows_process_audio
from interview_copilot.qwen_asr import QwenASRCancelled, QwenASRError
from tests.test_audio import FakeManager


def source_pcm(frames, rate=48000, channels=2, opposite=False):
    samples = array("h")
    for index in range(frames):
        value = round(7000 * math.sin(2 * math.pi * 440 * index / rate))
        samples.extend((value, -value if opposite else value) if channels == 2 else (value,))
    return samples.tobytes()


class ConversionTests(unittest.TestCase):
    def test_ratecv_state_preserves_every_sample_across_irregular_callbacks(self):
        for rate in (16000, 44100, 48000):
            pcm = source_pcm(rate, rate)
            expected = PCM16StreamConverter(rate, 2).feed(pcm)
            converter = PCM16StreamConverter(rate, 2)
            step = 997 * 4
            actual = b"".join(converter.feed(pcm[index:index + step])
                               for index in range(0, len(pcm), step))
            self.assertEqual(actual, expected)
            self.assertEqual(len(actual), 16000 * 2)

    def test_realtime_opposite_phase_stereo_does_not_cancel(self):
        converted = PCM16StreamConverter(48000, 2).feed(source_pcm(4800, opposite=True))
        self.assertGreater(max(abs(v) for v in array("h", converted)), 6500)

    def test_partial_pcm_frame_is_rejected(self):
        with self.assertRaises(AudioError):
            PCM16StreamConverter(48000, 2).feed(b"\0\0")


class ActivityTests(unittest.TestCase):
    def test_ticks_count_consecutive_silence_and_preserve_speech_onsets(self):
        meter = RealtimeActivity()
        voice = source_pcm(1600, rate=16000, channels=1)
        quiet = bytes(3200)
        events = [meter.feed(packet) for packet in
                  [quiet, voice, voice, quiet, quiet, quiet, voice, quiet, quiet, quiet, quiet]]
        self.assertEqual([e["packet_seq"] for e in events], list(range(1, 12)))
        self.assertEqual([e["speech_seq"] for e in events], [0, 2, 2, 2, 2, 2, 7, 7, 7, 7, 7])
        self.assertEqual([e["silence_ms"] for e in events],
                         [100, 0, 0, 100, 200, 300, 0, 100, 200, 300, 400])
        self.assertEqual(set(events[-1]), {"type", "packet_seq", "speech_seq", "silence_ms"})
        self.assertEqual(RealtimeActivity().feed(voice)["speech_seq"], 1)
        with self.assertRaises(AudioError):
            meter.feed(quiet[:1600])
        self.assertEqual(meter.snapshot(), events[-1])

    def test_empty_process_wakeup_does_not_advance_silence_early(self):
        stream = Mock()
        stream.read.side_effect = [b"", b"pcm"]
        with patch("interview_copilot.audio.time.monotonic", side_effect=[0.0, 0.05]):
            self.assertEqual(_read_realtime_loopback(stream, threading.Event()), b"pcm")
        self.assertEqual([c.args[0] for c in stream.read.call_args_list], [100, 50])


class FakeRealtime:
    def __init__(self, api_key, *, language, silence_ms, on_final, on_partial, vocabulary):
        self.vocabulary = vocabulary
        self.language, self.silence_ms = language, silence_ms
        self.final, self.partial = on_final, on_partial
        self.connected = threading.Event()
        self.sent = threading.Event()
        self.closed = threading.Event()
        self.packets = []
        self.block_connect = False
        self.block_send = False
        self.failure = None
        self.tracking = False

    def enable_speaker_tracking(self):
        self.tracking = True

    def connect(self, cancel=None):
        self.connected.set()
        if self.block_connect:
            self.closed.wait(3)
            raise QwenASRCancelled("实时识别已停止。")

    def send_audio(self, packet):
        self.packets.append(packet)
        self.sent.set()
        if self.block_send:
            self.closed.wait(3)

    def check_error(self):
        if self.failure:
            raise QwenASRError(self.failure)

    def close(self):
        self.closed.set()


class FakeStream:
    def __init__(self, callback):
        self.callback = callback
        self.active = True

    def is_active(self):
        return self.active

    def stop_stream(self):
        self.active = False

    def close(self):
        self.active = False


class CaptureModule:
    paWASAPI, paInt16, paComplete, paContinue = 13, 8, 1, 0

    def __init__(self):
        self.opened = threading.Event()
        self.stream = None
        self.managers = []

    def PyAudio(self):
        owner = self
        class Manager(FakeManager):
            def open(self, **kwargs):
                owner.stream = FakeStream(kwargs["stream_callback"])
                owner.opened.set()
                return owner.stream
        manager = Manager()
        self.managers.append(manager)
        return manager


class RealtimePipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.events, self.transcripts = [], []
        self.service = AudioService(Path(self.temp.name), self.events.append, self.transcripts.append)
        self.service.configure({"asr_provider": "qwen", "asr_language": "zh", "silence_ms": 700},
                               {"cloud_asr_key": "test-placeholder"})
        self.module = CaptureModule()
        self.clients = []
        self.client_options = {}
        def make_client(*args, **kwargs):
            client = FakeRealtime(*args, **kwargs)
            for key, value in self.client_options.items():
                setattr(client, key, value)
            self.clients.append(client)
            return client
        self.capture_patch = patch.object(self.service, "_pyaudio", return_value=self.module)
        self.client_patch = patch("interview_copilot.qwen_asr.QwenASRStream", side_effect=make_client)
        self.capture_patch.start()
        self.client_patch.start()

    def tearDown(self):
        self.service.close()
        self.client_patch.stop()
        self.capture_patch.stop()
        self.temp.cleanup()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(predicate())

    def test_missing_key_is_rejected_before_audio_device_access(self):
        self.service.configure({"asr_provider": "qwen"}, {})
        with self.assertRaisesRegex(AudioError, "百炼"):
            self.service.start()
        self.assertEqual(self.module.managers, [])
        self.assertEqual(self.clients, [])

    def test_robotics_vocabulary_reaches_the_realtime_stream(self):
        self.service.configure({"asr_provider": "qwen", "asr_vocabulary": "robotics"},
                               {"cloud_asr_key": "test-placeholder"})
        self.service.start()
        self.wait_for(lambda: self.clients)
        self.assertEqual(self.clients[0].vocabulary, "robotics")

    def test_realtime_endpoint_uses_qwen_pause_instead_of_local_segmentation(self):
        self.service.configure({"asr_provider": "qwen", "qwen_quiet_ms": 1400, "silence_ms": 600},
                               {"cloud_asr_key": "test-placeholder"})
        self.service.start()
        self.wait_for(lambda: self.clients)
        self.assertEqual(self.clients[0].silence_ms, 1400)

    def test_process_loopback_feeds_realtime_and_stops_on_native_error(self):
        ready = threading.Event()
        def read(timeout_ms):
            self.assertEqual(timeout_ms, 100)
            if not ready.is_set():
                ready.set()
                return source_pcm(4410, rate=44100)
            self.clients[0].sent.wait(2)
            raise windows_process_audio.ProcessAudioError("静音采集已中断")
        with patch.object(windows_process_audio, "supported", return_value=True), \
                patch.object(windows_process_audio, "ProcessAudioStream") as factory:
            factory.return_value.read.side_effect = read
            self.service.start(windows_process_audio.DEVICE_ID)
            self.wait_for(lambda: factory.return_value.close.called)
            self.assertEqual(self.module.managers, [])
            self.assertEqual(len(self.clients[0].packets[0]), 3200)
            self.assertTrue(any(self.clients[0].packets[0]))
            self.assertIn("静音采集已中断", self.service.status()["message"])
            self.assertFalse(self.service.status()["listening"])

    def test_silent_driver_advances_activity_and_snapshot_is_private_to_the_run(self):
        self.assertIsNone(self.service.activity_snapshot())
        self.service.start()
        self.assertTrue(self.module.opened.wait(2))
        self.module.stream.callback(source_pcm(4800), 4800, {}, 0)
        self.wait_for(lambda: any(e.get("silence_ms") == 400 and e["speech_seq"] > 0
                                  for e in self.events))
        snapshot = self.service.activity_snapshot()
        self.assertGreaterEqual(snapshot["silence_ms"], 400)
        self.assertEqual(snapshot["packet_seq"] - snapshot["speech_seq"], snapshot["silence_ms"] // 100)
        snapshot["packet_seq"] = -1
        self.assertGreater(self.service.activity_snapshot()["packet_seq"], 0)
        self.service.stop()
        self.assertIsNone(self.service.activity_snapshot())

    def test_continuous_packets_are_sent_before_utterance_endpoint_and_only_final_delivers(self):
        self.service.start()
        self.assertTrue(self.module.opened.wait(2))
        client = self.clients[0]
        self.assertFalse(client.tracking)
        pcm = source_pcm(14400, opposite=True)  # 300 ms, no endpoint silence.
        self.module.stream.callback(pcm, 14400, {}, 0)
        self.assertTrue(client.sent.wait(2))
        self.wait_for(lambda: len(client.packets) >= 3)
        self.assertTrue(all(len(packet) == 3200 for packet in client.packets))
        self.assertGreater(max(abs(v) for v in array("h", client.packets[0])), 6500)
        self.assertEqual(self.transcripts, [])
        client.partial("请介绍一下")
        self.assertEqual(self.transcripts, [])
        self.assertTrue(any(event.get("type") == "transcript_partial" for event in self.events))
        client.final("请介绍一下你上一份工作。")
        self.assertEqual(len(self.transcripts), 1)
        self.assertEqual(self.transcripts[0]["text"], "请介绍一下你上一份工作。")
        self.assertFalse(self.transcripts[0]["continuation"])
        self.assertIsNone(self.transcripts[0]["asr_ms"])
        self.assertNotIn("_speaker_pcm", self.transcripts[0])
        run = self.service._run
        self.service.stop()
        self.assertTrue(client.closed.is_set())
        self.assertTrue(run.qwen_audio.empty())
        count = len(self.transcripts)
        client.final("停止后的旧结果")
        self.service._run = _Run({"asr_provider": "qwen"}, {}, FakeManager.devices[1])
        client.final("上一代的结果")
        self.assertEqual(len(self.transcripts), count)

    def test_speaker_audio_is_private_to_the_matching_final(self):
        self.service.configure({"asr_provider": "qwen", "speaker_tracking": True},
                               {"cloud_asr_key": "test-placeholder"})
        self.service.start()
        self.assertTrue(self.module.opened.wait(2))
        client = self.clients[0]
        self.assertTrue(client.tracking)
        client.current_item_id = "turn"
        client.current_item_pcm = b"\x01\x00" * 16000
        client.partial("请介绍")
        client.final("请介绍一个项目")
        self.assertEqual(self.transcripts[0]["_speaker_pcm"], client.current_item_pcm)
        self.assertEqual(self.transcripts[0]["item_id"], "turn")
        client.current_item_pcm = None
        client.final("还有吗")
        self.assertNotIn("_speaker_pcm", self.transcripts[1])
        self.assertFalse(any("_speaker_pcm" in event for event in self.events))

    def test_preview_reads_active_client_only_and_drops_results_after_concurrent_stop(self):
        self.assertIsNone(self.service.preview_pcm("turn"))
        self.service.configure({"asr_provider": "qwen", "speaker_tracking": True},
                               {"cloud_asr_key": "test-placeholder"})
        self.service.start()
        self.assertTrue(self.module.opened.wait(2))
        client = self.clients[0]
        pcm = b"\x01\x00" * 16000
        client.preview_pcm = lambda item: pcm if item == "turn" else None
        self.assertEqual(self.service.preview_pcm("turn"), pcm)
        self.assertIsNone(self.service.preview_pcm("other"))
        started = threading.Event()
        release = threading.Event()
        def delayed(item):
            started.set()
            release.wait(3)
            return pcm
        client.preview_pcm = delayed
        result = []
        worker = threading.Thread(target=lambda: result.append(self.service.preview_pcm("turn")))
        worker.start()
        self.assertTrue(started.wait(1))
        stopper = threading.Thread(target=self.service.stop)
        stopper.start()
        try:
            # Calling the SDK with the service lock held would block stop here.
            self.assertTrue(client.closed.wait(1))
        finally:
            release.set()
            worker.join(2)
            stopper.join(2)
        self.assertEqual(result, [None])
        self.assertIsNone(self.service.preview_pcm("turn"))

    def test_stop_during_connect_does_not_open_capture_or_emit_old_results(self):
        self.client_options["block_connect"] = True
        self.service.start()
        self.wait_for(lambda: bool(self.clients))
        client = self.clients[0]
        self.assertTrue(client.connected.wait(2))
        self.service.stop()
        self.assertTrue(client.closed.is_set())
        self.assertFalse(self.module.opened.is_set())
        self.assertFalse(self.service.status()["listening"])
        self.assertEqual(self.service.status()["asr_state"], "idle")

    def test_network_backlog_is_bounded_and_disconnects_instead_of_dropping_words(self):
        self.client_options["block_send"] = True
        self.service.start()
        self.assertTrue(self.module.opened.wait(2))
        run = self.service._run
        pcm = source_pcm(96000)  # Faster than a stalled network can consume.
        self.module.stream.callback(pcm, 96000, {}, 0)
        self.wait_for(lambda: self.service.status()["state"] == "error")
        self.assertIn("积压", self.service.status()["message"])
        self.assertFalse(self.service.status()["listening"])
        self.assertTrue(run.stop.is_set())
        self.assertTrue(run.qwen_audio.empty())
        self.assertTrue(self.clients[0].closed.is_set())
        self.assertFalse(self.service._closed)

    def test_transient_timeout_reconnects_once_and_rejects_stale_callbacks(self):
        self.service.start()
        self.assertTrue(self.module.opened.wait(2))
        old = self.clients[0]
        old.failure = "发送超时"
        self.wait_for(lambda: len(self.clients) == 2)
        new = self.clients[1]
        self.assertTrue(new.connected.wait(1))
        old.final("上一个连接的结果")
        new.final("你怎么做电机测试？")
        self.assertEqual([t["text"] for t in self.transcripts], ["你怎么做电机测试？"])
        self.assertTrue(old.closed.is_set())
        new.failure = "发送超时"
        self.wait_for(lambda: self.service.status()["state"] == "error")
        self.assertEqual(len(self.clients), 2)

    def test_cloud_error_stops_this_run_but_keeps_application_available(self):
        self.client_options["failure"] = "阿里云语音识别鉴权失败。"
        self.service.start()
        self.wait_for(lambda: self.service.status()["state"] == "error")
        self.assertIn("鉴权失败", self.service.status()["asr_message"])
        self.assertFalse(self.service.status()["listening"])
        self.assertFalse(self.service._closed)
        self.assertTrue(self.clients[0].closed.is_set())


if __name__ == "__main__":
    unittest.main()
