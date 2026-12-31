"""Regression oracle for clipped native site-search inputs."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    import android_site_search as site
    import android_native_fields as fields
    from android_dialogs import field_evidence_label
    from android_site_search import ink_height, layout_errors
    from android_native_fields import adb_text_chunks, field_value, field_render_errors, ink_metrics
    from android_adapter import Unavailable
finally:
    sys.path.pop(0)


class SiteSearchTests(unittest.TestCase):
    def test_restore_rotation_and_wait_for_stable_original_frame(self):
        for mode in ("free", "lock 0", "lock 3"):
            with self.subTest(mode=mode):
                device = Mock()
                device.shell.side_effect = lambda *args: {
                    ("wm", "size"): "Physical size: 720x1280",
                    ("wm", "user-rotation"): mode,
                }.get(args, "null")
                frame = (1280, 720, None) if mode == "lock 3" else (720, 1280, None)
                wrong = (frame[1], frame[0], None)
                with (patch.object(fields, "decode_frame",
                                   side_effect=[frame, wrong, frame, wrong, frame, frame]) as capture,
                      patch.object(fields.time, "sleep")):
                    original = fields.snapshot_display(device)
                    fields.restore_display(device, original)
                device.shell.assert_any_call("wm", "user-rotation", *mode.split())
                if mode == "free":
                    calls = device.shell.call_args_list
                    self.assertLess(calls.index(call("wm", "user-rotation", "lock", "0")),
                                    calls.index(call("wm", "user-rotation", "free")))
                self.assertEqual(capture.call_count, 6)

    def test_restore_reapplies_lock_after_delayed_landscape_override(self):
        device = Mock()
        locks = 0

        def shell(*args):
            nonlocal locks
            if args == ("wm", "user-rotation", "lock", "0"):
                locks += 1
            if args == ("wm", "user-rotation"):
                return "lock 0" if locks >= 2 else "lock 1"
            return ""

        device.shell.side_effect = shell
        with (patch.object(fields, "decode_frame",
                           side_effect=lambda _: (720, 1280, None) if locks >= 2 else (1280, 720, None)),
              patch.object(fields.time, "sleep"),
              patch.object(fields.time, "monotonic", side_effect=[0, 1, 2, 3, 4, 5, 6, 7, 20])):
            fields.restore_display(device, ({}, None, "lock 0", (720, 1280)))
        self.assertEqual(locks, 2)

    def test_restore_rejects_stuck_landscape_or_wrong_lock(self):
        for mode, frame in (("lock 0", (1280, 720, None)), ("lock 1", (720, 1280, None))):
            with self.subTest(mode=mode):
                device = Mock()
                device.shell.return_value = mode
                with (patch.object(fields, "decode_frame", return_value=frame),
                      patch.object(fields.time, "sleep"),
                      patch.object(fields.time, "monotonic", side_effect=[0, 1, 2, 20])):
                    with self.assertRaises(Unavailable):
                        fields.restore_display(device, ({}, None, "lock 0", (720, 1280)))

    def test_reset_locale_does_not_reopen_landscape_before_restoration(self):
        device = Mock()
        site.locale(device, "", relaunch=False)
        device.launch.assert_not_called()
        device.browser_toolbar.assert_not_called()
        device.disconnect_devtools.assert_called_once_with()
        site.locale(device, "en")
        device.launch.assert_called_once_with()
        device.browser_toolbar.assert_called_once_with()

    def test_only_prepare_profiles_that_will_be_measured(self):
        device = Mock()
        # A missing dialog must still be reported even on the last profile.
        with (patch.object(site, "snapshot_display"), patch.object(site, "restore_display") as restore,
              patch.object(site, "locale") as locale, patch.object(site, "configure_display"),
              patch.object(site, "open_list", side_effect=Unavailable("missing dialog"))):
            events = Mock()
            events.attach_mock(restore, "restore")
            events.attach_mock(device.run.reset_test_profile, "reset")
            with self.assertRaisesRegex(Unavailable, "missing dialog"):
                site.site_search_dialogs(device)
        self.assertEqual(device.prepare.call_count, len(site.PROFILES) - 1)
        self.assertEqual(restore.call_count, len(site.PROFILES))
        self.assertEqual([event[0] for event in events.mock_calls[-2:]], ["reset", "restore"])
        locale.assert_called_once_with(device, "", relaunch=False)
        device.run.reset_test_profile.assert_called_once_with()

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

    def test_sparse_descender_rows_do_not_split_the_glyph_band(self):
        w, h = 100, 60

        def measure(*, gap, caret=False, clipped=False):
            pixels = bytearray(b"\x20\x20\x20\xff" * w*h)
            def paint(y, xs):
                for x in xs:
                    pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\xff"*3
            # The main text band, then sparse descenders. A narrow
            # blinking caret changes the foreground count in the gap.
            for y in range(10, 25 if not clipped else 18):
                paint(y, range(20, 40))
            if not clipped:
                for y in range(25, 25+gap):
                    paint(y, (20, 21, 22, 23))
                for y in range(25+gap, 30+gap):
                    paint(y, range(20, 28))
            if caret:
                for y in range(5, 40):
                    paint(y, (5, 6))
            return ink_metrics((w,h,pixels), (0,0,w,h))["ink_px"]

        self.assertEqual(measure(gap=2), 20)
        self.assertEqual(measure(gap=2, caret=True), 22)
        self.assertEqual(measure(gap=5), 15)
        self.assertEqual(measure(gap=2, clipped=True), 8)
        valid = {"density": 1, "bounds": (0, 0, w, h),
                 "contrast": 8, "background": [32, 32, 32]}
        self.assertEqual(field_render_errors(
            {**valid, "ink_px": measure(gap=2)}, "dark",
            reference={**valid, "ink_px": measure(gap=2, caret=True)}), [])
        self.assertTrue(field_render_errors(
            {**valid, "ink_px": measure(gap=2, clipped=True)}, "dark",
            reference={**valid, "ink_px": measure(gap=2, caret=True)}))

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

    def test_fill_uses_verified_focus_and_literal_percent_chunks(self):
        from android_native_fields import fill_native
        a = Mock()
        value = "https://example.org/?q=%s"
        node = {"text": value, "focused": "true", "hint": "URL"}
        with patch("android_native_fields.focused_field") as focus, \
             patch("android_native_fields.clear_focused") as clear, \
             patch("android_native_fields.read_field", side_effect=[node, node]):
            fill_native(a, "url_input", value, "fill")
        focus.assert_called_once_with(a, "url_input", label="fill")
        clear.assert_called_once_with(a, "url_input", label="fill")
        self.assertEqual([call.args for call in a.shell.call_args_list],
                         [("input", "text", "https://example.org/?q=%"), ("input", "text", "s")])
        a.text.assert_not_called()
        a.wait_keyboard_hidden.assert_called_once()

    def test_missing_input_is_not_a_pass_and_does_not_measure_a_hint(self):
        from android_native_fields import fill_native
        a = Mock()
        hint = {"text": "URL", "hint": "URL", "focused": "true"}
        with patch("android_native_fields.focused_field"), \
             patch("android_native_fields.clear_focused"), \
             patch("android_native_fields.read_field", return_value=hint):
            with self.assertRaises(Unavailable):
                fill_native(a, "url_input", "https://example.org/?q=%s", "fill")
        a.text.assert_called_once_with("https://example.org/?q=%s", via_maestro=True)
        a.hide_keyboard.assert_not_called()

    def test_confirmed_text_lost_after_ime_is_a_failure(self):
        from android_native_fields import fill_native
        from android_adapter import ExpectationFailed
        a = Mock()
        entered = {"text": "abc", "focused": "true"}
        lost = {"text": "URL", "hint": "URL", "focused": "false"}
        with patch("android_native_fields.focused_field"), \
             patch("android_native_fields.clear_focused"), \
             patch("android_native_fields.read_field", side_effect=[entered, lost]):
            with self.assertRaises(ExpectationFailed):
                fill_native(a, "url_input", "abc", "fill")

    def test_scoped_idless_editors_require_unique_known_container(self):
        from android_native_fields import resource_id, field_nodes
        from android_adapter import APP
        def node(parent, name="", kind="android.widget.FrameLayout"):
            return ET.SubElement(parent, "node", {"resource-id": name, "package": APP,
                "class": kind, "bounds": "[0,0][100,50]"})
        tree = ET.Element("hierarchy")
        title = node(tree, APP + ":id/title_text")
        url = node(tree, APP + ":id/url_text")
        name_edit = node(title, kind="android.widget.EditText")
        url_edit = node(url, kind="android.widget.EditText")
        self.assertEqual(resource_id(name_edit, tree, containers=("title_text",)), "@title_text")
        self.assertEqual(resource_id(url_edit, tree, containers=("url_text",)), "@url_text")
        self.assertEqual(field_nodes(tree, "@url_text"), [url_edit])
        with self.assertRaises(Unavailable):
            resource_id(url_edit, tree, containers=("title_text",))
        node(url, kind="android.widget.EditText")
        with self.assertRaises(Unavailable):
            resource_id(url_edit, tree, containers=("url_text",))
        self.assertEqual(len(field_nodes(tree, "@url_text")), 2)

    def test_missing_field_in_confirmed_non_scrollable_modal_is_product_failure(self):
        from android_native_fields import obstructed_site_field, read_field
        from android_adapter import APP, ExpectationFailed
        def node(parent, name, kind="android.widget.FrameLayout", **attrs):
            return ET.SubElement(parent, "node", {"resource-id": APP + ":id/" + name,
                "package": APP, "class": kind, "bounds": "[0,0][100,50]", **attrs})
        tree = ET.Element("hierarchy")
        modal = node(tree, "modal_dialog_view")
        node(modal, "title", text="Add site search")
        body = node(modal, "custom_view_not_in_scrollable")
        node(body, "name_input", "android.widget.EditText")
        node(body, "shortcut_input", "android.widget.EditText")
        node(modal, "positive_button", "android.widget.Button")
        node(modal, "negative_button", "android.widget.Button")
        self.assertTrue(obstructed_site_field(tree, "url_input"))
        self.assertFalse(obstructed_site_field(tree, "name_input"))
        self.assertFalse(obstructed_site_field(tree, "unrelated"))
        a = Mock()
        a.tree.return_value = tree
        a.keyboard_shown.return_value = True
        with self.assertRaises(ExpectationFailed):
            read_field(a, "url_input", scroll=True)
        a.swipe.assert_not_called()
        a.capture.assert_called_once_with("obstruction-url_input")
        with self.assertRaises(ExpectationFailed):
            read_field(a, "url_input", scroll=True, label="ru-dark")
        with self.assertRaises(ExpectationFailed):
            read_field(a, "url_input", scroll=True, label="en-light")
        self.assertEqual([call.args[0] for call in a.capture.call_args_list],
                         ["obstruction-url_input", "ru-dark-obstruction-url_input",
                          "en-light-obstruction-url_input"])
        body.set("scrollable", "true")
        self.assertFalse(obstructed_site_field(tree, "url_input"))
        body.set("scrollable", "false")
        modal.remove(modal.find("./node[@resource-id='" + APP + ":id/positive_button']"))
        self.assertFalse(obstructed_site_field(tree, "url_input"))

    def test_scoped_editor_selector_does_not_break_snapshot_label(self):
        self.assertEqual(field_evidence_label("dialog-ca", "@custom"), "dialog-ca-container-custom")
        self.assertEqual(field_evidence_label("dialog-ua", "url_input"), "dialog-ua-url_input")

    def test_scrolling_targets_only_site_search_modal_not_keyboard(self):
        from android_native_fields import field_scroll_container, read_field
        from android_adapter import APP
        def node(parent, name, package=APP, kind="android.widget.FrameLayout",
                 rect="[10,20][210,220]", scrollable="false"):
            return ET.SubElement(parent, "node", {"resource-id": name, "package": package,
                "class": kind, "bounds": rect, "scrollable": scrollable})
        tree = ET.Element("hierarchy")
        modal = node(tree, APP + ":id/modal_dialog_view")
        body = node(modal, APP + ":id/modal_dialog_scroll_view", scrollable="true")
        node(tree, "ime:id/list", package="ime", rect="[0,220][300,500]", scrollable="true")
        node(tree, APP + ":id/other_scroll", rect="[0,0][300,500]", scrollable="true")
        self.assertIs(field_scroll_container(tree, "url_input"), body)
        import copy
        after = copy.deepcopy(tree)
        field = node(after.find(".//node[@resource-id='" + APP + ":id/modal_dialog_scroll_view']"),
                     APP + ":id/url_input", kind="android.widget.EditText")
        a = Mock()
        a.tree.side_effect = [tree, after]
        self.assertIs(read_field(a, "url_input", scroll=True), field)
        a.shell.assert_called_once_with("input", "swipe", 110, 195, 110, 45, 380)
        a.swipe.assert_not_called()
        body.set("scrollable", "false")
        a = Mock()
        a.tree.return_value = tree
        with self.assertRaises(Unavailable):
            read_field(a, "url_input", scroll=True)
        a.shell.assert_not_called()

    def test_ime_field_shrink_is_not_a_pass_even_with_visible_text(self):
        valid = {"density": 1, "bounds": (0, 0, 240, 48),
                 "ink_px": 16, "contrast": 8, "background": [32, 32, 32]}
        self.assertEqual(field_render_errors(valid, "dark", reference=valid), [])
        for bounds in ((0, 0, 180, 48), (0, 0, 240, 32)):
            self.assertTrue(field_render_errors({**valid, "bounds": bounds}, "dark", reference=valid))

    def test_dense_disconnected_text_is_not_mistaken_for_underline(self):
        w, h = 100, 40
        pixels = bytearray(b"\x29\x2a\x2f\xff" * w*h)
        for y in range(10, 25):
            for x in range(w):
                if x % 5 != 4:
                    pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\xe0\xe2\xe8"
        # Spell-check decoration must not extend the glyph band.
        for y in range(25, 30):
            for x in range(10, 70):
                pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\xff\x20\x20"
        self.assertEqual(ink_metrics((w,h,pixels), (0,0,w,h))["ink_px"], 15)
        # A horizontal line alone remains insufficient evidence.
        pixels = bytearray(b"\x29\x2a\x2f\xff" * w*h)
        for y in range(10, 25):
            for x in range(10, 80):
                pixels[(y*w+x)*4:(y*w+x)*4+3] = b"\xe0\xe2\xe8"
        self.assertEqual(ink_metrics((w,h,pixels), (0,0,w,h))["ink_px"], 0)

    def test_fullscreen_ime_is_not_a_browser_render_sample(self):
        from android_native_fields import fullscreen_ime, verify_field_ime
        from android_adapter import ExpectationFailed
        self.assertTrue(fullscreen_ime("mInFullscreenMode=true"))
        self.assertTrue(fullscreen_ime("mIsFullscreen=true"))
        self.assertFalse(fullscreen_ime("mIsFullscreen=false"))
        a = Mock()
        a.shell.return_value = "mInFullscreenMode=true"
        with self.assertRaises(ExpectationFailed):
            verify_field_ime(a, "url_input", "site-search-landscape")
        a.capture.assert_called_once_with("site-search-landscape-fullscreen-ime")
        with self.assertRaises(Unavailable):
            verify_field_ime(a, "@custom", "dialog-ca")
