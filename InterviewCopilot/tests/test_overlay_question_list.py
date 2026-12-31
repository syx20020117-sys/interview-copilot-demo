import unittest

try:
    import tkinter as tk
except ImportError:
    raise unittest.SkipTest("Tk is not installed")

from interview_copilot.overlay_pixels import Pixels
from interview_copilot.overlay_question_list import QuestionList, _preview


class QuestionPreviewTests(unittest.TestCase):
    def test_trim_line_breaks_and_reserve_space_for_ellipsis(self):
        self.assertEqual(_preview(" 上一题\n下一题 ", len, 7, 2), "上一题 下一题")
        self.assertEqual(_preview("12345678", len, 4, 2), "1234\n5678")
        self.assertEqual(_preview("123456789", len, 4, 2), "1234\n567…")
        self.assertEqual(_preview("123456789", len, 4, 1), "123…")


class QuestionListTests(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(root.destroy)
        root.overrideredirect(True)
        root.attributes("-alpha", 0)
        root.geometry("180x200+50000+50000")
        root.px = Pixels()
        self.events = []
        self.listing = QuestionList(root, self.events.append)
        self.listing.pack(fill="both", expand=True)
        self.canvas = self.listing.canvas
        self.rows = [{"id": str(i), "question": f"项目 {i} 是如何测试的？"} for i in range(30)]
        root.update()

    def show(self, selected=None, unread=()):
        self.listing.update_rows(self.rows, selected, unread)
        self.listing.update_idletasks()

    def test_streaming_keeps_canvas_items_and_reading_keeps_position(self):
        self.show()
        self.assertEqual(self.canvas.yview()[1], 1)
        before = self.canvas.find_all()
        self.rows[-1]["text"] = "正在生成"
        self.show()
        self.assertEqual(self.canvas.find_all(), before)
        self.show("4")
        top = self.canvas.canvasy(0)
        self.rows.append({"id": "30", "question": "追问"})
        self.show("4", {"30"})
        self.assertEqual(self.canvas.canvasy(0), top)
        self.assertEqual(self.events, [])
        self.show("30")
        self.assertEqual(self.canvas.yview()[1], 1)

    def test_selection_scrolling_font_and_reset(self):
        self.show("0")
        self.canvas.event_generate("<Button-1>", x=15, y=self.listing.step + 1)
        self.assertEqual(self.events, ["1"])
        self.canvas.event_generate("<MouseWheel>", delta=-120)
        self.listing.update_idletasks()
        self.assertGreater(self.canvas.canvasy(0), 0)
        self.listing.set_font(9)
        self.assertEqual(self.listing.font.cget("size"), 8)
        self.listing.set_font(18)
        self.assertEqual(self.listing.font.cget("size"), 16)
        self.rows.clear()
        self.show()
        self.assertTrue(self.canvas.find_withtag("empty"))
        self.assertFalse(self.listing.bar.winfo_manager())
