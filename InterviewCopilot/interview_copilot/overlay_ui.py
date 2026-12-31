"""Native controls and artwork for the floating interview panel."""
from __future__ import annotations

from math import cos, pi, sin
from pathlib import Path
import sys
import tkinter as tk

if __package__:
    from .overlay_pixels import Surface
else:
    from overlay_pixels import Surface

FONT = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei UI"
BG, PANEL, BAR = "#0c111d", "#080c16", "#0d1422"
BORDER, DIVIDER = "#293346", "#202a39"
FG, SOFT, MUTED = "#f3f5f7", "#dbe4f2", "#99a7bd"
PRIMARY, BLUE, GREEN, ORANGE = "#156bf4", "#8fb8fa", "#36e0ad", "#fa9d59"
HOVER, INPUT, TINT = "#1a2436", "#101c2f", "#14294c"
CLEAR = {"win32": "#010203", "darwin": "systemTransparent"}.get(sys.platform, PANEL)


def artwork(root):
    # Choose the nearest native SVG render, not a stretched 1x bitmap.
    percent = min((100, 125, 150, 175, 200, 225, 250, 300),
                  key=lambda p: abs(p - root.px.scale*100))
    name = "overlay.png" if percent == 100 else f"overlay-{percent}.png"
    sheet = tk.PhotoImage(master=root, file=Path(__file__).with_name("static") / name)

    def tile(x, y, w=20, h=20):
        left, top, right, bottom = (round(n * percent/100) for n in (x, y, x+w, y+h))
        image = tk.PhotoImage(master=root, width=right-left, height=bottom-top)
        root.tk.call(image, "copy", sheet, "-from", left, top, right, bottom)
        return image

    names = ("drag hidden visible mic pause chat copy settings pin pinned "
             "power minimize close down headphones bolt doc voice attach send").split()
    dock = ("split", "joined", "spark", "sliders", "audio", "private", "mark", "collapse", "expand")
    return {**{name: tile(i % 10 * 20, i // 10 * 20) for i, name in enumerate(names)},
            **{name: tile(i * 20, 80) for i, name in enumerate(dock)},
            "logo": tile(0, 45, 27, 27), "wave": tile(28, 40, 140, 40),
            "send_on": tile(170, 47), "stop": tile(170, 68, 20, 12)}


class Action(Surface):
    """Focusable button with a rounded hover/focus surface and optional icon."""

    def __init__(self, parent, command, *, icon=None, label="", hint="", bg=PANEL,
                 fill="", color=FG, size=13, tab=False, chevron=None):
        px = parent.winfo_toplevel().px
        super().__init__(parent, highlightthickness=0, bd=0, bg=bg, takefocus=1,
                         cursor="hand2", width=px(32), height=px(30))
        self.command, self.icon, self.label, self.hint = command, icon, label, hint
        self.fill, self.color, self.size = fill, color, size
        self.active = self.hover = False
        self.tab = tab
        self.chevron = chevron
        self.badge = ""
        self.timer = None
        self.tip = tk.Label(self.winfo_toplevel(), font=(FONT, -px(12)), bg="#273449", fg=FG, padx=px(8), pady=px(4))
        self.bind("<Configure>", self.paint)
        self.bind("<FocusIn>", self.paint)
        self.bind("<FocusOut>", self.paint)
        self.bind("<Enter>", self.enter)
        self.bind("<Leave>", self.leave)
        self.bind("<Unmap>", self.leave)
        self.bind("<ButtonRelease-1>", self.invoke)
        self.bind("<Return>", self.invoke)
        self.bind("<space>", self.invoke)

    def set(self, **kwargs):
        if any(getattr(self, k) != v for k, v in kwargs.items()):
            for key, value in kwargs.items():
                setattr(self, key, value)
            self.paint()

    def paint(self, event=None):
        w, h = self.dimensions()
        if w < 2:
            return
        self.delete("all")
        focus = self.focus_get() == self
        bg = self.fill
        if self.hover:
            bg = "#277dfb" if bg == PRIMARY else HOVER
        elif self.active and not self.tab:
            bg = TINT
        if bg or focus:
            self.rounded(0, 0, w, h, 3, bg, BLUE if focus else "")
        self.paint_icon(w, h)
        if self.badge:
            self.caption(5, h//2, text=self.label, fill=self.color, font=(FONT, -12), anchor="w")
            self.rounded(59, h//2-9, 96, h//2+9, 2, "#202b40")
            self.caption(78, h//2, text=self.badge, fill=SOFT, font=(FONT, -11))
        elif self.label:
            color = (FG if self.hover or self.active else MUTED) if self.tab else self.color
            offset = 10 if self.icon else -9 if self.chevron else 0
            self.caption(w//2+offset, h//2, text=self.label, fill=color,
                         font=(FONT, -self.size, "bold" if self.active else "normal"))
        if self.chevron:
            self.glyph(w-8, h//2, image=self.chevron)

    def paint_icon(self, w, h):
        if self.icon:
            self.glyph(13 if self.label else w//2, h//2, image=self.icon)

    def show_hint(self):
        self.timer = None
        root = self.winfo_toplevel()
        self.tip.configure(text=self.hint)
        width = self.tip.winfo_reqwidth()
        x = self.winfo_rootx() - root.winfo_rootx() + (self.winfo_width()-width)//2
        y = self.winfo_rooty() - root.winfo_rooty() + self.winfo_height()+3
        if y + self.tip.winfo_reqheight() > root.winfo_height():
            y -= self.winfo_height() + self.tip.winfo_reqheight()+6
        if y < 0:
            # In the folded toolbar, show the hint away from the pointer.
            on_right = x + width//2 >= root.winfo_width()//2
            width = max(width, root.px(106))
            x = root.px(6) if on_right else root.winfo_width()-width-root.px(6)
            y = (root.winfo_height()-self.tip.winfo_reqheight())//2
        self.tip.place(x=max(4, min(x, root.winfo_width()-width-4)), y=y, width=width)
        self.tip.lift()

    def enter(self, event):
        self.set(hover=True)
        if self.hint:
            self.timer = self.after(550, self.show_hint)

    def leave(self, event):
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None
        self.tip.place_forget()
        self.set(hover=False)

    def invoke(self, event):
        if event.num == 1 and not (0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()):
            return
        self.leave(event)
        self.command()
        return "break"


class FoldButton(Action):
    rotation = 0

    def paint_icon(self, w, h):
        if not self.rotation:
            return super().paint_icon(w, h)
        angle = pi * self.rotation
        a, b = cos(angle), sin(angle)
        points = []
        for x, y in ((-6, 3), (0, -3), (6, 3)):
            points.extend((w/2 + x*a - y*b, h/2 + x*b + y*a))
        self.line(*points, fill="#8ddfff", width=self.px(1.7), capstyle="round", joinstyle="round")


def update_scrollbar(bar, first, last):
    bar.set(first, last)
    if (float(first) <= 0 and float(last) >= 1) or float(last) <= float(first):
        bar.place_forget()
    elif not bar.winfo_manager():
        bar.place(relx=1, anchor="ne", relheight=1)


class ScrollThumb(tk.Canvas):
    """Scroll in the gutter without changing the width of a streaming answer."""

    def __init__(self, text, command=None):
        self.px = text.winfo_toplevel().px
        super().__init__(text.master, bg=text["bg"], width=self.px(9), highlightthickness=0, bd=0)
        self.text = text
        text.configure(yscrollcommand=command or (lambda a, b: update_scrollbar(self, a, b)))
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<Configure>", lambda _: self.set(*text.yview()))

    def set(self, first, last):
        first, last = float(first), float(last)
        self.delete("all")
        if (first <= 0 and last >= 1) or last <= first:
            return
        h = self.winfo_height()
        size = max(self.px(8), (last-first)*h)
        start = min(first*h, h-size)
        self.create_line(self.px(5), start+self.px(2), self.px(5), start+size-self.px(2), fill="#566070",
                         width=self.px(4), capstyle="round")

    def press(self, event):
        first, last = self.text.yview()
        pos = event.y / self.winfo_height()
        self.offset = pos-first if first <= pos <= last else (last-first)/2
        self.drag(event)

    def drag(self, event):
        self.text.yview_moveto(event.y/self.winfo_height() - self.offset)


def reader(parent, font, *, bg=BG, fg=FG, height=1):
    return tk.Text(parent, bg=bg, fg=fg, font=font, wrap="char", width=1, height=height,
                   padx=0, pady=0, borderwidth=0, highlightthickness=0, state="disabled",
                   cursor="arrow", selectbackground="#245588", selectforeground=FG, relief="flat")


class OverlayView:
    TOOLBAR_WIDTH = 496

    def build(self):
        px = self.px
        self.bottom = px.logical(self.root.winfo_reqheight())
        self.art = art = artwork(self.root)
        self.root.iconphoto(True, art["logo"])
        self.canvas = c = Surface(self.root, bd=0, highlightthickness=0, bg=CLEAR)
        c.pack(fill="both", expand=True)
        c.bind("<Configure>", self.layout)
        self.tab = "回答"
        self.listening = self.streaming = self.automatic = False
        self.status = tk.StringVar(value="正在连接本机工具…")
        self.privacy_action = Action(c, self.toggle_capture_privacy, icon=art["private"], bg=BAR)
        self.listen_action = Action(c, self.toggle_audio, icon=art["mic"], label="收听", bg=BAR, fill=PRIMARY)
        self.cue_action = Action(c, self.toggle_cues, label="提词", bg=BAR, color=BLUE)
        self.split_action = Action(c, self.toggle_split, icon=art["split"], bg=BAR)
        self.copy_action = Action(c, self.copy_answer, icon=art["copy"], hint="复制回答", bg=BAR)
        self.settings_action = Action(c, self.toggle_settings, icon=art["settings"], hint="小窗设置", bg=BAR)
        self.pin_action = Action(c, self.toggle_pin, icon=art["pin"], bg=BAR)
        self.collapse_button = FoldButton(c, self.request_fold, icon=art["collapse"], hint="折叠小窗", bg=BAR)
        self.minimize_button = Action(c, self.minimize, icon=art["minimize"], hint="最小化", bg=BAR)
        self.close_button = Action(c, self.close, icon=art["close"], hint="关闭小窗", bg=BAR, fill="#311c2b")
        # Move one full-size surface through a clip frame. Text, split panes and
        # scroll positions keep their normal dimensions throughout the motion.
        self.viewport = tk.Frame(c, bg=CLEAR, bd=0, highlightthickness=0)
        self.panel = c = Surface(self.viewport, bd=0, highlightthickness=0, bg=CLEAR)
        for surface in (self.canvas, self.panel):
            surface.bind("<ButtonPress-1>", self.drag_start)
            surface.bind("<B1-Motion>", self.drag)
            surface.bind("<ButtonRelease-1>", lambda _: self.save())
        self.tabs = {}
        for name, label, icon in (("回答", "AI 回答", "spark"), ("转写文本", "转写文本", "chat"),
                                  ("设置", "设置", "sliders")):
            self.tabs[name] = Action(c, lambda n=name: self.switch(n), label=label,
                                     icon=art[icon], tab=True, bg=BG)
        self.history_tab = Action(c, lambda: self.show_side("问题"), label="面试官问题", tab=True,
                                  hint="按题回看本场回答 · ↑ ↓ 切题", bg=BG)
        self.mine_tab = Action(c, lambda: self.show_reply(True), label="我的作答", tab=True,
                               hint="查看这一题对应的本人转写", bg=BG)
        self.star_action = Action(c, self.toggle_star, label="☆ 收藏", size=12, color=MUTED,
                                  hint="收藏本题，方便在会话记录中复习", bg=BG)
        self.mode = Action(c, self.show_modes, label="手动回答", hint="切换自动或手动回答",
                           bg=BG, chevron=art["down"])
        self.nav_widgets = (*self.tabs.values(), self.history_tab, self.mine_tab, self.star_action, self.mode)
        self.mode_menu = tk.Frame(c, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        self.choices = []
        for automatic, label in ((True, "自动回答"), (False, "手动回答")):
            choice = Action(self.mode_menu, lambda a=automatic: self.set_auto(a), label=label)
            choice.pack(fill="x", padx=px(4), pady=px(2))
            self.choices.append(choice)
        self.root.bind("<ButtonPress-1>", self.dismiss_menu, add="+")
        self.root.bind("<FocusOut>", self.dismiss_menu, add="+")
        self.voice = Action(c, self.submit_live, icon=art["audio"], fill=TINT, color=BLUE, size=12, hint="回答当前听到的问题 · F2")
        self.attach = Action(c, self.attach_file, icon=art["attach"], bg=INPUT, hint="提取文档文字到输入框")
        self.send = Action(c, self.send_or_stop, icon=art["send"], bg=INPUT, fill=TINT, hint="发送问题 · Enter")
        self.draft = tk.StringVar()
        self.entry = tk.Entry(c, textvariable=self.draft, bg=INPUT, fg=FG, font=(FONT, -px(14)),
                              bd=0, highlightthickness=0, insertbackground=FG, selectbackground="#245588")
        self.placeholder = tk.Label(c, fg=MUTED, bg=INPUT, font=(FONT, -px(14)), anchor="w", cursor="xterm")
        self.placeholder.bind("<Button-1>", lambda _: self.entry.focus_set())
        self.entry.bind("<FocusIn>", self.update_input)
        self.entry.bind("<FocusOut>", self.update_input)
        self.entry.bind("<Return>", self.send_question)
        self.draft.trace_add("write", self.update_input)
        self.grip = Surface(c, width=px(8), height=px(8), bg=BG, bd=0, highlightthickness=0,
                             cursor="bottom_right_corner" if sys.platform == "darwin" else "size_nw_se")
        for i in (3, 7):
            self.grip.line(0, i, i, 0, fill="#646b78")
        self.grip.bind("<ButtonPress-1>", self.resize_start)
        self.grip.bind("<B1-Motion>", self.resize)
        self.grip.bind("<ButtonRelease-1>", lambda _: self.save())
        self.content = tk.Frame(c, bg=BG)
        self.separator = tk.Frame(self.content, bg=BG, cursor="sb_h_double_arrow")
        self.divider_line = tk.Frame(self.separator, bg=DIVIDER, cursor="sb_h_double_arrow")
        self.divider_line.place(relx=.5, width=px(1), relheight=1)
        for grip in (self.separator, self.divider_line):
            grip.bind("<B1-Motion>", self.adjust_split)
            grip.bind("<ButtonRelease-1>", lambda _: self.save())
            grip.bind("<Enter>", lambda _: self.divider_line.configure(bg=BLUE))
            grip.bind("<Leave>", lambda _: self.divider_line.configure(bg=DIVIDER))
        self.answer_page = tk.Frame(self.content, bg=BG)
        self.build_answer()
        self.build_question_list()
        self.transcript_page = tk.Frame(self.content, bg=BG)
        self.transcript = reader(self.transcript_page, self.transcript_font)
        self.follow_resize = True
        self.transcript.bind("<Configure>", self.transcript_resized)
        self.transcript.pack(fill="both", expand=True, padx=(0, px(10)))
        ScrollThumb(self.transcript)
        self.transcript.configure(spacing3=px(6), spacing2=px(2), fg=SOFT)
        self.transcript.tag_configure("speaker", foreground=ORANGE, font=(FONT, -px(12), "bold"))
        self.transcript.tag_configure("candidate", foreground=BLUE, font=(FONT, -px(12), "bold"))
        self.transcript.tag_configure("unknown", foreground=MUTED, font=(FONT, -px(12), "bold"))
        self.transcript.tag_configure("partial", foreground=MUTED)
        self.last_transcript = None
        self.build_settings()
        self.notice = tk.Label(self.canvas, bg="#1e2d45", fg=FG, font=(FONT, -px(13)), justify="left", padx=px(12), pady=px(6))
        self.notice.bind("<Button-1>", lambda _: self.notice.place_forget())
        self.notice_job = None
        self.switch(self.reading_tab, cues=self.cue_mode)

    def dismiss_menu(self, event):
        if event.widget is not self.mode and event.widget not in self.choices:
            self.mode_menu.place_forget()

    def show_audio_state(self, style):
        live = self.listening
        self.listen_action.set(icon=self.art["pause" if live else "mic"],
                               label="暂停" if live else "收听", color=GREEN if live else FG,
                               fill="#0e302e" if live else PRIMARY,
                               hint="停止监听" if live else "从主窗口所选设备开始监听")
        self.mode.set(label="自动回答" if self.automatic else "手动回答",
                      color=BLUE if self.automatic else SOFT,
                      badge={"star": "STAR", "technical": "技术", "concise": "简洁"}.get(style, ""))
        if self.mode_menu.winfo_manager():
            self.mark_mode()

    def mark_mode(self):
        for selected, choice in zip((self.automatic, not self.automatic), self.choices):
            choice.set(active=selected, color=BLUE if selected else FG)

    def show_modes(self):
        if self.mode_menu.winfo_manager():
            self.mode_menu.place_forget()
            return
        self.mark_mode()
        self.mode_menu.place(in_=self.mode, rely=1, y=self.px(4), relwidth=1)
        self.mode_menu.lift()

    def build_answer(self):
        px = self.px
        page = self.answer_page
        self.empty = Surface(page, bg=BG, bd=0, highlightthickness=0)
        self.empty.bind("<Configure>", self.draw_empty)
        self.prompt = prompt = tk.Frame(page, bg=BG)
        self.answer_tools = tools = tk.Frame(prompt, bg=BG, height=px(23))
        tools.pack(fill="x")
        tools.pack_propagate(False)
        self.return_action = Action(tools, self.back_to_latest, label="回到最新", size=12,
                                    bg=BG, fill=TINT, color=BLUE, hint="继续跟随新问题")
        self.exit_focus = Action(tools, self.toggle_focus, label="退出专注", size=12,
                                 bg=BG, color=BLUE, hint="双击回答或按 Esc 退出专注")
        self.status_label = tk.Label(tools, textvariable=self.status, font=(FONT, -px(12)), width=1,
                                     bg=BG, fg=BLUE, anchor="w", bd=0, pady=0)
        self.status_label.pack(side="left", fill="both", expand=True)
        self.question = reader(prompt, (FONT, -px(15), "bold"))
        self.question_bar = ScrollThumb(self.question, self.scroll_question)
        self.question.pack(fill="x", pady=(px(3), px(8)), padx=(0, px(12)))
        self.question.bind("<Configure>", self.fit_question)
        self.question.bind("<Map>", self.fit_question)
        self.last_question = None
        self.body = tk.Frame(page, bg=BG)
        self.text = reader(self.body, self.font, fg=SOFT)
        self.text.tag_configure("lead", foreground=FG, font=self.lead_font, spacing3=px(10))
        self.text.tag_configure("metric", foreground=ORANGE)
        for widget in (self.text, self.question):
            widget.bind("<Double-Button-1>", self.toggle_focus)
        self.text.configure(spacing2=px(3), spacing3=px(6))
        self.text.pack(fill="both", expand=True, padx=(0, px(10)))
        ScrollThumb(self.text)
        self.user_line = tk.Frame(page, bg="#111f36", padx=px(8), pady=px(3))
        tk.Label(self.user_line, text="我", bg="#111f36", fg=BLUE,
                 font=(FONT, -px(12), "bold")).pack(side="left", anchor="n", padx=(0, px(8)))
        self.user_speech = reader(self.user_line, (FONT, -px(13)), bg="#111f36", height=2)
        self.user_speech.pack(fill="x", expand=True)
        self.last_user_text = ""
        self.empty.pack(fill="both", expand=True)

    def fit_question(self, event=None):
        if not self.question.winfo_ismapped():
            return
        wraps = self.question.compare("1.0 display lineend", "<", "end-1c")
        lines = 2 if wraps and not self.cue_mode and self.answer_page.winfo_height() >= self.px(172) else 1
        if self.question["height"] != lines:
            self.question.configure(height=lines)
        # Tk's first scroll callback can still report the pre-wrap line count.
        self.question.after_idle(self.sync_question_scroll)

    def sync_question_scroll(self):
        self.question.count("1.0", "end", "update", "ypixels")
        self.scroll_question(*self.question.yview())

    def build_settings(self):
        px = self.px
        self.settings = p = tk.Frame(self.content, bg=BG)
        p.columnconfigure(1, weight=1)
        for i, text in enumerate(("回答字号", "不透明度", "窗口置顶", "共享时隐藏")):
            p.rowconfigure(i, weight=1)
            tk.Label(p, text=text, bg=BG, fg=SOFT, font=(FONT, -px(14)), anchor="w").grid(
                row=i, column=0, sticky="w", padx=(0, px(14)))
        controls = tk.Frame(p, bg=BG)
        controls.grid(row=0, column=1, sticky="e")
        for delta, text in [(-1, "A−"), (1, "A+")]:
            Action(controls, lambda d=delta: self.font_size(d), label=text, bg=BG, fill=HOVER).pack(
                side="left", padx=(px(6), 0))
        self.font_label = tk.Label(p, text=str(self.size), fg=FG, bg=BG, font=(FONT, -px(14)))
        self.font_label.grid(row=0, column=1, sticky="w")
        self.percent = tk.Label(p, text=f"{self.opacity.get():.0f}%", fg=FG, bg=BG, font=(FONT, -px(14)))
        self.percent.grid(row=1, column=1, sticky="w")
        slider = tk.Scale(p, from_=50, to=100, orient="horizontal", variable=self.opacity,
                          command=self.change_opacity, showvalue=False, resolution=1, width=px(8), sliderlength=px(16),
                          bg=BLUE, activebackground=FG, highlightthickness=0, troughcolor=BORDER, bd=0,
                          sliderrelief="flat")
        slider.grid(row=1, column=1, sticky="ew", padx=(px(48), 0))
        slider.bind("<ButtonRelease-1>", lambda _: self.save())
        self.pin_button = Action(p, self.toggle_pin, label="置顶", bg=BG, fill=HOVER)
        self.pin_button.grid(row=2, column=1, sticky="e", ipadx=px(18))
        self.capture_label = tk.Label(p, textvariable=self.capture_message, bg=BG, fg=MUTED,
                                      font=(FONT, -px(12)), anchor="w", justify="left")
        self.capture_label.grid(row=3, column=1, sticky="w", padx=(0, px(72)))
        self.privacy_button = Action(p, self.toggle_capture_privacy, label="开启", bg=BG, fill=HOVER)
        self.privacy_button.grid(row=3, column=1, sticky="e", ipadx=px(18))
        self.refresh_toggles()

    def refresh_toggles(self):
        pinned = self.pinned.get()
        self.pin_button.set(label="已置顶" if pinned else "置顶", active=pinned, color=BLUE if pinned else FG)
        self.pin_action.set(icon=self.art["pinned" if pinned else "pin"], hint="取消置顶" if pinned else "窗口置顶")
        hidden = self.capture_excluded.get()
        self.privacy_button.set(label=("已开启" if hidden else "开启") if self.capture_supported else "不支持",
                                active=hidden, color=BLUE if hidden else MUTED)
        self.privacy_action.set(icon=self.art["private" if hidden else "visible"],
                            hint="关闭共享隐藏" if hidden else "共享时隐藏小窗")

    def update_collapse_controls(self):
        self.collapse_button.set(icon=self.art["expand" if self.collapsed else "collapse"],
                                 hint="展开小窗" if self.collapsed else "折叠小窗", active=self.collapsed,
                                 rotation=0 if self.collapsed else self.fold_phase)
        if self.collapsed:
            self.viewport.place_forget()

    def draw_fold(self):
        c, px = self.canvas, self.px
        w, h = c.dimensions()
        bar = self.toolbar_height(h)
        top = px(bar + (6 if h < 380 else 8))
        t = self.fold_phase
        # Cubic ease-in/out, sampled from the same curve in both directions.
        folded = t*t*(3-2*t)
        self.panel.place_configure(y=-top-round((c.winfo_height()-top)*folded))
        self.collapse_button.set(rotation=folded)
        c.delete("fold-light")
        # Follow the eased travel so a short reversal doesn't fire a bright flash.
        pulse = sin(pi*folded)
        if pulse < .12:
            return
        # A blue trail with two bright tips converging under the toolbar.
        radius = min(w-20, self.TOOLBAR_WIDTH) * .48 * pulse
        y = bar + (3 if h < 380 else 4)
        for span, depth, color in ((1, 5, "#10274b"), (.96, 3, "#174fbc"),
                                   (.90, 1.6, "#309aff"), (.78, 1, "#81eaff")):
            r = radius * span
            c.line(w/2-r, y, w/2+r, y, width=max(1, px(depth*pulse)),
                   fill=color, capstyle="round", tags="fold-light")
        if pulse < .35:
            return
        for sign in (-1, 1):
            x = w/2 + sign*radius*(1-folded)*.8
            c.line(x-10*pulse, y, x+10*pulse, y, width=max(1, px(1.6*pulse)),
                   fill="#ddffff", capstyle="round", tags="fold-light")

    @staticmethod
    def toolbar_height(height):
        return 40 if height < 380 else 44

    def layout_toolbar(self, w, h):
        c = self.canvas
        bw = min(self.TOOLBAR_WIDTH, w-6)
        left = (w-bw)//2
        mid = h//2
        c.rounded(left, 0, left+bw, h, 4, BAR, BORDER)
        c.glyph(left+14, mid, image=self.art["drag"])
        c.glyph(left+36, mid, image=self.art["mark"])
        # Keep both text actions accessible down to 380 logical pixels.
        if bw >= 462:
            c.caption(left+50, mid, text="面试伴航", font=(FONT, -13, "bold"), fill=FG, anchor="w")
        compact = bw < 425
        listen_width = 60 if compact else 72
        x = left + (54 if bw < 462 else 110)
        self.px.place(self.listen_action, x=x, y=mid-14, width=listen_width, height=28)
        x += listen_width+5
        cue_width = 37 if compact else 47
        self.px.place(self.cue_action, x=x, y=mid-14, width=cue_width, height=28)
        x += cue_width+3
        actions = (self.split_action, self.copy_action, self.privacy_action, self.pin_action,
                   self.settings_action, self.collapse_button, self.minimize_button, self.close_button)
        step = (left+bw-8-x-12)/len(actions)
        for index, widget in enumerate(actions):
            if index in (2, 5):
                c.line(round(x)+2, mid-7, round(x)+2, mid+7, fill=BORDER)
                x += 6
            self.px.place(widget, x=round(x), y=mid-13, width=round(step)-2, height=26)
            x += step

    def layout(self, event=None):
        c = self.canvas
        w, h = c.dimensions()
        if w < 2:
            return
        c.delete("all")
        if self.collapsed:
            self.layout_toolbar(w, h)
            return
        short = h < 380
        bar = self.toolbar_height(h)
        top = bar + (6 if short else 8)
        nav = 0 if self.focused else (36 if short else 40)
        self.bottom = h - (2 if self.focused else 50 if short else 57)
        self.layout_toolbar(w, bar)
        self.viewport.place(x=0, y=self.px(top), relwidth=1, relheight=1, height=-self.px(top))
        self.panel.place(x=0, relwidth=1, relheight=1, height=self.px(top))
        self.draw_fold()
        c = self.panel
        c.delete("all")
        c.rounded(0, top, w, h, 4, BG, BORDER)
        column = 0
        if self.tab == "分屏" and not self.focused:
            column = min(max(round(w*self.split_ratio), 130), int(w)-248)
        self.layout_navigation(w, top, nav, column)
        available = self.bottom-top-nav-1
        self.px.place(self.content, x=1, y=top+nav+1, width=w-2, height=available)
        self.layout_pages(w-2, available, column)
        self.capture_label.configure(wraplength=self.px(max(120, w-218)))
        if self.focused:
            for widget in (self.voice, self.entry, self.placeholder, self.attach, self.send):
                widget.place_forget()
            self.px.place(self.grip, x=w-13, y=h-14)
        else:
            self.layout_input(w, h)

    def layout_navigation(self, w, top, nav, column):
        c = self.panel
        shown = set()

        def tab(button, x, width, active, label, command, icon=None):
            shown.add(button)
            button.set(active=active, label=label, icon=icon)
            button.command = command
            self.px.place(button, x=x, y=top+4, width=width, height=nav-8)
            if active:
                c.line(x+6, top+nav, x+width-6, top+nav, fill=BLUE)
            return x+width+2

        if nav:
            c.line(1, top+nav, w-1, top+nav, fill=DIVIDER)
            shown.add(self.mode)
            self.px.place(self.mode, x=w-118, y=top+4, width=112, height=nav-8)
        if column:
            c.line(column, top+1, column, top+nav+1, fill=DIVIDER)
            wide = column >= 177
            x = tab(self.history_tab, 7, 88 if wide else 55, self.side == "问题",
                    "面试官问题" if wide else "问题", self.history_tab.command)
            tab(self.tabs["转写文本"], x, 64 if wide else 51, self.side == "转写",
                "转写", lambda: self.show_side("转写"), self.art["chat"] if wide else None)
            room = w-column
            wide = room >= 376
            x = tab(self.tabs["回答"], column+6, 81 if wide else 50, not self.replay.mine,
                    "AI 回答" if wide else "回答", lambda: self.show_reply(False),
                    self.art["spark"] if wide else None)
            x = tab(self.mine_tab, x, 75 if room >= 318 else 39, self.replay.mine,
                    "我的作答" if room >= 318 else "我的", self.mine_tab.command)
            shown.add(self.star_action)
            self.px.place(self.star_action, x=x, y=top+4, width=65 if wide else 28, height=nav-8)
            self.star_wide = wide
            self.update_star()
        elif nav:
            x = tab(self.history_tab, 5, 52, False, "问题", self.history_tab.command)
            for name, label, icon, width in (("回答", "AI 回答", "spark", 75),
                                             ("转写文本", "转写", "chat", 62), ("设置", "设置", "sliders", 59)):
                x = tab(self.tabs[name], x, width, self.tab == name, label,
                        lambda name=name: self.switch(name), self.art[icon])
        for widget in self.nav_widgets:
            if widget not in shown:
                widget.place_forget()

    def transcript_resized(self, event):
        # The Text widget reflows only after its containing frame has resized.
        if self.follow_resize:
            self.transcript.after_idle(lambda: self.transcript.yview_moveto(1))

    def layout_pages(self, w, h, column):
        if column:
            self.px.place(self.separator, x=column-4, y=0, width=7, height=h)
            self.separator.lift()
        else:
            self.separator.place_forget()
        if self.tab == "设置":
            self.px.place(self.settings, x=18, y=6, width=w-36, height=h-12)
        else:
            self.settings.place_forget()
        if column and self.side == "问题":
            self.px.place(self.question_list, x=5, y=5, width=column-10, height=h-10)
        else:
            self.question_list.place_forget()
        if (column and self.side == "转写") or self.tab == "转写文本":
            self.follow_resize = self.transcript.yview()[1] >= .995 or not self.transcript_page.winfo_manager()
            self.px.place(self.transcript_page, x=10, y=8, width=(column or w)-16, height=h-15)
            if self.follow_resize:
                self.transcript.yview_moveto(1)
        else:
            self.transcript_page.place_forget()
        if self.tab in ("分屏", "回答"):
            self.px.place(self.answer_page, x=column, y=7, width=w-column, height=h-14)
        else:
            self.answer_page.place_forget()
        self.user_speech.configure(height=1 if h < 255 else 2)
        if self.answer_page.winfo_manager():
            self.answer_page.after_idle(self.fit_question)

    def layout_input(self, w, h):
        c = self.panel
        c.line(1, self.bottom, w-1, self.bottom, fill=DIVIDER)
        mid = (self.bottom+h)//2
        fh = 34 if h < 380 else 38
        wide = w >= 500
        l, r = (111 if wide else 55), w-15
        self.voice.set(label="听题回答" if wide else "")
        self.px.place(self.voice, x=12, y=mid-fh//2, width=l-19, height=fh)
        self.input_bounds = (l, mid-fh//2, r, mid+fh//2)
        self.input_focused = None
        self.px.place(self.entry, x=l+10, y=mid-12, width=r-l-82, height=24)
        self.px.place(self.attach, x=r-64, y=mid-12, width=26, height=24)
        self.px.place(self.send, x=r-33, y=mid-13, width=28, height=26)
        self.placeholder.configure(text="输入问题或关键词…" if w < 540 else "输入问题或关键词，例如项目经历、ROS2…")
        self.px.place(self.grip, x=w-13, y=h-14)
        self.notice.configure(wraplength=self.px(w-64))
        if self.notice.winfo_manager():
            self.place_notice()
        self.update_input()

    def switch(self, tab, *, cues=False):
        self.mode_menu.place_forget()
        self.return_to_cues = tab == "设置" and self.cue_mode
        changed = self.cue_mode != cues
        self.cue_mode = self.focused = cues
        self.cue_action.set(active=cues, label="全文" if cues else "提词",
                            hint="查看完整回答 · Esc" if cues else "极简提词 · 显示要点和关键数字")
        self.copy_action.set(hint="复制完整回答" if cues else "复制回答")
        self.question.configure(fg=MUTED if cues else FG,
                                font=(FONT, -self.px(13), "normal") if cues else (FONT, -self.px(15), "bold"))
        self.exit_focus.pack_forget()
        self.tab = tab
        if (tab == "回答" or cues) and self.replay.mine:
            self.show_reply(False)
        elif changed and self.answer_id:
            if self.replay.session:
                self.render_replay(refresh_list=False)
            else:
                # A legacy feed may provide the live answer before its first history snapshot.
                self.paint_answer(self.displayed_answer, switched=True)
        if tab in ("回答", "分屏"):
            self.reading_tab = tab
        dual = tab == "分屏" and not cues
        self.split_action.set(active=dual, icon=self.art["joined" if dual else "split"],
                              hint="切回单栏" if dual else "分屏查看问题与回答")
        self.settings_action.set(active=tab == "设置")
        self.layout()
        self.layout_user_speech()

    def toggle_settings(self):
        self.expand()
        if self.tab == "设置":
            self.switch(self.reading_tab, cues=self.return_to_cues)
        else:
            self.switch("设置")

    def toggle_split(self):
        self.expand()
        self.switch("回答" if self.tab == "分屏" and not self.cue_mode else "分屏")
        self.save()

    def update_input(self, *_):
        if self.collapsed or self.focused:
            return
        focused = self.entry.focus_get() == self.entry
        if hasattr(self, "input_bounds") and self.input_focused != focused:
            self.panel.delete("input-border")
            self.panel.rounded(*self.input_bounds, 3, INPUT, "#4488e8" if focused else "#344661",
                               backing=BG, tags="input-border")
            self.input_focused = focused
        if self.draft.get() or focused:
            self.placeholder.place_forget()
        else:
            self.placeholder.place(in_=self.entry, relwidth=1, relheight=1)
            self.placeholder.lift()
        if self.streaming:
            self.send.set(icon=self.art["stop"], fill="#482d3b", hint="停止生成")
        elif self.draft.get().strip():
            self.send.set(icon=self.art["send_on"], fill=PRIMARY, hint="发送问题 · Enter")
        else:
            self.send.set(icon=self.art["send"], fill=TINT, hint="发送问题 · Enter")

    def draw_empty(self, event=None):
        c = self.empty
        w, h = c.dimensions()
        c.delete("all")
        if w < 2:
            return
        show_keys = h >= 135 and w >= 265
        cy = h//2 if show_keys else h//2 + (20 if h >= 80 else 0)
        gap = max(39, min(52, h//4))
        if h >= 80:
            c.glyph(w//2, cy-gap, image=self.art["wave"])
        if self.listening:
            message = "正在收听，识别到问题后自动回答" if self.automatic else "正在收听，听完问题后按 F2"
        else:
            message = "点击「收听」开始听题，或直接输入问题"
        c.caption(w//2, cy, text=message, fill=SOFT, width=self.px(w-24), justify="center",
                      font=(FONT, -14 if w >= 360 else -13))
        if not show_keys:
            return
        x, y = w//2-115, cy+gap-5
        for key, label, length in (("F2", "回答当前问题", 29), ("Enter", "发送提问", 44)):
            c.rounded(x, y-10, x+length, y+10, 2, HOVER, "#324057")
            c.caption(x+length//2, y, text=key, font=("Consolas", -12), fill=SOFT)
            c.caption(x+length+7, y, text=label, fill=MUTED, font=(FONT, -12), anchor="w")
            x += 126

    def place_notice(self):
        self.notice.place_forget()
        self.notice.configure(text=self.notice_message)
        if self.collapsed:
            # Keep the drag handle, expand, minimize and close buttons usable.
            width = self.collapse_button.winfo_x()-self.px(34)
            if self.notice.winfo_reqwidth() > width or self.notice.winfo_reqheight() > self.root.winfo_height():
                self.notice.configure(text=self.notice_message.partition("\n")[0][:9] + "… 展开查看")
            self.notice.place(x=self.px(26), rely=.5, anchor="w", width=width)
        else:
            self.notice.place(relx=.5, y=self.px(self.bottom-6), anchor="s")
        self.notice.lift()

    def notify(self, message, duration=3800):
        if self.notice_job:
            self.root.after_cancel(self.notice_job)
        self.notice_message = message
        self.place_notice()
        self.notice_job = self.root.after(duration, self.notice.place_forget)
