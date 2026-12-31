"""Explicitly selected playback or microphone audio capture and speech recognition.

No device or network is opened on import. Raw audio lives only in bounded memory
queues. WASAPI loopback records the selected playback device, including every
application playing on it. Windows application loopback can instead capture
across endpoints with the system output muted. Optional per-turn audio samples are for local
speaker matching only. Loopback does not remove sidetone.
Physical microphone capture is opt-in for each start and never a fallback.
"""
from __future__ import annotations

from array import array
import asyncio
from collections import deque
from dataclasses import dataclass, field
from io import BytesIO
import importlib
import math
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Callable
from urllib.parse import urlsplit
import wave

from . import windows_process_audio
from .local_asr import LocalASRError, LocalASRWorker
from .storage import DEFAULT_SETTINGS


class AudioError(RuntimeError):
    """An actionable, user-facing audio error."""


class SpeechChunk(bytes):
    """PCM or an empty endpoint marker, both ordered through the same queue."""
    def __new__(cls, data, continuation=False, endpoint=False):
        obj = super().__new__(cls, data)
        obj.continuation = continuation
        obj.endpoint = endpoint
        return obj


class EnergySegmenter:
    """PCM16 energy endpoint detector with pre-roll and a strict duration bound.

    This is an energy detector, not speaker diarization. Local Whisper adds its
    own Silero speech filter. Counting voiced samples rejects brief clicks.
    """

    def __init__(self, sample_rate: int, channels: int, *, silence_ms=700,
                 min_speech_ms=300, max_segment_s=12, energy_threshold=0.008,
                 pre_roll_ms=240):
        if sample_rate <= 0 or channels <= 0:
            raise ValueError("采样率和声道数必须大于零")
        self.sample_rate = sample_rate
        self.channels = channels
        self.silence_samples = max(1, round(sample_rate * silence_ms / 1000))
        self.min_speech_samples = max(1, round(sample_rate * min_speech_ms / 1000))
        self.max_samples = max(1, round(sample_rate * max_segment_s))
        self.pre_roll_samples = min(round(sample_rate * pre_roll_ms / 1000), self.max_samples // 2)
        self.threshold = float(energy_threshold)
        self.level = 0.0
        self._pre: deque[tuple[bytes, int]] = deque()
        self._pre_samples = 0
        self._parts: list[bytes] = []
        self._total = self._voiced = self._silent = 0
        self._awaiting_endpoint = False
        self._endpoint_silence = 0

    def reset(self):
        self._pre.clear()
        self._pre_samples = 0
        self._parts.clear()
        self._total = self._voiced = self._silent = 0
        self._awaiting_endpoint = False
        self._endpoint_silence = 0

    def cut(self) -> SpeechChunk | None:
        """End the current utterance without waiting for the silence timer."""
        if not self._voiced and not self._awaiting_endpoint:
            return None
        chunks = self._finish(manual=True)
        return chunks[0] if chunks and not chunks[0].endpoint else None

    def feed(self, pcm: bytes) -> list[bytes]:
        alignment = 2 * self.channels
        if len(pcm) % alignment:
            raise ValueError("PCM 音频帧不完整")
        count = len(pcm) // alignment
        if not count:
            self.level = 0.0
            return []
        # Handle unusually large callbacks without exceeding the segment bound.
        if count > self.max_samples:
            result = []
            step = self.max_samples * alignment
            for offset in range(0, len(pcm), step):
                result.extend(self.feed(pcm[offset:offset + step]))
            return result
        values = array("h")
        values.frombytes(pcm)
        if sys.byteorder != "little":
            values.byteswap()
        self.level = max(math.sqrt(sum(v * v for v in values[channel::self.channels]) / count)
                         for channel in range(self.channels)) / 32768
        # Hysteresis keeps a quieter syllable at the end of an already-started
        # phrase instead of treating it as silence and trimming it away.
        threshold = self.threshold * (0.6 if self._parts or self._awaiting_endpoint else 1.0)
        voiced = self.level >= threshold
        if not self._parts and not voiced:
            self._remember(pcm, count)
            if self._awaiting_endpoint:
                self._endpoint_silence += count
                if self._endpoint_silence >= self.silence_samples:
                    self._awaiting_endpoint = False
                    self._endpoint_silence = 0
                    # A speaker may finish exactly on the forced cut. An empty
                    # marker preserves FIFO ordering behind its ASR work without
                    # uploading/transcribing silence or waiting for another word.
                    return [SpeechChunk(b"", endpoint=True)]
            return []
        if not self._parts:
            self._endpoint_silence = 0
            self._parts = [part for part, _ in self._pre]
            self._total = self._pre_samples
            self._pre.clear()
            self._pre_samples = 0
        # A callback can cross a forced segment boundary. Split on a frame.
        room = self.max_samples - self._total
        if voiced and room <= 0:
            result = self._finish(forced=True)
            result.extend(self.feed(pcm))
            return result
        if voiced and count > room:
            first = pcm[:room * alignment]
            rest = pcm[room * alignment:]
            self._append(first, room, voiced)
            result = self._finish(forced=True)
            result.extend(self.feed(rest))
            return result
        self._append(pcm, count, voiced)
        if self._silent >= self.silence_samples or (voiced and self._total >= self.max_samples):
            return self._finish(forced=self._silent < self.silence_samples)
        return []

    def _remember(self, pcm, count):
        self._pre.append((pcm, count))
        self._pre_samples += count
        while self._pre_samples > self.pre_roll_samples and self._pre:
            excess = self._pre_samples - self.pre_roll_samples
            first, first_count = self._pre.popleft()
            removed = min(first_count, excess)
            self._pre_samples -= removed
            if removed < first_count:
                self._pre.appendleft((first[removed * 2 * self.channels:], first_count - removed))

    def _append(self, pcm, count, voiced):
        self._parts.append(pcm)
        self._total += count
        if voiced:
            self._voiced += count
            self._silent = 0
        else:
            self._silent += count

    def _finish(self, forced=False, manual=False):
        was_awaiting = self._awaiting_endpoint
        # Preserve a short follow-up confirmed by the user, or a brief tail
        # belonging to an existing utterance. Never submit pure silence.
        accepted = self._voiced >= self.min_speech_samples or ((manual or was_awaiting) and self._voiced > 0)
        data = b"".join(self._parts) if accepted else b""
        if accepted and self._silent:
            # Keep 150 ms of trailing silence, reducing ASR work.
            trim = max(0, self._silent - round(self.sample_rate * 0.15), self._total - self.max_samples)
            if trim:
                data = data[:-trim * 2 * self.channels]
        self.reset()
        self._awaiting_endpoint = forced and (accepted or was_awaiting)
        if data:
            return [SpeechChunk(data, continuation=forced)]
        if was_awaiting and not forced:
            return [SpeechChunk(b"", endpoint=True)]
        return []


def _wav_bytes(pcm: bytes, rate: int, channels: int) -> bytes:
    buffer = BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return buffer.getvalue()


def _replace_oldest(target: queue.Queue, item) -> bool:
    """Never block the PortAudio callback; return whether an item was dropped."""
    try:
        target.put_nowait(item)
        return False
    except queue.Full:
        try:
            target.get_nowait()
        except queue.Empty:
            pass
        try:
            target.put_nowait(item)
        except queue.Full:
            pass
        return True


def _cloud_url(value: str) -> str:
    url = str(value).strip()
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == "https" and parsed.hostname and not parsed.username
                 and not parsed.password and not parsed.fragment
                 and parsed.path.rstrip("/").endswith("/audio/transcriptions"))
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise AudioError("请填写 HTTPS 云端语音接口完整地址，以 /audio/transcriptions 结尾；地址中不能包含账号密码。")
    return url


