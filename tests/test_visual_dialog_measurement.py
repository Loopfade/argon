"""Dark User-Agent editor with a blinking Android cursor (DIALOG-001)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_native_fields import field_render_errors, ink_metrics
finally:
    sys.path.pop(0)


class DialogMeasurementTests(unittest.TestCase):
    def measure(self, width, *, caret=False, clipped=False):
        height = 100
        pixels = bytearray(bytes((41, 42, 47, 255)) * width * height)
        accent = bytes((178, 197, 255, 255))
        glyph = bytes((227, 226, 233, 255))

        def paint(x, y, length, color):
            start = (width*y + x) * 4
            pixels[start:start+length*4] = color * length

        for y in range(82, 86):
            paint(8, y, width-16, accent)
        if caret:
            for y in range(20, 78):
                paint(8, y, 4, accent)
        # Sparse descenders across three rows can fall below width//35.
        # The cursor must not join them to the main text band.
        for y in range(35, 54 if clipped else 67):
            paint(25, y, 30, glyph)
        if not clipped:
            for y in range(67, 70):
                paint(25, y, 12, glyph)
            for y in range(70, 76):
                paint(25, y, 18, glyph)
        rect = (0, 0, width, height)
        return dict(bounds=rect, density=2, **ink_metrics((width, height, pixels), rect))

    def test_blink_does_not_change_glyph_height_or_mask_clipping(self):
        reference = self.measure(512, caret=True)
        self.assertEqual(reference["ink_px"], self.measure(512)["ink_px"])
        self.assertEqual(field_render_errors(self.measure(544), "dark", reference=reference), [])
        for caret in (True, False):
            with self.subTest(caret=caret):
                actual = self.measure(544, caret=caret, clipped=True)
                errors = field_render_errors(actual, "dark", reference=reference)
                self.assertTrue(any("Вертикально обрезаны" in error for error in errors))
