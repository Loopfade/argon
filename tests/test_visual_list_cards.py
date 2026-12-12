"""Exercise the pixel oracle with independent synthetic mutations."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_list_visual import card_metrics
finally:
    sys.path.pop(0)


def scene(*, square=False, bad_gap=False, wrong_fill=False, wrong_inset=False):
    width, height = 180, 160
    bg, fill = (232, 231, 239), (250, 248, 255)
    data = bytearray(bytes((*bg, 255)) * width * height)
    rows = [((16, 15, 164, 75), (48, 30, 80, 46)),
            ((16, 82 if bad_gap else 77, 164, 138), (32 if not wrong_inset else 36, 90, 90, 110))]
    for index, (row, _) in enumerate(rows):
        l, t, r, b = row
        color = (210, 210, 210) if wrong_fill and index else fill
        for y in range(t,b):
            radius = 0 if square and index else (24 if index == 0 and y < (t+b)//2 else 4)
            for x in range(l,r):
                xx = min(x-l, r-1-x)
                yy = min(y-t, b-1-y)
                if xx < radius and yy < radius and (radius-xx-.5)**2+(radius-yy-.5)**2 > radius**2:
                    continue
                offset = (y*width+x)*4
                data[offset:offset+4] = bytes((*color,255))
    return (width, height, bytes(data)), (0, 0, width, height), rows, 1


class CardOracleTests(unittest.TestCase):
    def test_correct_card_geometry_and_color(self):
        self.assertEqual(card_metrics(*scene())["failures"], [])

    def test_square_corner_is_detected(self):
        self.assertTrue(any("скругление" in item for item in card_metrics(*scene(square=True))["failures"]))

    def test_wrong_gap_is_detected(self):
        self.assertTrue(any("промежуток" in item for item in card_metrics(*scene(bad_gap=True))["failures"]))

    def test_shifted_label_is_detected(self):
        self.assertTrue(any("отступ текста" in item for item in card_metrics(*scene(wrong_inset=True))["failures"]))

    def test_wrong_fill_is_detected(self):
        self.assertTrue(any("фон отличается" in item for item in card_metrics(*scene(wrong_fill=True))["failures"]))
