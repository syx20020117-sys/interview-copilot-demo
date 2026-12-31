"""Limit the native window's transcript to recent, displayable turns."""
from __future__ import annotations

import json
from pathlib import Path

if __package__:
    from .overlay_history import history_rows
else:
    from overlay_history import history_rows

OVERLAY_TRANSCRIPT_ROWS = 40
OVERLAY_TRANSCRIPT_CHARS = 12000


def recent_transcript_rows(transcripts):
    # Prefer whole turns. Keep the tail if the newest turn alone exceeds the limit.
    rows = []
    remaining = OVERLAY_TRANSCRIPT_CHARS
    for turn in reversed(transcripts[-OVERLAY_TRANSCRIPT_ROWS:]):
        if not isinstance(turn, dict) or not isinstance(turn.get("text"), str) or not turn["text"]:
            continue
        text = turn["text"]
        if rows and len(text) > remaining:
            break
        rows.append({"id": turn.get("id"), "role": turn.get("role") or "unknown",
                     "text": text[-remaining:]})
        remaining -= len(text)
        if remaining <= 0:
            break
    rows.reverse()
    return rows


class LegacyTranscript:
    """Older servers save each completed turn before waking the overlay feed."""

    def __init__(self, data_dir: Path):
        self.path = data_dir / "current-session.json"
        self.stamp = None
        self.rows = []
        self.history = []
        self.session_id = None

    def supplement(self, value, *, include_history=False):
        # An explicit empty list means a new/cleared session. Never override it.
        if "transcript_rows" in value and not include_history:
            return
        try:
            stat = self.path.stat()
            stamp = stat.st_mtime_ns, stat.st_size
            if stamp != self.stamp:
                session = json.loads(self.path.read_bytes())
                turns = session.get("transcripts") if isinstance(session, dict) else None
                if isinstance(turns, list):
                    self.rows = recent_transcript_rows(turns)
                    if include_history and session.get("id") and isinstance(session.get("answers"), list):
                        self.history = history_rows(session)
                        self.session_id = session["id"]
                    self.stamp = stamp
        except FileNotFoundError:
            self.stamp = None
            self.rows = []
            self.session_id, self.history = None, []
        except (OSError, ValueError):
            # Retry on the next update without interrupting the answer stream.
            pass
        value.setdefault("transcript_rows", self.rows)
        if include_history and self.session_id:
            value.update(session_id=self.session_id, history=self.history,
                         latest_id=self.history[-1]["id"] if self.history else None)