class PCM16StreamConverter:
    """Stateful audioop conversion to the realtime service's PCM16/16k/mono.

    A stable active channel avoids cancelling opposite-phase stereo. The
    CPython audioop backport preserves resampling state across input callbacks.
    """
    def __init__(self, rate, channels):
        if rate < 1 or channels < 1:
            raise AudioError("采样率和声道数必须大于零。")
        try:
            self._audioop = importlib.import_module("audioop")
        except ImportError as exc:
            raise AudioError("实时语音转换组件未就绪，请运行语音组件安装脚本。") from exc
        self.rate, self.channels = rate, channels
        self._state = None
        self._channel = None
        self.level = 0.0

    def feed(self, pcm):
        if len(pcm) % (2 * self.channels):
            raise AudioError("系统播放声音的 PCM 帧不完整。")
        if not pcm:
            return b""
        values = array("h", pcm)
        if sys.byteorder != "little":
            values.byteswap()
        count = len(values) // self.channels
        powers = [sum(v * v for v in values[channel::self.channels]) / count
                  for channel in range(self.channels)]
        strongest = max(range(self.channels), key=lambda channel: powers[channel])
        if self._channel is None or powers[self._channel] < powers[strongest] * 0.1:
            self._channel = strongest
        self.level = math.sqrt(max(powers)) / 32768
        mono = values[self._channel::self.channels]
        if sys.byteorder != "little":
            mono.byteswap()
        converted, self._state = self._audioop.ratecv(mono.tobytes(), 2, 1,
                                                     self.rate, 16000, self._state)
        return converted


def _speaker_sample(pcm: bytes, rate: int, channels: int) -> bytes:
    """Use up to eight seconds of the same speech sent for recognition."""
    sample = pcm[:8 * rate * channels * 2]
    if rate == 16000 and channels == 1:
        return sample
    try:
        return PCM16StreamConverter(rate, channels).feed(sample)
    except (AudioError, ValueError):
        # Optional conversion must not discard an otherwise valid transcript.
        return b""


