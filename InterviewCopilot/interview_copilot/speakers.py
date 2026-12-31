"""Local speaker matching with an optional, user-enrolled reference."""
from __future__ import annotations

from array import array
import asyncio
import hashlib
import importlib.util
import math
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

import httpx

from .questions import classify_utterance


MODEL_NAME = "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
MODEL_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL_NAME
MODEL_SIZE = 28_281_139
MODEL_SHA256 = "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"
BUNDLED_MODEL_DIR = "voiceprint-models"
# A personal match suppresses questions, so require a stronger match than
# for temporary speaker numbering. Leave borderline matches unassigned.
SELF_MATCH = .68
SELF_UNCERTAIN = .60
STRONG_MATCH = .62
VOICE_MATCH = .56
VOICE_MARGIN = .06
# For a brief reply, require a larger lead over the next known voice.
BRIEF_MATCH = .48
BRIEF_MARGIN = .12
# Only a direct account of the candidate's work can break a weak match
# after a question. An interviewer may also speak in the first person.
_ANSWER_START = re.compile(
    r"^(?:嗯[，, ]*|好的[，, ]*)?(?:我们?(?:在.{1,20}?中)?(?:当时|之前|主要|曾经)?"
    r"(?:负责|参与|开发|设计|实现|带领|主导|做过)|"
    r"i (?:worked on|was responsible for|implemented|developed|built|led)\b)", re.I
)
# One slot is reserved for the enrolled reference when it is loaded.
MAX_SPEAKERS = 4


def speaker_engine(root: Path) -> str:
    if importlib.util.find_spec("sherpa_onnx") is None:
        return "unavailable"
    return "ready" if any(path.is_file() for path in _local_model_paths(root)) else "download"


def _local_model_paths(root: Path):
    if getattr(sys, "frozen", False):
        yield Path(sys._MEIPASS) / BUNDLED_MODEL_DIR / MODEL_NAME
    yield root / "models" / MODEL_NAME


def _verified(path):
    if not path.is_file() or path.stat().st_size != MODEL_SIZE:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == MODEL_SHA256


async def _download(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temp = Path(output.name)
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=20) as client:
            async with client.stream("GET", MODEL_URL) as response:
                response.raise_for_status()
                with temp.open("wb") as output:
                    async for chunk in response.aiter_bytes(128 * 1024):
                        if output.tell() + len(chunk) > MODEL_SIZE:
                            raise ValueError("Unexpected speaker model size")
                        output.write(chunk)
        if not await asyncio.to_thread(_verified, temp):
            raise ValueError("Unexpected speaker model contents")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load_cached_extractor(root: Path):
    path = next((path for path in _local_model_paths(root) if _verified(path)), None)
    if path is None:
        return None
    import sherpa_onnx

    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=2)
    if not config.validate():
        raise ValueError("Cannot initialize speaker model")
    return sherpa_onnx.SpeakerEmbeddingExtractor(config)


async def download_extractor(root: Path):
    path = root / "models" / MODEL_NAME
    await asyncio.wait_for(_download(path), timeout=90)
    return await asyncio.to_thread(load_cached_extractor, root)


def _unit(vector):
    norm = math.hypot(*vector)
    return [v / norm for v in vector] if norm and math.isfinite(norm) else None


