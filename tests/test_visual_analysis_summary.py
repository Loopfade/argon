"""Compact analysis index must not expose raw excerpts or invent results."""
import sys
import json
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from publish_dashboard import collect_analysis_index
    from analysis_summary import log_hint, material_hint, case_hint, target_hint, build_summary, validate_summary, regression_outcome
finally:
    sys.path.pop(0)


class AnalysisSummaryTests(unittest.TestCase):
    def test_log_hints_are_bounded_and_do_not_include_raw_text(self):
        rows = [{"line": i, "step": 1, "categories": ["LEVEL"], "excerpt": "secret-cookie"} for i in range(1, 21)]
        rows.append({"line": 21, "step": 2, "categories": ["CRASH"], "excerpt": "secret-cookie"})
        hint = log_hint(rows, 1, 25, "COMPLETE")
        self.assertEqual(hint["candidate_count"], 21)
        self.assertEqual(hint["examples"][0]["line"], 21)
        self.assertEqual(len(hint["examples"]), 8)
        self.assertTrue(hint["truncated"])
        self.assertNotIn("secret-cookie", str(hint))

    def test_missing_executor_is_visible_without_report(self):
        case = {"id": "T-001", "priority": "P0", "target": "android", "expected": ["Ready"]}
        result = {"case_id": "T-001", "status": "NOT_RUN", "diagnostics": {"status": "NO_DATA"},
                  "expectations": [{"number": 1, "status": "NOT_RUN"}], "not_run_reason": "MISSING_RESULT"}
        target = target_hint("android", None, [case], [result], {"cases": {}}, "APK_NOT_INSTALLED")
        c = {"pr_number": 102, "source_sha": "a"*40, "build_run_id": 42, "build_attempt": 1,
             "apk_sha256": "b"*64, "apk_arch": "arm64-v8a", "apk_artifact_id": 99}
        summary = build_summary({"candidate": c}, "c"*40, {"mode": "full", "case_ids": ["T-001"]},
                                [target], "10", "1", "https://github.com/x/y/actions/runs/10")
        kwargs = dict(run_id="10", attempt="1", pr=102, source_sha="a"*40, build_run_id=42,
                      catalog_sha="c"*40, repository="x/y", server="https://github.com")
        self.assertEqual(validate_summary(summary, [], {"cases": [case]}, **kwargs), summary)
        historical = {"cases": [case, dict(case, id="PWA-003")]}
        self.assertEqual(validate_summary(summary, [], historical, **kwargs), summary)
        historical["cases"].append(dict(case, id="PWA-006"))
        with self.assertRaisesRegex(ValueError, "Incomplete profile"):
            validate_summary(summary, [], historical, **kwargs)
        self.assertEqual(summary["outcome"], "ERROR")
        row = summary["targets"][0]["cases"][0]
        self.assertEqual(row.pop("not_run_reason"), "MISSING_RESULT")
        with self.assertRaises(ValueError):
            validate_summary(summary, [], {"cases": [case]}, **kwargs)
        summary.pop("outcome")  # historical indexes without the derived field remain valid
        self.assertEqual(validate_summary(summary, [], {"cases": [case]}, **kwargs), summary)
        row["not_run_reason"] = "PRECONDITION"
        with self.assertRaises(ValueError):
            validate_summary(summary, [], {"cases": [case]}, **kwargs)
        row["not_run_reason"] = "MISSING_RESULT"
        summary["targets"][0]["cases"][0]["status"] = "PASS"
        with self.assertRaises(ValueError):
            validate_summary(summary, [], {"cases": [case]}, **kwargs)

    def test_outcome_separates_incomplete_from_execution_failure(self):
        for row, expected in (
                ({"status": "PASS"}, "PASS"),
                ({"status": "NOT_RUN"}, "INCOMPLETE"),
                ({"status": "NOT_RUN", "reason": "UNSUPPORTED"}, "INCOMPLETE"),
                ({"status": "NOT_RUN", "not_run_reason": "MISSING_RESULT"}, "ERROR"),
                ({"status": "FAIL"}, "FAIL")):
            with self.subTest(row=row):
                self.assertEqual(regression_outcome([{"cases": [row]}]), expected)

    def test_prioritize_failure_materials(self):
        files = [{"path": "android/A/shot-"+str(i)+".png", "kind": "SCREENSHOT", "bytes": 100} for i in range(20)]
        files += [{"path": "android/A/failure.png", "kind": "SCREENSHOT", "bytes": 200}]
        hint = material_hint({"files": files})
        self.assertEqual(hint["file_counts"]["SCREENSHOT"], 21)
        self.assertEqual(hint["paths"][0]["path"], "android/A/failure.png")
        self.assertTrue(hint["truncated"])

    def test_dashboard_only_indexes_existing_summary_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            data = {"schema_version": 1, "summary_id": "regression-42-1",
                    "run_id": 42, "run_attempt": 1, "pr_number": 102,
                    "build_run_id": 12, "build_attempt": 1, "source_sha": "a"*40, "outcome": "INCOMPLETE"}
            (directory / "regression-42-1.json").write_text(json.dumps(data))
            (directory / "regression-43-1.json").write_text(json.dumps(data))
            indexed = collect_analysis_index(directory)
            self.assertEqual([x["id"] for x in indexed], ["regression-42-1"])
            self.assertEqual(indexed[0]["outcome"], "INCOMPLETE")
