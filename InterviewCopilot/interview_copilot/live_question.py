"""Short-lived recognition state for one listening run."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re
import time

from .questions import (announced_questions, classify_utterance, complete_preview,
                        is_acknowledgement, is_list_heading, scenario_lead_in,
                        split_prefix, unfinished_question)


def _blocked_turns(turns, automatic=True):
    return any(t["role"] == "candidate" or (automatic and t.get("speaker_uncertain")
               and t["role"] != "interviewer") for t in turns)


def _normalized(text):
    return re.sub(r"\s+", "", text).rstrip("。.!！?？")


@dataclass
class Preview:
    """An ASR revision, independent of the latest text shown in the UI."""
    item_id: str
    question: str
    since: float
    speaker_id: int | None = None
    retry_at: float = 0.0


@dataclass
class QuestionBatch:
    """Keep the source turns until dispatch so a role correction still applies."""
    parts: list[tuple[list[dict], str]]
    tracking: bool
    automatic: bool
    uses_partial: bool = False
    previews: tuple[Preview, ...] = ()

    @property
    def questions(self):
        return [text for turns, text in self.parts
                if not self.tracking or not _blocked_turns(turns, self.automatic)]

    @property
    def text(self):
        return ("\n" if self.tracking else " ").join(self.questions)

    def split(self, limit):
        """Keep earlier questions when a long round requires multiple requests."""
        group, size = [], 0
        for turns, question in self.parts:
            if group and size + 1 + len(question) > limit:
                yield QuestionBatch(group, self.tracking, self.automatic)
                group, size = [], 0
            group.append((turns, question))
            size += len(question) + (len(group) > 1)
        if group:
            yield QuestionBatch(group, self.tracking, self.automatic)


class LiveQuestion:
    def __init__(self, microphone=False, speaker_tracking=False):
        self.microphone = microphone
        self.speaker_tracking = speaker_tracking
        self.fragments = []
        # Keep references to the turns, so correcting a speaker can remove
        # just that speaker's contribution while the auto-answer timer runs.
        self._prompts = []
        self._expected = 0
        self._fallback = []
        self._suppressed = []
        self.partial = ""
        self.partial_id = None
        self.submitted = deque(maxlen=256)
        self.early = {}
        self.previews: dict[str, Preview] = {}
        self.generation = 0
        self.setup = None
        self.last_interviewer = None
        self.packet_seq = self.speech_seq = self.silence_ms = 0
        self.awaiting_words = False
        self.failed_batch = None
        self.next_voice_check = 0.0
        self.recent_candidate = None
        self.last_pause_seq = None
        self.cutting = False

    def _blocked(self, items):
        return self.speaker_tracking and _blocked_turns(items)

    @property
    def continuing(self):
        return bool(self.fragments) and not self._blocked(self.fragments)

    def _prompt_count(self):
        return sum(max(1, len(re.findall(r"[?？]+", q))) for q in self.batch().questions)

    @property
    def awaiting_more(self):
        return bool(self._expected) and self._prompt_count() < self._expected

    @property
    def pending(self):
        return self.batch().text

    def batch(self, *, manual=False, merge=False, speaker_for=None):
        parts = [(items, text) for items, text in self._prompts if not self._blocked(items)]
        if not manual:
            return QuestionBatch(parts, self.speaker_tracking, True)
        sources = []
        if speaker_for:
            # F2 can race the enrolled user's reply, before the previous
            # preview has made it into the final transcript.
            for draft in self.previews.values():
                if draft.item_id == self.partial_id or not draft.question:
                    continue
                speaker = speaker_for(draft)
                if speaker is not None:
                    parts.append(([speaker] if speaker else [], draft.question))
                    sources.append(draft)
        # F2 can include the current live preview. Do not consume its item_id
        # when only earlier final questions were actually submitted.
        # A masked ASR vocabulary echo is a display placeholder, not a topic.
        # In playback mode F2 would otherwise replace a real question with it.
        partial = "" if self.partial == "…" else self.partial
        current = self._combined(partial)
        if current:
            role, question = self._classify(current)
            if not parts and role == "unknown" and not is_acknowledgement(current) and not is_list_heading(current):
                question = current
            if question:
                if not (self.speaker_tracking or merge or sources):
                    parts.clear()
                if partial and speaker_for and self.partial_id in self.previews:
                    sources.append(self.previews[self.partial_id])
                    question = self.stable_text or question
                parts.append((list(self.fragments), question))
                return QuestionBatch(parts, self.speaker_tracking, False, bool(partial), tuple(sources))
        if self._suppressed and all(t["role"] != "candidate" for t in self._suppressed):
            _, question = classify_utterance(" ".join(t["text"] for t in self._suppressed))
            if question:
                parts.append((self._suppressed, question[-8000:]))
        if not parts and self._fallback and not self._blocked(self._fallback):
            parts.append((self._fallback, " ".join(t["text"] for t in self._fallback)[-8000:]))
        return QuestionBatch(parts, self.speaker_tracking, False, bool(sources), tuple(sources))

    def _classify(self, text):
        if self._blocked(self.fragments):
            return "candidate", ""
        if self.microphone or self.speaker_tracking:
            return classify_utterance(text)
        return "playback", text

    def _combined(self, tail=""):
        parts = [t["text"] for t in self.fragments]
        return " ".join([*parts, tail]).strip()[-8000:]

    @property
    def preview_question(self):
        return self.pending or ("" if self._blocked(self.fragments) else self._combined())

    @property
    def stable_text(self):
        draft = self.previews.get(self.partial_id)
        return draft.question if draft else ""

    def preview(self, text, item_id):
        if item_id in self.submitted:
            return False
        self.partial = text.strip()
        self.partial_id = item_id
        self.awaiting_words = False
        if not item_id:
            return True
        question = complete_preview(self.partial)
        previous = self.previews.get(item_id)
        # Some recognizers replace the entire item with the reply. Retain a
        # voice-confirmed prefix for the handover, never a retracted half question.
        if (previous and previous.question and previous.speaker_id is not None and not question
                and classify_utterance(self.partial)[0] == "candidate"):
            return True
        if previous and _normalized(question) == _normalized(previous.question):
            previous.question = question
        else:
            # Replacing the object also invalidates an in-flight voice result.
            if not previous and len(self.previews) >= 8:
                self.previews.pop(next(iter(self.previews)))
            self.previews[item_id] = Preview(item_id, question, time.monotonic())
        return True

    def realtime_batch(self, *, self_match, stable_before, speaker_for, handover=False):
        """Collect only verified questions. Never use the permissive F2 fallback."""
        if self.continuing or (not self_match and not handover and self.awaiting_words):
            return None
        parts = list(self.batch().parts)
        sources = []
        expected = self._expected
        count = self._prompt_count()
        for draft in self.previews.values():
            if not draft.question:
                continue
            speaker = speaker_for(draft)
            if speaker is None or (not self_match and draft.since > stable_before):
                if self_match or (handover and speaker is None):
                    continue
                return None
            question = draft.question
            if announced := announced_questions(question):
                expected = count + announced
            count += max(1, len(re.findall(r"[?？]+", question)))
            turns = [speaker] if speaker else []
            if self.setup and not sources:
                at, prior, setup = self.setup
                if (time.monotonic() - at < 15 and not self._blocked(prior)
                        and prior[-1].get("speaker_id") == speaker.get("speaker_id")):
                    turns = prior + turns
                    question = (setup + " " + question)[-8000:]
            parts.append((turns, question))
            sources.append(draft)
        if not self_match:
            # Temporary identity alone cannot promote an unverified text
            # question. Only the ordinary pause path may handle those.
            if handover and any(not turns or turns[-1].get("speaker_id") is None
                                or turns[-1]["role"] != "interviewer" for turns, _ in parts):
                return None
            if count < expected or (self.setup and not sources):
                return None
            if self.partial and not self.stable_text and not handover:
                role, _ = classify_utterance(self.partial)
                if role != "candidate" and not is_acknowledgement(self.partial):
                    return None
        if parts:
            return QuestionBatch(parts, self.speaker_tracking, True, bool(sources), tuple(sources))

    def consume(self, batch):
        """Only clear the displayed preview if the dispatched batch included it."""
        self.last_interviewer = None
        if batch.parts and batch.parts[-1][0]:
            turn = batch.parts[-1][0][-1]
            if turn.get("role") == "interviewer" and turn.get("speaker_id") is not None:
                self.last_interviewer = (turn["speaker_id"], time.monotonic())
        for draft in batch.previews:
            if batch.automatic:
                if len(self.early) >= 256:
                    self.early.pop(next(iter(self.early)))
                self.early[draft.item_id] = draft.question
            self.submitted.append(draft.item_id)
            self.previews.pop(draft.item_id, None)
        current = batch.uses_partial and (not batch.previews or self.partial_id in self.submitted)
        self.clear(use_partial=current)
        return current

    def accept(self, item, *, merge=False, realtime=False):
        """Keep the raw transcript. Only the extracted prompt is eligible for auto-answer."""
        text = item["text"]
        item_id = item.pop("item_id", None)
        draft = self.previews.pop(item_id, None)
        if not draft or _normalized(text) != _normalized(draft.question):
            self.awaiting_words = False
        if self.microphone and not self.speaker_tracking:
            role, question = classify_utterance(text)
            item["role"] = role
            if question and question != text:
                item["question"] = question
        if item_id == self.partial_id or (not realtime and (not self.partial_id or not item_id)):
            self.partial = ""
            self.partial_id = None
        if item_id in self.submitted:
            # Keep the corrected transcript. If ASR appended a distinct new
            # question to an answered preview, only submit that extra question.
            if item_id is None:
                self.submitted.remove(None)
            sent = self.early.pop(item_id, None)
            if sent and not self._blocked([item]):
                end = text.find(sent.rstrip("？?。"))
                if end >= 0:
                    tail = text[end + len(sent.rstrip("？?。")):].lstrip("？?。 ")
                    extra = complete_preview(tail)
                    if extra and _normalized(extra) != _normalized(sent) and re.match(r"^(?:那|这[个种台]|还有|另外|再|接下来|第|你|请|为什么|如何|怎么|what|how|why)", extra, re.I):
                        self._prompts.append(([item], extra))
                        return True
            return False
        previous_ended = False
        if self.speaker_tracking and self.fragments:
            prior = self.fragments[-1]
            if ((prior.get("speaker_id") and item.get("speaker_id")
                 and prior["speaker_id"] != item["speaker_id"])
                    or self._blocked([prior]) != self._blocked([item])):
                previous_ended = self.end(merge=merge)
        self.fragments.append(item)
        self.fragments = self.fragments[-8:]
        if item.get("continuation"):
            return previous_ended or not self._blocked(self.fragments)
        return self.end(merge=merge, realtime=realtime) or previous_ended

    def end(self, *, merge=False, realtime=False):
        if not self.fragments:
            return False
        text = self._combined()
        role, question = self._classify(text)
        if realtime and not self._blocked(self.fragments):
            role, question = classify_utterance(text)
            closed = complete_preview(text, final=True)
            if unfinished_question(question) or unfinished_question(text):
                question = closed
            else:
                question = closed or question
        items, self.fragments = self.fragments, []
        # A manual correction can make the most recent rejected question
        # available to F2. Editing older history never replays an answer.
        self._suppressed = items if self._blocked(items) else []
        if (self.speaker_tracking or realtime) and not self._blocked(items):
            if scenario_lead_in(text) or (realtime and role != "candidate" and split_prefix(text)):
                self.setup = (time.monotonic(), items, text)
                self._fallback = items
                return False
            if self.setup:
                at, prior, setup = self.setup
                same_turn = (time.monotonic() - at < 15 and not self._blocked(prior)
                             and prior[-1].get("speaker_id") == items[0].get("speaker_id"))
                if not same_turn or role == "candidate":
                    self.setup = None
                elif question:
                    self.setup = None
                    items = prior + items
                    question = (setup + " " + question)[-8000:]
                elif realtime and split_prefix(setup) and not is_acknowledgement(text):
                    # A noun phrase such as “自动化测试项目” completes a
                    # request but cannot be classified as a question by itself.
                    combined = setup.rstrip("，,。！？!?；;：:.、… ") + " " + text
                    question = complete_preview(combined[-8000:], final=True)
                    if question:
                        self.setup = None
                        items = prior + items
            if (realtime and not question and self.last_interviewer and not self.setup
                    and items[-1].get("role") == "interviewer"
                    and items[-1].get("speaker_id") == self.last_interviewer[0]
                    and time.monotonic() - self.last_interviewer[1] < 90
                    and re.fullmatch(r"(?:请|那)?再?(?:展开说说|详细一点|具体一点|展开讲讲)[吧呢。？?！!]*", text)):
                question = text
        elif self._blocked(items):
            self.setup = None
        if (self.speaker_tracking or realtime) and role != "candidate" and (count := announced_questions(text)):
            self._expected = self._prompt_count() + count
        if question:
            if not (self.speaker_tracking or merge):
                self._prompts.clear()
            self._prompts.append((items, question))
            self._fallback = []
            return True
        # An answer or acknowledgement must not replace a pending question.
        # F2 can still submit an unrecognised topic like “Redis 缓存穿透”.
        if role == "candidate" or is_list_heading(text):
            self._fallback = []
        elif not is_acknowledgement(text):
            self._fallback = items
        return False

    def manual_question(self, *, merge=False):
        return self.batch(manual=True, merge=merge).text

    def clear(self, *, use_partial=False, discard=False):
        self.generation += 1
        self.fragments.clear()
        self._prompts.clear()
        self._expected = 0
        self._fallback = []
        self._suppressed = []
        self.setup = None
        self.awaiting_words = False
        self.failed_batch = None
        self.recent_candidate = None
        self.last_pause_seq = None
        self.cutting = False
        if discard:
            self.submitted.extend(self.previews)
            self.previews.clear()
            use_partial = True
        if use_partial and self.partial:
            self.previews.pop(self.partial_id, None)
            if self.partial_id not in self.submitted:
                self.submitted.append(self.partial_id)
            self.partial = ""
            self.partial_id = None
