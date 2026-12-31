"""Keyboard-accessible question history for the floating panel."""
from __future__ import annotations

from datetime import datetime
import tkinter as tk
from tkinter import font as tkfont

if __package__:
    from .overlay_ui import (BG, BLUE, DIVIDER, FG, FONT, GREEN, MUTED, ORANGE,
                             SOFT, TINT, ScrollThumb, update_scrollbar)
else:
    from overlay_ui import (BG, BLUE, DIVIDER, FG, FONT, GREEN, MUTED, ORANGE,
                            SOFT, TINT, ScrollThumb, update_scrollbar)


def _time_label(value):
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _preview(question, measure, width, lines):
    """Fit at most two lines, including mixed Chinese and long unbroken terms."""
    text = " ".join(question.split()) or "未命名问题"
    result = []
    for line in range(lines):
        if measure(text) <= width:
            result.append(text)
            break
        suffix = "…" if line == lines - 1 else ""
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if measure(text[:mid] + suffix) <= width:
                low = mid
            else:
                high = mid - 1
        result.append(text[:low].rstrip() + suffix)
        text = text[low:].lstrip()
    return "\n".join(result)


class QuestionList(tk.Frame):
    """The caller owns selection and unread state, including follow-latest mode."""

    def __init__(self, parent, on_select):
        super().__init__(parent, bg=BG, takefocus=1)
        self.px = self.winfo_toplevel().px
        self.on_select = on_select
        self.rows = []
        self.selected = -1
        self.unread = set()
        self.drawn = {}
        self.meta = tkfont.Font(root=self, family=FONT, size=-self.px(11))
        self.font = tkfont.Font(root=self, family=FONT, size=10)
        self.canvas = c = tk.Canvas(self, width=1, height=1, bg=BG, bd=0,
                                    highlightthickness=0, takefocus=0)
        c.pack(fill="both", expand=True)
        self.bar = ScrollThumb(c, self._scroll)
        c.bind("<Configure>", self._layout)
        c.bind("<Button-1>", self._click)
        for widget in (c, self.bar):
            widget.bind("<MouseWheel>", self._wheel)
            widget.bind("<Button-4>", self._wheel)
            widget.bind("<Button-5>", self._wheel)
        self.bind("<Up>", lambda _: self._choose(self.selected - 1))
        self.bind("<Down>", lambda _: self._choose(self.selected + 1))
        self.bind("<Home>", lambda _: self._choose(0))
        self.bind("<End>", lambda _: self._choose(len(self.rows) - 1))
        self.bind("<FocusIn>", self._paint)
        self.bind("<FocusOut>", self._paint)
        self._layout()

    def set_font(self, size):
        # Match the answer's point-size scaling. Only geometry is in 96-DPI units.
        size = max(8, int(size) - 2)
        if self.font.cget("size") != size:
            self.font.configure(size=size)
            self._layout()

    def update_rows(self, history, selected_id, unread_ids):
        # Never invalidate a question row on a streamed answer token.
        rows = [(item["id"], item.get("question") or "", item.get("at"),
                 bool(item.get("starred")), bool(item.get("parent_id"))) for item in history]
        selected = next((i for i, row in enumerate(rows) if row[0] == selected_id), len(rows) - 1)
        unread = set(unread_ids)
        if (rows, selected, unread) == (self.rows, self.selected, self.unread):
            return
        reveal = selected != self.selected or (selected >= 0 and rows[selected][0] != self.rows[selected][0])
        resized = len(rows) != len(self.rows)
        self.rows, self.selected, self.unread = rows, selected, unread
        if resized:
            self.canvas.configure(cursor="hand2" if rows else "arrow")
            self._region()
        if reveal:
            self._reveal()
        self._paint()

    def _layout(self, event=None):
        px = self.px
        line = self.font.metrics("linespace")
        height = self.canvas.winfo_height()
        self.header = px(5) + self.meta.metrics("linespace")
        self.lines = 2 if self.header + 2 * line + px(4) <= height else 1
        # Fit whole rows where possible, including the oldest visible item
        # when following the newest question at the bottom of the list.
        minimum = self.header + self.lines * line + px(2)
        count = max(1, height // minimum)
        self.step = max(minimum, min(minimum+px(15), height//count))
        self.canvas.delete("all")
        self.drawn.clear()
        self._region()
        self._reveal()
        self._paint()

    def _region(self):
        self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), len(self.rows) * self.step))

    def _reveal(self):
        if self.selected < 0:
            return
        c = self.canvas
        top = c.canvasy(0)
        y = self.selected * self.step
        target = min(y, max(top, y + self.step - c.winfo_height()))
        if target != top:
            c.yview_moveto(target / (len(self.rows) * self.step))

    def _click(self, event):
        self.focus_set()
        return self._choose(int(self.canvas.canvasy(event.y) // self.step))

    def _choose(self, index):
        if 0 <= index < len(self.rows):
            self.selected = index
            self._reveal()
            self._paint()
            self.on_select(self.rows[index][0])
        return "break"

    def _wheel(self, event):
        if event.num in (4, 5):
            distance = -self.step if event.num == 4 else self.step
        elif self.tk.call("tk", "windowingsystem") == "aqua":
            distance = -event.delta * self.px(8)
        else:
            distance = -event.delta * self.step / 120
        if self.rows:
            self.canvas.yview_moveto(self.canvas.yview()[0] + distance / (len(self.rows) * self.step))
        return "break"

    def _scroll(self, first, last):
        update_scrollbar(self.bar, first, last)
        self._paint()

    def _paint(self, event=None):
        c = self.canvas
        if c.winfo_width() < self.px(40):
            return
        start = max(0, int(c.canvasy(0) // self.step))
        end = min(len(self.rows), int(c.canvasy(c.winfo_height()) // self.step) + 1)
        visible = range(start, end)
        for i in self.drawn.keys() - set(visible):
            c.delete(f"row{i}")
            del self.drawn[i]
        if not self.rows:
            if not c.find_withtag("empty"):
                c.create_text(c.winfo_width() // 2, c.winfo_height() // 2, text="暂无提问",
                              fill=MUTED, font=self.meta, tags="empty")
            return
        c.delete("empty")
        focused = self.focus_get() is self
        for i in visible:
            row = self.rows[i]
            active = i == self.selected
            flags = (active, focused and active, i == len(self.rows) - 1, row[0] in self.unread)
            if self.drawn.get(i) != (row, flags):
                self._draw(i, row, *flags)
                self.drawn[i] = (row, flags)

    def _draw(self, i, row, active, focused, latest, unread):
        _, question, at, starred, followup = row
        px, c, tag = self.px, self.canvas, f"row{i}"
        c.delete(tag)
        top = i * self.step
        left, right = px(10), c.winfo_width() - px(14)
        if active:
            c.create_rectangle(px(1), top + px(1), right + px(5), top + self.step - px(2),
                               fill=TINT, outline=BLUE if focused else "", tags=tag)
            c.create_rectangle(px(1), top + px(6), px(4), top + self.step - px(7),
                               fill=BLUE, outline="", tags=tag)
        else:
            c.create_line(left, top + self.step - 1, right, top + self.step - 1, fill=DIVIDER, tags=tag)
        y = top + px(3)
        number = f"{i + 1:02d}"
        stamp = _time_label(at)
        label = f"{number}  {stamp}".rstrip()
        badges = [("最新", GREEN)] if latest else []
        if starred:
            badges.append(("★", ORANGE))
        if followup:
            badges.append(("追问", BLUE))
        x = right
        if unread and not active:
            c.create_oval(x - px(6), y + px(4), x, y + px(10), fill=BLUE, outline="", tags=tag)
            x -= px(10)
        if sum(self.meta.measure(text) + px(4) for text, _ in badges) + self.meta.measure(label) > x - left:
            badges = [(text[:1], color) for text, color in badges]
        for text, color in badges:
            c.create_text(x, y, anchor="ne", text=text, font=self.meta, fill=color, tags=tag)
            x -= self.meta.measure(text) + px(4)
        c.create_text(left, y, anchor="nw", text=label if self.meta.measure(label) <= x - left else number,
                      font=self.meta, fill=BLUE if active else MUTED, tags=tag)
        indent = px(8) if followup and right-left > px(115) else 0
        preview = _preview(question, self.font.measure, right - left - indent, self.lines)
        c.create_text(left + indent, top + self.header, anchor="nw", text=preview, font=self.font,
                      fill=FG if active else SOFT, tags=tag)
