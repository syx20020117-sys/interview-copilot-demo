import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from interview_copilot.app import OVERLAY_TRANSCRIPT_CHARS, create_app


BASE = "http://127.0.0.1:8765"


class OverlayControlsTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("interview_copilot.app.AnswerHotkey"))
        app = create_app(Path(directory), "overlay-controls")
        self.client = self.enterContext(TestClient(app, base_url=BASE, headers={"Origin": BASE}))
        self.client.get("/launch?token=overlay-controls")
        self.c = app.state.controller
        self.c.audio = Mock()
        self.c.audio.status.return_value = {"listening": False}
        self.c.start_hotkey = Mock()
        self.c.start_hotkey.start.return_value = False

    def state(self):
        return self.client.get("/api/overlay/state").json()

    def connect(self):
        ws = self.enterContext(self.client.websocket_connect("ws://127.0.0.1:8765/ws", headers={"Origin": BASE}))
        self.assertEqual(ws.receive_json()["type"], "snapshot")
        return ws

    def test_recent_turns_exclude_metadata_and_preserve_order(self):
        self.c.live.partial = "再介绍一下"
        self.c.session["transcripts"] = [
            {"id": str(i), "text": str(i), "original_text": "不要转发", "speaker_id": 42}
            for i in range(42)
        ]
        self.c.session["transcripts"][-1]["role"] = "candidate"
        state = self.state()
        self.assertEqual(state["partial"], "再介绍一下")
        self.assertEqual(state["user_text"], "41")
        rows = state["transcript_rows"]
        self.assertEqual(len(rows), 40)
        self.assertEqual(rows[0], {"id": "2", "role": "unknown", "text": "2"})
        self.assertEqual(rows[-1], {"id": "41", "role": "candidate", "text": "41"})

    def test_transcript_budget_keeps_latest_end(self):
        self.c.session["transcripts"] = [
            {"id": "1", "text": "前" * OVERLAY_TRANSCRIPT_CHARS},
            {"id": "2", "text": "最新"},
        ]
        self.assertEqual([t["text"] for t in self.state()["transcript_rows"]], ["最新"])
        self.c.session["transcripts"][-1]["text"] = "超" * OVERLAY_TRANSCRIPT_CHARS + "结尾"
        row, = self.state()["transcript_rows"]
        self.assertEqual(len(row["text"]), OVERLAY_TRANSCRIPT_CHARS)
        self.assertTrue(row["text"].endswith("结尾"))

    def test_settings_wake_overlay_and_notify_live_page(self):
        ws = self.connect()
        before = self.state()
        for enabled in (True, False):
            self.client.post("/api/settings", json={"auto_answer": enabled}).raise_for_status()
            self.assertEqual(ws.receive_json(), {"type": "auto_answer", "enabled": enabled})
            current = self.state()
            self.assertGreater(current["revision"], before["revision"])
            self.assertIs(current["auto_answer"], enabled)
            before = current
        self.client.post("/api/settings", json={"answer_style": "star"}).raise_for_status()
        current = self.state()
        self.assertGreater(current["revision"], before["revision"])
        self.assertEqual(current["answer_style"], "star")

    def test_listen_requires_live_selection_even_with_request_body(self):
        response = self.client.post("/api/overlay/listen", json={"device_id": 1, "microphone": True})
        self.assertEqual(response.status_code, 409)
        self.assertIn("实时面试", response.json()["detail"])
        ws = self.connect()
        ws.send_text('start-shortcut:{"microphone":true}')
        self.assertEqual(ws.receive_json()["type"], "start_shortcut")
        self.assertEqual(self.client.post("/api/overlay/listen").status_code, 409)
        self.c.audio.start.assert_not_called()

    def test_listen_reuses_live_selection_even_without_global_hotkey(self):
        ws = self.connect()
        ws.send_text('start-shortcut:{"device_id":7,"microphone":true}')
        self.assertFalse(ws.receive_json()["global_alt_q"])
        self.c.audio.status.return_value = {"listening": True}
        self.assertEqual(self.client.post("/api/overlay/listen").json(), {"listening": True})
        self.assertTrue(self.state()["listening"])
        self.c.audio.start.assert_called_once_with(7, microphone=True)
        self.client.post("/api/audio/stop").raise_for_status()
        ws.send_text('start-shortcut:{"device_id":null,"microphone":false}')
        self.assertEqual(ws.receive_json()["type"], "start_shortcut")
        self.client.post("/api/overlay/listen").raise_for_status()
        self.c.audio.start.assert_called_with(None)
