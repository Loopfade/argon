"""Tests for static visual report publication and exact build identity."""
import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("visual_dashboard", ROOT / "tests/visual/publish_dashboard.py")
mod = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    spec.loader.exec_module(mod)
finally:
    sys.path.pop(0)


def fixture():
    case = {"id": "T-001", "title": "Test", "target": "android", "priority": "P0",
            "preconditions": "Test profile", "steps": ["Open"], "expected": ["Ready"]}
    catalog = {"schema_version": 1, "cases": [case]}
    plan = {"schema_version": 1, "stages": [{"id": "01", "title": "Start",
            "target": "android", "case_ids": ["T-001"]}]}
    row = {"number": 1, "status": "PASS", "actual": "Ready", "artifacts": []}
    return {"schema_version": 1, "report_id": "test-run", "source_sha": "a" * 40,
            "created_at": "2026-01-01T00:00:00Z", "target": "android",
            "tool": "android-mcp", "environment": "Emulator", "build_run_id": 42,
            "build_attempt": 2, "apk_arch": "arm64-v8a", "apk_sha256": "b" * 64,
            "profile": "full", "catalog": catalog, "plan": plan,
            "results": [{"case_id": "T-001", "status": "PASS", "actual": "Ready",
                         "steps": [dict(row)], "expectations": [dict(row)]}]}


class VisualDashboardTests(unittest.TestCase):
    def test_real_catalog_has_complete_plan(self):
        folder = ROOT / "tests/visual"
        cases = mod.catalog_index(mod.read_json(folder / "cases.json"),
                                  mod.read_json(folder / "plan.json"))
        self.assertTrue(cases)

    def test_matrix_report_cannot_claim_pass_without_both_positions(self):
        r = fixture()
        r["plan"]["android_toolbar_positions"] = ["top", "bottom"]
        row = r["results"][0]
        with self.assertRaisesRegex(ValueError, "Missing Android toolbar position"):
            mod.validate_report(r, "test-run")
        row["toolbar_positions"] = {
            p: {"status": "PASS", "actual": "Observed", "position_verified": True}
            for p in ("top", "bottom")}
        self.assertEqual(mod.validate_report(r, "test-run"), r)
        for key, value in (("position_verified", False), ("status", "NOT_RUN"), ("status", "FAIL")):
            invalid = copy.deepcopy(r)
            invalid["results"][0]["toolbar_positions"]["bottom"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                mod.validate_report(invalid, "test-run")

    def test_report_requires_exact_apk_and_confirmed_expectations(self):
        r = fixture()
        self.assertEqual(mod.validate_report(r, "test-run"), r)
        for key in ("source_sha", "build_run_id", "build_attempt", "apk_sha256"):
            broken = copy.deepcopy(r)
            broken[key] = None
            with self.assertRaises(ValueError):
                mod.validate_report(broken, "test-run")
        broken = copy.deepcopy(r)
        broken["results"][0]["expectations"][0]["status"] = "NOT_RUN"
        with self.assertRaises(ValueError):
            mod.validate_report(broken, "test-run")
        broken["results"][0]["status"] = "NOT_RUN"
        self.assertEqual(mod.validate_report(broken, "test-run"), broken)

    def test_report_rejects_missing_coverage_and_unsafe_links(self):
        r = fixture()
        r["results"] = []
        with self.assertRaises(ValueError):
            mod.validate_report(r, "test-run")
        r = fixture()
        r["results"][0]["steps"][0]["artifacts"] = ["javascript:alert(1)"]
        with self.assertRaises(ValueError):
            mod.validate_report(r, "test-run")

    def test_build_sha_is_not_inferred_from_workflow_head(self):
        records = mod.build_index({"builds": [
            {"run": {"id": 42, "run_attempt": 2, "head_sha": "c" * 40},
             "source_sha": "a" * 40, "source_verified": True},
            {"run": {"id": 43, "head_sha": "c" * 40},
             "source_sha": "a" * 40, "source_verified": False}]})
        self.assertEqual(records[0]["source_sha"], "a" * 40)
        self.assertEqual(records[0]["attempt"], 2)
        self.assertIsNone(records[1]["source_sha"])

    def test_publish_empty_and_invalid_reports_without_fabricated_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            site, reports = root / "site", root / "reports"
            site.mkdir()
            reports.mkdir()
            (site / "index.html").write_text('<div class="actions"></div>')
            (root / "dashboard.json").write_text('{"builds":[]}')
            (reports / "bad.json").write_text('{}')
            mod.publish(ROOT, site, reports, root / "dashboard.json")
            result = json.loads((site / "visual-tests-data.json").read_text())
            self.assertEqual(result["reports"], [])
            self.assertEqual(len(result["errors"]), 1)
            self.assertIn('href="visual-tests.html"', (site / "index.html").read_text())
            self.assertTrue((site / "visual-tests.html").is_file())
            mod.publish(ROOT, site, reports, root / "dashboard.json")
            self.assertEqual((site / "index.html").read_text().count('href="visual-tests.html"'), 1)
            (reports / "test-run.json").write_text(json.dumps(fixture()))
            mod.publish(ROOT, site, reports, root / "dashboard.json")
            result = json.loads((site / "visual-tests-data.json").read_text())
            self.assertEqual(result["reports"][0]["build_run_id"], 42)
            self.assertEqual(result["reports"][0]["results"][0]["status"], "PASS")

    def test_v2_requires_diagnostics_and_preserves_ui_verdict(self):
        r = fixture()
        r.update(schema_version=2, catalog_sha="c" * 40)
        missing = {"status": "NO_DATA", "coverage": "NONE", "summary": "No collector",
                   "artifacts": [], "findings": []}
        r["diagnostics"] = copy.deepcopy(missing)
        r["results"][0]["diagnostics"] = copy.deepcopy(missing)
        self.assertEqual(mod.validate_report(r, "test-run")["results"][0]["status"], "PASS")
        r["results"][0]["diagnostics"]["status"] = "CLEAN"
        with self.assertRaises(ValueError):
            mod.validate_report(r, "test-run")
