"""Native answer window. The main application's controller owns audio capture."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from time import perf_counter
from tkinter import filedialog

import httpx

if __package__:
    from .overlay_cues import METRIC, cue_text
    from .overlay_pixels import Pixels, enable_native_dpi
    from .overlay_question_list import QuestionList
    from .overlay_replay import QuestionReplay, ReplayFeed
    from .overlay_ui import BLUE, CLEAR, FONT, MUTED, ORANGE, PRIMARY, TINT, FG, OverlayView, update_scrollbar
    from .window_capture import CapturePrivacyError, set_capture_excluded
else:
    from overlay_cues import METRIC, cue_text
    from overlay_pixels import Pixels, enable_native_dpi
    from overlay_question_list import QuestionList
    from overlay_replay import QuestionReplay, ReplayFeed
    from overlay_ui import BLUE, CLEAR, FONT, MUTED, ORANGE, PRIMARY, TINT, FG, OverlayView, update_scrollbar
    from window_capture import CapturePrivacyError, set_capture_excluded


class AnswerWindow(OverlayView):
    side = "问题"
    cue_mode = showing_cues = return_to_cues = False
    split_ratio = .33
    fold_phase = 0.0
    fold_target = None
    fold_job = None
    fold_request = None
    last_fold_click = -1.0
    FOLD_BURST_MS = 260

    def __init__(self, config):
        self.config = config
        self.data_dir = Path(config["data_dir"])
        self.path = self.data_dir / "overlay-window.json"
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if saved.get("layout_version", 0) < 2:
            saved.update(width=660, height=510, font_size=12)
        enable_native_dpi()
        self.root = root = tk.Tk()
        root.withdraw()
        self.px = root.px = px = Pixels.for_window(root)
        root.title("面试伴航 · 回答悬浮窗")
        root.configure(bg=CLEAR)
        if sys.platform == "win32":
            root.overrideredirect(True)
            root.attributes("-transparentcolor", CLEAR)
        elif sys.platform == "darwin":
            root.attributes("-transparent", True)
        self.expanded_size = None
        root.minsize(px(380), px(280))
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        width = min(max(px(int(saved.get("width", 660))), px(380)), screen_w)
        height = min(max(px(int(saved.get("height", 510))), px(280)), screen_h)
        x = px(int(saved["x"])) if "x" in saved else screen_w-width-px(40)
        y = px(int(saved.get("y", 100)))
        x = min(max(x, 0), screen_w-width)
        y = min(max(y, 0), screen_h-height)
        root.geometry(f"{width}x{height}+{x}+{y}")
        self.opacity = tk.DoubleVar(value=min(100, max(50, float(saved.get("opacity", 96)))))
        self.pinned = tk.BooleanVar(value=bool(saved.get("pinned", True)))
        self.capture_supported = sys.platform == "win32"
        self.capture_excluded = tk.BooleanVar(value=self.capture_supported and bool(saved.get("exclude_from_capture", True)))
        self.capture_message = tk.StringVar(value="正在设置…")
        self.capture_affinity = None
        self.capture_error = ""
        self.capture_job = None
        self.ready_path = self.data_dir / "overlay-ready.json"
        self.size = min(22, max(9, int(saved.get("font_size", 12))))
        self.font = tkfont.Font(family=FONT, size=self.size)
        self.lead_font = tkfont.Font(family=FONT, size=self.size+1, weight="bold")
        self.cue_mode = saved.get("cue_mode") is True
        self.stop = threading.Event()
        self.inbox = queue.Queue(maxsize=2)
        self.answer_id = None
        self.last_text = self.full_text = None
        self.show_revision = -1
        self.api = f"http://127.0.0.1:{int(config['port'])}"
        self.results = queue.SimpleQueue()
        self.pending = set()
        self.legacy_settings_stamp = None
        self.answer_style = None
        self.disconnected = False
        self.replay = QuestionReplay()
        self.focused = self.star_wide = self.showing_mine = False
        self.reading_tab = "分屏" if saved.get("split_view", True) else "回答"
        self.side = "转写" if saved.get("side") == "转写" else "问题"
        self.split_ratio = min(.5, max(.22, float(saved.get("split_ratio", .33))))
        self.build()
        root.attributes("-alpha", self.opacity.get() / 100)
        root.attributes("-topmost", self.pinned.get())
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Control-l>", self.focus_input)
        root.bind("<Escape>", lambda _: self.switch(self.reading_tab))
        root.bind("<Map>", self.capture_mapped, add="+")
        root.update_idletasks()
        if sys.platform == "win32":
            # Tk removes borderless windows from the taskbar by default.
            import ctypes
            self.win = ctypes.windll.user32
            self.hwnd = self.win.GetAncestor(root.winfo_id(), 2)
            style = self.win.GetWindowLongW(self.hwnd, -20)
            self.win.SetWindowLongW(self.hwnd, -20, (style & ~0x80) | 0x40000)
        self.apply_capture_privacy()
        root.deiconify()
        root.update_idletasks()
        root.lift()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.write_ready()
        root.after(40, self.drain)
        threading.Thread(target=self.receive, name="overlay-feed", daemon=True).start()
        threading.Thread(target=self.watch_parent, name="overlay-lifecycle", daemon=True).start()

    @property
    def collapsed(self):
        return self.expanded_size is not None

    def expanded_geometry(self):
        root = self.root
        x, y = root.winfo_x(), root.winfo_y()
        if not self.collapsed:
            return x, y, root.winfo_width(), root.winfo_height()
        # The toolbar stays centred over the full panel, including after a drag.
        width, height = self.expanded_size
        x -= (width-root.winfo_width())//2
        x = max(0, min(x, root.winfo_screenwidth()-width))
        y = max(0, min(y, root.winfo_screenheight()-height))
        return x, y, width, height

    def cancel_fold_request(self):
        if self.fold_request is not None:
            self.root.after_cancel(self.fold_request)
            self.fold_request = None

    def request_fold(self):
        # Pair off clicks before moving the native window. A deliberate second
        # click can still reverse an animation that is already on screen.
        now = perf_counter()
        rapid = (now - self.last_fold_click)*1000 < self.FOLD_BURST_MS
        self.last_fold_click = now
        if self.fold_request is not None:
            self.cancel_fold_request()
        elif self.fold_target is not None:
            self.toggle_collapse()
        else:
            delay = self.FOLD_BURST_MS if rapid else 125
            self.fold_request = self.root.after(delay, self.start_requested_fold)

    def start_requested_fold(self):
        self.fold_request = None
        self.toggle_collapse()

    def toggle_collapse(self):
        closing = not (self.collapsed if self.fold_target is None else self.fold_target)
        if self.fold_job is not None:
            self.root.after_cancel(self.fold_job)
        self.fold_target = closing
        if closing:
            self.notice.place_forget()
            self.mode_menu.place_forget()
            self.collapse_button.focus_set()
        elif self.collapsed:
            # Grow the transparent window first, with the panel still clipped.
            self.fold_phase = 1.0
            self.set_toolbar_only(False)
        # Reverse from the last displayed frame, even on rapid clicks.
        self.fold_duration = .245 if closing else .285
        elapsed = self.fold_phase if closing else 1-self.fold_phase
        self.fold_started = perf_counter() - elapsed*self.fold_duration
        self.step_fold()

    def step_fold(self):
        self.fold_job = None
        t = (perf_counter()-self.fold_started)/self.fold_duration
        if t >= 1:
            self.finish_fold()
            return
        self.fold_phase = t if self.fold_target else 1-t
        self.draw_fold()
        self.fold_job = self.root.after(10, self.step_fold)

    def finish_fold(self):
        self.cancel_fold_request()
        if self.fold_target is None:
            return
        if self.fold_job is not None:
            self.root.after_cancel(self.fold_job)
            self.fold_job = None
        closing, self.fold_target = self.fold_target, None
        self.fold_phase = float(closing)
        if closing:
            self.set_toolbar_only(True)
        else:
            self.draw_fold()

    def set_toolbar_only(self, collapsed):
        root, px = self.root, self.px
        x, y, width, height = self.expanded_geometry()
        if not collapsed:
            self.expanded_size = None
            root.minsize(px(380), px(280))
        else:
            self.expanded_size = width, height
            toolbar_width = min(width, px(self.TOOLBAR_WIDTH+6))
            x += (width-toolbar_width)//2
            width = toolbar_width
            height = px(self.toolbar_height(height / px.scale))
            x = max(0, min(x, root.winfo_screenwidth()-width))
            root.minsize(px(380), height)
        if sys.platform == "darwin":
            root.resizable(not self.collapsed, not self.collapsed)
        self.update_collapse_controls()
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.update_idletasks()
        if collapsed and self.notice.winfo_manager():
            self.place_notice()

    def expand(self):
        self.cancel_fold_request()
        if self.collapsed or self.fold_target:
            self.toggle_collapse()

    def focus_input(self, event):
        self.expand()
        if self.focused:
            self.switch(self.reading_tab)
        self.entry.focus_set()

    def minimize(self):
        self.finish_fold()
        if sys.platform == "win32":
            # Defer WM_SYSCOMMAND to Tk's message loop. Synchronous ShowWindow
            # can re-enter a Tk callback while ctypes has released the GIL.
            self.win.PostMessageW(self.hwnd, 0x0112, 0xF020, 0)  # SC_MINIMIZE
        else:
            self.root.iconify()

    def show(self):
        if sys.platform == "win32" and self.win.IsIconic(self.hwnd):
            self.win.PostMessageW(self.hwnd, 0x0112, 0xF120, 0)  # SC_RESTORE
            self.root.after(50, self.expand)
            self.root.after(50, self.root.lift)
            return
        if self.root.state() == "iconic":
            self.root.deiconify()
        self.expand()
        self.root.lift()

    def display_answer(self, present):
        if present == bool(self.prompt.winfo_manager()):
            return
        if present:
            self.empty.pack_forget()
            padding = (self.px(16), self.px(10))
            self.prompt.pack(fill="x", padx=padding)
            self.body.pack(fill="both", expand=True, padx=padding)
        else:
            self.prompt.pack_forget()
            self.body.pack_forget()
            self.empty.pack(fill="both", expand=True)

    def set_user_speech(self, text):
        if text == self.last_user_text:
            return
        self.last_user_text = text
        self.user_speech.configure(state="normal")
        self.user_speech.delete("1.0", "end")
        if text:
            self.user_speech.insert("1.0", text)
            self.user_speech.yview_moveto(1)
        self.user_speech.configure(state="disabled")
        self.layout_user_speech()

    def layout_user_speech(self):
        if self.tab == "分屏" or self.focused or self.replay.locked or not self.last_user_text:
            self.user_line.pack_forget()
        elif not self.user_line.winfo_manager():
            before = self.body if self.body.winfo_manager() else self.empty
            self.user_line.pack(side="bottom", fill="x", before=before, padx=self.px(14), pady=self.px(2))

    def drag_start(self, event):
        self.finish_fold()
        self.drag_origin = (event.x_root, event.y_root, self.root.winfo_x(), self.root.winfo_y())

    def drag(self, event):
        px, py, x, y = self.drag_origin
        visible_width = self.root.winfo_width() if self.collapsed else self.px(80)
        x = max(0, min(self.root.winfo_screenwidth()-visible_width, x+event.x_root-px))
        y = max(0, min(self.root.winfo_screenheight()-self.px(50), y+event.y_root-py))
        self.root.geometry(f"+{x}+{y}")

    def resize_start(self, event):
        self.finish_fold()
        self.resize_origin = (event.x_root, event.y_root, self.root.winfo_width(), self.root.winfo_height())

    def resize(self, event):
        px, py, width, height = self.resize_origin
        width = min(self.root.winfo_screenwidth(), max(self.px(380), width+event.x_root-px))
        height = min(self.root.winfo_screenheight(), max(self.px(280), height+event.y_root-py))
        self.root.geometry(f"{width}x{height}")

    def scroll_question(self, first, last):
        # Use the right margin so showing the bar never changes line wrapping
        # or the height reserved for the answer and bottom controls.
        update_scrollbar(self.question_bar, first, last)

    def set_question(self, value, new_answer=False):
        if value == self.last_question and not new_answer:
            return
        self.question.configure(state="normal")
        self.question.delete("1.0", "end")
        self.question.insert("1.0", value)
        self.question.configure(state="disabled")
        self.question.yview_moveto(0)
        self.last_question = value
        self.question.after_idle(self.fit_question)

    def write_ready(self):
        value = {"pid": os.getpid(), "mapped": bool(self.root.winfo_ismapped()),
                 "launch_id": self.config["launch_id"],
                 "capture_requested": self.capture_excluded.get(),
                 "capture_supported": self.capture_supported,
                 "capture_affinity": self.capture_affinity, "capture_error": self.capture_error}
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            temp = self.ready_path.with_suffix(".tmp")
            temp.write_text(json.dumps(value), encoding="utf-8")
            os.replace(temp, self.ready_path)
        except OSError:
            pass

    def apply_capture_privacy(self):
        self.capture_job = None
        if not self.capture_supported:
            self.capture_excluded.set(False)
            self.capture_affinity = None
            self.capture_error = "macOS 版不支持共享隐藏"
            self.capture_message.set(self.capture_error)
            self.capture_label.configure(fg=MUTED)
            self.write_ready()
            return
        try:
            self.capture_affinity = set_capture_excluded(self.root.winfo_id(), self.capture_excluded.get())
            self.capture_error = ""
            self.capture_message.set("系统已开启 · 请在会议中验证" if self.capture_excluded.get() else "未开启")
            self.capture_label.configure(fg=MUTED)
        except (CapturePrivacyError, OSError, AttributeError) as exc:
            self.capture_affinity = None
            self.capture_error = str(exc)
            self.capture_message.set("未确认：" + self.capture_error)
            self.capture_label.configure(fg="#ff92a3")
            self.notify("共享隐藏未确认，" + self.capture_error)
        self.write_ready()

    def schedule_capture_privacy(self):
        if self.capture_job is None:
            self.capture_job = self.root.after_idle(self.apply_capture_privacy)

    def capture_mapped(self, event):
        if event.widget is self.root:
            self.schedule_capture_privacy()

    def toggle_capture_privacy(self):
        if not self.capture_supported:
            self.notify(self.capture_message.get())
            return
        self.capture_excluded.set(not self.capture_excluded.get())
        self.apply_capture_privacy()
        self.refresh_toggles()
        self.notify(self.capture_message.get())
        self.save()

    def toggle_pin(self):
        self.pinned.set(not self.pinned.get())
        self.root.attributes("-topmost", self.pinned.get())
        self.refresh_toggles()
        self.schedule_capture_privacy()
        self.save()

    def change_opacity(self, value):
        self.percent.configure(text=f"{float(value):.0f}%")
        self.root.attributes("-alpha", float(value)/100)
        self.schedule_capture_privacy()

    def font_size(self, delta):
        self.size = max(9, min(22, self.size+delta))
        self.font.configure(size=self.size)
        self.lead_font.configure(size=self.size+1)
        self.question_list.set_font(self.size)
        self.transcript_font.configure(size=max(8, self.size-2))
        self.font_label.configure(text=str(self.size))
        self.save()

    def save(self):
        if self.root.state() == "iconic" or (sys.platform == "win32" and self.win.IsIconic(self.hwnd)):
            return
        logical = self.px.logical
        x, y, width, height = self.expanded_geometry()
        value = {"x": logical(x), "y": logical(y),
                 "width": logical(width), "height": logical(height),
                 "opacity": self.opacity.get(),
                 "pinned": self.pinned.get(), "font_size": self.size, "layout_version": 2,
                 "split_view": self.reading_tab == "分屏",
                 "cue_mode": self.cue_mode or self.return_to_cues,
                 "side": self.side, "split_ratio": self.split_ratio,
                 "exclude_from_capture": self.capture_excluded.get()}
        try:
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(value), encoding="utf-8")
            os.replace(temp, self.path)
        except OSError:
            pass

    def toggle_audio(self):
        self.request("audio", "/api/audio/stop" if self.listening else "/api/overlay/listen")

    def build_question_list(self):
        self.question_list = QuestionList(self.content, self.select_question)
        self.question_list.set_font(self.size)
        self.transcript_font = tkfont.Font(family=FONT, size=max(8, self.size-2))

    def show_side(self, side):
        self.side = side
        self.switch("分屏")
        if side == "问题":
            self.question_list.focus_set()
        self.save()

    def adjust_split(self, event):
        x = (event.x_root-self.root.winfo_rootx()) / self.px.scale
        width = self.canvas.dimensions()[0]
        self.split_ratio = max(.22, min(.5, x/width))
        self.layout()

    def toggle_focus(self, event=None):
        if self.focused:
            self.switch(self.reading_tab)
        else:
            self.focused = True
            self.mode_menu.place_forget()
            self.exit_focus.pack(side="right", fill="y", ipadx=self.px(15), before=self.status_label)
            self.layout_user_speech()
            self.layout()
            self.text.focus_set()
        return "break"

    def toggle_cues(self):
        self.expand()
        self.switch(self.reading_tab, cues=not self.cue_mode)
        self.text.focus_set()
        self.save()

    def update_star(self):
        row = self.replay.answer
        marked = row and row.get("starred")
        label = ("★ 已收藏" if marked else "☆ 收藏") if self.star_wide else ("★" if marked else "☆")
        self.star_action.set(label=label, color=ORANGE if marked else MUTED,
                             hint="取消收藏" if marked else "收藏本题，方便在会话记录中复习")

    def toggle_star(self):
        row = self.replay.rows.get(self.answer_id)
        if not row:
            self.notify("请先选择一道面试问题。")
        elif self.replay.legacy:
            self.notify("从主窗口退出应用后重开，即可保存收藏。")
        else:
            self.request("star", "/api/overlay/star", {"id": row["id"], "starred": not row.get("starred")})

    def select_question(self, answer_id):
        self.replay.select(answer_id)
        self.render_replay()

    def back_to_latest(self):
        self.select_question(self.replay.latest)

    def show_reply(self, mine):
        if self.answer_id not in self.replay.rows:
            self.notify("请先选择一道面试问题。")
            return
        self.replay.mine = mine
        self.replay.locked = mine or self.answer_id != self.replay.latest
        self.render_replay()

    def set_auto(self, automatic):
        self.mode_menu.place_forget()
        if "mode" not in self.pending and self.automatic != automatic:
            self.request("mode", "/api/settings", {"auto_answer": automatic})

    def legacy_answer_settings(self):
        # A running server may predate the two overlay fields. Read just the
        # leading settings object on changes, without requesting /api/state
        # (which would send all profiles and the full interview to this view).
        path = self.data_dir / "state.json"
        try:
            stamp = path.stat().st_mtime_ns
            if stamp == self.legacy_settings_stamp:
                return {}
            # Store writes settings first, on separate lines before profiles.
            with path.open(encoding="utf-8") as stream:
                lines = []
                for line in stream:
                    lines.append(line)
                    if line.rstrip().endswith(("},", "}")):
                        break
            prefix = "".join(lines)
            match = re.match(r'^\s*\{\s*"settings"\s*:\s*', prefix)
            if not match:
                return {}
            settings, _ = json.JSONDecoder().raw_decode(prefix, match.end())
            if not isinstance(settings, dict):
                return {}
            self.legacy_settings_stamp = stamp
            return {key: settings[key] for key in ("auto_answer", "answer_style") if key in settings}
        except (OSError, ValueError):
            return {}

    def update_mode(self, settings):
        automatic = settings.get("auto_answer", self.automatic)
        if isinstance(automatic, bool) and automatic != self.automatic:
            self.automatic = automatic
            self.draw_empty()
        self.answer_style = settings.get("answer_style", self.answer_style)
        self.show_audio_state(self.answer_style)

    def copy_answer(self):
        if self.answer_id and self.full_text:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.full_text)
            self.notify("已复制完整回答" if self.cue_mode else "已复制当前回答", 1500)
        else:
            self.notify("还没有可复制的回答")

    def submit_live(self):
        if not self.listening:
            self.notify("请先点击工具栏的「收听」，再提交听到的问题。")
            return
        self.request("live", "/api/answer/current")

    def send_or_stop(self):
        if self.streaming:
            self.request("stop", "/api/answer/stop")
        else:
            self.send_question()

    def send_question(self, event=None):
        text = self.draft.get().strip()
        if self.streaming:
            self.notify("回答正在生成，请稍候或先停止生成。")
        elif not text:
            self.entry.focus_set()
            self.notify("请先输入问题，或点击左侧声波按钮回答当前听到的问题。")
        elif len(text) > 8000:
            self.notify("问题最多可输入 8000 字，请删减后再发送。")
        else:
            self.request("question", "/api/answer", {"question": text})
        return "break"

    def attach_file(self):
        name = filedialog.askopenfilename(parent=self.root, title="提取文档文字到问题框",
                                          filetypes=[("文本文档", "*.txt *.md *.docx *.pdf")])
        if name:
            self.request("file", "/api/import", file=Path(name))

    def request(self, action, endpoint, data=None, file=None):
        # Keep commands separate from the coalesced feed: a fast stream must
        # never evict a command error or clear a draft before acceptance.
        if action in self.pending:
            return
        self.pending.add(action)
        if action == "audio":
            self.listen_action.set(label="稍候")

        def worker():
            try:
                options = {"json": data}
                if file:
                    with file.open("rb") as stream:
                        content = stream.read(8 * 1024 * 1024 + 1)
                    if len(content) > 8 * 1024 * 1024:
                        raise ValueError("单个文件不能超过 8 MB。")
                    options = {"files": {"file": (file.name, content)}}
                response = httpx.post(self.api + endpoint, headers={"Origin": self.api},
                                      cookies={"interview_session": self.config["token"]},
                                      trust_env=False, timeout=30, **options)
                result = response.json()
                if not response.is_success:
                    if response.status_code == 404 and action == "audio":
                        raise ValueError("请从主窗口退出应用并重开，以启用小窗收听。")
                    raise ValueError(result.get("detail") or "操作未完成，请稍后重试。")
            except (OSError, httpx.HTTPError, json.JSONDecodeError):
                self.results.put((action, data, None, "请求未完成，请检查主窗口连接或文件。"))
            except ValueError as exc:
                self.results.put((action, data, None, str(exc)))
            else:
                self.results.put((action, data, result, ""))

        threading.Thread(target=worker, name="overlay-" + action, daemon=True).start()

    def handle_results(self):
        while not self.results.empty():
            action, data, result, error = self.results.get()
            self.pending.discard(action)
            if action == "audio":
                self.listen_action.set(label="暂停" if self.listening else "收听")
            if error:
                self.notify(error, 6000)
            elif action == "mode":
                # Use the confirmed setting even if the long poll never sends it.
                self.update_mode(result if "auto_answer" in result else data)
            elif action in ("question", "live"):
                if action == "question" and self.draft.get().strip() == data["question"]:
                    self.draft.set("")
                self.switch(self.reading_tab)
                if result.get("queued"):
                    self.notify("问题已加入回答队列")
            elif action == "file":
                text = (self.draft.get().strip() + " " + result["text"]).strip()
                if len(text) > 8000:
                    self.notify("文档和问题合计超过 8000 字，请复制需要的段落。")
                else:
                    self.draft.set(text)
                    if not self.collapsed:
                        self.entry.focus_set()
                    self.entry.icursor("end")
                    self.entry.xview_moveto(1)
                    self.notify("文档文字已加入输入框，请检查后发送。")

    def receive(self):
        url = self.api + "/api/overlay/state"
        revision = -1
        replay_feed = ReplayFeed(self.data_dir)
        with httpx.Client(timeout=20, trust_env=False,
                          cookies={"interview_session": self.config["token"]}) as client:
            while not self.stop.is_set():
                try:
                    response = client.get(url, params={"after": revision, "include_stream": True})
                    response.raise_for_status()
                    value = response.json()
                    revision = value["revision"]
                except (httpx.HTTPError, ValueError, KeyError):
                    revision = -1
                    value = {"disconnected": True}
                    self.deliver(value)
                    self.stop.wait(1)
                    continue
                replay_feed.supplement(value, client, self.api)
                self.deliver(value)

    def watch_parent(self):
        try:
            for line in sys.stdin.buffer:
                if json.loads(line).get("op") == "close":
                    break
        except (OSError, ValueError):
            pass
        # An EOF also means the owning app exited. Dispatch Tk work on its thread.
        self.root_quit = True

    def deliver(self, value):
        try:
            self.inbox.put_nowait(value)
        except queue.Full:
            try:
                self.inbox.get_nowait()
            except queue.Empty:
                pass
            self.inbox.put_nowait(value)

    def set_text(self, value, new_answer=False):
        # A compact paragraph rhythm keeps the floating answer easy to scan.
        # This is display-only; stored answers and exports keep their formatting.
        value = re.sub(r"\n[ \t]*\n+", "\n", value.strip())
        if value == self.last_text and not new_answer:
            return
        scroll = self.text.yview()[0]
        self.text.configure(state="normal")
        if not new_answer and self.last_text and value.startswith(self.last_text):
            self.text.insert("end", value[len(self.last_text):])
        else:
            self.text.delete("1.0", "end")
            self.text.insert("1.0", value)
        if self.cue_mode:
            self.text.tag_add("lead", "1.0", "1.end")
            self.text.tag_remove("metric", "1.0", "end")
            for match in METRIC.finditer(value):
                self.text.tag_add("metric", f"1.0+{match.start()}c", f"1.0+{match.end()}c")
        self.text.configure(state="disabled")
        self.text.yview_moveto(0 if new_answer else scroll)
        self.last_text = value

    def refresh_feed(self, value):
        if self.disconnected:
            self.disconnected = False
            self.notice.place_forget()
        listening = value.get("listening", False)
        if listening != self.listening:
            self.listening = listening
            self.draw_empty()
        if "auto_answer" not in value and "mode" not in self.pending:
            self.update_mode(self.legacy_answer_settings())
        else:
            self.update_mode(value)
        answer = value.get("answer")
        streaming = bool(value.get("active_stream") or (answer and answer.get("status") == "streaming"))
        if streaming != self.streaming:
            self.streaming = streaming
            self.update_input()
        if "session_id" not in value:
            self.display_answer(bool(answer))
        if "user_text" in value:
            self.set_user_speech(value["user_text"])
        rows, partial = value.get("transcript_rows", []), value.get("partial", "")
        if (rows, partial, listening) != self.last_transcript:
            self.last_transcript = rows, partial, listening
            self.render_transcript(rows, partial)

    def render_transcript(self, rows, partial):
        view = self.transcript
        start, end = view.yview()
        view.configure(state="normal")
        view.delete("1.0", "end")
        for i, row in enumerate(rows):
            role = row["role"]
            name = {"candidate": "我", "interviewer": "面试官"}.get(role, "说话人")
            tag = {"candidate": "candidate", "interviewer": "speaker"}.get(role, "unknown")
            view.insert("end", name + "   ", tag)
            view.insert("end", row["text"])
            if i < len(rows)-1 or partial:
                view.insert("end", "\n")
        if partial:
            view.insert("end", partial, "partial")
        if not rows and not partial:
            view.insert("end", "正在收听，等待语音…" if self.listening else "点击「收听」开始实时转写。", "partial")
        view.configure(state="disabled")
        view.yview_moveto(1 if end >= .995 else start)

    def render_replay(self, refresh_list=True):
        replay = self.replay
        row = replay.answer
        switched = (replay.current != self.answer_id or self.showing_mine != replay.mine
                    or self.showing_cues != self.cue_mode)
        if switched and self.answer_id in replay.rows:
            replay.positions[self.answer_id, self.showing_mine, self.showing_cues] = self.text.yview()[0]
        if switched or refresh_list:
            self.question_list.update_rows(replay.rows.values(), replay.current, replay.unread)
            self.update_star()
            self.mine_tab.set(active=replay.mine)
            if self.tab == "分屏" and self.showing_mine != replay.mine:
                self.layout()
            self.layout_user_speech()
            if replay.locked and replay.latest:
                count = len(replay.unread)
                self.return_action.set(label=f"{count} 条新题 · 回到最新" if count else "回到最新",
                                       fill=PRIMARY if count else TINT, color=FG if count else BLUE)
                self.return_action.pack(side="right", fill="y", before=self.status_label,
                                        ipadx=self.px(51 if count else 19))
            else:
                self.return_action.pack_forget()
        self.showing_mine = replay.mine
        self.showing_cues = self.cue_mode
        self.display_answer(bool(row))
        self.paint_answer(row, mine=replay.mine, history=replay.locked, switched=switched)
        if switched and row:
            key = self.answer_id, self.showing_mine, self.showing_cues
            position = replay.positions.get(key)
            if position:
                self.text.after_idle(lambda: self.restore_scroll(key, position))

    def restore_scroll(self, key, position):
        if (self.answer_id, self.showing_mine, self.showing_cues) == key:
            self.text.count("1.0", "end", "update", "ypixels")
            self.text.yview_moveto(position)

    def paint_answer(self, answer, *, mine=False, history=False, switched=False):
        self.displayed_answer = answer
        if not answer:
            self.answer_id = self.last_text = self.full_text = None
            self.status.set("等待生成回答")
            return
        changed = answer.get("id") != self.answer_id
        self.answer_id = answer.get("id")
        self.set_question(answer.get("question", ""), changed)
        if mine:
            status = "我的作答 · 语音转写"
            text = answer.get("user_text") or "这道题暂无可对应的本人发言。"
        else:
            labels = {"streaming": "正在生成 · 实时同步", "done": "回答已完成",
                      "error": "生成未完成", "cancelled": "生成已停止"}
            status = labels.get(answer.get("status"), "面试回答")
            if history:
                status = "正在回看" if answer.get("status") == "done" else "回看 · " + status
            text = answer.get("text") or answer.get("error")
            if not text:
                text = "正在组织回答…" if answer.get("status") == "streaming" else "这道题没有生成回答。"
        self.full_text = answer.get("user_text" if mine else "text")
        if self.cue_mode and not mine and self.full_text:
            text = cue_text(self.full_text, answer.get("cue"))
            if answer.get("status") == "done" and not history:
                status = "速答卡提词" if answer.get("cue") else "回答要点"
            else:
                status = "提词 · " + status
        self.status.set(status)
        self.set_text(text, changed or switched)

    def drain(self):
        if getattr(self, "root_quit", False):
            self.close()
            return
        self.handle_results()
        try:
            while True:
                value = self.inbox.get_nowait()
                if value.get("disconnected"):
                    self.disconnected = True
                    self.notify("本机连接已断开，正在重试…")
                    continue
                if value.get("show_revision", 0) != self.show_revision:
                    self.show()
                    self.show_revision = value.get("show_revision", 0)
                    self.switch(self.reading_tab, cues=self.cue_mode)
                self.refresh_feed(value)
                if "session_id" in value:
                    self.render_replay(self.replay.update(value))
                else:
                    self.paint_answer(value.get("answer"))
        except queue.Empty:
            pass
        if not self.stop.is_set():
            self.root.after(40, self.drain)

    def close(self):
        self.cancel_fold_request()
        if self.fold_job is not None:
            self.root.after_cancel(self.fold_job)
        self.save()
        self.stop.set()
        self.ready_path.unlink(missing_ok=True)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    settings = json.loads(sys.stdin.buffer.readline())
    AnswerWindow(settings).run()
