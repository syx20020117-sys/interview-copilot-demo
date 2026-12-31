"""Windows application-loopback capture (no playback volume changes).

This virtual WASAPI input is independent of any particular speaker endpoint.
It captures application render streams, excluding our own process tree. Only
the explicitly selected silent-capture mode opens it; no microphone or file
recording is involved. COM objects are owned by the calling capture thread.
"""
from __future__ import annotations

import ctypes as ct
import os
import sys
import threading
import time
import uuid


DEVICE_ID = 2147483647  # Reserved virtual input, not a PortAudio device index.
DEVICE_NAME = "静音采集（所有应用声音）"
RATE, CHANNELS = 44100, 2


def supported():
    return (sys.platform == "win32" and hasattr(sys, "getwindowsversion")
            and sys.getwindowsversion().build >= 20348)


def device_info():
    return {"index": DEVICE_ID, "name": DEVICE_NAME, "defaultSampleRate": RATE,
            "maxInputChannels": CHANNELS, "isLoopbackDevice": True,
            "processLoopback": True}


HRESULT = ct.c_int32
DWORD = ct.c_uint32
PTR = ct.c_void_p
GUID = ct.c_ubyte * 16


def _guid(value):
    return GUID.from_buffer_copy(uuid.UUID(value).bytes_le)


IID_CLIENT = _guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_CAPTURE = _guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
_HANDLER_IIDS = {bytes(_guid(value)) for value in (
    "00000000-0000-0000-C000-000000000046",  # IUnknown
    "41D949AB-9862-444A-80F6-C261334DA5EB",  # completion handler
    "94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90",  # IAgileObject
)}


class ProcessAudioError(RuntimeError):
    pass


def _check(result, where):
    if result < 0:
        raise ProcessAudioError(f"{where}失败（0x{result & 0xffffffff:08X}）")


def _method(obj, slot, result, *parameters):
    vtable = ct.cast(obj, ct.POINTER(ct.POINTER(PTR))).contents
    return ct.WINFUNCTYPE(result, PTR, *parameters)(vtable[slot])


def _release(obj):
    if obj:
        _method(obj, 2, DWORD)(obj)


class _Blob(ct.Structure):
    _fields_ = [("size", DWORD), ("data", PTR)]


class _PropVariant(ct.Structure):
    _fields_ = [("vt", ct.c_uint16), ("reserved", ct.c_uint16 * 3),
                ("blob", _Blob)]


class _WaveFormat(ct.Structure):
    _pack_ = 1
    _fields_ = [("format", ct.c_uint16), ("channels", ct.c_uint16),
                ("rate", DWORD), ("bytes_per_second", DWORD),
                ("alignment", ct.c_uint16), ("bits", ct.c_uint16),
                ("extra", ct.c_uint16)]


# A timed-out or cancelled activation can still invoke its COM callback.
# Keep its Python vtable alive until Windows releases the last reference.
_handlers = {}


class _Completion:
    def __init__(self):
        self.event = threading.Event()
        self.refs = 1
        self.lock = threading.Lock()

        @ct.WINFUNCTYPE(HRESULT, PTR, PTR, ct.POINTER(PTR))
        def query(this, iid, output):
            output[0] = None
            if ct.string_at(iid, 16) not in _HANDLER_IIDS:
                return -2147467262  # E_NOINTERFACE
            output[0] = this
            add_ref(this)
            return 0

        @ct.WINFUNCTYPE(DWORD, PTR)
        def add_ref(this):
            with self.lock:
                self.refs += 1
                return self.refs

        @ct.WINFUNCTYPE(DWORD, PTR)
        def release(this):
            with self.lock:
                self.refs -= 1
                if not self.refs:
                    _handlers.pop(this, None)
                return self.refs

        @ct.WINFUNCTYPE(HRESULT, PTR, PTR)
        def completed(this, operation):
            self.event.set()
            return 0

        self.callbacks = (query, add_ref, release, completed)
        self.vtable = (PTR * 4)(*(ct.cast(fn, PTR).value for fn in self.callbacks))
        self.interface = ct.pointer(ct.cast(self.vtable, PTR))
        self.ptr = ct.cast(self.interface, PTR)
        _handlers[self.ptr.value] = self

    def release(self):
        self.callbacks[2](self.ptr)


