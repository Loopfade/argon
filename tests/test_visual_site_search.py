"""Regression oracle for clipped native site-search inputs."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_site_search import ink_height, layout_errors
    from android_native_fields import adb_text_chunks, field_value, field_render_errors, ink_metrics
    from android_adapter import Unavailable
finally:
    sys.path.pop(0)


class SiteSearchTests(unittest.TestCase):
    def test_geometry_and_glyph_clipping(self):
        rows = [(0, 0, 240, 48), (0, 60, 240, 108), (0, 120, 240, 168)]
        self.assertEqual(layout_errors(rows, [16, 16, 16], 1), [])
        self.assertTrue(layout_errors(rows, [16, 16, 5], 1))
        self.assertTrue(layout_errors([*rows[:2], (0, 120, 100, 140)], [16, 16, 16], 1))
        with self.assertRaises(Unavailable):
            layout_errors(rows, [0, 16, 16], 1)

    def test_underline_is_not_glyph_evidence(self):
        w, h = 100, 40
        pixels = bytearray(b"\x20\x20\x20\xff" * w*h)
        for y in (35, 36):
            for x in range(w):
                pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\xff"*3
        self.assertEqual(ink_height((w,h,pixels), (0,0,w,h)), 0)
        for y in range(10, 25):
            for x in range(5, 25):
                pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\xff"*3
        self.assertEqual(ink_height((w,h,pixels), (0,0,w,h)), 15)

    def test_literal_percent_s_is_split_not_converted_to_space(self):
        value = "https://example.org/?q=%s&view=long"
        self.assertEqual(adb_text_chunks(value), ["https://example.org/?q=%", "s&view=long"])
        self.assertEqual(adb_text_chunks("a b"), ["a%sb"])
        self.assertEqual(adb_text_chunks("%s%s"), ["%", "s%", "s"])

    def test_hint_is_not_entered_text(self):
        self.assertEqual(field_value({"text": "URL %s", "hint": "URL %s"}), "")
        self.assertEqual(field_value({"text": "https://example.org/?q=%s", "hint": "URL %s"}),
                         "https://example.org/?q=%s")

    def test_caret_alone_does_not_count_as_text(self):
        w, h = 100, 40
        pixels = bytearray(b"\x20\x20\x20\xff" * w*h)
        for y in range(5, 35):
            for x in (4, 5, 6, 7):
                pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\xff"*3
        self.assertEqual(ink_metrics((w,h,pixels), (0,0,w,h))["ink_px"], 0)

    def test_field_pixel_oracle_rejects_clipping_and_low_contrast(self):
        valid = {"density": 1, "bounds": (0, 0, 240, 48),
                 "ink_px": 16, "contrast": 8, "background": [32, 32, 32]}
        self.assertEqual(field_render_errors(valid, "dark", reference=valid), [])
        for change in ({"ink_px": 4}, {"ink_px": 10}, {"contrast": 2},
                       {"background": [245,245,245]}, {"bounds": (0,0,240,15)}):
            self.assertTrue(field_render_errors({**valid, **change}, "dark", reference=valid))
