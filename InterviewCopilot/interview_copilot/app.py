from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
import hmac
import importlib.util
import io
import json
import logging
from pathlib import Path
import platform
import secrets as security
import sys
import threading
import time
from typing import Literal
from urllib.parse import urlparse
from uuid import uuid4
import zipfile

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .storage import Store, now
from . import enrollment, intelligence, quick_cards, speakers, voiceprint
from .overlay_cues import cue_text
from .audio import AudioError
from .hotkey import AnswerHotkey, StartHotkey
from .live_question import LiveQuestion, QuestionBatch
from .questions import classify_utterance, confirmation_topics, mixed_question, complete_preview
from .qwen_asr import ASRVocabulary
from .robotics_terms import compile_aliases, correct_question, normalize_transcript
from .overlay import OverlayProcess
from .overlay_history import history_rows, is_question
from .overlay_transcripts import OVERLAY_TRANSCRIPT_CHARS, OVERLAY_TRANSCRIPT_ROWS, recent_transcript_rows

STATIC = Path(__file__).parent / "static"
MAX_IMPORT = 8 * 1024 * 1024
FOLLOW_UP_DELAY = 1.1
QUESTION_LIST_DELAY = 4.0
PARTIAL_GRACE = 4.0
PREVIEW_STABLE = 0.20
VOICE_CHECK_INTERVAL = 0.25


def desktop_capabilities():
    """Inspect installed components without opening audio or requesting access."""
    if sys.platform == "darwin":
        try:
            supported = int(platform.mac_ver()[0].split(".")[0]) >= 13
        except (ValueError, IndexError):
            supported = False
        return {"platform": "macOS", "audio": supported and all(
            importlib.util.find_spec(name) is not None
            for name in ("objc", "ScreenCaptureKit", "CoreAudio", "CoreMedia", "dispatch")),
            "audio_note": "Mac 首次监听需要允许系统的屏幕与系统音频录制权限；本工具只处理系统播放声音，不启用麦克风。"}
    if sys.platform == "win32":
        return {"platform": "Windows", "audio": importlib.util.find_spec("pyaudiowpatch") is not None,
                "audio_note": ""}
    return {"platform": platform.system(), "audio": False, "audio_note": "当前系统可手动输入问题，暂不支持声音监听。"}


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    deepseek_model: str | None = Field(None, min_length=1, max_length=100, pattern=r"^[\w.\-]+$")
    deepseek_key: str | None = Field(None, max_length=512)
    cloud_asr_key: str | None = Field(None, max_length=512)
    delete_deepseek_key: bool | None = None
    delete_cloud_asr_key: bool | None = None
    asr_provider: Literal["local", "cloud", "qwen"] | None = None
    whisper_model: Literal["tiny", "base", "small"] | None = None
    asr_language: Literal["zh", "en", "auto"] | None = None
    asr_vocabulary: ASRVocabulary | None = None
    asr_aliases: str | None = Field(None, max_length=6000)
    asr_quality: Literal["fast", "balanced", "accurate"] | None = None
    cloud_asr_url: str | None = Field(None, max_length=2048)
    cloud_asr_model: str | None = Field(None, max_length=100)
    silence_ms: int | None = Field(None, ge=350, le=2000)
    qwen_quiet_ms: int | None = Field(None, ge=300, le=3000, multiple_of=100, strict=True)
    min_speech_ms: int | None = Field(None, ge=150, le=1500)
    max_segment_s: float | None = Field(None, ge=4, le=30)
    energy_threshold: float | None = Field(None, ge=0.001, le=0.1)
    auto_answer: bool | None = None
    speaker_tracking: bool | None = None
    answer_language: Literal["zh", "en", "auto"] | None = None
    answer_style: Literal["concise", "star", "technical"] | None = None
    device_id: int | None = Field(None, ge=0)

    @field_validator("cloud_asr_url")
    @classmethod
    def https_endpoint(cls, value):
        if value:
            p = urlparse(value)
            if p.scheme != "https" or not p.hostname or p.username or p.password or p.query or p.fragment:
                raise ValueError("请输入不含用户名、密码和查询参数的 HTTPS 转写接口。")
        return value

    @field_validator("deepseek_key", "cloud_asr_key")
    @classmethod
    def key_is_header_safe(cls, value):
        if value and (not value.isascii() or any(ord(c) < 32 for c in value)):
            raise ValueError("密钥格式不正确")
        return value