class ProcessAudioStream:
    """A synchronous reader with bounded waits, opened and closed on one MTA."""

    def __init__(self, cancel, *, target_pid=None, include_target=False):
        if not supported():
            raise ProcessAudioError("静音采集需要 Windows 11 或支持应用回环的 Windows 版本。")
        self._client = PTR()
        self._capture = PTR()
        self._event = None
        self._com = self._started = False
        self._cancel = cancel
        self._ole = ct.WinDLL("ole32")
        self._kernel = ct.WinDLL("kernel32", use_last_error=True)
        self._ole.CoInitializeEx.argtypes = [PTR, DWORD]
        self._ole.CoInitializeEx.restype = HRESULT
        self._ole.CoUninitialize.argtypes = []
        self._ole.CoUninitialize.restype = None
        self._kernel.CreateEventW.argtypes = [PTR, ct.c_int, ct.c_int, ct.c_wchar_p]
        self._kernel.CreateEventW.restype = PTR
        self._kernel.WaitForSingleObject.argtypes = [PTR, DWORD]
        self._kernel.WaitForSingleObject.restype = DWORD
        self._kernel.CloseHandle.argtypes = [PTR]
        self._kernel.CloseHandle.restype = ct.c_int
        try:
            _check(self._ole.CoInitializeEx(None, 0), "初始化 Windows 音频")
            self._com = True
            self._activate(target_pid or os.getpid(), include_target)
            if cancel.is_set():
                return
            self._event = self._kernel.CreateEventW(None, False, False, None)
            if not self._event:
                raise ProcessAudioError("无法创建静音采集事件。")
            fmt = _WaveFormat(1, CHANNELS, RATE, RATE * CHANNELS * 2,
                              CHANNELS * 2, 16, 0)
            # Shared-mode loopback + event callback + automatic PCM conversion.
            _check(_method(self._client, 3, HRESULT, ct.c_int, DWORD, ct.c_int64,
                           ct.c_int64, PTR, PTR)(self._client, 0, 0x80060000,
                                                 0, 0, ct.byref(fmt), None), "初始化静音采集流")
            _check(_method(self._client, 14, HRESULT, PTR, ct.POINTER(PTR))(
                self._client, ct.byref(IID_CAPTURE), ct.byref(self._capture)), "获取静音采集接口")
            # IAudioClient::SetEventHandle (slot 13)
            _check(_method(self._client, 13, HRESULT, PTR)(self._client, self._event), "设置音频事件")
            _check(_method(self._client, 10, HRESULT)(self._client), "启动静音采集")
            self._started = True
        except BaseException:
            self.close()
            raise

    def _activate(self, pid, include_target):
        completion = _Completion()
        operation = PTR()
        # AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK, PID, include/exclude.
        params = (DWORD * 3)(1, pid, 0 if include_target else 1)
        variant = _PropVariant(65, (ct.c_uint16 * 3)(),
                               _Blob(ct.sizeof(params), ct.cast(params, PTR)))
        try:
            activate = ct.WinDLL("Mmdevapi").ActivateAudioInterfaceAsync
            activate.argtypes = [ct.c_wchar_p, PTR, PTR, PTR, ct.POINTER(PTR)]
            activate.restype = HRESULT
            _check(activate("VAD\\Process_Loopback", ct.byref(IID_CLIENT), ct.byref(variant),
                            completion.ptr, ct.byref(operation)), "打开应用音频回环")
            deadline = time.monotonic() + 5
            while not completion.event.wait(0.05):
                if self._cancel.is_set():
                    return
                if time.monotonic() >= deadline:
                    raise ProcessAudioError("打开静音采集超时，请重试。")
            if self._cancel.is_set():
                return
            result = HRESULT()
            _check(_method(operation, 3, HRESULT, ct.POINTER(HRESULT), ct.POINTER(PTR))(
                operation, ct.byref(result), ct.byref(self._client)), "获取应用音频接口")
            _check(result.value, "激活应用音频接口")
        finally:
            _release(operation)
            completion.release()

    def read(self, timeout_ms=150):
        """Read available frames; return empty bytes if no packet arrives."""
        if not self._started or self._cancel.is_set():
            return b""
        result = self._kernel.WaitForSingleObject(self._event, timeout_ms)
        if result not in (0, 258):  # WAIT_OBJECT_0 / WAIT_TIMEOUT
            raise ProcessAudioError("等待静音采集音频失败。")
        chunks = []
        # Even on a timeout, drain any pending packets.
        while not self._cancel.is_set():
            pending = DWORD()
            _check(_method(self._capture, 5, HRESULT, ct.POINTER(DWORD))(
                self._capture, ct.byref(pending)), "读取音频包长度")
            if not pending.value:
                break
            data, frames, flags = PTR(), DWORD(), DWORD()
            _check(_method(self._capture, 3, HRESULT, ct.POINTER(PTR), ct.POINTER(DWORD),
                           ct.POINTER(DWORD), PTR, PTR)(self._capture, ct.byref(data),
                           ct.byref(frames), ct.byref(flags), None, None), "读取应用音频")
            size = frames.value * CHANNELS * 2
            try:
                chunks.append(bytes(size) if flags.value & 2 else ct.string_at(data, size))
            finally:
                _check(_method(self._capture, 4, HRESULT, DWORD)(self._capture, frames), "释放音频包")
        return b"".join(chunks)

    def is_active(self):
        return self._started

    def stop_stream(self):
        if self._started:
            self._started = False
            _method(self._client, 11, HRESULT)(self._client)

    def close(self):
        self.stop_stream()
        _release(self._capture)
        self._capture = PTR()
        _release(self._client)
        self._client = PTR()
        if self._event:
            self._kernel.CloseHandle(self._event)
            self._event = None
        if self._com:
            self._ole.CoUninitialize()
            self._com = False
