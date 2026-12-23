"""Contract tests for the Android toolbar matrix (no device PASS)."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from toolbar_matrix import POSITIONS, aggregate, checked_observation, missing_variant
    from android_omnibox import position_matches
    from android_adapter import APP, Android, ExpectationFailed, Unavailable
    from android_extension_toolbar import (COUNTS, DISPLAY_PROFILES, cleanup_extension_stress,
                                           extension_toolbar_stress, home_extension_geometry,
                                           input_check, layout_errors)
    from run_regression import Run, ANDROID_ADAPTERS
    from select_cases import select, ADAPTERS
finally:
    sys.path.pop(0)


def observed(status="PASS", *, verified=True):
    return {"status": status, "actual": "fixture evidence", "position_verified": verified,
            "steps": [1], "passed_expectations": [1], "failed_expectation": 1 if status == "FAIL" else None,
            "not_run_reason": "PRECONDITION" if status == "NOT_RUN" else None}


class ToolbarMatrixTests(unittest.TestCase):
    def test_extension_stress_cleanup_preserves_product_failure(self):
        device = Mock(spec=Android)
        device.run = Mock(toolbar_position="bottom")
        primary = ExpectationFailed(1, "product")
        with patch("android_extension_toolbar.snapshot_display", return_value={}), \
                patch("android_extension_toolbar.decode_frame", return_value=(720, 1280, b"")), \
                patch("android_extension_toolbar.configure_home_plus", side_effect=primary), \
                patch("android_extension_toolbar.restore_stress_display",
                      side_effect=Unavailable("restore")) as restore:
            with self.assertRaises(ExpectationFailed) as result:
                extension_toolbar_stress(device)
        self.assertIs(result.exception, primary)
        restore.assert_called_once_with(device, {}, (720, 1280))
        device.adb.assert_called_once_with("exec-out", "screencap")
        device.run.mark_isolation_error.assert_called_once()
        device.observe.assert_called_once_with("extension-stress-cleanup-error",
                                               {"reason": "display: Unavailable: restore",
                                                "type": "Unavailable"})
        self.assertEqual(device.shell.call_args_list, [
            call("rm", "-rf", f"/sdcard/Download/argon-EXT-005-bottom-{n:02}")
            for n in range(1, max(COUNTS)+1)])

    def test_extension_cleanup_attempts_every_directory_and_retains_all_errors(self):
        for display_error in (None, Unavailable("restore")):
            with self.subTest(display_error=display_error):
                device = Mock(spec=Android)
                device.run = Mock(toolbar_position="top")
                device.shell.side_effect = [Unavailable("first removal")] + [None] * (max(COUNTS)-2) + [
                    Unavailable("last removal")]
                with patch("android_extension_toolbar.restore_stress_display", side_effect=display_error) as restore:
                    with self.assertRaises(Unavailable) as result:
                        cleanup_extension_stress(device, {}, (720, 1280))
                restore.assert_called_once_with(device, {}, (720, 1280))
                self.assertEqual(result.exception.reason, "MISSING_RESULT")
                self.assertIn("fixture-01: Unavailable: first removal", str(result.exception))
                self.assertIn(f"fixture-{max(COUNTS):02}: Unavailable: last removal", str(result.exception))
                if display_error is not None:
                    self.assertIn("display: Unavailable: restore", str(result.exception))
                    self.assertIs(result.exception.__cause__, display_error)
                self.assertEqual(device.shell.call_args_list, [
                    call("rm", "-rf", f"/sdcard/Download/argon-EXT-005-top-{n:02}")
                    for n in range(1, max(COUNTS)+1)])

    def test_extension_cleanup_success_is_not_an_error(self):
        device = Mock(spec=Android)
        device.run = Mock(toolbar_position="bottom")
        with patch("android_extension_toolbar.restore_stress_display") as restore:
            cleanup_extension_stress(device, {}, (720, 1280))
        restore.assert_called_once_with(device, {}, (720, 1280))
        self.assertEqual(device.shell.call_count, max(COUNTS))

    def test_extension_input_does_not_open_ime_before_common_focus_helper(self):
        device = Mock(spec=Android)
        with patch("android_extension_toolbar.fill_native",
                   side_effect=Unavailable("IME not hidden")) as fill:
            with self.assertRaisesRegex(Unavailable, "IME not hidden"):
                input_check(device, "http://127.0.0.1:8000/", "pins-3-input", [])
        fill.assert_called_once_with(device, "url_bar",
            "http://127.0.0.1:8000/?draft=abcdefghijklmnopqrstuvwxyz0123456789", "pins-3-input")
        device.tap.assert_not_called()
        device.key.assert_not_called()
        device.observe.assert_called_once_with("pins-3-input-phase", {"phase": "fill-native"})

    def test_extension_input_keeps_real_submission_and_passive_ime_check(self):
        device = Mock(spec=Android)
        device.evaluate.return_value = 10
        field = {"text": "http://127.0.0.1:8000/?submitted=20"}
        device.find.return_value = field
        with patch("android_extension_toolbar.fill_native"), \
                patch("android_extension_toolbar.geometry"), \
                patch("android_extension_toolbar.sample_field",
                      return_value={"ink_px": 10, "density": 1, "contrast": 4}), \
                patch("android_extension_toolbar.time.monotonic_ns", return_value=20):
            input_check(device, "http://127.0.0.1:8000/", "pins-1-input", [])
        device.tap.assert_not_called()
        device.replace_text.assert_called_once_with(field, field["text"])
        device.key.assert_called_once_with("KEYCODE_ENTER")
        self.assertIn("performance.timeOrigin !== 10", device.wait_web.call_args.args[0])
        self.assertIn(field["text"], device.wait_web.call_args.args[0])
        device.wait_keyboard_hidden.assert_called_once()
        self.assertEqual(device.observe.call_args_list, [
            call("pins-1-input-phase", {"phase": phase}) for phase in (
                "fill-native", "focused-geometry", "sample-text",
                "submit-address", "settle-ime", "complete")])

    def test_conflicting_failure_is_not_a_valid_observation(self):
        invalid = observed("FAIL")
        result = checked_observation(invalid, 1, 1)
        self.assertEqual(result["status"], "NOT_RUN")
        self.assertEqual(result["not_run_reason"], "MISSING_RESULT")
        self.assertIn("fixture evidence", result["actual"])
        self.assertIn("passed=[1], failed=1", result["actual"])
        valid = {**invalid, "passed_expectations": []}
        self.assertEqual(checked_observation(valid, 1, 1), valid)

    def test_aggregate_requires_both_verified_positions(self):
        for a in ("PASS", "FAIL", "NOT_RUN"):
            for b in ("PASS", "FAIL", "NOT_RUN"):
                with self.subTest(top=a, bottom=b):
                    actual = aggregate({"top": observed(a), "bottom": observed(b)})
                    self.assertEqual(actual["status"], "FAIL" if "FAIL" in (a, b)
                                     else "PASS" if a == b == "PASS" else "NOT_RUN")
        for rows in ({}, {"top": observed()}, {"bottom": observed()},
                     {"top": observed(), "bottom": observed(verified=False)}):
            with self.subTest(rows=rows):
                actual = aggregate(rows)
                self.assertEqual(actual["status"], "NOT_RUN")
                self.assertEqual(actual["not_run_reason"], "MISSING_RESULT")
        with self.assertRaises(ValueError):
            aggregate({"other": observed()})

    def test_only_shared_step_and_expectation_observations_are_aggregated(self):
        top = {**observed("NOT_RUN"), "steps": [1, 2], "passed_expectations": [1, 3]}
        bottom = {**observed("NOT_RUN"), "steps": [1, 3], "passed_expectations": [2, 3]}
        result = aggregate({"top": top, "bottom": bottom})
        self.assertEqual(result["steps"], [1])
        self.assertEqual(result["passed_expectations"], [3])

    def test_all_selected_android_cases_route_to_two_independent_executions(self):
        catalog = json.loads((ROOT / "tests/visual/cases.json").read_text())
        plan = json.loads((ROOT / "tests/visual/plan.json").read_text())
        self.assertEqual(plan["android_toolbar_positions"], list(POSITIONS))
        android = {c["id"] for c in catalog["cases"] if c["target"] == "android"}
        self.assertIn("EXT-005", android)
        pwa = {"PWA-001": "pwa_001", "PWA-002": "pwa_002", "PWA-003": "pwa_003"}
        self.assertEqual(android, set(ANDROID_ADAPTERS) | set(pwa))
        full = select(catalog, plan, "full", scope="android")["case_ids"]
        self.assertEqual(set(full), android)
        for mode, ids in (("p0", []), ("targeted", ["HOME-009", "EXT-005"]),
                          ("changed", [])):
            if mode == "changed":
                chosen = select(catalog, plan, mode, changed=["tests/visual/android_extension_toolbar.py"],
                                scope="android")
            else:
                chosen = select(catalog, plan, mode, explicit=ids, scope="android")
            self.assertTrue(set(chosen["case_ids"]) <= android)
        seen = []

        def execute_cell(child, case, handler):
            self.assertTrue(callable(handler))
            self.assertEqual(child.progress, {})
            self.assertFalse(child.position_verified)
            seen.append((case, child.toolbar_position, child.report_id, child.dir))
            child.progress[case] = observed()
            child.save()

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.installed = run.candidate_ready = True
            with patch.object(Run, "run_android_case", execute_cell), \
                    patch.object(Run, "marker"), patch("run_regression.shutil.copytree"):
                for case in full:
                    run.android_case_matrix(case, pwa)
            self.assertEqual([(c, p) for c, p, _, _ in seen],
                             [(case, position) for case in full for position in POSITIONS])
            self.assertEqual(len({folder for _, _, _, folder in seen}), 2*len(full))
            self.assertEqual({rid for _, _, rid, _ in seen}, {
                "regression-10-1-android-top", "regression-10-1-android-bottom"})
            self.assertEqual(set(run.progress), android)
            for case in full:
                self.assertEqual(run.progress[case]["status"], "PASS")
                self.assertTrue((run.dir / case / "top/progress.json").is_file())
                self.assertTrue((run.dir / case / "bottom/progress.json").is_file())

    def test_budget_between_positions_preserves_evidence_but_not_a_complete_pair(self):
        executed = []

        def execute_cell(child, case, handler):
            executed.append(child.toolbar_position)
            child.progress[case] = observed()
            child.save()

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.installed = run.candidate_ready = True
            run.deadline = 100
            with patch.object(Run, "run_android_case", execute_cell), \
                    patch.object(Run, "marker"), patch("run_regression.time.monotonic", return_value=101):
                self.assertIs(run.android_case_matrix("HOME-009", {}), False)
            self.assertEqual(executed, ["top"])
            self.assertNotIn("HOME-009", run.progress)
            self.assertTrue((run.dir / "HOME-009/top/progress.json").is_file())
            self.assertFalse((run.dir / "HOME-009/bottom").exists())
            self.assertEqual(json.loads((run.dir / "time-budget.json").read_text()),
                             {"next_case": "HOME-009", "reason": "TIME_BUDGET"})

    def test_extension_overflow_respects_pixel_boundaries_at_both_edges(self):
        for density in (1, 1.5, 2.625, 3):
            for focused, minimum in ((False, 48), (True, 96)):
                width = round(minimum * density)
                height = round(24 * density)
                for y in (0, 900 - height):
                    with self.subTest(density=density, focused=focused, y=y):
                        rects = {"url_bar": (0, y, width, y + height),
                                 "pin": (width, y, width + 48, y + height)}
                        def errors(**changes):
                            return layout_errors({**rects, **changes}, (600, 900),
                                                 density, focused=focused)
                        self.assertEqual(errors(), [])
                        self.assertTrue(errors(url_bar=(0, y, width - 1, y + height)))
                        self.assertTrue(errors(url_bar=(0, y, width, y + height - 1)))
                        self.assertTrue(errors(pin=(width - 1, y, width + 47, y + height)))

    def test_home_extension_geometry_requires_visible_pins_without_overlap(self):
        from xml.etree import ElementTree
        for position, y in (("top", 20), ("bottom", 732)):
            device = Mock(spec=Android)
            device.run = Mock(toolbar_position=position)
            device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
            for pin_x, minimum, failure in ((144, 1, None), (None, 1, "ожидалось"),
                                             (200, 1, "overlaps"), (None, 0, None)):
                with self.subTest(position=position, pin_x=pin_x, minimum=minimum):
                    tree = ElementTree.Element("hierarchy")
                    for resource, x in (("optional_toolbar_button", 192),
                                        ("tab_switcher_button", 264), ("menu_button", 312)):
                        ElementTree.SubElement(tree, "node", {
                            "resource-id": APP + ":id/" + resource, "package": APP,
                            "bounds": f"[{x},{y}][{x+48},{y+48}]"})
                    if pin_x is not None:
                        ElementTree.SubElement(tree, "node", {
                            "content-desc": "Fixture", "package": APP,
                            "bounds": f"[{pin_x},{y}][{pin_x+48},{y+48}]"})
                    device.tree.return_value = tree
                    with patch("android_extension_toolbar.decode_frame", return_value=(360, 800, b"")), \
                            patch("android_extension_toolbar.density", return_value=1):
                        if failure:
                            with self.assertRaisesRegex(ExpectationFailed, failure):
                                home_extension_geometry(device, "home", ["Fixture"],
                                                        minimum_visible=minimum, screen=(360, 800))
                        else:
                            self.assertEqual(home_extension_geometry(device, "home", ["Fixture"],
                                             minimum_visible=minimum, screen=(360, 800)),
                                             {"Fixture"} if pin_x is not None else set())

    def test_geometry_rejects_wrong_edge_mid_screen_clipped_and_overlap(self):
        for position, rect in (("top", (5, 10, 100, 50)), ("bottom", (5, 410, 100, 450))):
            self.assertTrue(position_matches(rect, (240, 480), position))
            self.assertFalse(position_matches(rect, (240, 480), "bottom" if position == "top" else "top"))
        for rect in ((5, 220, 100, 260), (5, -1, 100, 40)):
            self.assertFalse(position_matches(rect, (240, 480), "top"))
            self.assertFalse(position_matches(rect, (240, 480), "bottom"))
        base = {"url_bar": (0, 0, 100, 32), "menu": (200, 0, 240, 32)}
        self.assertEqual(layout_errors(base, (240, 480), 1, focused=True), [])
        self.assertTrue(layout_errors({**base, "pin": (80, 0, 120, 32)}, (240, 480), 1))
        self.assertTrue(layout_errors({**base, "pin": (230, 0, 260, 32)}, (240, 480), 1))
        self.assertTrue(layout_errors({**base, "url_bar": (0, 0, 40, 32)}, (240, 480), 1))
        self.assertTrue(layout_errors({**base, "url_bar": (0, 0, 80, 32)}, (240, 480), 1, focused=True))
        self.assertEqual(COUNTS, (0, 1, 3, 5, 10))
        self.assertEqual({cell[0] for cell in DISPLAY_PROFILES}, {320, 360, 412, 600})


if __name__ == "__main__":
    unittest.main()
