"""Cancellable, per-session wrapper around the official DashScope realtime SDK.

Audio is continuous 16 kHz mono, signed little-endian PCM16. Callbacks run on
the SDK receive thread and must return promptly. No audio is saved to disk.
"""
from __future__ import annotations

import base64
from collections import deque
import logging
import queue
import threading
import time
from typing import Callable, Literal


QWEN_ASR_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
QWEN_ASR_MODEL = "qwen3-asr-flash-realtime"
# Fixed vocabulary only. Personal profiles and transcript history stay out of ASR hints.
ROBOTICS_VOCABULARY = (
    "机器人关节模组测试面试。相关术语：驱动板、定位板、电路板、贴片元件、焊接、焊线、排针、"
    "万用表、示波器、主站、从站、上位机、ROS 2、Linux、EtherCAT、CANopen、PP 模式、CSP 模式。"
)
# This model takes a text context. The local priorities order terms without
# injecting weight numbers, duplicate words, or expected answers into speech.
RELIABILITY_TERMS = {
    5: ("松延动力", "Dora", "沃德检测", "赛模", "飞模", "Python", "pH", "可靠性测试", "盐雾测试",
        "氯化钠", "双足人形机器人", "赛车模拟器", "飞行模拟器", "机电一体化"),
    4: ("老化测试", "寿命测试", "回归测试", "整机寿命", "规格寿命", "浸泡测试", "喷淋测试",
        "海水浸泡", "海水配比", "含盐浓度", "氯化钠溶液", "可靠性实验室", "整机", "电机"),
    3: ("偏酸", "偏碱性", "强度不足", "自动化", "数据处理", "编写脚本", "智能硬件"),
}
RELIABILITY_VOCABULARY = "机器人与智能硬件可靠性测试面试。相关术语：" + "、".join(
    term for priority in sorted(RELIABILITY_TERMS, reverse=True) for term in RELIABILITY_TERMS[priority]
) + "。"
ASRVocabulary = Literal["general", "robotics", "reliability"]
_VOCABULARIES = {"general": None, "robotics": ROBOTICS_VOCABULARY, "reliability": RELIABILITY_VOCABULARY}


class _SpeechBuffer:
    """Match server VAD offsets to the sent PCM, under the stream lock.

    Delayed or interleaved finals must never use another item's speech.
    Keep only 45 seconds of audio and a bounded set of timestamp pairs.
    """
    BYTES_PER_MS = 32  # 16 kHz mono PCM16
    MAX_BYTES = 45_000 * BYTES_PER_MS

    def __init__(self):
        self.audio = bytearray()
        self.position = 0
        self.spans = {}
        self.latest_start = -1

    def append(self, pcm):
        self.audio.extend(pcm)
        self.position += len(pcm)
        if len(self.audio) > self.MAX_BYTES:
            del self.audio[:-self.MAX_BYTES]

    def mark(self, message):
        item_id = message.get("item_id")
        if not isinstance(item_id, str) or not item_id:
            return
        if message["type"] == "input_audio_buffer.speech_started":
            start = message.get("audio_start_ms")
            if type(start) is int and start >= 0:
                self.spans[item_id] = (start, None)
                self.latest_start = max(self.latest_start, start)
                if len(self.spans) > 32:
                    del self.spans[next(iter(self.spans))]
        elif item_id in self.spans:
            start, _ = self.spans[item_id]
            end = message.get("audio_end_ms")
            if type(end) is int and end > start:
                self.spans[item_id] = (start, end)

    def take(self, item_id):
        start, end = self.spans.pop(item_id, (None, None))
        if end is None:
            return None
        return self._clip(start, end)

    def preview(self, item_id):
        """Read without consuming the timestamps needed by the eventual final."""
        start, end = self.spans.get(item_id, (None, None))
        if start is None or (end is None and start < self.latest_start):
            # An older item with a missing stop could include a different voice.
            return None
        return self._clip(start, end, preview=True)

    def _clip(self, start, end, *, preview=False):
        oldest = self.position - len(self.audio)
        begin = start * self.BYTES_PER_MS
        stop = self.position if end is None else end * self.BYTES_PER_MS
        if not oldest <= begin < stop <= self.position:
            return None
        if preview:
            # A long VAD span can begin with a different speaker. Prefer
            # recent speech, leaving up to 1.2 s for a reply or ASR lag.
            begin = max(begin, stop - 7200 * self.BYTES_PER_MS)
            stop = min(stop, begin + 6000 * self.BYTES_PER_MS)
        else:
            stop = min(stop, begin + 8000 * self.BYTES_PER_MS)
        return bytes(self.audio[begin - oldest:stop - oldest])


class QwenASRError(RuntimeError):
    """A safe, user-facing ASR failure, without provider response bodies."""


