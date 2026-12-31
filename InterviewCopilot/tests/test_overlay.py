import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient
from interview_copilot.app import create_app
from interview_copilot.overlay_pixels import Pixels
from interview_copilot.overlay_transcripts import LegacyTranscript
from interview_copilot.overlay_window import AnswerWindow

BASE = "http://127.0.0.1:8765"


class OverlayCollapseTests(unittest.TestCase):
    def setUp(self):
        self.window = w = AnswerWindow.__new__(AnswerWindow)
        w.root = Mock()
        w.root.winfo_screenwidth.return_value = 1920
        w.root.winfo_screenheight.return_value = 1080
        w.px = Pixels(1.25)
        w.expanded_size = None
        w.update_collapse_controls = Mock()
        w.draw_fold = Mock()
        w.notice, w.mode_menu, w.collapse_button = Mock(), Mock(), Mock()
        w.notice.winfo_manager.return_value = ""
        self.clock = self.enterContext(patch("interview_copilot.overlay_window.perf_counter", return_value=0.0))

    def advance(self, seconds):
        self.clock.return_value += seconds
        self.window.root.after.call_args.args[1]()

    def place(self, x, y, width, height):
        root = self.window.root
        root.winfo_x.return_value = x
        root.winfo_y.return_value = y
        root.winfo_width.return_value = width
        root.winfo_height.return_value = height

    def test_fold_tracks_toolbar_centre_and_restores_after_drag(self):
        w = self.window
        self.place(100, 50, 825, 638)
        w.toggle_collapse()
        self.advance(.1)
        self.assertTrue(0 < w.fold_phase < 1)
        w.root.geometry.assert_not_called()
        self.advance(.2)
        self.assertTrue(w.collapsed)
        w.root.geometry.assert_called_with("628x55+198+50")
        self.place(238, 70, 628, 55)
        w.expand()
        self.advance(.3)
        self.assertFalse(w.collapsed)
        self.assertEqual(w.fold_phase, 0)
        self.assertIsNone(w.fold_job)
        w.root.geometry.assert_called_with("825x638+140+70")
        w.root.minsize.assert_called_with(475, 350)

    def test_narrow_window_keeps_width_and_short_toolbar(self):
        w = self.window
        self.place(50, 40, 475, 350)
        w.toggle_collapse()
        self.advance(.3)
        w.root.geometry.assert_called_with("475x50+50+40")
        self.place(50, 40, 475, 50)
        w.toggle_collapse()
        w.root.geometry.assert_called_with("475x350+50+40")

    def test_reversing_uses_the_visible_frame_and_cancels_the_old_timer(self):
        w = self.window
        self.place(50, 40, 825, 638)
        w.toggle_collapse()
        self.advance(.12)
        phase, job = w.fold_phase, w.fold_job
        w.toggle_collapse()
        w.root.after_cancel.assert_called_once_with(job)
        self.assertAlmostEqual(w.fold_phase, phase)
        self.advance(.05)
        self.assertLess(w.fold_phase, phase)
        self.advance(.2)
        self.assertEqual(w.fold_phase, 0)
        self.assertIsNone(w.fold_target)
        self.assertIsNone(w.fold_job)
        w.root.geometry.assert_not_called()

    def test_rapid_click_pairs_do_not_resize_or_flash_the_folded_window(self):
        w = self.window
        self.place(198, 50, 628, 55)
        w.expanded_size = 825, 638
        for i in range(8):
            self.clock.return_value = i*.11
            w.request_fold()
        self.assertIsNone(w.fold_request)
        self.assertIsNone(w.fold_job)
        self.assertTrue(w.collapsed)
        self.assertEqual(w.root.after_cancel.call_count, 4)
        w.root.geometry.assert_not_called()
        w.draw_fold.assert_not_called()

    def test_odd_click_burst_runs_one_transition_after_the_last_click(self):
        w = self.window
        self.place(100, 50, 825, 638)
        for i in range(5):
            self.clock.return_value = i*.06
            w.request_fold()
        self.assertIsNotNone(w.fold_request)
        self.advance(.27)
        self.assertIsNone(w.fold_request)
        self.assertTrue(w.fold_target)
        self.advance(.3)
        self.assertTrue(w.collapsed)
        w.root.geometry.assert_called_once_with("628x55+198+50")

    def test_explicit_open_cancels_a_queued_collapse(self):
        w = self.window
        w.request_fold()
        pending = w.fold_request
        w.expand()
        w.root.after_cancel.assert_called_once_with(pending)
        self.assertIsNone(w.fold_request)
        self.assertIsNone(w.fold_target)
        w.root.geometry.assert_not_called()

    def test_drag_finishes_animation_before_recording_origin(self):
        w = self.window
        self.place(50, 40, 475, 350)
        w.toggle_collapse()
        self.advance(.08)
        job = w.fold_job
        w.drag_start(Mock(x_root=100, y_root=100))
        w.root.after_cancel.assert_called_once_with(job)
        self.assertTrue(w.collapsed)
        self.assertIsNone(w.fold_job)
        w.root.geometry.assert_called_once_with("475x50+50+40")

    def test_folded_save_and_reopen_use_full_size_inside_screen(self):
        w = self.window
        w.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "overlay-window.json"
        w.win, w.hwnd = Mock(), 1
        w.win.IsIconic.return_value = False
        w.opacity, w.pinned, w.capture_excluded = Mock(), Mock(), Mock()
        w.opacity.get.return_value = 90
        w.pinned.get.return_value = w.capture_excluded.get.return_value = True
        w.size, w.reading_tab = 12, "分屏"
        w.expanded_size = 800, 600
        self.place(1292, 1000, 628, 55)
        w.save()
        saved = json.loads(w.path.read_text(encoding="utf-8"))
        self.assertEqual([saved[k] for k in ("x", "y", "width", "height")], [896, 384, 640, 480])
        self.assertTrue(saved["split_view"])
        w.show()
        w.root.geometry.assert_called_with("800x600+1120+480")


class OverlayTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = self.directory / "current-session.json"
        self.reader = LegacyTranscript(self.directory)

    def save(self, turns):
        payload = {"transcripts": turns, "listening": False, "answers": [{"text": "private"}]}
        self.session.write_text(json.dumps(payload), encoding="utf-8")

    def test_old_server_loads_existing_rows_on_open_and_follows_updates(self):
        self.save([{"id": str(i), "text": str(i), "original_text": "private"} for i in range(46)])
        state = {"listening": True, "revision": 1, "answer": None}
        self.reader.supplement(state)
        rows = state["transcript_rows"]
        self.assertTrue(state["listening"])
        self.assertEqual(len(rows), 40)
        self.assertEqual(rows[0], {"id": "6", "text": "6", "role": "unknown"})
        self.assertNotIn("private", json.dumps(state))
        with patch.object(Path, "read_bytes", side_effect=AssertionError("unchanged session")):
            next_state = {"revision": 2}
            self.reader.supplement(next_state)
            self.assertIs(next_state["transcript_rows"], rows)

        corrected = {"id": "45", "text": "请介绍一下项目。", "role": "interviewer"}
        self.save([corrected])
        value = {}
        self.reader.supplement(value)
        self.assertEqual(value["transcript_rows"], [corrected])
        self.save([])
        new_session = {}
        self.reader.supplement(new_session)
        self.assertEqual(new_session["transcript_rows"], [])

    def test_modern_feed_including_empty_session_always_wins(self):
        self.save([{"text": "stale"}])
        with patch.object(Path, "stat", side_effect=AssertionError("unexpected disk access")):
            for partial in ("正在识别", ""):
                value = {"transcript_rows": [], "partial": partial}
                self.reader.supplement(value)
                self.assertEqual(value, {"transcript_rows": [], "partial": partial})

    def test_temporary_read_failure_does_not_drop_answer_or_stop_receiving(self):
        self.session.write_text("{", encoding="utf-8")
        recovered = [{"id": "a", "role": "candidate", "text": "我负责测试。"}]
        window = AnswerWindow.__new__(AnswerWindow)
        window.data_dir, window.api, window.config = self.directory, BASE, {"token": "local"}
        window.stop = Mock()
        window.stop.is_set.side_effect = [False, False, True]
        window.deliver = Mock(side_effect=lambda value: self.save(recovered) if value["revision"] == 1 else None)
        with patch("interview_copilot.overlay_window.httpx.Client") as client:
            response = client.return_value.__enter__.return_value.get.return_value
            response.json.side_effect = [{"revision": 1, "answer": {"text": "保留回答"}},
                                         {"revision": 2, "answer": None}]
            window.receive()
        self.assertEqual(window.deliver.call_args_list, [
            call({"revision": 1, "answer": {"text": "保留回答"}, "transcript_rows": []}),
            call({"revision": 2, "answer": None, "transcript_rows": recovered}),
        ])


class OverlayModeTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.window = w = AnswerWindow.__new__(AnswerWindow)
        w.data_dir = Path(temp)
        w.legacy_settings_stamp = w.answer_style = None
        w.automatic = w.listening = w.streaming = w.disconnected = False
        w.pending = set()
        w.results = queue.SimpleQueue()
        w.last_transcript = ([], "", False)
        w.render_transcript = Mock()
        w.draw_empty = Mock()
        w.show_audio_state = Mock()
        w.display_answer = Mock()
        w.mode_menu = Mock()
        w.notify = Mock()

    def test_confirmed_mode_survives_old_servers_missing_fields(self):
        w = self.window
        for mode in (True, False):
            w.pending.add("mode")
            w.results.put(("mode", {"auto_answer": mode}, {"auto_answer": mode, "answer_style": "star"}, ""))
            w.handle_results()
            self.assertIs(w.automatic, mode)
            w.refresh_feed({"listening": True, "answer": None})
            w.refresh_feed({"listening": False, "answer": None})
            self.assertIs(w.automatic, mode)
            w.show_audio_state.assert_called_with("star")

    def test_older_service_initializes_from_saved_settings_only(self):
        w = self.window
        path = w.data_dir / "state.json"
        value = {"settings": {"auto_answer": True, "answer_style": "technical", "other": 1},
                 "profiles": [{"auto_answer": False}]}
        path.write_text(json.dumps(value, indent=2), encoding="utf-8")
        w.refresh_feed({})
        self.assertTrue(w.automatic)
        self.assertEqual(w.answer_style, "technical")
        self.assertEqual(w.legacy_answer_settings(), {})
        path.write_text("{", encoding="utf-8")
        w.refresh_feed({})
        self.assertTrue(w.automatic)
        w.refresh_feed({"auto_answer": False, "answer_style": "star"})
        self.assertFalse(w.automatic)
        w.show_audio_state.assert_called_with("star")

    def test_save_failure_keeps_confirmed_selection(self):
        w = self.window
        w.request = Mock()
        w.set_auto(True)
        w.request.assert_called_once_with("mode", "/api/settings", {"auto_answer": True})
        w.pending.add("mode")
        w.results.put(("mode", {"auto_answer": True}, None, "未能保存"))
        w.handle_results()
        self.assertFalse(w.automatic)
        self.assertNotIn("mode", w.pending)
        w.notify.assert_called_once_with("未能保存", 6000)


