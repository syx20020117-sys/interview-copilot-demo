"""Question history in the floating window, independent of live generation."""
from __future__ import annotations

import httpx

if __package__:
    from .overlay_transcripts import LegacyTranscript
else:
    from overlay_transcripts import LegacyTranscript


class ReplayFeed:
    """Keep immutable history snapshots alongside the coalesced live messages."""

    def __init__(self, data_dir):
        self.legacy = LegacyTranscript(data_dir)
        self.key = self.rows = None

    def supplement(self, value, client, api):
        if "history_revision" not in value:
            self.legacy.supplement(value, include_history=True)
            return
        key = value["session_id"], value["history_revision"]
        if self.key != key:
            try:
                response = client.get(api + "/api/overlay/history")
                response.raise_for_status()
                result = response.json()
                if (result["session_id"], result["history_revision"]) != key:
                    # A newer event is already waiting on the long poll. Never
                    # pair an old stream fragment with a different session.
                    return
                self.key, self.rows = key, result["history"]
            except (httpx.HTTPError, ValueError, KeyError):
                # A history read failure must not stop the current answer.
                return
        value["history"] = self.rows


class QuestionReplay:
    """A local selection never redirects the main window's answer stream."""

    def __init__(self):
        self.session = self.selection = self.snapshot = None
        self.rows = {}
        self.live = self.current = None
        self.locked = self.mine = False
        self.unread = set()
        self.positions = {}
        self.legacy = False

    @property
    def latest(self):
        return next(reversed(self.rows), None)

    @property
    def answer(self):
        if self.current in self.rows:
            return self.rows[self.current]
        return self.live

    def select(self, answer_id):
        if answer_id not in self.rows:
            return
        self.current = answer_id
        self.locked = answer_id != self.latest
        self.unread.discard(answer_id)
        if not self.locked:
            self.unread.clear()
            self.mine = False

    def update(self, value):
        session = value.get("session_id")
        changed = session != self.session
        if changed:
            self.__init__()
            self.session = session
        self.legacy = "history_revision" not in value
        old_live = self.live
        self.live = value.get("answer")
        live_id = self.live.get("id") if self.live else None
        selection = value.get("selection_revision")
        explicit = self.selection != selection or changed
        self.selection = selection
        rows = value.get("history")
        new_rows = rows is not None and rows is not self.snapshot
        if new_rows:
            self.snapshot = rows
            incoming = {r["id"]: r for r in rows}
            if self.locked:
                self.unread.update(incoming.keys() - self.rows.keys())
            self.rows = incoming
        if live_id in self.rows:
            # The current stream contains text not yet saved to history.
            self.rows[live_id] = {**self.rows[live_id], **self.live}
        elif live_id and value.get("latest_id") == live_id:
            self.rows[live_id] = self.live
            new_rows = True
            if self.locked:
                self.unread.add(live_id)
        active = value.get("active_stream")
        if active and active["id"] in self.rows:
            self.rows[active["id"]] = {**self.rows[active["id"]], **active}
        if explicit or self.current not in self.rows:
            self.locked = self.mine = False
            self.current = live_id
            self.unread.clear()
            if live_id in self.rows:
                self.select(live_id)
        elif not self.locked:
            # The web app may still be pointing at an older answer after
            # "back to latest". Ordinary polls must not re-select it.
            if old_live and live_id != old_live.get("id"):
                self.current = live_id
                self.mine = False
            elif new_rows:
                self.current = self.latest
        return new_rows or explicit