def _embedding(extractor, pcm, *, enrolling=False):
    """Return a normalized embedding and the number of usable 20 ms frames."""
    samples = array("h", pcm[:8 * 32000])
    frames = [math.hypot(*samples[i:i + 320]) for i in range(0, len(samples), 320)]
    if enrolling:
        # Reject steady fan noise, a stuck input and silence before running
        # the model. Natural reading has varying energy, even without pauses.
        levels = sorted(frames)
        if (not levels or levels[9 * len(levels) // 10] <
                max(70 * math.sqrt(320), 1.8 * levels[len(levels) // 5])):
            return None, 0
    threshold = max(32 * math.sqrt(320), max(frames, default=0) * .04)
    voiced = [i for i, energy in enumerate(frames) if energy >= threshold]
    if len(voiced) < 20:
        return None, len(voiced)
    clip = samples[max(0, voiced[0] - 2) * 320:(voiced[-1] + 3) * 320]
    stream = extractor.create_stream()
    stream.accept_waveform(16000, [x / 32768 for x in clip])
    stream.input_finished()
    if not extractor.is_ready(stream):
        return None, len(voiced)
    return _unit(extractor.compute(stream)), len(voiced)


class EnrollmentError(ValueError):
    """A recoverable problem with a sample recorded for the user's voiceprint."""


def _enrollment_parts(extractor, pcm):
    """Require enough consistent speech in two independent segments."""
    middle = len(pcm) // 4 * 2
    first, n1 = _embedding(extractor, pcm[:middle], enrolling=True)
    second, n2 = _embedding(extractor, pcm[middle:], enrolling=True)
    if not first or not second or min(n1, n2) < 50 or n1 + n2 < 150:
        raise EnrollmentError("清晰语音不足，请靠近麦克风，用正常音量持续朗读 8 秒。")
    if len(first) != len(second) or sum(x * y for x, y in zip(first, second)) < SELF_UNCERTAIN:
        raise EnrollmentError("两段声音差异较大，请在安静处独自朗读，再试一次。")
    return first, second


def enrollment_vector(extractor, pcm):
    """Require consistent speech in both halves before replacing a saved reference."""
    first, second = _enrollment_parts(extractor, pcm)
    return _unit([x + y for x, y in zip(first, second)])


def verify_reference(extractor, pcm, reference, expected):
    """Check a fresh recording against the saved reference without updating it."""
    if not reference or len(reference) != extractor.dim:
        raise EnrollmentError("无法使用已保存的个人声纹，请重新录制。")
    parts = _enrollment_parts(extractor, pcm)
    if any(len(part) != len(reference) for part in parts):
        raise EnrollmentError("声纹模型与已保存的声纹不兼容，请重新录制。")
    scores = [max(-1.0, min(1.0, sum(x * y for x, y in zip(part, reference)))) for part in parts]
    labels = ["match" if score >= SELF_MATCH else "uncertain" if score >= SELF_UNCERTAIN else "different"
              for score in scores]
    target = "match" if expected == "self" else "different"
    return {"expected": expected, "passed": all(label == target for label in labels),
            "segments": [{"score": score, "label": label} for score, label in zip(scores, labels)],
            "match_threshold": SELF_MATCH, "uncertain_threshold": SELF_UNCERTAIN}


class SpeakerMatcher:
    """Compare normalized CAM++ vectors with recent per-speaker centroids."""

    def __init__(self, extractor, next_id, reference=None):
        self.extractor = extractor
        self.next_id = next_id
        self.voices = {}
        # IDs are session-wide for role edits. Display numbers are assigned
        # in order of first speech, so a silent reference is not counted.
        self.numbers = {}
        # One temporary, confidently matched sample per voice. These can
        # veto a duplicate, never assign an identity or change enrollment.
        self._last_confirmed = {}
        self.self_id = None
        if reference is not None:
            self.self_id = self.next_id
            self.next_id += 1
            self.voices[self.self_id] = (reference, 1)

    def preview_identify(self, pcm: bytes) -> int | None:
        """Match an existing voice only. The final owns all enrollment and updates."""
        if not self.voices or not pcm:
            return None
        vector, voiced = _embedding(self.extractor, pcm)
        if vector is None or voiced < 45:
            return None
        return self._match(vector, short=False, preview=True)

    def identify(self, pcm: bytes, *, text="", previous=None):
        vector, voiced = _embedding(self.extractor, pcm)
        if vector is None:
            return None
        # At the first change of speaker there is no second centroid to
        # compare with. A weak match can otherwise lock an answer to the host.
        first_reply = (
            len(self.voices) == 1 and self.self_id is None and previous
            and previous.get("speaker_id") in self.voices
            and previous.get("role_source") == "voice" and previous.get("question")
            and previous.get("role") == "interviewer" and voiced >= 45
            and _ANSWER_START.match(text.strip()) and _hint(text)[0] == "candidate"
        )
        key = self._match(vector, short=voiced < 45, brief=45 <= voiced < 80,
                          first_reply=bool(first_reply))
        if key is not None and key not in self.numbers:
            self.numbers[key] = len(self.numbers) + 1
        return key

    def _match(self, vector, *, short, brief=False, first_reply=False, preview=False):
        scores = []
        for key, (center, _) in self.voices.items():
            score = sum(x * y for x, y in zip(vector, center))
            if key != self.self_id or score >= SELF_UNCERTAIN:
                scores.append((score, key))
        scores.sort(reverse=True)
        threshold = STRONG_MATCH if first_reply else VOICE_MATCH
        # A brief but usable turn often scores lower than a whole sentence.
        # Require two competing temporary voices and never relax enrollment
        # checks or train a centroid from this weaker match.
        if (brief and len(scores) >= 2 and scores[0][1] != self.self_id
                and scores[1][1] != self.self_id
                and scores[0][0] - scores[1][0] >= BRIEF_MARGIN):
            threshold = BRIEF_MATCH
        if scores and scores[0][0] >= threshold:
            score, key = scores[0]
            if key == self.self_id and score < SELF_MATCH:
                return None
            if len(scores) > 1 and score - scores[1][0] < VOICE_MARGIN:
                return None
            # Interview audio may include multiple voices. Never use it to
            # update the reference, even for the remainder of this run.
            if not preview and not short and score >= STRONG_MATCH:
                self._last_confirmed[key] = vector
                if key != self.self_id:
                    center, count = self.voices[key]
                    updated = _unit([x * count + y for x, y in zip(center, vector)])
                    self.voices[key] = (updated, min(count + 1, 6))
            return key
        # At capacity, still match returning speakers above. Never force an
        # unrecognised voice into another person's role.
        if preview or short or len(self.voices) >= MAX_SPEAKERS:
            return None
        # Echo and changes of pace can lower similarity to the clean reference
        # while preserving a strong match to a recent turn in the same room.
        if any(sum(x * y for x, y in zip(vector, previous)) >= STRONG_MATCH
               for previous in self._last_confirmed.values()):
            return None
        key = self.next_id
        self.next_id += 1
        self.voices[key] = (vector, 1)
        return key


_INTERVIEWER_INTRO = re.compile(
    r"(?:^|[。！,，\s])(?:我是[^，。！？]{0,12}(?:面试官|招聘经理|HR\b)|我(?:来|负责)面试你|"
    r"我们(?:先|现在)?开始(?:今天的|这次)?面试|I(?:'m| am) your interviewer\b)", re.I
)
_OPENING = re.compile(r"^(?:大家好[，,]?)?(?:我来自|我们(?:部门|团队|公司|这边|先来|先说))")


def _hint(text):
    role, question = classify_utterance(text)
    if _INTERVIEWER_INTRO.search(text):
        role = "interviewer"
    elif role == "candidate" and _OPENING.match(text):
        role = "unknown"  # Either participant can introduce a team or company.
    return role, question


def _label(item, role, source, question):
    item.update(role=role, role_source=source)
    if role == "interviewer" and question:
        item["question"] = question
    else:
        item.pop("question", None)


def label_turn(item, history, speaker_id, *, uncertain=False, self_match=False):
    """Manual labels take priority, then explicit introductions, then turn cues."""
    role, question = _hint(item["text"])
    if speaker_id is None:
        if uncertain and role == "interviewer":
            # A short or ambiguous voice could be the candidate asking back.
            # Keep the words for F2, but require confirmation before automation.
            item["speaker_uncertain"] = True
            role = "unknown"
        _label(item, role, "text", question)
        return []
    item["speaker_id"] = speaker_id
    source = "voice"
    previous = next((t for t in reversed(history) if t.get("speaker_id") == speaker_id), None)
    if self_match:
        item["self_match"] = True
        if previous and previous["role_source"] == "manual":
            _label(item, previous["role"], "manual", question)
        else:
            _label(item, "candidate", "enrolled", "")
        return []
    updated = []
    if previous and (previous["role_source"] == "manual" or (
            previous["role"] != "unknown" and not _INTERVIEWER_INTRO.search(item["text"]))):
        role, source = previous["role"], previous["role_source"]
    elif previous and role != "unknown" and role != previous["role"]:
        # Backfill earlier turns without submitting their questions again.
        updated = [t for t in history if t.get("speaker_id") == speaker_id]
        for turn in updated:
            _label(turn, role, source, _hint(turn["text"])[1])
    _label(item, role, source, question)
    return updated


def set_role(history, item_id, role):
    target = next((item for item in history if item["id"] == item_id), None)
    if not target or "role_source" not in target:
        raise KeyError("本场没有可修改的这条转写。")
    speaker_id = target.get("speaker_id")
    items = ([t for t in history if t.get("speaker_id") == speaker_id]
             if speaker_id is not None else [target])
    hints = [_hint(t["text"]) for t in items]
    source = "manual"
    if role == "auto":
        source = "voice" if speaker_id is not None else "text"
        if target.get("self_match"):
            role, source = "candidate", "enrolled"
        elif target.get("speaker_uncertain"):
            role = "unknown"
        elif any(_INTERVIEWER_INTRO.search(t["text"]) for t in items):
            role = "interviewer"
        else:
            role = next((r for r, _ in hints if r != "unknown"), "unknown")
    for item, (_, question) in zip(items, hints):
        _label(item, role, source, question)
    return items
