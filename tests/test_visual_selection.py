"""Selection and deterministic UA fixture regression tests."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from select_cases import select, ADAPTERS
    from ua_fixture import Fixture
finally:
    sys.path.pop(0)


class SelectCasesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads((ROOT / "tests/visual/cases.json").read_text())
        cls.plan = json.loads((ROOT / "tests/visual/plan.json").read_text())

    def test_full_and_p0(self):
        full = select(self.catalog, self.plan, "full")
        self.assertEqual(full["case_ids"], [key for s in self.plan["stages"] for key in s["case_ids"]])
        self.assertEqual(set(full["unsupported"]), set(full["case_ids"]) - ADAPTERS.keys())
        p0 = select(self.catalog, self.plan, "p0")
        self.assertEqual(set(p0["case_ids"]), {c["id"] for c in self.catalog["cases"] if c["priority"] == "P0"})

    def test_all_android_catalog_cases_have_an_adapter(self):
        android = {case["id"] for case in self.catalog["cases"] if case["target"] == "android"}
        selected = select(self.catalog, self.plan, "targeted", android)
        self.assertEqual(set(selected["case_ids"]), android)
        self.assertEqual(selected["unsupported"], [])
        self.assertTrue({key for key, tool in ADAPTERS.items() if tool == "android"} <= android)

    def test_targeted_order_and_unknown(self):
        chosen = select(self.catalog, self.plan, "targeted", ["WEB-001", "UA-003", "UA-003"])
        self.assertEqual(chosen["case_ids"], ["UA-003", "WEB-001"])
        with self.assertRaises(ValueError):
            select(self.catalog, self.plan, "targeted", ["UNKNOWN"])

    def test_rejects_catalog_duplicates_and_cases_in_the_wrong_target(self):
        duplicate = {**self.catalog, "cases": [*self.catalog["cases"], self.catalog["cases"][0]]}
        with self.assertRaisesRegex(ValueError, "duplicate case"):
            select(duplicate, self.plan, "full")
        stages = list(self.plan["stages"])
        index = next(i for i, stage in enumerate(stages) if stage["case_ids"])
        stage = stages[index]
        wrong_target = "browser" if stage["target"] == "android" else "android"
        stages[index] = {**stage, "target": wrong_target}
        wrong_plan = {**self.plan, "stages": stages}
        with self.assertRaisesRegex(ValueError, "target mismatch"):
            select(self.catalog, wrong_plan, "full")

    def test_retry_legacy_and_diagnostics(self):
        previous = [{"report_id": "old", "results": [
            {"case_id": "UA-005", "status": "FAIL"},
            {"case_id": "WEB-001", "status": "PASS", "diagnostics": {"status": "ERROR"}},
            {"case_id": "WEB-002", "status": "PASS", "diagnostics": None}]}]
        chosen = select(self.catalog, self.plan, "failed", previous=previous)
        self.assertEqual(set(chosen["case_ids"]), {"UA-001", "UA-002", "WEB-001"})

    def test_changed_fallback(self):
        result = select(self.catalog, self.plan, "changed", changed=["unknown-production-file"])
        self.assertEqual(len(result["case_ids"]), len(self.catalog["cases"]))
        result = select(self.catalog, self.plan, "changed", changed=["docs/user-agent.md"])
        self.assertIn("UA-003", result["case_ids"])
        self.assertIn("SITE-001", result["case_ids"])

    def test_local_fixture_records_http_and_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "samples.log"
            with Fixture(log) as port:
                url = f"http://127.0.0.1:{port}"
                request = Request(url + "/", headers={"User-Agent": "TestUA", "Sec-CH-UA-Mobile": "?1"})
                with urlopen(request, timeout=5) as response:
                    self.assertIn(b"Argon UA fixture", response.read())
                request = Request(url + "/sample", data=b'{"ua":"TestUA","width":400}',
                                  headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(rows[0]["ua"], "TestUA")
            self.assertEqual(rows[0]["client_hints"]["sec-ch-ua-mobile"], "?1")
            self.assertEqual(rows[1]["js"]["width"], 400)
