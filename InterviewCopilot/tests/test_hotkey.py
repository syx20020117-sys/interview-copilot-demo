"""Exercise the Windows message loop without claiming a real desktop shortcut."""
import ctypes
from ctypes import wintypes
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from interview_copilot import hotkey


class HotkeyTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.RegisterHotKey.return_value = True
        self.api.PeekMessageW.return_value = False
        self.api.MsgWaitForMultipleObjects.side_effect = lambda *args: time.sleep(0.01)
        self.enterContext(patch.object(hotkey, "sys", SimpleNamespace(platform="win32")))
        self.load = self.enterContext(patch.object(ctypes, "WinDLL", create=True, return_value=self.api))
        self.callback = Mock()
        self.key = hotkey.AnswerHotkey(self.callback)
        self.addCleanup(self.key.stop)

    def test_non_windows_never_loads_user32(self):
        hotkey.sys.platform = "darwin"
        self.assertFalse(self.key.start())
        self.load.assert_not_called()

    def test_busy_key_or_unavailable_api_can_retry(self):
        self.load.side_effect = OSError()
        self.assertFalse(self.key.start())
        self.load.side_effect = None
        self.api.RegisterHotKey.return_value = False
        self.assertFalse(self.key.start())
        self.key.stop()
        self.api.UnregisterHotKey.assert_not_called()
        self.api.RegisterHotKey.return_value = True
        self.assertTrue(self.key.start())
        self.key.stop()
        self.api.UnregisterHotKey.assert_called_once_with(None, hotkey.HOTKEY_ID)

    def test_alt_q_and_f2_are_independent(self):
        start = hotkey.StartHotkey(Mock())
        self.addCleanup(start.stop)
        self.assertTrue(start.start())
        self.api.RegisterHotKey.assert_called_once_with(None, hotkey.HOTKEY_ID, 0x4001, 0x51)
        self.assertTrue(self.key.start())
        self.key.stop()
        self.assertTrue(start.start())
        self.assertEqual(self.api.RegisterHotKey.call_count, 2)
        start.stop()
        self.assertEqual(self.api.UnregisterHotKey.call_count, 2)

    def test_idempotent_lifecycle_and_restart(self):
        self.key.stop()
        self.assertTrue(self.key.start())
        self.assertTrue(self.key.start())
        self.api.RegisterHotKey.assert_called_once_with(None, hotkey.HOTKEY_ID, 0x4000, 0x71)
        self.key.stop()
        self.key.stop()
        self.api.UnregisterHotKey.assert_called_once_with(None, hotkey.HOTKEY_ID)
        self.assertTrue(self.key.start())
        self.key.stop()
        self.assertEqual(self.api.UnregisterHotKey.call_count, 2)
        self.callback.assert_not_called()

    def test_only_own_hotkey_runs_callback_on_registering_thread(self):
        done = threading.Event()
        threads = []
        events = iter([(hotkey.WM_HOTKEY, 99), (0, hotkey.HOTKEY_ID),
                       (hotkey.WM_HOTKEY, hotkey.HOTKEY_ID)])

        def record(*args):
            threads.append(threading.get_ident())
            return True

        def read(ptr, *_):
            item = next(events, None)
            if item is None:
                return False
            msg = ctypes.cast(ptr, wintypes.LPMSG).contents
            msg.message, msg.wParam = item
            return True

        def callback():
            record()
            done.set()

        self.api.RegisterHotKey.side_effect = record
        self.api.PeekMessageW.side_effect = read
        self.callback.side_effect = callback
        self.api.UnregisterHotKey.side_effect = record
        self.assertTrue(self.key.start())
        self.assertTrue(done.wait(1))
        self.key.stop()
        self.callback.assert_called_once_with()
        self.assertEqual(len(threads), 3)
        self.assertEqual(len(set(threads)), 1)
        self.assertNotEqual(threads[0], threading.get_ident())


if __name__ == "__main__":
    unittest.main()
