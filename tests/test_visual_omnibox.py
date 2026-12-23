"""Synthetic positive/negative controls for the pixel oracle, not device PASS."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_adapter import Android, ExpectationFailed, Unavailable
    from android_omnibox import (check_hidden, check_scrolled, full_scrolled_field,
                                 pill_scores, shifted_rect, verdict)
finally:
    sys.path.pop(0)


def frame(rect, outside, inside=None, glyphs=False):
    width, height = 240, 480
    pixels = bytearray(bytes((*outside, 255)) * width * height)
    if inside is not None:
        l, t, r, b = rect
        for y in range(t + 4, b - 4):
            for x in range(l, r):
                i = (y * width + x) * 4
                color = (255, 255, 255) if glyphs and y == (t + b) // 2 and x % 3 == 0 else inside
                pixels[i:i + 3] = bytes(color)
    return width, height, bytes(pixels)


class OmniboxEvidenceTests(unittest.TestCase):
    def test_pill_and_empty_pill_detected_at_both_edges_in_three_palettes(self):
        for top in (20, 410):
            rect = (35, top, 180, top + 40)
            for outside, inside in (((0, 0, 0), (28, 30, 36)),
                                    ((32, 34, 36), (53, 56, 61)),
                                    ((245, 245, 245), (222, 225, 228))):
                with self.subTest(top=top, outside=outside):
                    for glyphs in (False, True):
                        self.assertEqual(verdict(pill_scores(frame(rect, outside, inside, glyphs), rect)), "pill")
                    self.assertEqual(verdict(pill_scores(frame(rect, outside), rect)), "flat")

    def test_low_contrast_and_clipped_geometry_are_not_evidence(self):
        rect = (35, 20, 180, 60)
        self.assertEqual(verdict(pill_scores(frame(rect, (0, 0, 0), (8, 8, 8)), rect)), "ambiguous")
        with self.assertRaises(Unavailable):
            pill_scores(frame(rect, (0, 0, 0)), (35, -1, 180, 39))

    def test_geometry_follows_native_menu_not_assumed_position(self):
        ref = {"size": (240, 480), "menu": (200, 20, 230, 60), "rect": (35, 20, 180, 60)}
        self.assertEqual(shifted_rect(ref, (200, 410, 230, 450), (240, 480)), (35, 410, 180, 450))
        for menu, size in (((200, 410, 230, 450), (480, 240)), ((200, 410, 230, 430), (240, 480))):
            with self.assertRaises(Unavailable):
                shifted_rect(ref, menu, size)

    def test_ghost_without_native_node_fails_and_ambiguity_is_not_pass(self):
        device = Mock()
        device.matches.return_value = []
        with patch("android_omnibox.control_bounds", return_value=(200, 20, 230, 60)):
            with patch("android_omnibox.sample_pill", return_value="pill"), self.assertRaises(ExpectationFailed):
                check_hidden(device, {"size": (240, 480), "menu": (200, 20, 230, 60)}, "ghost")
            with patch("android_omnibox.sample_pill", return_value="ambiguous"), self.assertRaises(Unavailable):
                check_hidden(device, {"size": (240, 480), "menu": (200, 20, 230, 60)}, "ambiguous")
            with patch("android_omnibox.sample_pill", return_value="flat"):
                check_hidden(device, {"size": (240, 480), "menu": (200, 20, 230, 60)}, "clean")
        device.browser_toolbar.assert_not_called()
        device.tap.assert_not_called()

    def test_extensions_toolbar_on_home_clips_or_covers_pixel_strip(self):
        from xml.etree import ElementTree
        ref = {"size": (360, 800), "menu": (312, 20, 360, 68),
               "rect": (48, 20, 260, 68), "position": "top"}
        device = Mock()
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        device.tree.return_value = ElementTree.fromstring(
            '<hierarchy><node bounds="[160,20][312,68]" '
            'resource-id="app:id/extensions_toolbar_container"/></hierarchy>')
        with patch("android_omnibox.control_bounds", return_value=ref["menu"]), \
                patch("android_omnibox.sample_pill", return_value="flat") as sample:
            check_hidden(device, ref, "partial-ext")
        sample.assert_called_once_with(device, "partial-ext", ref, ref["menu"],
                                       field_rect=(48, 20, 160, 68))
        device.tree.return_value = ElementTree.fromstring(
            '<hierarchy><node bounds="[100,20][312,68]" '
            'resource-id="app:id/extensions_toolbar_container"/></hierarchy>')
        with patch("android_omnibox.control_bounds", return_value=ref["menu"]), \
                patch("android_omnibox.sample_pill") as sample:
            check_hidden(device, ref, "full-ext")
        sample.assert_not_called()
        device.capture.assert_called_with("full-ext")

    def test_both_positions_pass_only_at_the_selected_edge(self):
        for position, menu, other in (("top", (200, 20, 230, 60), (200, 410, 230, 450)),
                                     ("bottom", (200, 410, 230, 450), (200, 20, 230, 60))):
            device = Mock()
            device.matches.return_value = []
            ref = {"size": (240, 480), "menu": menu, "position": position}
            with self.subTest(position=position), patch("android_omnibox.sample_pill", return_value="flat"):
                with patch("android_omnibox.control_bounds", return_value=menu):
                    check_hidden(device, ref, "correct")
                with patch("android_omnibox.control_bounds", return_value=other), \
                        self.assertRaisesRegex(ExpectationFailed, "не сохранила выбранное положение"):
                    check_hidden(device, ref, "wrong")

    def test_scrolled_native_field_is_allowed_at_either_selected_edge(self):
        from xml.etree import ElementTree
        device = Mock()
        device.evaluate.return_value = True
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        renderer = Mock()
        renderer.decode_frame.return_value = (240, 480, b"")
        renderer.frame_png.return_value = b"png"
        with patch.dict(sys.modules, {"android_theme": renderer}):
            for position, rect in (("top", "[35,20][180,60]"), ("bottom", "[35,410][180,450]")):
                device.tree.return_value = ElementTree.fromstring(
                    f'<hierarchy><node bounds="{rect}" resource-id="app:id/url_bar" '
                    'class="android.widget.EditText"/></hierarchy>')
                check_scrolled(device, "scrolled", position=position)
                with self.assertRaises(ExpectationFailed):
                    check_scrolled(device, "wrong-edge", position="bottom" if position == "top" else "top")
            device.tree.return_value = ElementTree.fromstring("<hierarchy/>")
            with self.assertRaises(ExpectationFailed):
                check_scrolled(device, "scrolled-missing", position="bottom")
            device.evaluate.return_value = False
            with self.assertRaises(Unavailable):
                check_scrolled(device, "scroll-changed", position="bottom")

    def test_scrolled_role_dialog_is_precondition_not_product_failure(self):
        from xml.etree import ElementTree
        device = Mock()
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        clean = ElementTree.fromstring('<hierarchy><node bounds="[35,410][180,450]" '
            'resource-id="app:id/url_bar" class="android.widget.EditText"/></hierarchy>')
        dialog = ElementTree.fromstring('<hierarchy><node package="com.android.permissioncontroller" '
            'text="Set Argon Test as your default browser app?" bounds="[0,0][100,100]"/></hierarchy>')
        renderer = Mock()
        renderer.decode_frame.return_value = (240, 480, b"")
        renderer.frame_png.return_value = b"png"
        with patch.dict(sys.modules, {"android_theme": renderer}):
            for screens in ([dialog], [clean, dialog]):
                with self.subTest(screens=screens):
                    device.tree.side_effect = screens
                    with self.assertRaises(Unavailable) as error:
                        check_scrolled(device, "scrolled", position="bottom")
                    self.assertEqual(error.exception.reason, "PRECONDITION")

    def test_scrolled_geometry_rejects_clipping_at_both_edges(self):
        reference = {"field": (35, 25, 180, 55), "menu": (200, 20, 230, 60)}
        for top in (20, 410):
            toolbar = (0, top, 240, top + 40)
            menu = (200, top, 230, top + 40)
            with self.subTest(top=top):
                self.assertTrue(full_scrolled_field((35, top+5, 180, top+35), toolbar, menu, reference))
                for rect in ((35, top-5, 180, top+25), (35, top+5, 180, top+20),
                             (35, top+9, 180, top+39), (35, top+15, 180, top+45), None):
                    self.assertFalse(full_scrolled_field(rect, toolbar, menu, reference))
        with self.assertRaises(Unavailable):
            full_scrolled_field((35, 25, 180, 55), None, reference["menu"], reference)

    def test_missing_menu_cannot_hide_clipping_or_prove_success(self):
        ref = {"field": (35, 25, 180, 55), "menu": (200, 20, 230, 60)}
        for top in (20, 410):
            toolbar = (0, top, 240, top + 40)
            for y, h in ((-10, 30), (5, 15), (20, 30)):
                field = (35, top + y, 210, top + y + h)
                self.assertFalse(full_scrolled_field(field, toolbar, None, ref))
            with self.assertRaises(Unavailable):
                full_scrolled_field((35, top, 210, top + 40), toolbar, None, ref)

    def test_missing_positive_control_does_not_pass(self):
        device = Mock()
        device.matches.return_value = []
        with patch("android_omnibox.control_bounds", return_value=(200, 20, 230, 60)), \
                patch("android_omnibox.sample_pill") as sample, self.assertRaises(Unavailable):
            check_hidden(device, None, "no-reference")
        sample.assert_not_called()

    def test_missing_controls_or_visible_native_field_do_not_pass(self):
        device = Mock()
        device.matches.return_value = []
        with patch("android_omnibox.control_bounds", return_value=None), self.assertRaises(ExpectationFailed):
            check_hidden(device, {}, "missing")
        with patch("android_omnibox.control_bounds", return_value=(200, 20, 230, 60)), \
                patch("android_omnibox.sample_pill") as sample, self.assertRaises(ExpectationFailed):
            device.matches.return_value = [Mock()]
            check_hidden(device, {}, "visible")
        sample.assert_not_called()


if __name__ == "__main__":
    unittest.main()
