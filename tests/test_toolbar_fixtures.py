"""Offline checks for HOME-009 and EXT-005."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    import android_home
    import android_omnibox as omnibox
    import android_settings
    import android_theme
    import android_extension_toolbar as extensions
    from android_omnibox import full_scrolled_field, MissingScrollMenu
    from regression_report import check_failures
    from android_adapter import Android, APP, ExpectationFailed, Unavailable
    from android_extension_toolbar import choose_fixture_folder
finally:
    sys.path.pop(0)


DIRECTORY = "argon-EXT-005-top-09"


def picker(crumb="Download", enabled="false", y=700):
    return ET.fromstring(f"""
        <hierarchy>
          <node resource-id="ui:id/breadcrumb_text" text="{crumb}" bounds="[0,0][300,50]"/>
          <node resource-id="android:id/title" text="{DIRECTORY}" bounds="[0,{y}][300,{y+50}]"/>
          <node text="USE THIS FOLDER" bounds="[0,800][600,900]" enabled="{enabled}"/>
        </hierarchy>""")


class ToolbarFixtures(unittest.TestCase):
    def test_home_restart_package(self):
        self.assertEqual(android_home.APP, APP)

    def device(self, trees):
        device = Mock(spec=Android)
        device.matches.side_effect = Android.matches.__get__(device)
        device.tree.side_effect = trees
        return device

    @staticmethod
    def extension_menu(number, *, offset=0, scrollable="true", duplicate=False):
        # Run 74: only a 72 px RecyclerView was exposed in landscape.
        row = f"""
            <node resource-id="ui:id/extensions_menu_item_primary_action" bounds="[76,286][836,358]">
              <node resource-id="ui:id/extensions_menu_item_title"
                    text="Argon pin fixture {number:02}" bounds="[164,{308+offset}][820,{346+offset}]"/>
              <node resource-id="ui:id/extensions_menu_item_context_menu" bounds="[836,286][932,358]"/>
            </node>"""
        return ET.fromstring(f"""
            <hierarchy>
              <node text="Argon pin fixture 03" bounds="[0,0][80,50]"/>
              <node resource-id="ui:id/extensions_menu_main_page" bounds="[44,68][980,620]">
                <node resource-id="ui:id/extensions_menu_items"
                      class="androidx.recyclerview.widget.RecyclerView"
                      scrollable="{scrollable}" bounds="[44,286][980,358]">
                  {row}{row if duplicate else ""}
                </node>
              </node>
            </hierarchy>""")

    def test_extension_row_search_uses_narrow_list_and_same_tree(self):
        # Eight small gestures are not a sufficient coverage guarantee.
        trees = [self.extension_menu(1 + i // 5, offset=i % 5) for i in range(10)]
        target = self.extension_menu(3)
        device = self.device(trees + [target])
        with patch.object(extensions.time, "sleep"):
            tree, row = extensions.find_extension_row(device, "Argon pin fixture 03")
        self.assertIs(tree, target)
        self.assertEqual(row.get("text"), "Argon pin fixture 03")
        self.assertEqual(device.shell.call_count, 10)
        for call in device.shell.call_args_list:
            self.assertEqual(call.args, ("input", "swipe", 512, 351, 512, 293, 250))

    def test_extension_row_reverses_at_edge_and_never_uses_unrelated_match(self):
        edge = self.extension_menu(10)
        target = self.extension_menu(3)
        device = self.device([edge] * 6 + [target])
        with patch.object(extensions.time, "sleep"):
            tree, row = extensions.find_extension_row(device, "Argon pin fixture 03")
        self.assertIs(tree, target)
        self.assertEqual(row.get("text"), "Argon pin fixture 03")
        self.assertEqual(device.shell.call_args.args, ("input", "swipe", 512, 293, 512, 351, 250))
        for bad in (self.extension_menu(3, duplicate=True),
                    self.extension_menu(1, scrollable="false")):
            device = self.device([bad, bad])
            with self.assertRaises(Unavailable):
                extensions.find_extension_row(device, "Argon pin fixture 03")
            device.tap_node.assert_not_called()
            device.observe.assert_called_once()
            device.capture.assert_called_once()

    def test_extension_row_search_continues_past_run_75_limit(self):
        # Both run 75 searches were still advancing at observation 48.
        # Reproduce slow scrolling (six/eight frames per extension) and
        # require reaching the final target without a premature reversal.
        for samples_per_row in (6, 8):
            with self.subTest(samples_per_row=samples_per_row):
                trees = [self.extension_menu(number, offset=offset)
                         for number in range(1, 10) for offset in range(samples_per_row)]
                target = self.extension_menu(10)
                device = self.device(trees + [target])
                with patch.object(extensions.time, "sleep"):
                    tree, row = extensions.find_extension_row(device, "Argon pin fixture 10")
                self.assertIs(tree, target)
                self.assertEqual(row.get("text"), "Argon pin fixture 10")
                self.assertEqual(device.shell.call_count, len(trees))
                self.assertGreater(device.shell.call_count, 47)
                for call in device.shell.call_args_list:
                    self.assertEqual(call.args, ("input", "swipe", 512, 351, 512, 293, 250))

    def test_extension_search_title_gap_is_not_a_scroll_edge(self):
        trees = []
        for offset in range(6):
            tree = self.extension_menu(2)
            primary = tree.find(".//node[@resource-id='ui:id/extensions_menu_item_primary_action']")
            title = primary.find("node[@resource-id='ui:id/extensions_menu_item_title']")
            primary.remove(title)
            # Other controls keep moving while no title is visible.
            button = primary.find("node[@resource-id='ui:id/extensions_menu_item_context_menu']")
            button.set("bounds", f"[836,{286+offset}][932,358]")
            trees.append(tree)
        target = self.extension_menu(3)
        device = self.device(trees + [target])
        with patch.object(extensions.time, "sleep"):
            tree, row = extensions.find_extension_row(device, "Argon pin fixture 03")
        self.assertIs(tree, target)
        self.assertEqual(row.get("text"), "Argon pin fixture 03")
        self.assertEqual(device.shell.call_count, 6)
        for call in device.shell.call_args_list:
            self.assertEqual(call.args, ("input", "swipe", 512, 351, 512, 293, 250))

    def test_extension_search_budget_exhaustion_is_not_a_list_edge(self):
        device = self.device([self.extension_menu(1, offset=i) for i in range(6)])
        with (patch.object(extensions, "EXTENSION_MENU_SCAN_LIMIT", 6),
              patch.object(extensions.time, "sleep")):
            with self.assertRaisesRegex(Unavailable, "Исчерпан бюджет") as error:
                extensions.find_extension_row(device, "Argon pin fixture 10")
        self.assertEqual(error.exception.reason, "PRECONDITION")
        self.assertEqual(device.shell.call_count, 5)
        self.assertTrue(all(call.args[3] > call.args[5] for call in device.shell.call_args_list))
        device.observe.assert_called_once()
        self.assertEqual(len(device.observe.call_args.args[1]["samples"]), 6)
        device.capture.assert_called_once()

    def test_context_uses_matching_row_context_button(self):
        tree = self.extension_menu(3)
        device = self.device([tree])
        with patch.object(extensions, "open_menu"):
            extensions.open_context(device, "Argon pin fixture 03")
        self.assertEqual(device.tree.call_count, 1)
        self.assertEqual(device.tap_node.call_args.args[0].get("resource-id"),
                         "ui:id/extensions_menu_item_context_menu")

    def test_restore_stress_display_requires_original_physical_frame(self):
        # Exercise the actual snapshot contract shared with SEARCH-004.
        source = Mock()
        source.shell.side_effect = lambda *args: {
            ("wm", "size"): "Physical size: 720x1280",
            ("wm", "user-rotation"): "lock 0",
            ("settings", "get", "system", "font_scale"): "1.0",
        }.get(args, "0")
        with patch("android_native_fields.decode_frame", return_value=(720, 1280, b"")):
            original = extensions.snapshot_display(source)
        for succeeds in (True, False):
            with self.subTest(succeeds=succeeds):
                clock = 0.
                device = self.device([ET.Element("hierarchy")])
                device.shell.return_value = "1.0"

                def advance(seconds):
                    nonlocal clock
                    clock += seconds

                def frame(_):
                    return (*( (720, 1280) if succeeds and clock >= 3 else (1280, 720)), b"")

                with (patch.object(extensions, "restore_display") as restore,
                      patch.object(extensions, "decode_frame", side_effect=frame),
                      patch.object(extensions, "time") as timer):
                    timer.monotonic.side_effect = lambda: clock
                    timer.sleep.side_effect = advance
                    if succeeds:
                        extensions.restore_stress_display(device, original, (720, 1280))
                        self.assertGreaterEqual(clock, 4.5)
                    else:
                        with self.assertRaisesRegex(Unavailable, "Не восстановлены"):
                            extensions.restore_stress_display(device, original, (720, 1280))
                        device.observe.assert_called_once()
                    restore.assert_called_once_with(device, original)
                    locks = [call.args for call in device.shell.call_args_list
                             if call.args[:3] == ("wm", "user-rotation", "lock")]
                    self.assertEqual(locks, [("wm", "user-rotation", "lock", "0")] * 2)

    def prepare_display(self, frame, *, profile=extensions.DISPLAY_PROFILES[-1],
                        position="top", scale=None, position_error=None, write_error=None):
        device = Mock(spec=Android)
        device.run = Mock(toolbar_position=position)
        device.observe.side_effect = write_error
        clock = 0.
        locks = []

        def advance(seconds):
            nonlocal clock
            clock += seconds

        def shell(*args, **kwargs):
            if args == ("wm", "density"):
                return "Physical density: 320"
            if args[:3] == ("wm", "user-rotation", "lock"):
                locks.append((clock, args[-1]))
            if args == ("settings", "get", "system", "font_scale"):
                return scale or profile[3]
            return ""

        device.shell.side_effect = shell
        with (patch.object(extensions, "time") as timer,
              patch.object(extensions, "theme_settings"),
              patch.object(extensions, "select_position", side_effect=position_error) as position_check,
              patch.object(extensions, "decode_frame") as decode):
            timer.monotonic.side_effect = lambda: clock
            timer.sleep.side_effect = advance
            decode.side_effect = lambda _: (*frame(clock, len(locks), position_check.called), b"")
            self.display_device = device
            self.locks = locks
            self.position_check = position_check
            return extensions.display_cell(device, profile)

    def test_landscape_recovers_lost_and_transient_rotation(self):
        # Run 73: portrait throughout on top, a single 0.854 s landscape interval below.
        for position in ("top", "bottom"):
            def frame(now, locks, checked):
                if locks >= 2 or (position == "bottom" and now < .854):
                    return 1200, 720
                return 720, 1200

            with self.subTest(position=position):
                screen = self.prepare_display(frame, position=position)
                self.assertEqual(screen, (1200, 720))
                self.assertEqual([rotation for _, rotation in self.locks], ["1", "1"])
                self.position_check.assert_called_once_with(self.display_device, position, select=False)
                self.display_device.shell.assert_any_call("wm", "size", "720x1200")
                self.display_device.shell.assert_any_call("settings", "put", "system",
                                                         "accelerometer_rotation", "0")
                history = self.display_device.observe.call_args.args[1]
                self.assertGreaterEqual(history["samples"][-1]["elapsed"] - self.locks[-1][0], 1.5)

    def test_display_rejects_wrong_size_rotation_font_and_late_drift(self):
        for name, frame, scale in (
                ("portrait", lambda *_: (720, 1200), None),
                ("wrong width", lambda *_: (1212, 720), None),
                ("wrong height", lambda *_: (1200, 800), None),
                ("unstable", lambda now, *_: (1200 + int(now * 2) % 2, 720), None),
                ("transient", lambda now, *_: (1200, 720) if now < .854 else (720, 1200), None),
                ("after settings", lambda now, locks, checked: (720, 1200) if checked else (1200, 720), None),
                ("font", lambda *_: (1200, 720), "1.0"),
                ("missing font", lambda *_: (1200, 720), "null")):
            with self.subTest(name=name):
                with self.assertRaises(Unavailable) as error:
                    self.prepare_display(frame, scale=scale)
                self.assertEqual(error.exception.reason, "PRECONDITION")
                self.assertLessEqual(len(self.locks), 3)
                label, evidence = self.display_device.observe.call_args.args
                self.assertEqual(label, "stress-600-landscape-system_default-1_3-display")
                self.assertTrue(evidence["samples"])
                self.assertEqual(self.position_check.called, name == "after settings")

    def test_display_evidence_error_preserves_position_failure(self):
        primary = ExpectationFailed(2, "wrong toolbar position")
        with self.assertRaises(ExpectationFailed) as result:
            self.prepare_display(lambda *_: (1200, 720), position_error=primary,
                                 write_error=OSError("read-only"))
        self.assertIs(result.exception, primary)
        self.position_check.assert_called_once()
        self.display_device.run.mark_isolation_error.assert_called_once()
        with self.assertRaises(Unavailable) as missing:
            self.prepare_display(lambda *_: (1200, 720), write_error=OSError("read-only"))
        self.assertEqual(missing.exception.reason, "MISSING_RESULT")
        self.display_device.run.mark_isolation_error.assert_called_once()

    def test_portrait_profiles_wait_without_relocking(self):
        for profile in extensions.DISPLAY_PROFILES[:-1]:
            with self.subTest(profile=profile):
                size = (profile[0] * 2, 1600)
                screen = self.prepare_display(lambda *_: size, profile=profile)
                self.assertEqual(screen, size)
                self.assertEqual([rotation for _, rotation in self.locks], ["0"])
                self.assertGreaterEqual(self.display_device.adb.call_count, 4)

    def test_stress_measurements_reject_portrait_before_judging_controls_or_ink(self):
        device = self.device([ET.Element("hierarchy"), ET.Element("hierarchy")])
        device.run = Mock(toolbar_position="bottom")
        with (patch.object(extensions, "decode_frame", return_value=(720, 1200, b"")),
              patch.object(extensions, "frame_png", return_value=b"")):
            for focused in (False, True):
                with self.assertRaises(Unavailable):
                    extensions.geometry(device, "site", [], focused=focused, screen=(1200, 720))
        with (patch.object(extensions, "fill_native"),
              patch.object(extensions, "geometry") as geometry,
              patch.object(extensions, "sample_field", return_value={"frame": [720, 1200]}),
              self.assertRaises(Unavailable)):
            extensions.input_check(device, "url", "landscape", [], screen=(1200, 720))
        self.assertEqual(geometry.call_args.kwargs["screen"], (1200, 720))
        device.key.assert_not_called()

    def test_scroll_before_selecting_obscured_row(self):
        device = self.device([picker(y=790), picker(), picker(DIRECTORY, "true")])
        choose_fixture_folder(device, DIRECTORY)
        device.swipe.assert_called_once()
        self.assertEqual(device.tap_node.call_count, 2)
        self.assertEqual(device.tap_node.call_args_list[0].args[0].get("bounds"), "[0,700][300,750]")
        self.assertIn("visibilityState", device.wait_web.call_args.args[0])

    def test_refuse_wrong_folder_or_disabled_button(self):
        for tree in (picker("other", "true"), picker(DIRECTORY)):
            with self.subTest(tree=tree):
                device = self.device([picker()] + [tree] * 4)
                with self.assertRaises(Unavailable):
                    choose_fixture_folder(device, DIRECTORY)
                device.tap_node.assert_called_once()
                device.wait_web.assert_not_called()

    def test_select_only_visible_part_of_matching_tile(self):
        tree = picker(y=790)
        row = tree[1]
        tree.remove(row)
        tile = ET.SubElement(tree, "node", {"resource-id": "ui:id/item_root",
                                            "clickable": "true", "bounds": "[0,760][300,860]"})
        tile.append(row)
        device = self.device([tree, picker(DIRECTORY, "true")])
        choose_fixture_folder(device, DIRECTORY)
        device.shell.assert_called_once_with("input", "tap", 150, 780)
        device.tap_node.assert_called_once()

    def test_scrolled_pixels_include_toolbar_padding_without_menu(self):
        for position, y in (("top", 48), ("bottom", 1072)):
            a = Mock()
            a.evaluate.return_value = True
            field = (144, y + 12, 688, y + 100)
            toolbar = (0, y, 720, y + 112)
            controls = {"url_bar": field, "toolbar": toolbar, "menu_button": None,
                        "location_bar": (32, y, 688, y + 112)}
            a.matches.return_value = [ET.Element("node", bounds=f"[144,{y+12}][688,{y+100}]")]
            reference = {"size": (720, 1280), "field": (160, y + 12, 328, y + 100)}
            with (patch.object(omnibox, "require_no_browser_prompt"),
                  patch.object(android_theme, "decode_frame", return_value=reference["size"]),
                  patch.object(android_theme, "frame_png"),
                  patch.object(omnibox, "control_bounds", side_effect=lambda a, t, k: controls[k]),
                  patch.object(omnibox, "sample_pill", return_value="pill") as sample):
                omnibox.check_scrolled(a, "test", position=position, reference=reference)
                self.assertEqual(sample.call_args.kwargs["field_rect"], (144, y, 688, y + 112))

    def test_pin_cleanup_only_after_possible_change(self):
        for available in (False, True):
            a = Mock()
            a.run.isolation_error = False
            control = ET.Element("node", checked="false", clickable="true")
            reads = [(None, control)] if available else []
            reads.append(Unavailable("switch missing"))
            with (patch.object(extensions, "foreground_fixture"),
                  patch.object(android_settings, "switch_control", side_effect=reads),
                  patch.object(android_home, "restore_toolbar_pin") as restore,
                  self.assertRaisesRegex(Unavailable, "switch missing")):
                extensions.check_pinned_extensions(a, "url", [])
            self.assertEqual(restore.call_count, int(available))
            self.assertEqual(a.tap_node.call_count, int(available))
            a.run.mark_isolation_error.assert_not_called()

    def test_expanded_field_requires_calibrated_geometry(self):
        for y in (48, 1072):
            toolbar = (0, y, 720, y + 112)
            location = (32, y, 688, y + 112)
            reference = {"field": (160, y, 328, y + 112)}
            field = (144, y, 688, y + 112)
            with self.assertRaises(MissingScrollMenu):
                full_scrolled_field(field, toolbar, None, reference)
            self.assertTrue(full_scrolled_field(field, toolbar, None, reference, location=location))
            for invalid in ((144, y, 688, y + 100), (144, y, 700, y + 112), (144, y, 200, y + 112)):
                self.assertFalse(full_scrolled_field(invalid, toolbar, None, reference, location=location))

    def test_targeted_not_run_blocks_success_without_reclassifying_case(self):
        cases = [{"case_id": "HOME-009", "status": "NOT_RUN", "not_run_reason": "PRECONDITION"},
                 {"case_id": "EXT-005", "status": "NOT_RUN"}]
        summary = {"selected_ids": ["HOME-009", "EXT-005"], "targets": [{"cases": cases}]}
        self.assertEqual(check_failures(dict(summary, mode="full")), [])
        self.assertEqual(check_failures(dict(summary, mode="targeted")),
                         ["HOME-009 (NOT_RUN, PRECONDITION)", "EXT-005 (NOT_RUN)"])
        for case in cases:
            self.assertEqual(case["status"], "NOT_RUN")
            case["status"] = "PASS"
        self.assertEqual(check_failures(dict(summary, mode="targeted")), [])

    def test_pinned_home_measures_toolbar_when_menu_collapses(self):
        for y in (48, 1072):
            tree = ET.fromstring(f"""
                <hierarchy>
                  <node resource-id="ui:id/toolbar" bounds="[0,{y}][720,{y+112}]"/>
                  <node resource-id="ui:id/location_bar" bounds="[32,{y}][688,{y+112}]"/>
                  <node resource-id="ui:id/url_bar" bounds="[144,{y}][688,{y+112}]"/>
                </hierarchy>""")
            ref = {"field": (160, y, 328, y+112), "menu": (624, y, 720, y+112)}
            before = (0, y, 720, y+112)
            android_home.check_pinned_home(self.device([tree]), before, ref)
            with self.assertRaises(ExpectationFailed):
                android_home.check_pinned_home(self.device([tree]), (0, y+5, 720, y+117), ref)
            tree.remove(tree[-1])
            with self.assertRaises(ExpectationFailed):
                android_home.check_pinned_home(self.device([tree]), before, ref)

    def test_site_without_shortcut_needs_control_and_enabled_menu_action(self):
        tree = ET.fromstring("""
            <hierarchy>
              <node resource-id="ui:id/url_bar" bounds="[160,48][352,160]"/>
              <node resource-id="ui:id/tab_switcher_button" bounds="[448,48][544,160]"/>
              <node resource-id="ui:id/menu_button" bounds="[544,48][640,160]"/>
            </hierarchy>""")
        menu = ET.fromstring("""
            <hierarchy><node resource-id="ui:id/app_menu_list" bounds="[20,40][600,900]">
              <node text="New tab" enabled="true" bounds="[40,60][550,150]"/>
            </node></hierarchy>""")
        with patch.object(extensions, "decode_frame", return_value=(640, 1600, b"")), \
                patch.object(extensions, "frame_png", return_value=b""), \
                patch.object(extensions, "density", return_value=2):
            for allowed, enabled in ((False, True), (True, False), (True, True)):
                menu[0][0].set("enabled", str(enabled).lower())
                device = self.device([tree, menu])
                device.run = Mock(toolbar_position="top")
                if allowed and enabled:
                    extensions.geometry(device, "site", [], allow_menu_action=True)
                else:
                    with self.assertRaises(ExpectationFailed):
                        extensions.geometry(device, "site", [], allow_menu_action=allowed)
                if allowed:
                    device.dismiss_native_popup.assert_called_once_with("app_menu_list")