class QwenASRCancelled(QwenASRError):
    """The caller stopped this session."""


class _PrivateRealtimeLogs(logging.Filter):
    def filter(self, record):
        # This SDK module logs incoming transcripts and raw remote errors.
        # Keep other DashScope logging intact, even when SDK debug is enabled.
        path = record.pathname.replace("\\", "/")
        return not path.endswith("/audio/qwen_omni/omni_realtime.py")


def _load_sdk():
    from dashscope.audio.qwen_omni import (
        MultiModality, OmniRealtimeCallback, OmniRealtimeConversation,
    )
    from dashscope.audio.qwen_omni.omni_realtime import TranscriptionParams
    from dashscope.common.logging import logger

    if not any(isinstance(item, _PrivateRealtimeLogs) for item in logger.filters):
        logger.addFilter(_PrivateRealtimeLogs())
    return OmniRealtimeConversation, OmniRealtimeCallback, MultiModality, TranscriptionParams


def _safe_failure(error=None, code=None):
    """Classify structured codes only; never interpolate remote/exception text."""
    if code is None:
        code = getattr(error, "status_code", None)
    value = str(code or "").lower().replace("_", "").replace("-", "")
    if value in {"401", "403", "4001", "invalidapikey", "invalidapi-key",
                 "unauthorized", "authenticationerror", "authenticationfailed",
                 "invalidcredential", "accessdenied"}:
        return "阿里云语音识别鉴权失败，请检查百炼北京地域 API Key 和模型权限。"
    if value in {"429", "throttling", "ratelimitexceeded", "limitrequests",
                 "insufficientquota", "arrearage", "quotaexceeded"}:
        return "阿里云语音识别额度不足或请求过于频繁，请检查百炼余额与限额。"
    if isinstance(error, TimeoutError):
        return "阿里云实时语音连接超时，请检查网络后重新开始监听。"
    return "阿里云实时语音连接失败或已中断，请检查网络、API Key 和服务状态后重试。"


