"""Native-pixel drawing for the Tk overlay, whose saved layout uses 96-DPI units."""
from __future__ import annotations

from math import hypot
import sys
import tkinter as tk


def enable_native_dpi():
    """Opt in before Tk creates its first HWND, only on the overlay UI thread."""
    if sys.platform != "win32":
        return
    import ctypes
    user = ctypes.windll.user32
    try:
        # System-aware: Tk 8.6 lays out the window at the primary monitor DPI.
        aware = user.SetThreadDpiAwarenessContext
        aware.argtypes = [ctypes.c_void_p]
        aware.restype = ctypes.c_void_p
        if aware(-2):
            return
    except AttributeError:
        pass
    user.SetProcessDPIAware()


class Pixels:
    def __init__(self, scale=1.0):
        self.scale = scale
        self.corners = {}

    @classmethod
    def for_window(cls, root):
        if sys.platform != "win32":
            return cls()
        import ctypes
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(root.winfo_id()))
        except AttributeError:
            dpi = root.winfo_fpixels("1i")
        return cls((dpi or 96) / 96)

    def __call__(self, units):
        return round(units * self.scale)

    def logical(self, physical):
        return round(physical / self.scale)

    def place(self, widget, x, y, width=None, height=None):
        # Round edges, not sizes, so adjacent panels meet at fractional DPI.
        options = {"x": self(x), "y": self(y)}
        if width is not None:
            options["width"] = self(x+width)-self(x)
        if height is not None:
            options["height"] = self(y+height)-self(y)
        widget.place(**options)


def _blend(a, b, fraction):
    return tuple(round(x+(y-x)*fraction) for x, y in zip(a, b))


def corner_colors(radius, face, border, backing):
    """One quadrant at pixel centres. The colour-key window has a binary outer edge."""
    pixels = []
    for y in range(radius):
        row = []
        for x in range(radius):
            inset = radius - hypot(radius-x-.5, radius-y-.5)
            color = face
            if border:
                color = _blend(border, face, min(1, max(0, inset-.5)))
            if backing is None:
                if inset < 0:
                    color = None
            else:
                color = _blend(backing, color, min(1, max(0, inset+.5)))
            row.append(color)
        pixels.append(row)
    return pixels


class Surface(tk.Canvas):
    """A canvas with logical coordinates and cached, antialiased micro-corners."""

    def __init__(self, parent, **kwargs):
        self.px = parent.winfo_toplevel().px
        super().__init__(parent, **kwargs)

    def dimensions(self):
        return self.winfo_width()/self.px.scale, self.winfo_height()/self.px.scale

    def line(self, *coords, **options):
        return self.create_line(*(self.px(v) for v in coords), **options)

    def glyph(self, x, y, image):
        return self.create_image(self.px(x), self.px(y), image=image)

    def caption(self, x, y, *, font, **options):
        family, size, *style = font
        return self.create_text(self.px(x), self.px(y), font=(family, self.px(size), *style), **options)

    def _tiles(self, radius, face, border, background):
        key = radius, face, border, background
        if key not in self.px.corners:
            def rgb(color):
                return tuple(v//257 for v in self.winfo_rgb(color))

            transparent = background in ("#010203", "systemTransparent")
            pixels = corner_colors(radius, rgb(face), rgb(border) if border else None,
                                   None if transparent else rgb(background))
            tiles = []
            for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                tile = tk.PhotoImage(master=self, width=radius, height=radius)
                for y, row in enumerate(pixels[::dy]):
                    colors = ["#%02x%02x%02x" % c for c in row[::dx] if c is not None]
                    if colors:
                        start = radius-len(colors) if dx == 1 else 0
                        tile.put("{" + " ".join(colors) + "}", to=(start, y))
                tiles.append(tile)
            self.px.corners[key] = tiles
        return self.px.corners[key]

    def rounded(self, x, y, right, bottom, radius, color, border="", *, tags=(), backing=None):
        """Draw pixel-aligned straight edges and four small native-resolution arcs."""
        l, t, r, b = map(self.px, (x, y, right, bottom))
        n = min(self.px(radius), (r-l)//2, (b-t)//2)
        if n < 1:
            return
        face = color or self["bg"]

        def rect(x1, y1, x2, y2, fill):
            self.create_rectangle(x1, y1, x2, y2, fill=fill, outline="", tags=tags)

        rect(l+n, t, r-n, b, face)
        rect(l, t+n, r, b-n, face)
        if border:
            rect(l+n, t, r-n, t+1, border)
            rect(l+n, b-1, r-n, b, border)
            rect(l, t+n, l+1, b-n, border)
            rect(r-1, t+n, r, b-n, border)
        positions = ((l, t), (r-n, t), (l, b-n), (r-n, b-n))
        for (x, y), tile in zip(positions, self._tiles(n, face, border, backing or self["bg"])):
            self.create_image(x, y, image=tile, anchor="nw", tags=tags)
