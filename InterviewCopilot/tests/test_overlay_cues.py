"""Exercise cue selection, rendering and replay without opening the desktop."""
import unittest
from unittest.mock import Mock

from interview_copilot.overlay_cues import METRIC, cue_text
from interview_copilot.overlay_replay import QuestionReplay
from interview_copilot.overlay_window import AnswerWindow


class CueTextTests(unittest.TestCase):
    def test_priority_for_authored_cue_and_nonblank_fallback(self):
        cue = "工况一致\n扭矩 10.0 → 9.5 N·m\n衰减 5%\n复测"
        self.assertEqual(cue_text("完整回答", cue), cue)
        self.assertEqual(cue_text("额，先看工况。", "  "), "先看工况。")

    def test_first_sentence_keeps_figures_and_limits_in_spoken_order(self):
        answer = "先固定工况。再做记录。对齐时间。举例从 10.0 降到 9.5 N·m，衰减 5%。但还要看输出下限。"
        self.assertEqual(cue_text(answer), "先固定工况。\n举例从 10.0 降到 9.5 N·m，衰减 5%。\n但还要看输出下限。")

    def test_multi_question_and_english_sentences_preserve_decimals(self):
        text = "固定姿态。用测力计。记录峰值。重复测量。\n\nAlign clocks. Wait 4.5 ms. Then compare."
        self.assertEqual(cue_text(text), "固定姿态。\n用测力计。\n记录峰值。\nAlign clocks.\nWait 4.5 ms.\nThen compare.")

    def test_number_highlights_include_units_and_signs(self):
        self.assertEqual(METRIC.findall("−40°C，≥ 9.6 N·m，衰减 5%，120～240小时，10 samples"),
                         ["−40°C", "≥ 9.6 N·m", "5%", "120～240小时", "10"])


class CueDisplayTests(unittest.TestCase):
    def setUp(self):
        self.w = w = AnswerWindow.__new__(AnswerWindow)
        w.cue_mode = w.focused = True
        w.answer_id = w.last_text = None
        w.status, w.text, w.root = Mock(), Mock(), Mock()
        w.text.yview.return_value = (0, 1)
        w.notify, w.set_question = Mock(), Mock()
        self.row = dict(id="1", question="怎么检测？", text="第一句。\n\n第二题。", status="done",
                        cue="复测 5 次", user_text="我的实际回答")

    def test_copy_uses_unabridged_answer_without_display_normalization(self):
        w = self.w
        w.paint_answer(self.row)
        self.assertEqual(w.last_text, self.row["cue"])
        w.text.tag_add.assert_any_call("metric", "1.0+3c", "1.0+6c")
        w.copy_answer()
        w.root.clipboard_append.assert_called_once_with(self.row["text"])
        w.paint_answer(None)
        w.copy_answer()
        w.root.clipboard_append.assert_called_once()

    def test_new_stream_and_personal_replay_never_inherit_previous_cues(self):
        w = self.w
        w.paint_answer(self.row)
        w.paint_answer(self.row, mine=True, switched=True)
        self.assertEqual(w.last_text, "我的实际回答")
        w.paint_answer(dict(id="2", text="", status="streaming"))
        self.assertEqual(w.last_text, "正在组织回答…")
        w.paint_answer(dict(id="2", text="额，首句。第二句。", status="streaming"))
        self.assertEqual(w.last_text, "首句。\n第二句。")

    def test_locked_history_preserves_full_and_cue_scroll_positions_separately(self):
        w = self.w
        w.replay = replay = QuestionReplay()
        replay.update(dict(session_id="test", history=[self.row, dict(self.row, id="2")]))
        replay.select("1")
        w.answer_id = "1"
        w.showing_mine = False
        w.tab = "分屏"
        w.question_list, w.mine_tab, w.return_action = Mock(), Mock(), Mock()
        w.status_label, w.px = Mock(), int
        w.layout_user_speech, w.display_answer, w.update_star = Mock(), Mock(), Mock()
        w.text.yview.return_value = (.5, .8)
        w.render_replay()
        self.assertTrue(replay.locked)
        self.assertEqual(w.last_text, self.row["cue"])
        self.assertEqual(replay.positions["1", False, False], .5)
        w.text.yview.return_value = (0, 1)
        w.cue_mode = False
        w.render_replay()
        self.assertEqual(replay.positions["1", False, True], 0)
        w.text.after_idle.call_args.args[0]()
        w.text.yview_moveto.assert_called_with(.5)
        self.assertEqual(w.full_text, self.row["text"])

