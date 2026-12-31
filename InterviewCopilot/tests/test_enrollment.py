"""Voiceprint enrollment tests use an in-memory PortAudio substitute only."""
from array import array
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from interview_copilot import enrollment
from interview_copilot.audio import AudioError
from tests.test_audio import FakeManager


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.manager = FakeManager()
        self.manager.devices = [dict(d) for d in self.manager.devices]
        self.manager.open = Mock()
        self.stream = self.manager.open.return_value
        self.module = SimpleNamespace(PyAudio=Mock(return_value=self.manager),
                                      paWASAPI=13, paInt16=8, paComplete=1, paContinue=0)
        self.enterContext(patch.object(enrollment, "sys", SimpleNamespace(platform="win32")))
        self.load = self.enterContext(patch.object(enrollment.AudioService, "_pyaudio", return_value=self.module))

    def test_only_selected_microphone_and_exact_length_after_downmix(self):
        self.manager.devices[0].update(defaultSampleRate=48000, maxInputChannels=2)
        results = []

        def start(**kwargs):
            callback = kwargs["stream_callback"]
            stereo = array("h", [0, 1500] * 48000).tobytes()
            for _ in range(7):
                results.append(callback(stereo, 48000, {}, 0)[1])
            results.append(callback(stereo * 2, 96000, {}, 0)[1])
            return self.stream

        self.manager.open.side_effect = start
        pcm = enrollment.record_sample(2, self.cancel)
        self.assertEqual(pcm, array("h", [1500] * (16000 * 8)).tobytes())
        self.assertEqual(results, [0] * 7 + [1])
        self.assertTrue(self.manager.open.call_args.kwargs["input"])
        self.assertEqual(self.manager.open.call_args.kwargs["input_device_index"], 2)
        self.stream.close.assert_called_once()
        self.assertTrue(self.manager.terminated)

    def test_no_default_or_non_windows_capture(self):
        for device in (None, -1, True, "2"):
            with self.assertRaises(AudioError):
                enrollment.record_sample(device, self.cancel)
        enrollment.sys.platform = "darwin"
        with self.assertRaises(AudioError):
            enrollment.record_sample(2, self.cancel)
        self.load.assert_not_called()

    def test_reject_loopback_unavailable_or_wrong_host_device(self):
        for device_id, update in [(7, {}), (9, {}), (2, {"hostApi": 3}),
                                  (2, {"hostApi": 1, "maxInputChannels": 0})]:
            self.manager.devices[0].update(update)
            with self.assertRaises(AudioError):
                enrollment.record_sample(device_id, self.cancel)
        self.manager.open.assert_not_called()

    def test_cancellation_before_start_and_while_waiting(self):
        self.cancel.set()
        with self.assertRaisesRegex(AudioError, "取消"):
            enrollment.record_sample(2, self.cancel)
        self.load.assert_not_called()
        self.cancel.clear()

        def cancel_capture(**kwargs):
            self.cancel.set()
            return self.stream

        self.manager.open.side_effect = cancel_capture
        with self.assertRaisesRegex(AudioError, "取消"):
            enrollment.record_sample(2, self.cancel)
        self.stream.close.assert_called_once()
        self.assertTrue(self.manager.terminated)

    def test_timeout_releases_microphone(self):
        with patch.object(enrollment, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 30]))):
            with self.assertRaisesRegex(AudioError, "超时"):
                enrollment.record_sample(2, self.cancel)
        self.stream.close.assert_called_once()
        self.assertTrue(self.manager.terminated)

    def test_disconnect_or_open_error_exposes_no_driver_text(self):
        self.stream.is_active.return_value = False
        with self.assertRaisesRegex(AudioError, "断开"):
            enrollment.record_sample(2, self.cancel)
        self.stream.close.assert_called_once()
        self.manager.open.side_effect = OSError("private path")
        with self.assertRaisesRegex(AudioError, "权限") as failure:
            enrollment.record_sample(2, self.cancel)
        self.assertNotIn("private", str(failure.exception))
