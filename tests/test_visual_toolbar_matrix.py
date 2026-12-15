"""Contract tests for the Android toolbar matrix (no device PASS)."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from toolbar_matrix import POSITIONS, aggregate, checked_observation, missing_variant
    from android_omnibox import position_matches
    from android_extension_toolbar import COUNTS, DISPLAY_PROFILES, layout_errors
    from run_regression import Run, ANDROID_ADAPTERS
    from select_cases import select, ADAPTERS
finally:
    sys.path.pop(0)


def observed(status="PASS", *, verified=True):
    return {"status": status, "actual": "fixture evidence", "position_verified": verified,
            "steps": [1], "passed_expectations": [1], "failed_expectation": 1 if status == "FAIL" else None,
            "not_run_reason": "PRECONDITION" if status == "NOT_RUN" else None}


class ToolbarMatrixTests(unittest.TestCase):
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