class TermPreview(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    asr_vocabulary: ASRVocabulary
    asr_aliases: str = Field("", max_length=6000)


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | None = None
    name: str | None = Field(None, max_length=100)
    company: str | None = Field(None, max_length=200)
    role: str | None = Field(None, max_length=200)
    resume: str | None = Field(None, max_length=50000)
    jd: str | None = Field(None, max_length=50000)
    company_notes: str | None = Field(None, max_length=50000)
    materials: str | None = Field(None, max_length=50000)
    source_notes: str | None = Field(None, max_length=10000)
    custom_prompt: str | None = Field(None, max_length=4000)


class IdInput(BaseModel):
    id: str


class QuickCard(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    aliases: str = Field("", max_length=3000)
    answer: str = Field(min_length=1, max_length=8000)
    cue: str = Field("", max_length=600)
    source: str = Field("", max_length=300)
    legacy: bool = False


class CardLibrary(BaseModel):
    profile_id: str
    cards: list[QuickCard] = Field(max_length=300)


class CardImport(BaseModel):
    text: str = Field(min_length=1, max_length=1_000_000)


class CardPreview(BaseModel):
    profile_id: str
    question: str = Field(min_length=1, max_length=8000)


class OverlayInput(BaseModel):
    answer_id: str | None = None


class OverlayStarInput(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    starred: bool = Field(strict=True)


class AnswerInput(BaseModel):
    question: str = Field("", max_length=8000)
    mode: Literal["answer", "prepare", "review"] = "answer"


class AudioInput(BaseModel):
    device_id: int | None = Field(None, ge=0)
    microphone: bool = False
    # The UI explicitly passes the selected switch. Older clients should
    # never unexpectedly start a model download or voice analysis.
    speaker_tracking: bool = False


class RoleInput(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    role: Literal["interviewer", "candidate", "auto"]


class VoiceprintInput(BaseModel):
    device_id: int = Field(ge=0, strict=True)
    microphone: bool = Field(strict=True)


class VoiceprintTestInput(VoiceprintInput):
    expected: Literal["self", "other"]


class FeedbackInput(BaseModel):
    answer_id: str
    rating: Literal["useful", "improve"]
    note: str = Field("", max_length=2000)


def new_session(profile):
    return {"id": uuid4().hex, "at": now(), "name": profile.get("name", "面试记录"),
            "profile_id": profile.get("id"), "listening": False, "transcripts": [], "answers": []}


class Controller:
    def __init__(self, store: Store):
        from .audio import AudioService
        self.store = store
        self.loop = asyncio.get_running_loop()
        self.clients: dict[WebSocket, asyncio.Queue] = {}
        self.audio = AudioService(store.root, self.thread_event, self.thread_transcript)
        self.session = store.load_session() or new_session(store.active_profile())
        if self.session.get("profile_id") != store.state["active_profile_id"]:
            if self.session.get("transcripts") or self.session.get("answers"):
                store.save_session(self.session, archive=True)
            self.session = new_session(store.active_profile())
            store.save_session(self.session)
        self.answer_task = None
        self.current_answer = None
        self.auto_task = None
        self.live = LiveQuestion()
        self.live_queue: deque[QuestionBatch] = deque()
        self.partial_done = asyncio.Event()
        self.last_questions = self.live_questions()
        self.speaker_task = None
        self.voice_task = None
        self.voice_lock = threading.Lock()
        self.speaker_mode = "off"
        self.matcher = None
        self.enrollment_cancel = None
        self.enrollment_phase = "idle"
        self.enrollment_download = None
        self.hotkey = None
        self.global_f2 = False
        self.start_hotkey = StartHotkey(self.thread_start)
        self.global_alt_q = False
        self.start_inputs: dict[WebSocket, AudioInput] = {}
        self.start_key_lock = asyncio.Lock()
        self.last_auto_question = ""
        self.last_confirmation = None
        self.disconnect_task = None
        self.answer_lock = asyncio.Lock()
        self.control_lock = asyncio.Lock()
        self.closing = False
        self.components = {}
        self.audio_epoch = 0
        self.overlay = OverlayProcess()
        self.overlay_selected_id = None
        self.overlay_revision = 0
        self.overlay_show_revision = 0
        self.history_revision = 0
        self.selection_revision = 0
        self.reply_target = None
        self.overlay_changed = asyncio.Event()

    def touch_overlay(self):
        previous = self.overlay_changed
        self.overlay_changed = asyncio.Event()
        self.overlay_revision += 1
        previous.set()

    def overlay_snapshot(self):
        answers = self.session["answers"]
        latest_id = next((a["id"] for a in reversed(answers) if is_question(a)), None)
        selected = next((a for a in reversed(answers) if a["id"] == self.overlay_selected_id), None)
        selected = selected or (answers[-1] if answers else None)
        answer = {k: selected.get(k) for k in ("id", "question", "text", "status", "error")} if selected else None
        if selected and selected.get("cue"):
            answer["cue"] = selected["cue"]
        transcripts = self.session["transcripts"]
        user_text = next((t["text"] for t in reversed(transcripts)
                          if t.get("role") == "candidate" and t.get("text")), "")
        rows = recent_transcript_rows(transcripts)
        settings = self.store.state["settings"]
        return {"revision": self.overlay_revision, "show_revision": self.overlay_show_revision,
                "session_id": self.session["id"], "history_revision": self.history_revision,
                "selection_revision": self.selection_revision, "latest_id": latest_id,
                "user_text": user_text, "transcript_rows": rows, "partial": self.live.partial,
                "auto_answer": settings["auto_answer"], "answer_style": settings["answer_style"],
                "answer": answer, "listening": self.session["listening"],
                "audio_message": self.components.get("asr", {}).get("message", "等待生成回答")}

    def live_questions(self):
        return {"pending": self.live.batch().questions,
                "queued": [text for batch in self.live_queue if (text := batch.text)]}

    async def publish_questions(self):
        state = self.live_questions()
        if state != self.last_questions:
            self.last_questions = state
            await self.publish({"type": "live_questions", **state})

    def snapshot(self):
        audio_status = {**self.audio.status(), "microphone": self.live.microphone, "speaker_mode": self.speaker_mode,
                        "global_f2": self.global_f2, "global_alt_q": self.global_alt_q,
                        "cutting": self.live.cutting}
        return {"settings": self.store.public_settings(), "profiles": deepcopy(self.store.state["profiles"]),
                "active_profile_id": self.store.state["active_profile_id"], "session": deepcopy(self.session),
                "capabilities": {**desktop_capabilities(),
                                 "speaker_engine": speakers.speaker_engine(self.store.root),
                                 "voiceprint": self.voiceprint_status(),
                                 "cloud_edition": bool(getattr(sys, "_interview_cloud_edition", False)),
                                 "local_asr": importlib.util.find_spec("faster_whisper") is not None,
                                 "audio_status": audio_status, "secret_error": self.store.secret_error},
                "components": deepcopy(self.components), "live_questions": self.live_questions()}

    async def publish(self, event):
        if event.get("type") == "answer_start":
            self.overlay_selected_id = event.get("id")
        if event.get("type") == "session_reset":
            self.overlay_selected_id = None
        if (event.get("type") in ("session_reset", "transcript_update")
                or (event.get("type") == "transcript" and self.reply_target is not None)
                or (event.get("type") in ("answer_start", "answer_done") and is_question(event))):
            self.history_revision += 1
        if event.get("type") == "status":
            self.components[event.get("component", "audio")] = event
            if event.get("component") == "audio":
                if event.get("state") in ("error", "idle"):
                    self.session["listening"] = False
                elif event.get("state") == "listening":
                    self.session["listening"] = True
        if event.get("type") != "level":
            self.touch_overlay()
        for ws, queue in list(self.clients.items()):
            if queue.full():
                if event.get("type") == "level":
                    continue
                self.clients.pop(ws, None)
                asyncio.create_task(ws.close(code=1013))
                continue
            queue.put_nowait(event)

    def thread_event(self, event):
        if not self.closing and not self.loop.is_closed():
            epoch = self.audio_epoch
            self.loop.call_soon_threadsafe(lambda: asyncio.create_task(self.audio_event(event, epoch)))

    async def audio_event(self, event, epoch):
        if event["type"] == "level":
            if epoch == self.audio_epoch:
                await self.publish(event)
            return
        async with self.control_lock:
            if epoch != self.audio_epoch or self.closing:
                return
            if event["type"] == "asr_reconnecting":
                self.reply_target = None
                self.live.previews.clear()
                self.live.partial = ""
                self.live.partial_id = None
                self.live.awaiting_words = False
                self.live.setup = None
                self.live.generation += 1
                self.partial_done.set()
                await self.publish({"type": "transcript_partial", "text": ""})
                await self.publish({"type": "warning", "message": "语音连接中断，正在重连。中断处可能缺字。"})
                return
            if event["type"] == "speech_activity":
                self.record_activity(event)
                if self.fast_auto():
                    await self.check_activity()
                return
            if event["type"] == "transcript_partial":
                if not self.session["listening"]:
                    return
                preview = normalize_transcript(event["text"], self.store.state["settings"])
                if not self.live.preview(preview, event.get("item_id")):
                    return
                self.partial_done.clear()
                event = {"type": "transcript_partial", "text": self.live.partial}
            elif event["type"] == "status" and event["component"] == "audio":
                if event["state"] in ("error", "idle"):
                    await self.clear_listening()
                event = {**event, "microphone": self.live.microphone, "global_f2": self.global_f2,
                         "speaker_mode": self.speaker_mode}
            await self.publish(event)
            if event["type"] == "transcript_partial" and self.fast_auto():
                await self.check_activity()

    def fast_auto(self):
        settings = self.store.state["settings"]
        return (self.session["listening"] and not self.closing and not self.live.cutting
                and settings["auto_answer"] and settings["asr_provider"] == "qwen")

    def has_answer_service(self):
        if self.store.secrets.get("deepseek_key"):
            return True
        profile = self.store.active_profile()
        return self.store.state["settings"]["answer_language"] != "en" and bool(
            profile.get("quick_cards") or "【速答" in profile.get("materials", ""))

    def known_turn(self, speaker_id):
        if speaker_id is not None:
            return next((t for t in reversed(self.session["transcripts"])
                         if t.get("speaker_id") == speaker_id), None)

    def record_activity(self, event):
        """Use capture order, including when a slow callback delayed our event loop."""
        live = self.live
        seq = event.get("packet_seq", live.packet_seq + 1)
        if seq <= live.packet_seq:
            return
        silence = event["silence_ms"]
        if silence >= self.store.state["settings"]["qwen_quiet_ms"]:
            live.last_pause_seq = seq
        speech = event.get("speech_seq", seq if not silence and live.silence_ms else live.speech_seq)
        if speech > live.speech_seq and live.silence_ms >= 200 and (live.pending or live.stable_text):
            # Do not mistake the end of a new utterance for the old question's pause.
            live.awaiting_words = True
        elif silence and speech and seq - speech == silence // 100:
            # An isolated 100 ms bump resets the silence clock but need not produce ASR text.
            live.awaiting_words = False
        live.packet_seq, live.speech_seq, live.silence_ms = seq, speech, silence

    def preview_speaker(self, draft):
        if not self.matcher:
            return {} if not self.live.speaker_tracking or self.speaker_mode == "text" else None
        if draft.speaker_id is not None and draft.speaker_id != self.matcher.self_id:
            turn = self.known_turn(draft.speaker_id)
            if turn and turn["role"] == "interviewer":
                return turn
        return None

    def identify_voice(self, method, pcm, **kwargs):
        # The extractor and mutable speaker centroids have a single owner at a time.
        with self.voice_lock:
            return method(pcm, **kwargs)

    def schedule_voice_check(self, now):
        live, matcher = self.live, self.matcher
        if not matcher or (self.voice_task and not self.voice_task.done()):
            return
        draft = next((p for p in live.previews.values()
                      if p.question and p.speaker_id is None and now >= p.retry_at), None)
        check_self = (live.packet_seq and live.silence_ms <= 100
                      and now >= live.next_voice_check)
        if not draft and not check_self:
            return
        if draft:
            draft.retry_at = now + VOICE_CHECK_INTERVAL
        if check_self:
            live.next_voice_check = now + VOICE_CHECK_INTERVAL
        self.voice_task = asyncio.create_task(self.check_voice(
            live, matcher, draft, check_self, live.speech_seq, self.audio_epoch, live.generation))

    async def check_voice(self, live, matcher, draft, check_self, speech_seq, epoch, generation):
        # Do not hold control_lock during inference. A partial, F2 or a stop
        # can supersede the question before a result comes back.
        try:
            question_pcm = self.audio.preview_pcm(draft.item_id) if draft else None
            recent = self.audio.recent_pcm() if check_self else None
            question_id = current_id = None
            if question_pcm:
                question_id = await asyncio.to_thread(self.identify_voice, matcher.preview_identify, question_pcm)
            if recent:
                current_id = await asyncio.to_thread(self.identify_voice, matcher.preview_identify, recent)
        except Exception:
            # A missing sample or preview failure must not disable final recognition.
            return
        async with self.control_lock:
            if (epoch != self.audio_epoch or self.live is not live or live.generation != generation
                    or self.matcher is not matcher
                    or not self.fast_auto()):
                return
            if draft and live.previews.get(draft.item_id) is draft:
                draft.speaker_id = question_id
            current = current_id is not None and speech_seq == live.speech_seq
            hit = current and current_id == matcher.self_id
            # An interview recorded through a different microphone may not
            # match the enrolled reference. Two consistent matches to a
            # known candidate can close a verified interviewer's question.
            # This is never a personal identification or a role override.
            handover = False
            if recent:
                turn = self.known_turn(current_id) if current and not hit else None
                previous = live.recent_candidate
                live.recent_candidate = None
                if turn and turn["role"] == "candidate" and not turn.get("speaker_uncertain"):
                    live.recent_candidate = (current_id, live.packet_seq)
                    handover = bool(previous and previous[0] == current_id
                                    and 2 <= live.packet_seq - previous[1] <= 6)
            await self.check_activity(self_match=hit, handover=handover)

    async def check_activity(self, *, self_match=False, handover=False, closed_final=False):
        """One decision for silence, speaker changes, ASR revisions and finals, under control_lock."""
        live = self.live
        if (not self.fast_auto() or not self.has_answer_service()
                or not (live.pending or any(p.question for p in live.previews.values()))):
            return
        latest = self.audio.activity_snapshot()
        if isinstance(latest, dict) and latest["packet_seq"] > live.packet_seq:
            self_match = self_match and latest["speech_seq"] == live.speech_seq
            handover = handover and latest["speech_seq"] == live.speech_seq
            self.record_activity(latest)
        now = time.monotonic()
        quiet_ms = self.store.state["settings"]["qwen_quiet_ms"]
        # A final can arrive just after a qualifying gap, while the other
        # speaker starts. Only use that recent gap for a closed, verified
        # question with no newer preview. Do not reuse it for a later turn.
        if (closed_final and live.silence_ms < quiet_ms and not live.partial and live.last_pause_seq is not None
                and live.packet_seq - live.last_pause_seq <= 2):
            handover = True
        if not self_match:
            self.schedule_voice_check(now)
            if live.silence_ms < quiet_ms and not handover:
                return
        batch = live.realtime_batch(self_match=self_match, stable_before=now - PREVIEW_STABLE,
                                    speaker_for=self.preview_speaker, handover=handover)
        if not batch or not batch.text or live.failed_batch == batch.text:
            return
        try:
            await self.dispatch_live(batch)
            self.last_auto_question = batch.text
        except Exception as exc:
            live.failed_batch = batch.text
            await self.publish({"type": "warning", "message": safe_error(exc)})

    def voiceprint_status(self):
        return {"saved": voiceprint.exists(self.store.root), "phase": self.enrollment_phase,
                "active": self.matcher is not None and self.matcher.self_id is not None,
                "speaker_count": len(self.matcher.numbers) if self.matcher else 0,
                "speaker_limit": speakers.MAX_SPEAKERS}

    async def set_enrollment_phase(self, phase):
        self.enrollment_phase = phase
        await self.publish({"type": "voiceprint", **self.voiceprint_status()})

    def cancel_enrollment(self):
        if self.enrollment_cancel:
            self.enrollment_cancel.set()
        if self.enrollment_download:
            self.enrollment_download.cancel()

    async def enroll_voice(self, device_id, request, *, expected=None):
        if sys.platform != "win32":
            raise HTTPException(400, "目前仅支持在 Windows 上录制个人声纹。")
        async with self.control_lock:
            if self.closing or self.session["listening"] or self.enrollment_cancel:
                raise HTTPException(409, "请先停止监听或完成正在进行的声纹录制。")
            if expected is not None and not voiceprint.exists(self.store.root):
                raise HTTPException(400, "请先录制并保存个人声纹，再进行测试。")
            cancel = self.enrollment_cancel = threading.Event()

        async def watch_disconnect():
            # The JSON request has already been consumed. Stop capture if its
            # owner navigates away, even with other application windows open.
            while (await request.receive())["type"] != "http.disconnect":
                pass
            if self.enrollment_cancel is cancel:
                self.cancel_enrollment()

        watcher = asyncio.create_task(watch_disconnect())
        try:
            await self.set_enrollment_phase("preparing")
            root = self.store.root
            if speakers.speaker_engine(root) == "unavailable":
                raise HTTPException(400, "未安装声纹识别组件，请先安装 Windows 语音依赖。")
            try:
                extractor = await asyncio.to_thread(speakers.load_cached_extractor, root)
                if extractor is None and not cancel.is_set():
                    self.enrollment_download = asyncio.create_task(speakers.download_extractor(root))
                    extractor = await self.enrollment_download
            except asyncio.CancelledError:
                if not cancel.is_set():
                    raise
                return {"cancelled": True}
            except Exception:
                raise HTTPException(400, "声纹模型准备失败，请检查网络和模型文件后重试。") from None
            if cancel.is_set():
                return {"cancelled": True}
            if extractor is None:
                raise HTTPException(400, "声纹模型加载失败，请重新下载模型。")
            if expected is not None:
                try:
                    reference = await asyncio.to_thread(voiceprint.load, root)
                    if not reference or len(reference) != extractor.dim:
                        raise ValueError("无法使用已保存的个人声纹，请重新录制。")
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                if cancel.is_set():
                    return {"cancelled": True}
            await self.set_enrollment_phase("recording")
            pcm = await asyncio.to_thread(enrollment.record_sample, device_id, cancel)
            if cancel.is_set():
                return {"cancelled": True}
            await self.set_enrollment_phase("processing")
            try:
                if expected is not None:
                    result = await asyncio.to_thread(speakers.verify_reference, extractor, pcm, reference, expected)
                    return {"cancelled": True} if cancel.is_set() else result
                vector = await asyncio.to_thread(speakers.enrollment_vector, extractor, pcm)
            except speakers.EnrollmentError as exc:
                raise HTTPException(400, str(exc)) from None
            if cancel.is_set():
                return {"cancelled": True}
            # No await between the final cancellation check and local commit.
            try:
                voiceprint.save(root, vector)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            return {"saved": True}
        except AudioError as exc:
            if cancel.is_set():
                return {"cancelled": True}
            raise HTTPException(400, str(exc)) from None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, "无法处理个人声纹，请检查录音环境后重试。") from None
        finally:
            cancel.set()
            self.enrollment_cancel = self.enrollment_download = None
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            await self.set_enrollment_phase("idle")

    async def activate_speakers(self, extractor):
        # Keep internal IDs unique across stops so corrections never affect
        # an earlier run with the same on-screen speaker number.
        next_id = 1 + max((t.get("speaker_id", 0) for t in self.session["transcripts"]), default=0)
        reference = None
        if sys.platform == "win32" and voiceprint.exists(self.store.root):
            try:
                reference = await asyncio.to_thread(voiceprint.load, self.store.root)
                if reference and len(reference) != extractor.dim:
                    raise ValueError
            except ValueError:
                reference = None
                await self.publish({"type": "warning", "message": "无法使用我的声纹。本次仅区分临时说话人，请停止监听后重新录制。"})
        self.matcher = speakers.SpeakerMatcher(extractor, next_id, reference)
        self.speaker_mode = "voice"
        await self.publish({"type": "voiceprint", **self.voiceprint_status()})

    async def prepare_speakers(self):
        if not self.live.speaker_tracking:
            return
        engine = speakers.speaker_engine(self.store.root)
        if engine == "unavailable":
            self.speaker_mode = "text"
            return
        self.speaker_mode = "loading"
        if engine == "ready":
            # Load an installed model before capture so the very first turn
            # is numbered even on slower machines. Downloads run separately.
            try:
                extractor = await asyncio.to_thread(speakers.load_cached_extractor, self.store.root)
                if extractor is not None:
                    await self.activate_speakers(extractor)
            except Exception:
                await self.speaker_fallback()

    async def download_speakers(self, epoch):
        try:
            extractor = await speakers.download_extractor(self.store.root)
        except Exception:
            extractor = None
        async with self.control_lock:
            if epoch != self.audio_epoch or not self.session["listening"]:
                return
            if extractor is None:
                await self.speaker_fallback()
                return
            await self.activate_speakers(extractor)
            await self.publish({"type": "status", "component": "speaker", "state": "ready",
                                "speaker_mode": "voice", "message": "已启用本地声纹识别，可在转写中修改角色。"})

    async def speaker_fallback(self):
        self.matcher = None
        self.speaker_mode = "text"
        await self.publish({"type": "status", "component": "speaker", "state": "warning",
                            "speaker_mode": "text", "message": "声纹模型暂不可用，已按文字判断角色。可检查网络及语音组件后重新监听。"})

    async def question_prefix(self, item, pcm):
        """Verify the opening voice separately when the reply dominates a VAD span."""
        if (not self.fast_auto() or not self.matcher or not isinstance(pcm, bytes)
                or item.get("role_source") == "manual" or not item.get("item_id")
                or item["item_id"] in self.live.submitted):
            return None
        question = mixed_question(item["text"])
        if not question:
            return None
        draft = self.live.previews.get(item["item_id"])
        speaker = self.preview_speaker(draft) if draft else None
        if not speaker:
            try:
                key = await asyncio.to_thread(self.identify_voice, self.matcher.preview_identify,
                                              pcm[:2 * 32000])
            except Exception:
                return None
            speaker = self.known_turn(key)
            if not speaker or key == self.matcher.self_id or speaker["role"] != "interviewer":
                return None
        return dict(item, text=question, role="interviewer", speaker_id=speaker["speaker_id"],
                    speaker_uncertain=False)

    def thread_transcript(self, event):
        if not self.closing and not self.loop.is_closed():
            epoch = self.audio_epoch
            self.loop.call_soon_threadsafe(lambda: asyncio.create_task(self.transcript(event, epoch)))

    async def transcript(self, event, epoch=None):
        async with self.control_lock:
            if not self.session["listening"] or (epoch is not None and epoch != self.audio_epoch):
                return
            realtime = self.store.state["settings"]["asr_provider"] == "qwen"
            merge = self.fast_auto() or self.live.cutting or (self.auto_task is not None and not self.auto_task.done())
            continuing = self.live.continuing
            prefix = None
            local_question = ""
            if event.get("endpoint"):
                changed = self.live.end(merge=merge)
            elif event.get("text", "").strip():
                # Only transcript metadata may cross the storage/WS boundary.
                item = {"id": uuid4().hex, "at": now(), **{k: event[k] for k in
                        ("text", "asr_ms", "continuation", "item_id", "provider") if k in event}}
                corrected = normalize_transcript(item["text"], self.store.state["settings"])
                if corrected != item["text"]:
                    item["original_text"], item["text"] = item["text"], corrected
                updates = []
                if self.live.speaker_tracking:
                    speaker_id = None
                    if self.matcher and event.get("_speaker_pcm"):
                        count = len(self.matcher.numbers)
                        try:
                            history = self.session["transcripts"]
                            speaker_id = await asyncio.to_thread(
                                self.identify_voice, self.matcher.identify, event["_speaker_pcm"], text=item["text"],
                                previous=history[-1] if history else None,
                            )
                        except Exception:
                            await self.speaker_fallback()
                        if speaker_id is not None:
                            item["speaker_number"] = self.matcher.numbers[speaker_id]
                            if len(self.matcher.numbers) != count:
                                await self.publish({"type": "voiceprint", **self.voiceprint_status()})
                    uncertain = self.matcher is not None and speaker_id is None and bool(event.get("_speaker_pcm"))
                    self_match = speaker_id is not None and speaker_id == self.matcher.self_id
                    updates = speakers.label_turn(item, self.session["transcripts"], speaker_id,
                                                  uncertain=uncertain, self_match=self_match)
                # One cloud segment can span two voices. Preserve only an earlier,
                # independently matched interviewer question before consuming its ID.
                draft = self.live.previews.get(item.get("item_id"))
                if (self.fast_auto() and item.get("self_match") and item.get("role") == "candidate"
                        and draft and self.preview_speaker(draft)):
                    await self.check_activity(self_match=True)
                if self.live.speaker_tracking and item.get("role") != "interviewer":
                    prefix = await self.question_prefix(item, event.get("_speaker_pcm"))
                # Unknown voices stay unknown. A matching profile card can be
                # displayed locally without promoting the speaker or sending
                # this uncertain turn to the cloud.
                if (not prefix and self.fast_auto() and event.get("speech_endpoint")
                        and item.get("speaker_uncertain") and item.get("role") == "unknown"
                        and item.get("role_source") == "text" and item.get("item_id")
                        and item["item_id"] not in self.live.submitted and not self.live.pending
                        and not self.live.awaiting_more and not self.live.setup
                        and not self.live_queue and not (self.answer_task and not self.answer_task.done())
                        and self.store.state["settings"].get("answer_language") != "en"):
                    text = complete_preview(item["text"], final=True)
                    if text and all(card for _, card in intelligence.answer_parts(
                            self.store.active_profile(), text, self.store.state["settings"], "answer")):
                        local_question = text
                if prefix:
                    item.pop("item_id", None)
                submitted = item.get("item_id") in self.live.submitted
                changed = self.live.accept(prefix or item, merge=merge, realtime=realtime)
                if not self.live.partial:
                    self.partial_done.set()
                self.session["transcripts"].append(item)
                # A late final for a submitted preview is part of the question.
                # Never include it (or a mixed speaker turn) in the reply.
                if self.reply_target is not None:
                    if prefix or submitted:
                        if "reply_start" in self.reply_target:
                            self.reply_target = None
                    else:
                        end = len(self.session["transcripts"])
                        self.reply_target.setdefault("reply_start", end - 1)
                        self.reply_target["reply_end"] = end
                self.store.save_session(self.session)
                if updates:
                    await self.publish({"type": "transcript_update", "items": deepcopy(updates)})
                await self.publish({"type": "transcript", **item})
                if self.live.partial:
                    await self.publish({"type": "transcript_partial", "text": self.live.partial})
            else:
                return
            await self.publish_questions()
            if self.live.cutting:
                if event.get("manual_cut"):
                    self.live.cutting = False
                    await self.publish({"type": "question_cut", "pending": False})
                    try:
                        await self.submit_live_question()
                    except Exception as exc:
                        await self.publish({"type": "warning", "message": safe_error(exc)})
                return
            if self.fast_auto():
                if local_question:
                    # No correction/queue pass here: it could change the lookup
                    # between accepting an ambiguous voice and displaying the card.
                    await self._start_answer(local_question, "answer", automatic=True, local_only=True)
                    return
                self_match = (not event.get("endpoint") and item.get("self_match")
                              and item.get("role") == "candidate")
                closed = (changed and not event.get("endpoint") and item.get("role") == "interviewer"
                          and item.get("speaker_id") is not None
                          and item["text"].rstrip().endswith(("?", "？", "吗", "呢")))
                # Qwen has already observed a speech endpoint. When room noise
                # prevents a second local pause, submit a complete, voice-verified
                # question without waiting for the candidate to finish speaking.
                verified_end = bool(changed and not event.get("endpoint")
                                    and (prefix or (event.get("speech_endpoint")
                                         and item.get("role") == "interviewer"
                                         and item.get("speaker_id") is not None
                                         and (complete_preview(item["text"], final=True)
                                              or mixed_question(item["text"])))))
                await self.check_activity(self_match=bool(self_match) and not prefix,
                                          handover=verified_end, closed_final=closed)
            elif changed or (continuing and not self.live.continuing):
                await self.schedule_auto()

    async def schedule_auto(self):
        if not self.store.state["settings"]["auto_answer"] or self.live.cutting:
            return
        await self.cancel_auto(clear=False)
        if self.fast_auto():
            await self.check_activity()
        elif self.live.preview_question:
            self.auto_task = asyncio.create_task(self.auto_answer())

    async def update_role(self, item_id, role):
        async with self.control_lock:
            items = speakers.set_role(self.session["transcripts"], item_id, role)
            if self.auto_task and not self.live.preview_question:
                await self.cancel_auto(clear=False)
            self.live_queue = deque(batch for batch in self.live_queue if batch.text)
            self.store.save_session(self.session)
            await self.publish({"type": "transcript_update", "items": deepcopy(items)})
            await self.publish_questions()
            return {"items": items}

    async def auto_answer(self):
        try:
            await self.publish({"type": "auto_pending", "text": self.live.preview_question})
            # Forced long-speech slices normally merge with the next endpoint.
            # A bounded fallback handles speech ending exactly on the slice boundary.
            if self.live.continuing:
                await asyncio.sleep(self.store.state["settings"]["max_segment_s"] * 2 + 5)
            elif self.live.awaiting_more:
                # An announced list may have longer pauses. Never wait indefinitely
                # if the interviewer changes their mind or ASR misses an item.
                await asyncio.sleep(QUESTION_LIST_DELAY)
            else:
                await asyncio.sleep(FOLLOW_UP_DELAY if self.live.speaker_tracking else 0.35)
            # The next turn can already be in progress when the timer fires.
            # Keep the chunked recognizers' original merge behaviour.
            if (self.live.speaker_tracking and self.live.partial
                    and classify_utterance(self.live.partial)[0] != "candidate"):
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.partial_done.wait(), PARTIAL_GRACE)
            async with self.control_lock:
                if not self.session["listening"] or not self.store.state["settings"]["auto_answer"]:
                    return
                self.live.end(merge=True)
                batch = self.live.batch()
                question = batch.text
                if not question:
                    return
                if not (self.live.microphone or self.live.speaker_tracking) and (len(question) < 4 or question == self.last_auto_question):
                    return
                await self.dispatch_live(batch)
                self.last_auto_question = question
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self.publish({"type": "warning", "message": safe_error(exc)})

    async def cancel_auto(self, clear=True):
        task = self.auto_task
        self.auto_task = None
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if clear:
            discard = self.store.state["settings"]["asr_provider"] == "qwen"
            changed = bool(discard and self.live.partial)
            self.live.clear(discard=discard)
            if changed:
                self.partial_done.set()
                await self.publish({"type": "transcript_partial", "text": ""})
            await self.publish_questions()

    def start_input(self):
        # The most recently focused live window owns the shortcut. Its selected
        # microphone is never persisted or carried across a closed connection.
        ws = next(reversed(self.start_inputs), None)
        return self.start_inputs.get(ws) if ws in self.clients else None

    async def set_start_input(self, ws, selected):
        async with self.start_key_lock:
            self.start_inputs.pop(ws, None)
            if selected is not None and ws in self.clients and not self.closing:
                self.start_inputs[ws] = selected
            if self.start_inputs and not self.closing:
                self.global_alt_q = await asyncio.to_thread(self.start_hotkey.start)
            elif self.global_alt_q:
                self.global_alt_q = False
                await asyncio.to_thread(self.start_hotkey.stop)
            if not self.closing:
                await self.publish({"type": "start_shortcut", "global_alt_q": self.global_alt_q})

    def thread_start(self):
        if not self.closing and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(lambda: asyncio.create_task(self.hotkey_start()))

    async def hotkey_start(self):
        body = self.start_input()
        if not body or self.closing or self.session["listening"] or self.control_lock.locked():
            return
        try:
            await self.start_audio(body, shortcut=True)
        except HTTPException as exc:
            await self.publish({"type": "warning", "message": safe_error(exc)})

    def thread_hotkey(self, epoch):
        if not self.closing and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(lambda: asyncio.create_task(self.hotkey_answer(epoch)))

    async def hotkey_answer(self, epoch):
        try:
            await self.finish_question(epoch)
        except Exception as exc:
            await self.publish({"type": "warning", "message": safe_error(exc)})

    async def finish_question(self, epoch=None):
        async with self.control_lock:
            if epoch is not None and epoch != self.audio_epoch:
                return
            if not self.session["listening"]:
                raise HTTPException(409, "请先开始监听，再提交当前问题。")
            if not self.has_answer_service():
                raise HTTPException(400, "请先在设置中填写 DeepSeek API Key。")
            if self.live.cutting:
                return {"pending": True}
            # A chunked recognizer may still have live PCM or a request in
            # flight. The cut marker follows that audio in recognition order.
            if self.audio.request_cut():
                self.live.cutting = True
                await self.cancel_auto(clear=False)
                await self.publish({"type": "question_cut", "pending": True})
                return {"pending": True}
            return await self.submit_live_question()

    async def submit_live_question(self):
        merge = self.fast_auto() or (self.auto_task is not None and not self.auto_task.done())
        realtime = self.store.state["settings"]["asr_provider"] == "qwen"
        batch = self.live.batch(manual=True, merge=merge, speaker_for=self.preview_speaker if realtime else None)
        if not batch.text:
            raise HTTPException(400, "还没有新的问题。可选择一条转写，编辑后手动生成。")
        await self.cancel_auto(clear=False)
        return await self.dispatch_live(batch)

    async def dispatch_live(self, batch):
        """Called under control_lock. A new spoken turn never cancels a stream."""
        if not self.has_answer_service():
            raise HTTPException(400, "请先在设置中填写 DeepSeek API Key。")
        topics = None
        if batch.automatic:
            profile = self.store.active_profile()
            history = self.session["answers"]
            batch = QuestionBatch([(turns, correct_question(text, profile, history)[:intelligence.MAX_QUESTION])
                                   for turns, text in batch.parts], batch.tracking, True,
                                  batch.uses_partial, batch.previews)
            if self.fast_auto() and batch.tracking:
                topics = confirmation_topics(batch.text)
                if topics and self.last_confirmation and history:
                    previous, answer_id, at = self.last_confirmation
                    last = history[-1]
                    if (previous == topics and answer_id == last["id"] and last["status"] == "done"
                            and time.monotonic() - at <= 15 and not self.live_queue):
                        await self.consume_live(batch)
                        return {"id": answer_id}
        groups = iter(batch.split(intelligence.MAX_QUESTION))
        if self.answer_task and not self.answer_task.done():
            self.reply_target = None
            result = {"queued": True}
        else:
            result = await self._start_answer(next(groups).text, "answer", automatic=True)
        self.live_queue.extend(groups)
        self.last_confirmation = ((topics, result["id"], time.monotonic())
                                  if topics and "id" in result else None)
        await self.consume_live(batch)
        return result

    async def consume_live(self, batch):
        if self.live.consume(batch):
            self.partial_done.set()
            await self.publish({"type": "transcript_partial", "text": ""})
        await self.publish_questions()

    async def stop_answer(self):
        async with self.answer_lock:
            await self._cancel_answer_task()

    async def _cancel_answer_task(self):
        self.live_queue.clear()
        await self.publish_questions()
        if self.answer_task and not self.answer_task.done():
            self.answer_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.answer_task
        # Cancelling a task before its first execution bypasses its finally block.
        if self.current_answer and self.current_answer.get("status") == "streaming":
            self.current_answer.update(status="cancelled", total_ms=0)
            self.store.save_session(self.session)
            await self.publish({"type": "answer_done", **self.current_answer, "cancelled": True})
        self.answer_task = None
        self.current_answer = None

    async def start_answer(self, question, mode, automatic=False):
        async with self.control_lock:
            return await self._start_answer(question, mode, automatic)

    async def _start_answer(self, question, mode, automatic=False, *, local_only=False):
        question = question.strip()
        if not question:
            if mode == "answer":
                raise HTTPException(400, "请先输入或选择面试问题。")
            question = "请结合当前简历、岗位和公司资料生成面试准备清单。" if mode == "prepare" else "请复盘本场面试问题与回答，结合我的反馈列出改进和练习建议。"
        if not self.store.secrets.get("deepseek_key"):
            parts = intelligence.answer_parts(self.store.active_profile(), question, self.store.state["settings"], mode)
            if not any(card for _, card in parts):
                message = "未命中本地速答。" if mode == "answer" else ""
                raise HTTPException(400, message + "请先在设置中填写 DeepSeek API Key。")
        if not automatic:
            await self.cancel_auto()
        async with self.answer_lock:
            await self._cancel_answer_task()
            request = await self._begin_answer(question, mode, automatic)
            if local_only:
                request[0]["local_only"] = True
            elif automatic and mode == "answer" and self.session["listening"]:
                # Only a live question submitted now, never a delayed queue
                # entry or a typed prompt, has a reliable reply boundary.
                self.reply_target = request[0]
            self.answer_task = asyncio.create_task(self._answer_loop(request))
            return {"id": self.current_answer["id"]}

    async def _begin_answer(self, question, mode, automatic=False):
        self.reply_target = None
        answer = {"id": uuid4().hex, "question": question, "mode": mode, "text": "", "at": now(),
                  "status": "streaming", "first_token_ms": None, "total_ms": None, "sources": []}
        profile = self.store.active_profile()
        if automatic and mode == "answer":
            answer["automatic"] = True
        settings = dict(self.store.state["settings"])
        history = deepcopy([a for a in self.session["answers"][-12:] if not a.get("local_only")])
        self.session["answers"].append(answer)
        self.store.save_session(self.session)
        await self.publish({"type": "answer_start", **answer})
        self.current_answer = answer
        return answer, profile, settings, history

    async def _answer_loop(self, request):
        while True:
            await self.generate(*request)
            # Build each follow-up only after storing the previous answer.
            # No lock is held while waiting for the model to stream.
            async with self.control_lock:
                if not self.live_queue or self.closing or not self.session["listening"]:
                    return
                while self.live_queue:
                    batch = self.live_queue.popleft()
                    await self.publish_questions()
                    if batch.automatic and not self.store.state["settings"]["auto_answer"]:
                        continue
                    question = batch.text
                    if question:
                        request = await self._begin_answer(question, "answer", batch.automatic)
                        break
                else:
                    return

    async def generate(self, answer, profile, settings, history):
        started = time.perf_counter()
        await self.publish({"type": "status", "component": "llm", "state": "loading", "message": "正在组织回答"})

        async def emit(delta):
            if answer["first_token_ms"] is None:
                answer["first_token_ms"] = round((time.perf_counter() - started) * 1000)
            answer["text"] += delta
            await self.publish({"type": "answer_delta", "id": answer["id"], "text": delta,
                                "first_token_ms": answer["first_token_ms"]})

        try:
            parts = intelligence.answer_parts(profile, answer["question"], settings, answer["mode"])
            if answer.get("local_only") and not all(card for _, card in parts):
                raise intelligence.IntelligenceError("未匹配当前档案的本地速答。")
            cues = []
            failure = None
            for question, card in parts:
                separator = "\n\n" if answer["text"] else ""
                if card:
                    source = "本地速答 · " + (card.get("source") or "当前档案")
                    if source not in answer["sources"]:
                        answer["sources"].append(source)
                    cues.append(cue_text(card["answer"], card.get("cue")))
                    await emit(separator + card["answer"])
                    continue
                # Only missing questions go into the generation request. Never
                # send a structured library or its private cues as material.
                start = len(answer["text"])
                try:
                    if failure:
                        raise failure
                    messages, sources = intelligence.build_messages(profile, question, history, settings, answer["mode"])
                    answer["sources"].extend(s for s in sources if s not in answer["sources"])
                    opening = not start and intelligence.use_spoken_opening(
                        answer["mode"], question, settings.get("answer_language", "auto"))
                    pending = ""
                    async for delta in intelligence.stream_answer(settings, dict(self.store.secrets), messages):
                        if opening and not answer["text"]:
                            pending += delta
                            delta = intelligence.spoken_opening(pending)
                        if delta:
                            await emit(separator + delta)
                            separator = ""
                except intelligence.IntelligenceError as exc:
                    if len(parts) == 1:
                        raise
                    # A failed cloud request must not conceal later local hits.
                    failure = exc
                    await emit(separator + "（此问未能生成回答）")
                cues.append(cue_text(answer["text"][start:]))
            if any(card and card.get("cue") for _, card in parts):
                answer["cue"] = "\n\n".join(cues)
            if failure:
                raise failure
            answer["status"] = "done"
        except asyncio.CancelledError:
            answer["status"] = "cancelled"
            raise
        except Exception as exc:
            answer["status"] = "error"
            answer["error"] = safe_error(exc)
            await self.publish({"type": "answer_error", "id": answer["id"], "message": answer["error"]})
        finally:
            answer["total_ms"] = round((time.perf_counter() - started) * 1000)
            self.store.save_session(self.session)
            await self.publish({"type": "answer_done", **answer, "cancelled": answer["status"] == "cancelled"})
            await self.publish({"type": "status", "component": "llm", "state": "idle", "message": "等待下一个问题"})

    async def start_audio(self, body: AudioInput, *, shortcut=False):
        async with self.control_lock:
            if self.closing or (shortcut and body is not self.start_input()):
                return
            if self.enrollment_cancel:
                raise HTTPException(409, "请先完成或取消个人声纹录制。")
            if self.session["listening"]:
                return {"listening": True}
            try:
                self.audio_epoch += 1
                epoch = self.audio_epoch
                self.live = LiveQuestion(microphone=body.microphone, speaker_tracking=body.speaker_tracking)
                await self.prepare_speakers()
                settings = {**self.store.state["settings"], "speaker_tracking": self.speaker_mode in ("loading", "voice")}
                await asyncio.to_thread(self.audio.configure, settings, dict(self.store.secrets))
                if body.microphone:
                    await asyncio.to_thread(self.audio.start, body.device_id, microphone=True)
                else:
                    await asyncio.to_thread(self.audio.start, body.device_id)
                audio_status = self.audio.status()
                self.session["listening"] = bool(audio_status.get("listening"))
                if not self.session["listening"]:
                    raise HTTPException(400, audio_status.get("message", "音频启动失败，请检查设备与模型。"))
                if self.speaker_mode == "loading":
                    self.speaker_task = asyncio.create_task(self.download_speakers(epoch))
                self.hotkey = AnswerHotkey(lambda: self.thread_hotkey(epoch))
                self.global_f2 = await asyncio.to_thread(self.hotkey.start)
            except Exception as exc:
                await self.clear_listening()
                raise HTTPException(400, safe_error(exc)) from None
        return {"listening": True}

    async def clear_listening(self):
        self.session["listening"] = False
        self.reply_target = None
        if self.voice_task:
            self.voice_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.voice_task
            self.voice_task = None
        if self.speaker_task:
            self.speaker_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.speaker_task
            self.speaker_task = None
        self.matcher = None
        self.speaker_mode = "off"
        self.live_queue.clear()
        await self.cancel_auto()
        self.live = LiveQuestion()
        self.last_auto_question = ""
        self.last_confirmation = None
        self.global_f2 = False
        if self.hotkey:
            hotkey, self.hotkey = self.hotkey, None
            await asyncio.to_thread(hotkey.stop)

    async def stop_audio(self):
        self.audio_epoch += 1
        await self.clear_listening()
        await asyncio.to_thread(self.audio.stop)
        self.store.save_session(self.session)

    async def reset(self):
        await self.stop_audio()
        await self.stop_answer()
        if self.session["transcripts"] or self.session["answers"]:
            self.store.save_session(self.session, archive=True)
        self.session = new_session(self.store.active_profile())
        self.store.save_session(self.session)
        await self.publish({"type": "session_reset", "session": deepcopy(self.session)})

    async def disconnected(self):
        await asyncio.sleep(15)
        # The answer window can be the remaining active view of an interview.
        while not self.clients and self.overlay.running and not self.closing:
            await asyncio.sleep(2)
        if not self.clients:
            await self.stop_audio()
            await self.stop_answer()

    async def close(self):
        self.closing = True
        async with self.start_key_lock:
            self.start_inputs.clear()
            self.global_alt_q = False
            await asyncio.to_thread(self.start_hotkey.stop)
        self.cancel_enrollment()
        self.touch_overlay()
        if self.disconnect_task:
            self.disconnect_task.cancel()
        await self.stop_audio()
        await self.stop_answer()
        await asyncio.to_thread(self.audio.close)
        await asyncio.to_thread(self.overlay.close)


def safe_error(exc):
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    if isinstance(exc, (RuntimeError, ValueError)):
        message = str(exc)
        # Third-party exception text never travels to UI unless it is a curated module error.
        if type(exc).__module__.startswith("interview_copilot"):
            return message[:600]
    return "操作未完成，请检查服务设置、网络或音频设备后重试。"


def extract_document(filename, content):
    suffix = Path(filename).suffix.lower()
    warning = None
    try:
        if suffix in (".txt", ".md"):
            try:
                text = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = content.decode("gb18030")
        elif suffix == ".docx":
            from docx import Document
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                if sum(i.file_size for i in z.infolist()) > 40 * 1024 * 1024:
                    raise HTTPException(400, "Word 文档解压后过大，请导出为纯文本。")
            doc = Document(io.BytesIO(content))
            blocks = [p.text for p in doc.paragraphs]
            blocks.extend(" | ".join(c.text for c in row.cells) for table in doc.tables for row in table.rows)
            text = "\n".join(blocks)
        elif suffix == ".pdf":
            from pypdf import PdfReader
            pdf = PdfReader(io.BytesIO(content))
            if pdf.is_encrypted:
                raise HTTPException(400, "PDF 已加密，请先解密或粘贴文字。")
            if len(pdf.pages) > 100:
                raise HTTPException(400, "PDF 超过 100 页，请导入与面试相关的部分。")
            text = "\n".join((page.extract_text() or "") for page in pdf.pages)
        else:
            raise HTTPException(400, "支持 TXT、MD、DOCX 和带文字的 PDF 文件。")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "无法读取文档，请检查格式或复制文字导入。") from None
    text = text.replace("\x00", "").strip()
    if not text:
        raise HTTPException(400, "没有提取到文字。扫描版 PDF 需要先进行 OCR，或直接粘贴内容。")
    if len(text) > 50000:
        text = text[:50000]
        warning = "文件文字超过 50,000 字符，已截取前 50,000 字符，请检查后保存。"
    return {"filename": Path(filename).name, "text": text, "warning": warning}


def export_markdown(session):
    lines = [f"# {session.get('name', '面试记录')}", "", f"开始时间：{session.get('at', '')}", "", "## 转写", ""]
    roles = {"interviewer": "面试官语音", "candidate": "用户语音"}
    for t in session["transcripts"]:
        number = t.get("speaker_number", t.get("speaker_id"))
        speaker = f"说话人 {number}" if number else ""
        if t.get("role_source") == "enrolled":
            speaker = "我"
        role = roles.get(t.get("role"))
        source = {"manual": "手动", "enrolled": ""}.get(t.get("role_source"), "推测") if role else ""
        label = " · ".join(filter(None, (speaker, role or "待判断", source)))
        lines.append(f"- [{t.get('at', '')}] " + (f"【{label}】" if label else "") + t["text"])
    lines.extend(["", "## 问题与辅助回答", ""])
    for a in session["answers"]:
        lines.extend([f"### {a['question']}", "", a["text"] or "（未生成内容）", "",
                      f"状态：{a.get('status', '')}；首字：{a.get('first_token_ms')} ms；总耗时：{a.get('total_ms')} ms", ""])
        if a.get("feedback"):
            lines.extend([f"反馈：{a['feedback']['rating']} / {a['feedback'].get('note', '')}", ""])
    return "\n".join(lines)


def create_app(data_dir: Path, token: str | None = None, port: int = 8765):
    token = token or security.token_urlsafe(32)
    origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @asynccontextmanager
    async def lifespan(app):
        app.state.controller = Controller(Store(data_dir))
        yield
        await app.state.controller.close()

    app = FastAPI(title="面试伴航", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token
    app.state.shutdown_callback = None

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        if request.headers.get("host") not in hosts:
            return JSONResponse({"detail": "仅允许本机访问。"}, status_code=403)
        if request.url.path.startswith("/api/"):
            if not hmac.compare_digest(request.cookies.get("interview_session", ""), token):
                return JSONResponse({"detail": "请通过桌面启动器打开应用。"}, status_code=401)
            origin = request.headers.get("origin")
            if origin and origin not in origins:
                return JSONResponse({"detail": "拒绝跨站请求。"}, status_code=403)
            if request.method not in ("GET", "HEAD", "OPTIONS") and origin not in origins:
                return JSONResponse({"detail": "需要来自本机应用的请求。"}, status_code=403)
            if int(request.headers.get("content-length", "0") or "0") > MAX_IMPORT + 1024 * 64:
                return JSONResponse({"detail": "文件过大，单个文件上限为 8 MB。"}, status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'"
        return response

    @app.exception_handler(RequestValidationError)
    async def bad_input(request, exc):
        fields = ", ".join(str(e["loc"][-1]) for e in exc.errors())
        return JSONResponse({"detail": f"输入格式或范围不正确：{fields}"}, status_code=422)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": str(exc).strip("'")}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/health")
    async def health():
        return {"application": "interview-companion", "version": "0.1.0"}

    @app.get("/launch")
    async def launch(token: str = ""):
        if not hmac.compare_digest(token, app.state.token):
            raise HTTPException(401, "启动链接已失效，请重新运行启动器。")
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("interview_session", token, httponly=True, samesite="strict", path="/")
        return response

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    async def state():
        return app.state.controller.snapshot()

    @app.post("/api/settings")
    async def settings(patch: SettingsPatch):
        c = app.state.controller
        data = patch.model_dump(exclude_unset=True)
        data = {k: v for k, v in data.items() if v is not None or k == "device_id"}
        if getattr(sys, "_interview_cloud_edition", False) and data.get("asr_provider") == "local":
            raise HTTPException(400, "此分享版支持云端语音识别，请选择阿里云千问或其他云端服务。")
        capture_fields = {"device_id", "speaker_tracking", "asr_provider", "whisper_model",
                          "asr_language", "asr_vocabulary", "asr_aliases", "asr_quality", "cloud_asr_url",
                          "cloud_asr_model", "cloud_asr_key", "delete_cloud_asr_key",
                          "silence_ms", "qwen_quiet_ms", "min_speech_ms", "max_segment_s", "energy_threshold"}
        if c.session["listening"] and any(k in capture_fields and v != c.store.state["settings"].get(k) for k, v in data.items()):
            raise HTTPException(409, "请先暂停监听，再修改声音或转写设置。")
        if "asr_aliases" in data:
            try:
                compile_aliases(data["asr_aliases"])
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        was_automatic = c.store.state["settings"]["auto_answer"]
        previous_style = c.store.state["settings"]["answer_style"]
        try:
            result = c.store.update_settings(data)
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from None
        if result["auto_answer"] != was_automatic:
            await c.publish({"type": "auto_answer", "enabled": result["auto_answer"]})
        elif result["answer_style"] != previous_style:
            c.touch_overlay()
        if data.get("auto_answer") is False:
            async with c.control_lock:
                await c.cancel_auto(clear=False)
                c.live_queue = deque(batch for batch in c.live_queue if not batch.automatic)
                await c.publish_questions()
        elif data.get("auto_answer") and not was_automatic:
            async with c.control_lock:
                if c.session["listening"]:
                    await c.schedule_auto()
        return result

    @app.post("/api/settings/preview-terms")
    async def preview_terms(body: TermPreview):
        try:
            compile_aliases(body.asr_aliases)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"text": normalize_transcript(body.text, {
            "asr_provider": "qwen", "asr_vocabulary": body.asr_vocabulary, "asr_aliases": body.asr_aliases,
        })}

    @app.post("/api/settings/test")
    async def test_settings():
        c = app.state.controller
        try:
            return await intelligence.test_connection(c.store.state["settings"], c.store.secrets)
        except Exception as exc:
            raise HTTPException(400, safe_error(exc)) from None

    @app.get("/api/audio/devices")
    async def devices():
        try:
            return {"devices": await asyncio.to_thread(app.state.controller.audio.devices)}
        except Exception as exc:
            return {"devices": [], "error": safe_error(exc)}

    @app.get("/api/audio/status")
    async def audio_status():
        return app.state.controller.audio.status()

    @app.post("/api/voiceprint")
    async def enroll_voiceprint(body: VoiceprintInput, request: Request):
        if not body.microphone:
            raise HTTPException(422, "请明确选择录制用麦克风。")
        return await app.state.controller.enroll_voice(body.device_id, request)

    @app.post("/api/voiceprint/test")
    async def test_voiceprint(body: VoiceprintTestInput, request: Request):
        if not body.microphone:
            raise HTTPException(422, "请明确选择测试用麦克风。")
        return await app.state.controller.enroll_voice(body.device_id, request, expected=body.expected)

    @app.post("/api/voiceprint/cancel")
    async def cancel_voiceprint():
        app.state.controller.cancel_enrollment()
        return {"ok": True}

    @app.delete("/api/voiceprint")
    async def delete_voiceprint():
        c = app.state.controller
        async with c.control_lock:
            if c.session["listening"] or c.enrollment_cancel:
                raise HTTPException(409, "请先停止监听或取消录制，再删除个人声纹。")
            voiceprint.delete(c.store.root)
            await c.set_enrollment_phase("idle")
            return {"saved": False}

    @app.post("/api/audio/start")
    async def start_audio(body: AudioInput):
        c = app.state.controller
        return await c.start_audio(body)

    @app.post("/api/audio/stop")
    async def stop_audio():
        c = app.state.controller
        async with c.control_lock:
            await c.stop_audio()
        return {"listening": False}

    @app.post("/api/audio/warmup")
    async def warmup():
        c = app.state.controller
        async with c.control_lock:
            if c.session["listening"]:
                raise HTTPException(409, "请先暂停监听。")
            try:
                await asyncio.to_thread(c.audio.configure, dict(c.store.state["settings"]), dict(c.store.secrets))
                await asyncio.to_thread(c.audio.warmup)
            except Exception as exc:
                raise HTTPException(400, safe_error(exc)) from None
        return {"status": "loading", "message": "正在准备本地语音模型；首次使用需要下载。"}

    def current_library(profile_id):
        profile = app.state.controller.store.active_profile()
        if profile.get("id") != profile_id:
            raise HTTPException(409, "面试档案已切换，请刷新后再操作速答库。")
        return profile

    @app.post("/api/quick-cards")
    async def save_cards(body: CardLibrary):
        current_library(body.profile_id)
        cards = [card.model_dump() for card in body.cards]
        names = {"".join(card["question"].split()).casefold().rstrip("？?。！!") for card in cards}
        if "" in names:
            raise HTTPException(422, "请填写有意义的标准问题。")
        if len(names) != len(cards):
            raise HTTPException(422, "标准问题重复，请合并相同问题的问法和回答。")
        app.state.controller.store.save_quick_cards(body.profile_id, cards)
        return {"cards": cards}

    @app.post("/api/quick-cards/import")
    async def import_cards(body: CardImport):
        cards = quick_cards.parse_cards(body.text)
        if not cards or len(cards) < body.text.count("【速答｜") + body.text.count("【速答|"):
            raise HTTPException(422, "请检查速答卡格式。第一行写【速答｜问法一|问法二】，下一行写完整回答。")
        if len(cards) > 300:
            raise HTTPException(422, "每份档案最多保存 300 张速答卡。")
        try:
            return {"cards": [QuickCard.model_validate(c).model_dump() for c in cards]}
        except ValueError:
            raise HTTPException(422, "部分速答卡的问法或回答为空或过长，请检查后重试。") from None

    @app.post("/api/quick-cards/preview")
    async def preview_cards(body: CardPreview):
        if not body.question.strip():
            raise HTTPException(422, "请先输入试问内容。")
        plan = quick_cards.plan(current_library(body.profile_id), body.question)
        return {"matches": [{"question": q, "card": card} for q, card in plan]}

    @app.post("/api/profiles")
    async def save_profile(body: ProfilePatch):
        return app.state.controller.store.save_profile(body.model_dump(exclude_none=True))

    @app.post("/api/profiles/active")
    async def active_profile(body: IdInput):
        c = app.state.controller
        async with c.control_lock:
            if c.session["listening"]:
                raise HTTPException(409, "请先暂停监听，再切换面试档案。")
            if body.id != c.store.state["active_profile_id"]:
                # Validate first, archive the old session, then bind the new profile.
                if not any(p["id"] == body.id for p in c.store.state["profiles"]):
                    raise KeyError("资料档案不存在")
                c.store.activate(body.id)
                await c.reset()
        return c.snapshot()

    @app.delete("/api/profiles/{profile_id}")
    async def delete_profile(profile_id: str):
        c = app.state.controller
        async with c.control_lock:
            if c.session["listening"]:
                raise HTTPException(409, "请先暂停监听，再删除档案。")
            was_active = c.store.state["active_profile_id"] == profile_id
            c.store.delete_profile(profile_id)
            if was_active:
                await c.reset()
        return c.snapshot()

    @app.post("/api/import")
    async def import_file(file: UploadFile = File(...)):
        try:
            content = await file.read(MAX_IMPORT + 1)
            if len(content) > MAX_IMPORT:
                raise HTTPException(413, "单个文件不能超过 8 MB。")
            return await asyncio.to_thread(extract_document, file.filename or "file.txt", content)
        finally:
            await file.close()

    @app.post("/api/answer")
    async def answer(body: AnswerInput):
        return await app.state.controller.start_answer(body.question, body.mode)

    @app.post("/api/answer/current")
    async def answer_current():
        return await app.state.controller.finish_question()

    @app.post("/api/answer/skip-pending")
    async def skip_pending():
        c = app.state.controller
        async with c.control_lock:
            if c.live.cutting:
                raise HTTPException(409, "正在识别已提交的问题，请稍候。")
            await c.cancel_auto()
        return {"skipped": True}

    @app.post("/api/transcript/role")
    async def transcript_role(body: RoleInput):
        return await app.state.controller.update_role(body.id, body.role)

    @app.post("/api/answer/stop")
    async def stop_answer():
        c = app.state.controller
        async with c.control_lock:
            await c.cancel_auto()
            await c.stop_answer()
        return {"stopped": True}

    @app.post("/api/overlay/listen")
    async def listen_from_overlay():
        c = app.state.controller
        # Only the live page can authorize a microphone for this connection.
        selected = c.start_input()
        if selected is None or (selected.microphone and selected.device_id is None):
            raise HTTPException(409, "请在主窗口的「实时面试」页选择音频设备，再点击收听。")
        result = await c.start_audio(selected, shortcut=True)
        if result is None:
            raise HTTPException(409, "主窗口的音频选择已变更，请确认后重新收听。")
        return result

    @app.post("/api/overlay/open")
    async def open_overlay(body: OverlayInput | None = None):
        c = app.state.controller
        answer_id = body.answer_id if body else None
        if answer_id and not any(a["id"] == answer_id for a in c.session["answers"]):
            raise HTTPException(404, "本场回答不存在。")
        session_id, selection = c.session["id"], c.selection_revision
        try:
            await asyncio.to_thread(c.overlay.open, port, token, c.store.root)
        except RuntimeError as exc:
            raise HTTPException(400, safe_error(exc)) from None
        if session_id == c.session["id"] and selection == c.selection_revision:
            c.overlay_selected_id = answer_id
            c.selection_revision += 1
        c.overlay_show_revision += 1
        c.touch_overlay()
        return {"opened": True}

    @app.post("/api/overlay/close")
    async def close_overlay():
        await asyncio.to_thread(app.state.controller.overlay.close)
        return {"closed": True}

    @app.post("/api/overlay/select")
    async def select_overlay(body: IdInput):
        c = app.state.controller
        if not any(a["id"] == body.id for a in c.session["answers"]):
            raise HTTPException(404, "本场回答不存在。")
        c.overlay_selected_id = body.id
        c.selection_revision += 1
        c.touch_overlay()
        return {"selected": body.id}

    @app.get("/api/overlay/history")
    async def overlay_history():
        c = app.state.controller
        return {"session_id": c.session["id"], "history_revision": c.history_revision,
                "history": history_rows(c.session)}

    @app.post("/api/overlay/star")
    async def star_overlay(body: OverlayStarInput):
        c = app.state.controller
        async with c.control_lock:
            answer = next((a for a in c.session["answers"] if a["id"] == body.id and is_question(a)), None)
            if answer is None:
                raise HTTPException(404, "本场回答不存在。")
            previous = answer.get("starred")
            if (previous is True) != body.starred:
                answer["starred"] = body.starred
                try:
                    c.store.save_session(c.session)
                except OSError:
                    if previous is None:
                        answer.pop("starred", None)
                    else:
                        answer["starred"] = previous
                    raise HTTPException(500, "收藏未能保存，请检查本地存储后重试。") from None
                c.history_revision += 1
                c.touch_overlay()
            return {"session_id": c.session["id"], "history_revision": c.history_revision,
                    "id": body.id, "starred": body.starred}

    @app.get("/api/overlay/state")
    async def overlay_state(after: int = -1, include_stream: bool = False):
        c = app.state.controller
        if after == c.overlay_revision and not c.closing:
            try:
                await asyncio.wait_for(c.overlay_changed.wait(), timeout=12)
            except asyncio.TimeoutError:
                pass
        value = c.overlay_snapshot()
        # An explicit web selection can point to an old answer. Let the native
        # window return to the live stream locally, without changing that choice.
        active = c.current_answer
        if (include_stream and active and active.get("status") == "streaming"
                and active["id"] != (value["answer"] or {}).get("id")):
            value["active_stream"] = {k: active.get(k) for k in ("id", "question", "text", "status", "error")}
        return value

    @app.post("/api/session/new")
    async def reset_session():
        c = app.state.controller
        async with c.control_lock:
            await c.reset()
        return {"session": deepcopy(c.session)}

    @app.get("/api/session/export")
    async def export():
        return Response(export_markdown(app.state.controller.session), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="interview-session.md"'})

    @app.post("/api/feedback")
    async def feedback(body: FeedbackInput):
        c = app.state.controller
        answer = next((a for a in c.session["answers"] if a["id"] == body.answer_id), None)
        if answer is None:
            raise KeyError("回答不存在")
        answer["feedback"] = {"rating": body.rating, "note": body.note, "at": now()}
        c.store.save_session(c.session)
        return {"saved": True}

    @app.get("/api/sessions")
    async def sessions():
        return {"sessions": app.state.controller.store.list_sessions()}

    @app.get("/api/sessions/{session_id}")
    async def session(session_id: str):
        return app.state.controller.store.get_session(session_id)

    @app.post("/api/shutdown")
    async def shutdown():
        await app.state.controller.close()
        if app.state.shutdown_callback:
            asyncio.get_running_loop().call_later(0.4, app.state.shutdown_callback)
        return {"stopped": True}

    @app.websocket("/ws")
    async def socket(ws: WebSocket):
        if (ws.headers.get("host") not in hosts or ws.headers.get("origin") not in origins or
                not hmac.compare_digest(ws.cookies.get("interview_session", ""), token)):
            await ws.close(code=1008)
            return
        c = app.state.controller
        await ws.accept()
        queue = asyncio.Queue(maxsize=512)
        c.clients[ws] = queue
        if c.disconnect_task:
            c.disconnect_task.cancel()
        await ws.send_json({"type": "snapshot", **c.snapshot()})

        async def sender():
            while True:
                event = await queue.get()
                await ws.send_json(event)

        send_task = asyncio.create_task(sender())
        try:
            while True:
                message = await ws.receive_text()
                if message == "ping":
                    queue.put_nowait({"type": "pong"})
                elif message.startswith("start-shortcut:"):
                    raw = message.removeprefix("start-shortcut:")
                    try:
                        selected = AudioInput.model_validate_json(raw) if raw else None
                    except ValueError:
                        selected = None
                    await c.set_start_input(ws, selected)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            send_task.cancel()
            with suppress(asyncio.CancelledError, RuntimeError):
                await send_task
            c.clients.pop(ws, None)
            if ws in c.start_inputs:
                await c.set_start_input(ws, None)
            if not c.clients and not c.closing:
                c.cancel_enrollment()
                c.disconnect_task = asyncio.create_task(c.disconnected())

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
