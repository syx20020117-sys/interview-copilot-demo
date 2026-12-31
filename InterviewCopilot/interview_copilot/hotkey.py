"""Windows global shortcuts, each owned by its own message thread."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import threading
from typing import Callable

VK_F2 = 0x71
VK_Q = 0x51
MOD_ALT = 0x0001
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
HOTKEY_ID = 1
PM_REMOVE = 1
QS_HOTKEY = 0x0080
WAIT_FAILED = 0xFFFFFFFF


def _user32():
    api = ctypes.WinDLL("user32")
    api.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    api.RegisterHotKey.restype = wintypes.BOOL
    api.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    api.UnregisterHotKey.restype = wintypes.BOOL
    api.PeekMessageW.argtypes = [wintypes.LPMSG, wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    api.PeekMessageW.restype = wintypes.BOOL
    api.MsgWaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
                                             wintypes.BOOL, wintypes.DWORD, wintypes.DWORD]
    api.MsgWaitForMultipleObjects.restype = wintypes.DWORD
    return api


class WindowsHotkey:
    """Run callbacks on the registering thread. On failure use the page fallback."""

    key: int
    modifiers: int
    name: str

    def __init__(self, callback: Callable[[], None]):
        self._callback = callback
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._registered = False

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self._registered and not self._stop.is_set()
            self._stop.clear()
            ready = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(ready,), name=self.name, daemon=True)
            try:
                self._thread.start()
            except RuntimeError:
                self._thread = None
                return False
            if ready.wait(1) and self._registered:
                return True
            self._stop.set()
            self._thread.join(timeout=0.25)
            return False

    def stop(self):
        with self._lock:
            self._stop.set()
            if self._thread and self._thread is not threading.current_thread():
                self._thread.join(timeout=0.25)

    def _run(self, ready):
        try:
            api = _user32()
            if self._stop.is_set() or not api.RegisterHotKey(None, HOTKEY_ID, MOD_NOREPEAT | self.modifiers, self.key):
                return
            self._registered = True
            ready.set()
            msg = wintypes.MSG()
            while not self._stop.is_set():
                if api.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID and not self._stop.is_set():
                        self._callback()
                # Wake immediately on a keypress. The timeout bounds shutdown without
                # posting a quit message to a potentially recycled thread ID.
                elif api.MsgWaitForMultipleObjects(0, None, False, 50, QS_HOTKEY) == WAIT_FAILED:
                    break
        except (AttributeError, OSError, RuntimeError):
            # Missing Windows APIs or an event loop that has already closed.
            pass
        finally:
            if self._registered:
                self._registered = False
                api.UnregisterHotKey(None, HOTKEY_ID)
            ready.set()


class AnswerHotkey(WindowsHotkey):
    key, modifiers, name = VK_F2, 0, "answer-f2"


class StartHotkey(WindowsHotkey):
    key, modifiers, name = VK_Q, MOD_ALT, "start-alt-q"