class RealtimeActivity:
    """One tick per 100 ms of mono PCM16. Never include audio in events."""

    PACKET_MS = 100
    PACKET_BYTES = 16000 * 2 * PACKET_MS // 1000

    def __init__(self):
        self.recent = deque(maxlen=12)
        self.silence_ms = 0
        self.packet_seq = 0
        self.speech_seq = 0
        self.floor = 60.0
        self.levels = deque(maxlen=60)

    def feed(self, packet):
        if len(packet) != self.PACKET_BYTES:
            raise AudioError("实时语音活动检测需要完整的 100 毫秒音频包。")
        samples = array("h", packet)
        if sys.byteorder != "little":
            samples.byteswap()
        rms = math.sqrt(sum(x * x for x in samples) / len(samples))
        # Track room noise, limiting how much a loud speaker can raise the floor.
        self.levels.append(rms)
        threshold = max(92, min(240, self.floor * 2.1))
        if len(self.levels) >= 20:
            # A reverberant room can exceed the old ceiling even in a pause.
            # Require a contrast between quiet and spoken frames before adapting.
            levels = sorted(self.levels)
            low = levels[len(levels) // 10]
            if levels[-len(levels) // 5] > 3 * low:
                threshold = max(threshold, min(600, low * 1.65))
        quiet = rms < threshold
        self.floor += (.1 if rms < self.floor else .015) * (min(rms, 180) - self.floor)
        self.packet_seq += 1
        if not quiet and (not self.speech_seq or self.silence_ms):
            self.speech_seq = self.packet_seq
        self.silence_ms = min(30000, self.silence_ms + self.PACKET_MS) if quiet else 0
        self.recent.append(packet)
        return self.snapshot()

    def snapshot(self):
        return {"type": "speech_activity", "silence_ms": self.silence_ms,
                "packet_seq": self.packet_seq, "speech_seq": self.speech_seq}


def _read_realtime_loopback(stream, stop):
    """An early WASAPI wake with no frames is not a full tick of silence."""
    timeout_ms = RealtimeActivity.PACKET_MS
    deadline = time.monotonic() + timeout_ms / 1000
    while timeout_ms > 0 and not stop.is_set():
        pcm = stream.read(timeout_ms)
        if pcm or not stream.is_active():
            return pcm
        timeout_ms = math.ceil((deadline - time.monotonic()) * 1000)
    return b""


@dataclass
class _Run:
    settings: dict
    secrets: dict
    device: dict
    stop: threading.Event = field(default_factory=threading.Event)
    frames: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=40))
    # Two buffered segments plus one slot reserved for a manual cut.
    segments: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=3))
    detector: EnergySegmenter | None = None
    captured_frame: int = 0
    processed_frame: int = 0
    cut_frame: int = 0
    cut_remaining: int = 0
    capture_thread: threading.Thread | None = None
    asr_thread: threading.Thread | None = None
    dropped_frames: int = 0
    dropped_segments: int = 0
    cloud_loop: object = None
    cloud_task: object = None
    qwen_client: object = None
    qwen_ready: threading.Event = field(default_factory=threading.Event)
    reconnecting: bool = False
    qwen_audio: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=32))
    activity: RealtimeActivity = field(default_factory=RealtimeActivity)