class OverlayQuestionTests(unittest.TestCase):
    def setUp(self):
        # Simulate the Tk widgets without creating a visible window or feed.
        self.window = window = AnswerWindow.__new__(AnswerWindow)
        window.inbox = queue.Queue()
        window.results = queue.SimpleQueue()
        window.refresh_feed = Mock()
        window.reading_tab = "回答"
        window.stop = Mock()
        window.status = Mock()
        window.answer_id = window.last_question = None
        window.show_revision = 0
        window.set_text = Mock()
        window.question = Mock()
        window.question_bar = Mock()

    def test_submission_keeps_newer_draft_and_preserves_input_on_failure(self):
        window = self.window
        window.pending = set()
        window.streaming = False
        window.request = Mock()
        window.switch = Mock()
        window.notify = Mock()
        window.draft = Mock()
        window.draft.get.return_value = "  自我介绍  "
        window.send_question()
        data = {"question": "自我介绍"}
        window.request.assert_called_once_with("question", "/api/answer", data)
        window.results.put(("question", data, None, "请先配置服务"))
        window.handle_results()
        window.notify.assert_called_once()
        window.draft.set.assert_not_called()
        window.draft.get.return_value = "介绍项目"
        window.reading_tab = "分屏"
        window.results.put(("question", data, {"id": "first"}, ""))
        window.handle_results()
        window.draft.set.assert_not_called()
        window.switch.assert_called_once_with("分屏")
        window.results.put(("question", {"question": "介绍项目"}, {"id": "next"}, ""))
        window.handle_results()
        window.draft.set.assert_called_once_with("")

    def test_enter_during_generation_does_not_interrupt_answer(self):
        self.window.streaming = True
        self.window.draft = Mock()
        self.window.notify = Mock()
        self.window.request = Mock()
        self.window.send_question()
        self.window.request.assert_not_called()
        self.window.send_or_stop()
        self.window.request.assert_called_once_with("stop", "/api/answer/stop")

    def test_toolbar_listen_uses_only_the_active_page_selection(self):
        self.window.request = Mock()
        self.window.listening = False
        self.window.toggle_audio()
        self.window.listening = True
        self.window.toggle_audio()
        self.assertEqual(self.window.request.call_args_list,
                         [call("audio", "/api/overlay/listen"), call("audio", "/api/audio/stop")])

    def test_multi_part_prompt_remains_readable_during_stream(self):
        question = "为什么选择这个架构？\n" + "补充背景。" * 140 + "\n遇到故障如何回滚？"
        answer = {"id": "a", "question": question, "text": "首先", "status": "streaming"}
        self.window.inbox.put({"answer": answer})
        self.window.drain()
        widget = self.window.question
        widget.insert.assert_called_once_with("1.0", question)
        self.assertEqual(widget.configure.call_args_list, [call(state="normal"), call(state="disabled")])
        widget.yview_moveto.assert_called_once_with(0)

        widget.reset_mock()
        self.window.inbox.put({"answer": {**answer, "text": "首先考虑可用性。"}})
        self.window.inbox.put({"answer": {**answer, "text": "首先考虑可用性。", "status": "done"}})
        self.window.drain()
        self.assertFalse(widget.mock_calls)
        self.window.set_text.assert_called_with("首先考虑可用性。", False)

        self.window.inbox.put({"answer": {**answer, "id": "b", "question": "那成本呢？"}})
        self.window.drain()
        widget.insert.assert_called_once_with("1.0", "那成本呢？")
        widget.yview_moveto.assert_called_once_with(0)

    def test_scrollbar_is_shown_only_when_prompt_overflows(self):
        bar = self.window.question_bar
        bar.winfo_manager.return_value = ""
        self.window.scroll_question("0.0", "0.5")
        bar.place.assert_called_once()
        bar.winfo_manager.return_value = "place"
        self.window.scroll_question("0.5", "1.0")
        bar.set.assert_called_with("0.5", "1.0")
        bar.place_forget.assert_not_called()
        self.window.scroll_question("0.0", "1.0")
        bar.place_forget.assert_called_once()


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temp.name), "overlay-test")
        self.client = TestClient(self.app, base_url=BASE, headers={"Origin": BASE})
        self.client.__enter__()
        self.client.get("/launch?token=overlay-test")
        self.c = self.app.state.controller
        self.c.session["answers"] = [
            {"id": "old", "question": "旧问题", "text": "旧回答", "status": "done", "internal": "private"},
            {"id": "latest", "question": "最新问题", "text": "实时回答", "status": "streaming"},
        ]

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def test_feed_contains_only_selected_answer_and_no_resume_or_keys(self):
        self.c.store.state["profiles"][0]["resume"] = "PRIVATE_RESUME"
        self.c.store.secrets["deepseek_key"] = "PRIVATE_KEY"
        response = self.client.get("/api/overlay/state")
        self.assertEqual(response.json()["answer"]["id"], "latest")
        self.assertNotIn("PRIVATE", response.text)
        self.assertNotIn("profiles", response.text)
        self.assertNotIn("internal", response.text)

    def test_selection_rejects_missing_answer_and_resets_with_new_session(self):
        self.assertEqual(self.client.post("/api/overlay/select", json={"id": "other-session"}).status_code, 404)
        self.client.post("/api/overlay/select", json={"id": "old"}).raise_for_status()
        self.assertEqual(self.client.get("/api/overlay/state").json()["answer"]["id"], "old")
        self.client.post("/api/session/new").raise_for_status()
        self.assertIsNone(self.client.get("/api/overlay/state").json()["answer"])

    def test_open_selects_answer_and_requests_raise_without_disclosing_token(self):
        with patch.object(self.c.overlay, "open") as opened:
            response = self.client.post("/api/overlay/open", json={"answer_id": "old"})
        self.assertEqual(response.json(), {"opened": True})
        opened.assert_called_once_with(8765, "overlay-test", self.c.store.root)
        value = self.client.get("/api/overlay/state").json()
        self.assertEqual(value["answer"]["id"], "old")
        self.assertEqual(value["show_revision"], 1)

    def test_overlay_requires_cookie_and_same_origin(self):
        self.assertEqual(self.client.post("/api/overlay/open", headers={"Origin": "https://other.example"}).status_code, 403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/overlay/state").status_code, 401)

    def test_new_accuracy_settings_validate_and_persist(self):
        response = self.client.post("/api/settings", json={"asr_quality": "accurate", "asr_provider": "qwen"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["asr_quality"], "accurate")
        self.assertEqual(self.client.post("/api/settings", json={"asr_quality": "unknown"}).status_code, 422)
        self.assertEqual(response.json()["asr_provider"], "qwen")


if __name__ == "__main__":
    unittest.main()
