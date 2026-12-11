"""Regression oracle for clipped native site-search inputs."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_site_search import ink_height, layout_errors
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
        pixels = bytearray(b"\\x20\\x20\\x20\\xff" * w*h)
        for y in (35, 36):
            for x in range(w):
                pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\\xff"*3
        self.assertEqual(ink_height((w,h,pixels), (0,0,w,h)), 0)
        for y in range(10, 25):
            for x in range(5, 25):
                pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\\xff"*3
        self.assertEqual(ink_height((w,h,pixels), (0,0,w,h)), 15)