class AudioService:
    def __init__(self, data_dir: Path, emit: Callable[[dict], None],
                 on_transcript: Callable[[dict], None]):
        self.data_dir = Path(data_dir)
        self.emit = emit
        self.on_transcript = on_transcript
        self._lock = threading.RLock()
        self._settings: dict = {}
        self._secrets: dict = {}
        self._run: _Run | None = None
        self._model = None
        self._model_name: str | None = None
        self._warmup_thread: threading.Thread | None = None
        self._warmup_cancel = threading.Event()
        self._asr_generation = 0
        self._closed = False
        self._state = {"state": "idle", "message": "尚未监听", "listening": False,
                       "asr_state": "idle", "asr_message": "语音识别待命"}

    def configure(self, settings: dict, secrets: dict):
        obsolete = None
        with self._lock:
            if self._run:
                raise AudioError("请先停止监听，再修改语音设置。")
            previous = (self._settings.get("asr_provider", "local"), self._settings.get("whisper_model", "base"))
            selected = (settings.get("asr_provider", "local"), settings.get("whisper_model", "base"))
            if previous != selected:
                self._asr_generation += 1
                self._warmup_cancel.set()
                self._warmup_thread = None
                obsolete, self._model = self._model, None
                self._model_name = None
                self._status("asr", "idle", "语音设置已更新，模型需要重新加载。")
            self._settings = dict(settings)
            self._secrets = dict(secrets)
        if obsolete is not None:
            obsolete.close()

    @staticmethod
    def _pyaudio():
        if sys.platform == "darwin":
            from . import macos_audio
            return macos_audio
        if sys.platform != "win32":
            raise AudioError("系统声音监听支持 Windows 和 macOS 13 及以上。手动输入问题仍可使用。")
        try:
            return importlib.import_module("pyaudiowpatch")
        except (ImportError, OSError) as exc:
            raise AudioError("系统声音组件未就绪，请运行安装脚本安装 requirements-audio.txt（PyAudioWPatch）。") from exc

    def devices(self) -> list[dict]:
        devices = []
        if windows_process_audio.supported():
            info = windows_process_audio.device_info()
            devices.append({"id": info["index"], "name": info["name"], "is_default": False,
                            "source": "playback", "process_loopback": True,
                            "sample_rate": info["defaultSampleRate"], "channels": info["maxInputChannels"]})
        try:
            devices.extend(self._portaudio_devices())
        except AudioError:
            # Application loopback does not depend on a specific output device.
            if not devices:
                raise
        return devices

    def _portaudio_devices(self):
        module = self._pyaudio()
        try:
            with module.PyAudio() as manager:
                host = manager.get_host_api_info_by_type(module.paWASAPI)
                try:
                    default_id = int(manager.get_default_wasapi_loopback()["index"])
                except (OSError, ValueError):
                    default_id = None
                playback = [{"id": int(device["index"]), "name": str(device["name"]),
                         "is_default": int(device["index"]) == default_id,
                          "source": "playback",
                         "sample_rate": int(device["defaultSampleRate"]),
                         "channels": int(device["maxInputChannels"])}
                        for device in manager.get_loopback_device_info_generator()
                        if device.get("isLoopbackDevice")
                        and device.get("hostApi") == host["index"]
                        and device.get("maxInputChannels", 0) > 0]
                if sys.platform != "win32":
                    return playback
                microphones = [{"id": int(device["index"]), "name": str(device["name"]),
                                "is_default": int(device["index"]) == host.get("defaultInputDevice"),
                                "source": "microphone", "sample_rate": int(device["defaultSampleRate"]),
                                "channels": int(device["maxInputChannels"])}
                               for device in manager.get_device_info_generator()
                               if not device.get("isLoopbackDevice")
                               and device.get("hostApi") == host["index"]
                               and device.get("maxInputChannels", 0) > 0]
                return playback + microphones
        except (OSError, ValueError) as exc:
            raise AudioError("无法枚举音频设备。请连接耳机、扬声器或麦克风，并检查系统声音设置。") from exc

    def _select_device(self, selected, microphone):
        if microphone and (sys.platform != "win32" or selected is None):
            raise AudioError("请在 Windows 上手动选择一个具体的麦克风设备。")
        if selected == windows_process_audio.DEVICE_ID:
            if microphone:
                raise AudioError("静音采集不能用作麦克风。")
            if not windows_process_audio.supported():
                raise AudioError("此系统不支持静音采集，请选择具体的耳机或扬声器。")
            return None, windows_process_audio.device_info()
        module = self._pyaudio()
        # PortAudio/WASAPI initialization carries thread-local COM
        # state. Finish this temporary enumeration before the capture
        # thread creates and owns its own manager and stream.
        with module.PyAudio() as manager:
            host = manager.get_host_api_info_by_type(module.paWASAPI)
            device = (manager.get_default_wasapi_loopback() if selected is None
                      else manager.get_device_info_by_index(int(selected)))
            # A physical microphone requires explicit opt-in; never
            # allow an old playback identifier to open a microphone.
            if device.get("hostApi") != host["index"]:
                raise AudioError("请选择 WASAPI 音频设备。")
            if microphone and device.get("isLoopbackDevice"):
                raise AudioError("请选择麦克风，而不是电脑播放设备。")
            if not microphone and not device.get("isLoopbackDevice"):
                raise AudioError("电脑声音模式不能选择麦克风，请手动切换为麦克风模式。")
            if device.get("maxInputChannels", 0) < 1:
                raise AudioError("所选设备不支持音频输入。")
        return module, device

    def start(self, device_id=None, *, microphone=False):
        with self._lock:
            if self._closed:
                raise AudioError("语音服务已关闭，请重新启动工具。")
            if self._run:
                return
            settings, secrets = dict(self._settings), dict(self._secrets)
            provider = settings.get("asr_provider", "local")
            if provider == "qwen":
                if not secrets.get("cloud_asr_key"):
                    raise AudioError("请先填写阿里云百炼语音 API Key。DeepSeek Key 不用于语音识别。")
            elif provider == "cloud":
                _cloud_url(settings.get("cloud_asr_url", ""))
                if not secrets.get("cloud_asr_key"):
                    raise AudioError("请先填写云端语音识别 API Key。DeepSeek Key 不用于语音识别。")
                if not str(settings.get("cloud_asr_model", "")).strip():
                    raise AudioError("请填写云端语音识别模型名称。")
            elif provider != "local":
                raise AudioError("请选择阿里云实时识别、本地识别或兼容云端识别。")
            try:
                selected = settings.get("device_id") if device_id is None and not microphone else device_id
                module, device = self._select_device(selected, microphone)
                run = _Run(settings, secrets, dict(device))
                self._run = run
                self._status("audio", "loading", "正在打开麦克风…" if microphone else "正在打开系统播放设备…", run)
                run.capture_thread = threading.Thread(target=self._capture, args=(run, module),
                                                      name="system-playback", daemon=True)
                run.asr_thread = threading.Thread(target=self._recognize, args=(run,),
                                                  name="interview-asr", daemon=True)
                run.capture_thread.start()
                run.asr_thread.start()
            except BaseException as exc:
                if self._run:
                    self._run.stop.set()
                    self._run = None
                self._state.update(state="error", listening=False)
                if isinstance(exc, AudioError):
                    raise
                raise AudioError("无法打开音频设备。请刷新设备并重新选择；使用麦克风时请检查 Windows 麦克风隐私权限。") from exc

    def _active(self, run):
        return self._run is run and not run.stop.is_set() and not self._closed

    def activity_snapshot(self) -> dict | None:
        """Read the latest capture state independently of queued notifications."""
        with self._lock:
            run = self._run
            if run and self._active(run) and run.activity.packet_seq:
                return run.activity.snapshot()
        return None

    def preview_pcm(self, item_id: str) -> bytes | None:
        """Access a tracked realtime turn without putting PCM into partial events."""
        with self._lock:
            run = self._run
            if not run or not self._active(run) or not run.settings.get("speaker_tracking"):
                return None
            client = run.qwen_client
        # SDK callbacks acquire the stream lock before entering this service.
        # Never call back into the stream with the service lock held.
        if client is None:
            return None
        pcm = client.preview_pcm(item_id)
        with self._lock:
            return pcm if self._active(run) and run.qwen_client is client else None

    def recent_pcm(self):
        with self._lock:
            run = self._run
            if run and self._active(run) and run.settings.get("speaker_tracking"):
                return b"".join(run.activity.recent)
        return None

    def request_cut(self) -> bool:
        """Flush chunked speech and notify the controller after its ASR drains."""
        with self._lock:
            run = self._run
            if not run or not self._active(run) or run.settings.get("asr_provider") == "qwen":
                return False
            if run.cut_frame or run.cut_remaining:
                return True
            # Include frames still in the callback queue *and* a frame already
            # dequeued by capture but waiting for this lock. Never wait here.
            latest = run.captured_frame
            if latest > run.processed_frame:
                run.cut_frame = latest
                return True
            self._flush_cut(run)
            return bool(run.cut_remaining)

    def _flush_cut(self, run):
        tail = run.detector.cut() if run.detector else None
        if tail:
            run.segments.put_nowait(tail)
        # Both enqueue and task_done run under this lock. Include the chunk
        # already taken from the queue by a potentially slow ASR request.
        run.cut_remaining = run.segments.unfinished_tasks
        if run.cut_frame and not run.cut_remaining:
            # The deferred frames may be below threshold, or ASR may have
            # completed while capture caught up. Resolve the accepted request.
            self.on_transcript({"text": "", "endpoint": True, "manual_cut": True})
        run.cut_frame = 0

    def _queue_segment(self, run, segment):
        # During a cut protect the queued question, even under ASR overload.
        if run.segments.qsize() >= run.segments.maxsize - 1:
            if run.cut_remaining:
                run.dropped_segments += 1
                return
            try:
                run.segments.get_nowait()
                run.segments.task_done()
                run.dropped_segments += 1
            except queue.Empty:
                pass
        run.segments.put_nowait(segment)

    def _segment_done(self, run):
        run.segments.task_done()
        if run.cut_remaining:
            run.cut_remaining -= 1
            if not run.cut_remaining:
                self.on_transcript({"text": "", "endpoint": True, "manual_cut": True})

    def _emit_run(self, run, event):
        with self._lock:
            if self._active(run):
                self.emit(event)

    def _status(self, component, state, message, run=None):
        with self._lock:
            if self._closed or (run is not None and not self._active(run)):
                return
            if component == "audio":
                self._state.update(state=state, message=message,
                                   listening=state in {"loading", "listening"})
            else:
                self._state.update(asr_state=state, asr_message=message)
            self.emit({"type": "status", "component": component, "state": state, "message": message})

    def _fail(self, run, message):
        worker = None
        qwen_client = None
        with self._lock:
            if not self._active(run):
                return
            run.stop.set()
            self._run = None
            qwen_client = run.qwen_client
            for pending in (run.frames, run.segments, run.qwen_audio):
                while True:
                    try:
                        pending.get_nowait()
                    except queue.Empty:
                        break
            if run.settings.get("asr_provider", "local") == "local":
                self._asr_generation += 1
                self._warmup_cancel.set()
                self._warmup_thread = None
                worker, self._model = self._model, None
                self._model_name = None
            self._status("audio", "error", message)
            self._status("asr", "error", message)
            self.emit({"type": "error", "message": message})
        if worker is not None:
            worker.close()
        if qwen_client is not None:
            qwen_client.close()

    def _capture(self, run, module):
        manager = stream = None
        try:
            realtime = run.settings.get("asr_provider") == "qwen"
            # Begin capture only once the realtime connection is ready, so TLS
            # setup cannot leave the user several seconds behind the speaker.
            if realtime:
                while not run.qwen_ready.wait(0.1):
                    if run.stop.is_set():
                        return
            if run.stop.is_set():
                return
            device = run.device
            process_loopback = device.get("processLoopback", False)
            if not process_loopback:
                manager = module.PyAudio()
                host = manager.get_host_api_info_by_type(module.paWASAPI)
                device = manager.get_device_info_by_index(int(run.device["index"]))
                # Re-check the expected type and name on the capture thread so a
                # stale index cannot silently switch between playback and microphone.
                if (bool(device.get("isLoopbackDevice")) != bool(run.device.get("isLoopbackDevice"))
                        or device.get("hostApi") != host["index"]
                        or device.get("maxInputChannels", 0) < 1
                        or device.get("name") != run.device.get("name")):
                    raise AudioError("播放设备在启动时发生变化。请刷新设备并重新选择当前音频输入。")
                with self._lock:
                    if not self._active(run):
                        return
                    run.device = dict(device)
            rate, channels = int(device["defaultSampleRate"]), int(device["maxInputChannels"])
            detector = None if realtime else EnergySegmenter(rate, channels, **{key: run.settings[key] for key in
                ("silence_ms", "min_speech_ms", "max_segment_s", "energy_threshold") if key in run.settings})
            run.detector = detector
            converter = PCM16StreamConverter(rate, channels) if realtime else None
            realtime_pcm = bytearray()
            if run.stop.is_set():
                return
            if process_loopback:
                stream = windows_process_audio.ProcessAudioStream(run.stop)
            else:
                def callback(data, frame_count, time_info, flags):
                    if run.stop.is_set():
                        return (None, module.paComplete)
                    if data:
                        if not realtime:
                            # The callback is the sole producer. Digital silence
                            # cannot start an utterance, so it needs no new fence.
                            if data != bytes(len(data)):
                                run.captured_frame += 1
                            data = (run.captured_frame, data)
                        if _replace_oldest(run.frames, data):
                            run.dropped_frames += 1
                    return (None, module.paContinue)
                stream = manager.open(format=module.paInt16, channels=channels, rate=rate,
                                      input=True, input_device_index=int(device["index"]),
                                      frames_per_buffer=max(256, round(rate * 0.03)), stream_callback=callback,
                                      **({"cancel_event": run.stop} if sys.platform == "darwin" else {}))
            self._status("audio", "listening", "正在监听：" + str(device["name"]), run)
            last_level = last_warn = 0.0
            previous_drops = 0
            read_timeout = RealtimeActivity.PACKET_MS / 1000 if realtime else 0.15
            packet_bytes = RealtimeActivity.PACKET_BYTES
            while not run.stop.is_set():
                frame = None
                if process_loopback:
                    # Native events and COM calls stay on this capture thread.
                    pcm = _read_realtime_loopback(stream, run.stop) if realtime else stream.read()
                    if not realtime and pcm:
                        run.captured_frame += 1
                        frame = run.captured_frame
                else:
                    try:
                        pcm = run.frames.get(timeout=read_timeout)
                        if not realtime:
                            frame, pcm = pcm
                    except queue.Empty:
                        pcm = b""
                if not pcm:
                    if run.stop.is_set():
                        break
                    if not stream.is_active():
                        raise AudioError("音频流已中断，请刷新并重新选择输入设备。")
                    # Some Windows drivers stop sending packets when all apps
                    # become silent. Advance endpoint timing using silence so
                    # the final question is still recognized after playback ends.
                    pcm = b"\0\0" * round(rate * read_timeout) * channels
                if run.stop.is_set():
                    break
                if realtime:
                    if run.dropped_frames != previous_drops:
                        raise AudioError("系统声音采集出现积压，实时识别已停止。请关闭占用资源的程序后重新监听。")
                    realtime_pcm.extend(converter.feed(pcm))
                    while len(realtime_pcm) >= packet_bytes and not run.stop.is_set():
                        packet = bytes(realtime_pcm[:packet_bytes])
                        del realtime_pcm[:packet_bytes]
                        with self._lock:
                            if not self._active(run):
                                return
                            self.emit(run.activity.feed(packet))
                        try:
                            if not run.reconnecting and run.qwen_audio.qsize() >= 12:
                                raise queue.Full
                            run.qwen_audio.put_nowait(packet)
                        except queue.Full as exc:
                            raise AudioError("云端语音连接发送积压，已停止监听以避免延迟累积。请检查网络后重试。") from exc
                    level = converter.level
                else:
                    with self._lock:
                        if not self._active(run):
                            break
                        if run.cut_frame and frame is not None and frame > run.cut_frame:
                            # Overload dropped the boundary frame. Never include
                            # post-keypress speech in the pending question.
                            self._flush_cut(run)
                        if run.dropped_frames != previous_drops:
                            # A discontinuity must not splice unrelated words together.
                            detector.reset()
                            previous_drops = run.dropped_frames
                        for segment in detector.feed(pcm):
                            self._queue_segment(run, segment)
                        if frame is not None:
                            run.processed_frame = frame
                            if run.cut_frame and frame == run.cut_frame:
                                self._flush_cut(run)
                    level = detector.level
                now = time.monotonic()
                if now - last_level >= 0.10:
                    self._emit_run(run, {"type": "level", "value": min(1.0, level * 5)})
                    last_level = now
                if (run.dropped_frames or run.dropped_segments) and now - last_warn > 15:
                    self._emit_run(run, {"type": "warning", "message":
                        "语音识别暂时跟不上播放速度，已跳过部分片段以降低延迟。可改用 tiny 模型或更快的云端识别。"})
                    last_warn = now
        except windows_process_audio.ProcessAudioError as exc:
            self._fail(run, f"{exc} 可改选具体的耳机或扬声器后重试。")
        except Exception as exc:
            self._fail(run, str(exc) if isinstance(exc, AudioError) else
                       "系统声音采集失败。请确认设备仍已连接，关闭占用音频的独占模式，再重试。")
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            if manager is not None:
                manager.terminate()

    def _get_model(self, name, *, run=None, generation=None, cancel=None):
        if name not in {"tiny", "base", "small"}:
            raise AudioError("本地语音模型请选择 tiny、base 或 small。")
        obsolete = None
        with self._lock:
            if (self._closed or (run is not None and not self._active(run))
                    or (generation is not None and generation != self._asr_generation)
                    or (cancel is not None and cancel.is_set())):
                raise AudioError("本地语音识别已取消。")
            if self._model is None or self._model_name != name:
                obsolete = self._model
                self._model = LocalASRWorker(name, self.data_dir / "models")
                self._model_name = name
            model = self._model
        if obsolete is not None:
            obsolete.close()
        try:
            model.initialize(cancel)
        except LocalASRError as exc:
            with self._lock:
                if self._model is model:
                    self._model = self._model_name = None
            model.close()
            raise AudioError(str(exc)) from exc
        return model

    def warmup(self):
        with self._lock:
            if self._closed:
                raise AudioError("语音服务已关闭。")
            if self._settings.get("asr_provider", "local") != "local":
                self._status("asr", "ready", "云端识别无需本地模型预热。")
                return
            if self._warmup_thread and self._warmup_thread.is_alive():
                return
            name = self._settings.get("whisper_model", "base")
            generation = self._asr_generation
            cancel = self._warmup_cancel = threading.Event()
            self._status("asr", "loading", "正在预热本地模型；首次使用会下载模型到 data/models…")
            def load():
                try:
                    model = self._get_model(name, generation=generation, cancel=cancel)
                    with self._lock:
                        if (not cancel.is_set() and generation == self._asr_generation
                                and self._model is model and model.ready):
                            self._status("asr", "ready", "本地语音模型已就绪（CPU int8）。")
                except Exception as exc:
                    with self._lock:
                        if not cancel.is_set() and generation == self._asr_generation:
                            self._status("asr", "error", str(exc) if isinstance(exc, AudioError) else "本地模型预热失败，请重试。")
            self._warmup_thread = threading.Thread(target=load, name="asr-warmup", daemon=True)
            self._warmup_thread.start()

    def _recognize(self, run):
        if run.settings.get("asr_provider") == "qwen":
            self._recognize_qwen(run)
            return
        try:
            local = run.settings.get("asr_provider", "local") == "local"
            model = None
            if local:
                self._status("asr", "loading", "正在加载本地语音模型；首次可能需要下载…", run)
                model = self._get_model(run.settings.get("whisper_model", "base"), run=run, cancel=run.stop)
            self._status("asr", "ready", "语音识别已就绪", run)
            while not run.stop.is_set():
                try:
                    pcm = run.segments.get(timeout=0.15)
                except queue.Empty:
                    continue
                if run.stop.is_set():
                    break
                if getattr(pcm, "endpoint", False):
                    # Do not test bool(pcm): the empty bytes marker is deliberate.
                    # Its position in the queue ensures preceding ASR finishes
                    # before the application closes a continuation group.
                    with self._lock:
                        if self._active(run):
                            self.on_transcript({"text": "", "asr_ms": 0,
                                                "continuation": False, "endpoint": True})
                            self._segment_done(run)
                    continue
                self._status("asr", "transcribing", "正在识别刚刚的提问…", run)
                started = time.monotonic()
                rate, channels = int(run.device["defaultSampleRate"]), int(run.device["maxInputChannels"])
                wav = _wav_bytes(pcm, rate, channels)
                if local:
                    text = self._transcribe_local(model, wav, run)
                else:
                    text = self._transcribe_cloud(wav, run)
                elapsed = round((time.monotonic() - started) * 1000)
                continuation = bool(getattr(pcm, "continuation", False))
                result = {"text": text.strip(), "asr_ms": elapsed, "continuation": continuation}
                if result["text"] and run.settings.get("speaker_tracking") and not run.stop.is_set():
                    sample = _speaker_sample(pcm, rate, channels)
                    if sample:
                        result["_speaker_pcm"] = sample
                # Hold the state lock through delivery: stop() cannot return and
                # then receive a stale transcript from this generation.
                with self._lock:
                    if self._active(run):
                        if result["text"]:
                            self.on_transcript(result)
                        elif not continuation:
                            # VAD/ASR may reject a very short final voiced tail;
                            # the acoustic endpoint still ends prior text.
                            self.on_transcript({"text": "", "asr_ms": elapsed,
                                                "continuation": False, "endpoint": True})
                        self._segment_done(run)
                self._status("asr", "ready", "语音识别已就绪", run)
        except Exception as exc:
            self._fail(run, str(exc) if isinstance(exc, AudioError) else
                       "语音识别失败，监听已停止。请检查模型、语音接口和网络后重试。")

    def _recognize_qwen(self, run):
        try:
            from .qwen_asr import QwenASRError, QwenASRStream
        except ImportError:
            self._fail(run, "阿里云实时语音组件未就绪，请运行语音组件安装脚本。")
            return
        for attempt in range(2):
            try:
                self._qwen_connection(run, QwenASRStream)
                return
            except QwenASRError as exc:
                if run.stop.is_set():
                    return
                if attempt or not any(msg in str(exc) for msg in ("超时", "连接失败或已中断")):
                    self._fail(run, str(exc))
                    return
                with self._lock:
                    if not self._active(run):
                        return
                    run.reconnecting = True
                    self.emit({"type": "asr_reconnecting"})
                    self._status("asr", "loading", "语音连接中断，正在重连。中断处可能缺字。", run)
            except Exception as exc:
                self._fail(run, str(exc) if isinstance(exc, AudioError) else
                           "阿里云实时语音连接中断，请检查网络及百炼 API Key 后重新监听。")
                return

    def _qwen_connection(self, run, stream_factory):
        client = None
        try:
            def final(text):
                if not isinstance(text, str) or not text.strip():
                    return
                with self._lock:
                    if self._active(run) and run.qwen_client is client:
                        # Keep the item ID even when a preview was already submitted.
                        result = {"text": text.strip(), "continuation": False,
                                  "item_id": getattr(client, "current_item_id", None),
                                  "asr_ms": None, "provider": "qwen", "speech_endpoint": True}
                        sample = getattr(client, "current_item_pcm", None)
                        if run.settings.get("speaker_tracking") and sample:
                            result["_speaker_pcm"] = sample
                        self.on_transcript(result)
                        self._status("asr", "ready", "阿里云实时识别正在倾听…", run)
            def partial(text):
                if isinstance(text, str) and run.qwen_client is client:
                    self._emit_run(run, {"type": "transcript_partial", "text": text,
                                        "item_id": getattr(client, "current_item_id", None)})
            client = stream_factory(run.secrets.get("cloud_asr_key", ""),
                language=run.settings.get("asr_language", "auto"),
                vocabulary=run.settings.get("asr_vocabulary", "general"),
                # A verified cloud endpoint can also release a question.
                silence_ms=run.settings.get("qwen_quiet_ms", DEFAULT_SETTINGS["qwen_quiet_ms"]),
                on_final=final, on_partial=partial)
            if run.settings.get("speaker_tracking"):
                client.enable_speaker_tracking()
            with self._lock:
                if not self._active(run):
                    return
                run.qwen_client = client
            self._status("asr", "loading", "正在连接阿里云实时语音识别…", run)
            client.connect(cancel=run.stop)
            if run.stop.is_set():
                return
            run.qwen_ready.set()
            self._status("asr", "ready", "阿里云实时语音识别已连接。", run)
            while not run.stop.is_set():
                try:
                    packet = run.qwen_audio.get(timeout=0.1)
                except queue.Empty:
                    client.check_error()
                    continue
                if run.stop.is_set():
                    break
                client.send_audio(packet)
                client.check_error()
                if run.reconnecting and run.qwen_audio.qsize() < 10:
                    run.reconnecting = False
        finally:
            # Close outside AudioService's state lock. SDK callbacks may enter
            # that lock, so closing under it could deadlock stop vs callback.
            if client is not None:
                with self._lock:
                    if run.qwen_client is client:
                        run.qwen_client = None
                client.close()

    def _transcribe_local(self, model, wav, run):
        if run.stop.is_set():
            return ""
        try:
            language = run.settings.get("asr_language", "auto")
            text = model.transcribe(wav, language=None if language == "auto" else language,
                quality=run.settings.get("asr_quality", "balanced"),
                cancel=run.stop)
            return "" if run.stop.is_set() else text
        except LocalASRError as exc:
            if run.stop.is_set():
                return ""
            raise AudioError(str(exc)) from exc

    @staticmethod
    def _transcribe_cloud(wav, run):
        import httpx
        url = _cloud_url(run.settings.get("cloud_asr_url", ""))
        payload = {"model": str(run.settings["cloud_asr_model"])}
        endpoint = urlsplit(url)
        sensevoice_endpoint = (endpoint.hostname in {"api.siliconflow.cn", "api.siliconflow.com"}
                              and endpoint.path == "/v1/audio/transcriptions"
                              and payload["model"] == "FunAudioLLM/SenseVoiceSmall")
        # This provider documents only file/model and detects the language itself.
        # Keep the full OpenAI-compatible fields for every other endpoint/model.
        if not sensevoice_endpoint:
            payload["response_format"] = "json"
            language = run.settings.get("asr_language", "auto")
            if language != "auto":
                payload["language"] = language
        if run.stop.is_set():
            return ""
        async def request():
            run.cloud_loop = asyncio.get_running_loop()
            run.cloud_task = asyncio.current_task()
            if run.stop.is_set():
                return None
            # No redirect: a custom server cannot forward the Authorization
            # header or recorded audio to another host through a redirect.
            async with asyncio.timeout(30):
                async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=8), follow_redirects=False) as client:
                    return await client.post(url, headers={"Authorization": "Bearer " + run.secrets["cloud_asr_key"]},
                        data=payload, files={"file": ("segment.wav", wav, "audio/wav")})
        try:
            response = asyncio.run(request())
            if response is None or run.stop.is_set():
                return ""
            if response.status_code in {401, 403}:
                raise AudioError("云端语音识别鉴权失败，请检查语音服务专用 API Key。")
            if response.status_code == 429:
                raise AudioError("云端语音识别请求受限或余额不足，请检查服务额度。")
            if not response.is_success:
                raise AudioError(f"云端语音识别返回 HTTP {response.status_code}；请核对接口地址与模型名称。")
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                raise AudioError("云端语音接口未返回 JSON text 字段，请使用兼容的 /audio/transcriptions 接口。")
            return data["text"]
        except asyncio.CancelledError:
            return ""
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise AudioError("云端语音识别超时，请检查网络或改用本地识别。") from exc
        except httpx.RequestError as exc:
            raise AudioError("无法连接云端语音服务，请检查 HTTPS 地址和网络。") from exc
        except ValueError as exc:
            raise AudioError("云端语音接口未返回有效 JSON，请核对接口类型。") from exc
        finally:
            run.cloud_loop = run.cloud_task = None

    def stop(self):
        qwen_client = None
        with self._lock:
            self._asr_generation += 1
            self._warmup_cancel.set()
            self._warmup_thread = None
            worker, self._model = self._model, None
            self._model_name = None
            run = self._run
            self._run = None
            if run:
                run.stop.set()
                qwen_client = run.qwen_client
                if run.cloud_loop and run.cloud_task:
                    try:
                        run.cloud_loop.call_soon_threadsafe(run.cloud_task.cancel)
                    except RuntimeError:
                        pass  # The HTTP worker already closed its event loop.
                # Discard buffered audio and pending segments on explicit stop.
                for pending in (run.frames, run.segments, run.qwen_audio):
                    while True:
                        try:
                            pending.get_nowait()
                        except queue.Empty:
                            break
            self._status("audio", "idle", "监听已停止")
            self._status("asr", "idle", "语音识别已停止")
            if not self._closed:
                self.emit({"type": "level", "value": 0})
                self.emit({"type": "transcript_partial", "text": ""})
        if worker is not None:
            worker.close()
        if qwen_client is not None:
            qwen_client.close()
        if run and run.capture_thread and run.capture_thread is not threading.current_thread():
            run.capture_thread.join(timeout=0.75)
        if run and run.asr_thread and run.asr_thread is not threading.current_thread():
            run.asr_thread.join(timeout=0.75)

    def status(self) -> dict:
        with self._lock:
            run = self._run
            name = self._settings.get("whisper_model", "base")
            realtime = self._settings.get("asr_provider") == "qwen"
            return {**self._state, "listening": run is not None and not run.stop.is_set(),
                    "provider": self._settings.get("asr_provider", "local"),
                    "model": "qwen3-asr-flash-realtime" if realtime else name,
                    "model_ready": self._model is not None and self._model_name == name and self._model.ready,
                    "device_id": int(run.device["index"]) if run else None,
                    "device_name": str(run.device["name"]) if run else None,
                    "queue_depth": (run.qwen_audio.qsize() if realtime else run.segments.qsize()) if run else 0,
                    "dropped_segments": run.dropped_segments if run else 0,
                    "dropped_frames": run.dropped_frames if run else 0}

    def close(self):
        with self._lock:
            self._closed = True
        self.stop()
