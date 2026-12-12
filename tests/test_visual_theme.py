"""Check RGB evidence and expected-independent stability of sampled frames."""
import struct
import sys
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_theme import decode_frame, frame_png, sample_rendered, screen_color, stable_tail
    from android_adapter import Unavailable
finally:
    sys.path.pop(0)


def raw(color, fmt=1):
    return struct.pack("<III", 20, 20, fmt) + bytes((*color, 255)) * 400


class ThemeEvidenceTests(unittest.TestCase):
    def test_same_pixels_are_measured_and_encoded(self):
        color = (232, 231, 239)
        frame = decode_frame(raw(color))
        self.assertEqual(screen_color(frame), color)
        png = frame_png(frame)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        offset = 8
        data = b""
        while offset < len(png):
            length, kind = struct.unpack_from(">I4s", png, offset)
            if kind == b"IDAT":
                data += png[offset+8:offset+8+length]
            offset += 12 + length
        self.assertEqual(zlib.decompress(data), (b"\0" + bytes(color)*20)*20)

    def test_stability_does_not_prefer_expected_color(self):
        black = {"site": (0, 0, 0)}
        white = {"site": (255, 255, 255)}
        self.assertFalse(stable_tail([{"elapsed": 0.1, "colors": black}]*3))
        self.assertFalse(stable_tail([{"elapsed": 2, "colors": black},
                                     {"elapsed": 3, "colors": white}, {"elapsed": 4, "colors": white}]))
        self.assertTrue(stable_tail([{"elapsed": 2, "colors": black}]*3))

    def test_transient_dark_frame_is_kept_but_settled_white_is_measured(self):
        black, white = raw((0, 0, 0)), raw((255, 255, 255))
        device = Mock()
        device.adb.side_effect = [black, white, white, white]
        with patch("android_theme.time.monotonic", side_effect=[0, 0, .1, .6, .7, 1.2, 1.3, 1.8, 1.9]), patch(
                "android_theme.time.sleep"):
            self.assertEqual(sample_rendered(device, "site", {"site": None}), {"site": (255, 255, 255)})
        captures = device.run.capture.snapshot.call_args_list
        self.assertEqual(captures[0].kwargs["png"], frame_png(decode_frame(black)))
        self.assertEqual(captures[1].kwargs["png"], frame_png(decode_frame(white)))
        self.assertEqual(device.observe.call_args.args[1][0]["colors"], {"site": (0, 0, 0)})

    def test_slow_adb_frames_can_still_prove_three_identical_samples(self):
        color = raw((56, 57, 63))
        device = Mock()
        device.adb.side_effect = [color, color, color]
        with patch("android_theme.time.monotonic", side_effect=[0, 0, 4.2, 4.5, 6.7, 7.0, 10.1]), patch(
                "android_theme.time.sleep"):
            self.assertEqual(sample_rendered(device, "system-dark-menu", {"menu": None}),
                             {"menu": (56, 57, 63)})
        self.assertEqual(device.adb.call_count, 3)
        samples = device.observe.call_args.args[1]
        self.assertEqual(len(samples), 3)
        self.assertTrue(stable_tail(samples))

    def test_unsupported_format_is_not_a_color_failure(self):
        with self.assertRaises(Unavailable):
            decode_frame(raw((0, 0, 0), fmt=4))
