"""Short, local-only microphone capture for an explicitly requested voiceprint."""
from __future__ import annotations

import sys
import threading
import time

from .audio import AudioError, AudioService, PCM16StreamConverter


SAMPLE_SECONDS = 8


def record_sample(device_id: int, cancel: threading.Event) -> bytes:
    """Run on one worker thread. Never start the normal transcription pipeline."""
    if sys.platform != "win32" or type(device_id) is not int or device_id < 0:
        raise AudioError("请在 Windows 上手动选择一个麦克风录入声纹。")

    def check_cancelled():
        if cancel.is_set():
            raise AudioError("已取消声纹录入。")

    check_cancelled()
    module = AudioService._pyaudio()
    try:
        with module.PyAudio() as manager:
            host = manager.get_host_api_info_by_type(module.paWASAPI)
            device = manager.get_device_info_by_index(device_id)
            if (device.get("index") != device_id or device.get("hostApi") != host["index"]
                    or device.get("isLoopbackDevice", True) or device.get("maxInputChannels", 0) < 1):
                raise AudioError("声纹录入需要麦克风，请刷新设备并重新选择。")
            rate, channels = int(device["defaultSampleRate"]), int(device["maxInputChannels"])
            converter = PCM16StreamConverter(rate, channels)
            # One extra source frame covers interpolation for low-rate microphones.
            size = (SAMPLE_SECONDS * rate + int(rate < 16000)) * channels * 2
            raw = bytearray()
            done = threading.Event()

            def capture(data, frame_count, time_info, flags):
                if cancel.is_set() or done.is_set():
                    return None, module.paComplete
                if data:
                    raw.extend(data[:size - len(raw)])
                if len(raw) == size:
                    done.set()
                    return None, module.paComplete
                return None, module.paContinue

            check_cancelled()
            stream = manager.open(format=module.paInt16, channels=channels, rate=rate,
                                  input=True, input_device_index=device_id,
                                  frames_per_buffer=max(256, round(rate * .03)), stream_callback=capture)
            try:
                deadline = time.monotonic() + SAMPLE_SECONDS + 3
                while not done.wait(.05):
                    check_cancelled()
                    if time.monotonic() >= deadline:
                        raise AudioError("声纹录入超时，请检查麦克风后重试。")
                    if not stream.is_active() and not done.is_set():
                        raise AudioError("麦克风已断开，请重新选择设备并录入。")
            finally:
                stream.close()
        check_cancelled()
        pcm = converter.feed(raw)
        check_cancelled()
        return pcm[:SAMPLE_SECONDS * 32000]
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError("声纹录入失败，请检查麦克风连接和 Windows 麦克风权限。") from exc
