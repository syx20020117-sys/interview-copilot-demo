import struct
import unittest
from pathlib import Path
from unittest.mock import Mock

from interview_copilot.overlay_pixels import Pixels, corner_colors


class OverlayPixelTests(unittest.TestCase):
    def test_saved_geometry_survives_dpi_changes(self):
        for scale in (1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 3):
            px = Pixels(scale)
            for value in (0, 74, 351, 401, 582):
                self.assertEqual(px.logical(px(value)), value)
        self.assertEqual(Pixels(2)(401), 802)

    def test_fractional_scale_rounds_adjacent_edges_together(self):
        px = Pixels(1.25)
        left, right = Mock(), Mock()
        px.place(left, 1, 0, 201, 40)
        px.place(right, 202, 0, 199, 40)
        a, b = left.place.call_args.kwargs, right.place.call_args.kwargs
        self.assertEqual(a["x"] + a["width"], b["x"])

    def test_native_icon_sheet_dimensions(self):
        folder = Path(__file__).resolve().parents[1] / "interview_copilot" / "static"
        for percent in (100, 125, 150, 175, 200, 225, 250, 300):
            name = "overlay.png" if percent == 100 else f"overlay-{percent}.png"
            with (folder / name).open("rb") as f:
                header = f.read(24)
            self.assertEqual(struct.unpack(">II", header[16:24]), (percent*2, percent))

    def test_controls_blend_their_edges_but_window_exterior_stays_clear(self):
        bg, fg, edge = (12, 17, 29), (21, 107, 244), (41, 51, 70)
        button = corner_colors(6, fg, None, bg)
        self.assertEqual(button[0][0], bg)
        self.assertEqual(button[-1][-1], fg)
        self.assertTrue(any(c not in (fg, bg) for row in button for c in row))
        outer = corner_colors(8, bg, edge, None)
        self.assertIsNone(outer[0][0])
        self.assertEqual(outer[-1][-1], bg)
        self.assertTrue(any(c not in (edge, bg, None) for row in outer for c in row))