class QwenASRStream:
    """One realtime session. Closed sessions cannot be reused.

    ``close`` cancels without flushing more answers. ``finish`` explicitly
    requests remaining transcripts. Do not hold caller locks while closing:
    an already-running callback is allowed to finish before close returns.
    """

    def __init__(self, api_key: str, *, language: str = "auto",
                 vocabulary: ASRVocabulary = "general",
                 silence_ms: int = 700, on_final: Callable[[str], None],
                 on_partial: Callable[[str], None] | None = None,
                 connect_timeout: float = 8.0):
        if not isinstance(api_key, str) or not api_key.strip():
            raise QwenASRError("请先填写百炼北京地域 API Key，再开始实时语音识别。")
        if (not api_key.isascii() or any(ch.isspace() for ch in api_key.strip())
                or len(api_key) > 512):
            raise QwenASRError("百炼 API Key 格式不正确，请重新粘贴。")
        if language not in {"zh", "en", "auto"}:
            raise QwenASRError("实时识别语言须为中文、英文或自动。")
        if vocabulary not in _VOCABULARIES:
            raise QwenASRError("请选择通用面试、机器人测试或可靠性测试词汇。")
        if not isinstance(silence_ms, int) or not 200 <= silence_ms <= 6000:
            raise QwenASRError("语音停顿时间应为 200 至 6000 毫秒。")
        if not 0 < connect_timeout <= 30:
            raise QwenASRError("实时识别连接超时设置不正确。")
        self._api_key = api_key.strip()
        self.language = language
        self.vocabulary = vocabulary
        self._corpus = _VOCABULARIES[vocabulary]
        self._echo_title = (self._corpus or "").partition("。")[0]
        self._terms = (self._corpus or "").partition("：")[2].rstrip("。")
        self._echo_prefix = "、".join(self._terms.split("、")[:4])
        self.silence_ms = silence_ms
        self.connect_timeout = connect_timeout
        self._on_final = on_final
        self._on_partial = on_partial
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._configured = threading.Event()
        self._finished = threading.Event()
        self._cancel = None
        self._error: str | None = None
        self._state = "new"
        self._conversation = None
        self._operations = queue.Queue(maxsize=2)
        self._worker = None
        self._completed_items = deque(maxlen=256)
        # Callbacks run synchronously under _lock. A partial can be submitted
        # with F2 before the service finalizes the corresponding item.
        self.current_item_id = None
        self.current_item_pcm = None
        self._speech_buffer = None

    def enable_speaker_tracking(self):
        """Opt in before the first packet so the server and local clocks agree."""
        with self._lock:
            if self._state != "new":
                raise QwenASRError("需要在建立实时语音连接前开启说话人识别。")
            self._speech_buffer = _SpeechBuffer()

    def preview_pcm(self, item_id: str) -> bytes | None:
        """Snapshot up to six recent seconds locally for a pending speaker check."""
        with self._lock:
            if (self._speech_buffer is None or not isinstance(item_id, str) or not item_id
                    or (self._cancel is not None and self._cancel.is_set())):
                return None
            return self._speech_buffer.preview(item_id)

    def connect(self, cancel=None):
        self._cancel = cancel
        self.check_error()
        with self._lock:
            if self._state != "new":
                raise QwenASRError("此实时识别会话已启动，请创建新会话后重试。")
            self._state = "connecting"
        deadline = time.monotonic() + self.connect_timeout
        try:
            Conversation, Callback, Modality, Params = _load_sdk()
        except Exception:
            self.close()
            raise QwenASRError("实时语音组件未安装完整，请重新运行安装程序。") from None

        owner = self

        class Events(Callback):
            def on_event(self, message):
                owner._event(message)

            def on_close(self, close_status_code, close_msg):
                if not owner._closed.is_set() and not owner._finished.is_set():
                    owner._record_error(_safe_failure(code=close_status_code))

        class PrivateConversation(Conversation):
            def _on_error(self, ws, error):
                # Official SDK logs raw errors but never forwards them. Surface
                # a curated error and suppress potentially reflected secrets.
                owner._record_error(_safe_failure(error))

        try:
            conversation = PrivateConversation(
                model=QWEN_ASR_MODEL, callback=Events(), url=QWEN_ASR_URL,
                api_key=self._api_key,
            )
            with self._lock:
                self.check_error()
                self._conversation = conversation
                self._worker = threading.Thread(target=self._io_loop,
                                                name="qwen-asr-io", daemon=True)
                self._worker.start()

            def configure():
                conversation.connect()
                if self._closed.is_set():
                    return
                conversation.update_session(
                    output_modalities=[Modality.TEXT],
                    enable_input_audio_transcription=True,
                    enable_turn_detection=True,
                    turn_detection_type="server_vad",
                    turn_detection_threshold=0.0,
                    turn_detection_silence_duration_ms=self.silence_ms,
                    transcription_params=Params(
                        language=None if self.language == "auto" else self.language,
                        sample_rate=16000, input_audio_format="pcm",
                        corpus_text=self._corpus,
                    ),
                )

            self._call(configure, deadline)
            self._wait(self._configured, deadline, "阿里云实时语音初始化超时，请检查网络后重试。")
            with self._lock:
                self.check_error()
                self._state = "ready"
        except QwenASRError:
            self.close()
            raise
        except Exception as error:
            self.close()
            raise QwenASRError(_safe_failure(error)) from None

    def send_audio(self, pcm: bytes):
        self.check_error()
        if not isinstance(pcm, bytes) or len(pcm) % 2:
            raise QwenASRError("实时语音数据应为 16 kHz 单声道 PCM16。")
        if not pcm:
            return
        with self._lock:
            if self._state != "ready":
                raise QwenASRError("实时语音连接尚未就绪或已结束。")
        # Bound each request even if a caller supplies more than the usual
        # 100 ms packet. One worker is reused; no thread per audio packet.
        for offset in range(0, len(pcm), 3200):
            packet = pcm[offset:offset + 3200]
            # Record before sending: a callback can race append_audio's return.
            with self._lock:
                if self._speech_buffer is not None:
                    self._speech_buffer.append(packet)
            encoded = base64.b64encode(packet).decode("ascii")
            self._call(lambda data=encoded: self._conversation.append_audio(data),
                       time.monotonic() + 0.9)

    def check_error(self):
        if self._cancel is not None and self._cancel.is_set():
            self.close()
            raise QwenASRCancelled("实时识别已停止。")
        with self._lock:
            if self._error:
                raise QwenASRError(self._error)
            if self._closed.is_set():
                raise QwenASRCancelled("实时识别已停止。")

    def finish(self, timeout: float = 3.0):
        """Flush the last utterance; only use when final callbacks are wanted."""
        self.check_error()
        if not 0 < timeout <= 30:
            raise QwenASRError("实时识别结束等待时间不正确。")
        with self._lock:
            if self._state != "ready":
                raise QwenASRError("实时语音连接尚未就绪或已结束。")
            self._state = "finishing"
        deadline = time.monotonic() + timeout
        try:
            self._call(self._conversation.end_session_async, deadline)
            self._wait(self._finished, deadline, "等待最后一句识别结果超时，请重新开始监听。")
        finally:
            self.close()

    def close(self):
        """Cancel immediately; discard queued audio and all future callbacks."""
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._state = "closed"
            self._api_key = ""
            self._speech_buffer = None
            self.current_item_pcm = None
        while True:
            try:
                self._operations.get_nowait()
            except queue.Empty:
                break
        try:
            self._operations.put_nowait(None)
        except queue.Full:
            pass
        self._abort_socket()
        if self._conversation is not None:
            # SDK's graceful WebSocket close can wait 3 seconds. It must never
            # hold up the UI or the capture thread on user Stop.
            threading.Thread(target=self._close_sdk, name="qwen-asr-close",
                             daemon=True).start()

    def _abort_socket(self):
        ws = getattr(self._conversation, "ws", None)
        if ws is not None:
            ws.keep_running = False
            sock = getattr(ws, "sock", None)
            if sock is not None:
                try:
                    sock.abort()
                except Exception:
                    pass

    def _close_sdk(self):
        try:
            if getattr(self._conversation, "ws", None) is not None:
                self._conversation.close()
        except Exception:
            pass

    def _record_error(self, message):
        with self._lock:
            if not self._closed.is_set() and self._error is None:
                self._error = message
                self._speech_buffer = None

    def _transcription(self, text, *, final):
        # A quiet passage can return a verbatim copy of the context list.
        # Only mask an isolated echo. A real question mentioning the same
        # words, or a shorter final enumeration, is preserved unchanged.
        text = text.strip()
        if self._corpus:
            # A real filler can precede a copied prompt. Remove it only for
            # matching, never from an actual transcript.
            body = text.lstrip("嗯呃啊，,。 \t").rstrip("、。")
            if body in (self._terms, self._corpus.rstrip("。")):
                return "（本段未识别）" if final else "…"
            if not final and ((body.startswith(self._echo_prefix) and self._terms.startswith(body))
                              or (body.startswith(self._echo_title) and self._corpus.startswith(body))):
                return "…"
        return text

    def _event(self, message):
        if not isinstance(message, dict):
            return
        with self._lock:
            if self._closed.is_set() or self._error is not None:
                return
            kind = message.get("type")
            if kind == "session.updated":
                self._configured.set()
            elif kind == "session.finished":
                self._finished.set()
            elif kind in {"error", "conversation.item.input_audio_transcription.failed"}:
                error = message.get("error")
                self._record_error(_safe_failure(code=error.get("code")
                                   if isinstance(error, dict) else None))
            elif kind in {"input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped"}:
                if self._speech_buffer is not None:
                    self._speech_buffer.mark(message)
            elif kind == "conversation.item.input_audio_transcription.completed":
                value = message.get("transcript")
                item_id = message.get("item_id")
                if isinstance(item_id, str) and item_id in self._completed_items:
                    return
                self.current_item_id = item_id if isinstance(item_id, str) else None
                pcm = self._speech_buffer.take(self.current_item_id) if self._speech_buffer is not None else None
                if isinstance(value, str) and value.strip():
                    if isinstance(item_id, str):
                        self._completed_items.append(item_id)
                    self.current_item_pcm = pcm
                    try:
                        self._deliver(self._on_final, self._transcription(value, final=True))
                    finally:
                        self.current_item_pcm = None
            elif kind == "conversation.item.input_audio_transcription.text":
                value = message.get("text", "")
                stash = message.get("stash", "")
                item_id = message.get("item_id")
                if isinstance(item_id, str) and item_id in self._completed_items:
                    return
                self.current_item_id = item_id if isinstance(item_id, str) else None
                if isinstance(value, str) and isinstance(stash, str):
                    self._deliver(self._on_partial, self._transcription(value + stash, final=False))

    def _deliver(self, callback, text):
        if callback is not None and text:
            try:
                callback(text)
            except Exception:
                self._record_error("处理实时语音识别结果失败，请重新开始监听。")

    def _io_loop(self):
        try:
            while not self._closed.is_set():
                operation = self._operations.get()
                if operation is None or self._closed.is_set():
                    return
                function, completed = operation
                try:
                    function()
                except Exception as error:
                    self._record_error(_safe_failure(error))
                finally:
                    completed.set()
        finally:
            # connect() may have created its socket after cancellation. Close
            # again here so that a late successful connection cannot escape.
            if self._closed.is_set():
                self._abort_socket()
                self._close_sdk()

    def _call(self, function, deadline):
        self.check_error()
        completed = threading.Event()
        try:
            self._operations.put_nowait((function, completed))
        except queue.Full:
            self._record_error("实时语音发送积压，请检查网络后重新开始监听。")
            self.close()
            self.check_error()
        self._wait(completed, deadline, "阿里云实时语音发送或连接超时，请检查网络后重试。")

    def _wait(self, event, deadline, timeout_message):
        while True:
            self.check_error()
            if event.is_set():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._record_error(timeout_message)
                self.close()
                raise QwenASRError(timeout_message)
            event.wait(min(remaining, 0.05))
