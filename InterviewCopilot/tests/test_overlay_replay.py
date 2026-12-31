import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from interview_copilot.overlay_replay import QuestionReplay, ReplayFeed


def row(i):
    return dict(id=str(i), question="同题", text=f"第{i}份回答", status="done")


def message(rows, **changes):
    state = dict(session_id="A", selection_revision=1, history_revision=len(rows),
                 history=rows, answer=rows[-1] if rows else None, latest_id=rows[-1]["id"] if rows else None)
    return {**state, **changes}


class ReplayTests(unittest.TestCase):
    def test_history_uses_ids_and_holds_selection_across_coalesced_stream_updates(self):
        replay = QuestionReplay()
        replay.update(message([row(1), row(2)]))
        replay.select("1")
        rows = [row(i) for i in range(1, 5)]
        replay.update(message(rows))
        self.assertEqual(replay.unread, {"3", "4"})
        replay.update(message(rows, answer={**row(4), "text": "新片段", "status": "streaming"}))
        self.assertEqual(replay.answer["text"], "第1份回答")
        replay.select("3")
        self.assertEqual(replay.unread, {"4"})
        replay.select(replay.latest)
        self.assertEqual(replay.answer["text"], "新片段")
        self.assertFalse(replay.unread)
        self.assertFalse(replay.locked)

    def test_explicit_web_selection_and_local_follow_are_independent(self):
        replay = QuestionReplay()
        rows = [row(1), row(2)]
        replay.update(message(rows))
        state = message(rows, selection_revision=2, answer=row(1))
        replay.update(state)
        self.assertEqual(replay.current, "1")
        replay.select(replay.latest)
        replay.update({**state, "active_stream": {**row(2), "text": "还在生成"}})
        self.assertEqual(replay.answer["text"], "还在生成")
        replay.update({**state, "selection_revision": 3})
        self.assertEqual(replay.current, "1")

    def test_session_change_resets_positions_unread_and_personal_text(self):
        replay = QuestionReplay()
        replay.update(message([row(1), row(2)]))
        replay.select("1")
        replay.mine = True
        replay.positions["1", True] = .67
        replay.update(message([row(1), row(2), row(3)]))
        replay.update(message([], session_id="B"))
        self.assertIsNone(replay.answer)
        self.assertFalse(replay.mine or replay.locked or replay.unread or replay.positions)

    def test_feed_does_not_request_history_on_each_token_or_mix_sessions(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        feed, client = ReplayFeed(Path(temp)), Mock()
        client.get.return_value.json.return_value = dict(session_id="A", history_revision=1, history=[row(1)])
        for _ in range(5):
            event = dict(session_id="A", history_revision=1)
            feed.supplement(event, client, "http://localhost")
            self.assertEqual(event["history"], [row(1)])
        client.get.assert_called_once()
        reset = dict(session_id="B", history_revision=1)
        feed.supplement(reset, client, "http://localhost")
        self.assertNotIn("history", reset)

    def test_old_server_supports_local_replay_without_reading_other_profiles(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        session = dict(id="A", answers=[row(1), row(2)], transcripts=[], extra="UNRELATED")
        (directory / "current-session.json").write_text(json.dumps(session), encoding="utf-8")
        event = dict(answer=row(2), transcript_rows=[])
        ReplayFeed(directory).supplement(event, None, None)
        self.assertNotIn("UNRELATED", json.dumps(event))
        replay = QuestionReplay()
        replay.update(event)
        replay.select("1")
        self.assertEqual(replay.answer["text"], "第1份回答")
        self.assertTrue(replay.legacy)
