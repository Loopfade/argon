"""Selection and deterministic UA fixture regression tests."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import subprocess
import shutil
from unittest.mock import patch
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from select_cases import select, ADAPTERS, changed_selection, exact_git_diff, compare_files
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

    def test_webapk_upgrade_is_excluded_even_for_pinned_catalogs_and_retries(self):
        from copy import deepcopy
        from regression_resume import inventory
        old, active = "PWA-003", "PWA-006"
        self.assertNotIn(old, ADAPTERS)
        self.assertNotIn(old, {case["id"] for case in self.catalog["cases"]})
        catalog, plan = deepcopy((self.catalog, self.plan))
        local = next(case for case in catalog["cases"] if case["id"] == active)
        catalog["cases"].append(dict(local, id=old, priority="P0"))
        next(s for s in plan["stages"] if active in s["case_ids"])["case_ids"].insert(0, old)
        with patch("regression_resume.catalog_inputs", return_value=(catalog, plan)):
            ordered, _ = inventory("android")
        self.assertNotIn(old, ordered)
        for mode in ("full", "p0", "changed"):
            result = select(catalog, plan, mode, changed=["pwa.java"], scope="android")
            self.assertNotIn(old, result["case_ids"])
            self.assertIn(active, result["case_ids"])
            self.assertEqual(result["profile"], "targeted")
            if mode == "full":
                self.assertEqual(result["case_ids"], ordered)
        previous = [{"report_id": "old", "results": [
            {"case_id": old, "status": "NOT_RUN"}, {"case_id": active, "status": "FAIL"}]}]
        for c, p in ((catalog, plan), (self.catalog, self.plan)):
            self.assertEqual(select(c, p, "failed", previous=previous)["case_ids"], [active])
            with self.assertRaises(ValueError):
                select(c, p, "targeted", [old])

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
        self.assertEqual(result["mode"], "full")
        self.assertIn("fallback_reason", result)
        result = select(self.catalog, self.plan, "changed", changed=["docs/features/user-agent.md"])
        self.assertIn("UA-003", result["case_ids"])
        self.assertIn("SITE-001", result["case_ids"])
        result = select(self.catalog, self.plan, "changed", changed=["index.html"], scope="android")
        self.assertEqual(result["mode"], "p0")
        self.assertTrue(all(c["target"] == "android" for c in self.catalog["cases"] if c["id"] in result["case_ids"]))

    def test_changed_includes_cross_component_regressions(self):
        for path, case in (
            ("scripts/apply_homepage.py", "EXT-005"),
            ("scripts/apply_toolbar_pinning.py", "SEARCH-001"),
            ("chromium_overlay/chrome/android/java/res/values/argon_toolbar_pinning.xml", "SEARCH-002"),
            ("scripts/apply_phone_extension_toolbar.py", "EXT-005"),
            ("chrome/browser/toolbar_layout.java", "EXT-005"),
            ("chrome/browser/omnibox_layout.java", "EXT-005"),
            ("scripts/apply_site_search_dialog.py", "DIALOG-001"),
            ("scripts/apply_scoped_ca.py", "DIALOG-001"),
            ("scripts/apply_user_agent.py", "DIALOG-001"),
            ("scripts/apply_background_playback.py", "DIALOG-001"),
            ("scripts/apply_external_navigation.py", "DIALOG-001"),
        ):
            with self.subTest(path=path):
                result = select(self.catalog, self.plan, "changed", changed=[path])
                self.assertEqual(result["mode"], "changed")
                self.assertIn(case, result["case_ids"])
                self.assertIn(path, result["reasons"][case])

    def test_android_scope_excludes_browser_and_rejects_browser_targeted(self):
        full = select(self.catalog, self.plan, "full", scope="android")
        self.assertEqual(set(full["case_ids"]),
                         {c["id"] for c in self.catalog["cases"] if c["target"] == "android"})
        self.assertEqual(full["scope"], "android")
        with self.assertRaises(ValueError):
            select(self.catalog, self.plan, "targeted", ["WEB-001"], scope="android")

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_diverged_history_compares_exact_trees(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()
            git("init", "-q")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "Fixture")
            (root / "old.txt").write_text("original")
            git("add", ".")
            git("commit", "-qm", "root")
            ancestor = git("rev-parse", "HEAD")
            (root / "old.txt").write_text("baseline only")
            git("commit", "-qam", "baseline")
            baseline = git("rev-parse", "HEAD")
            git("checkout", "--detach", ancestor)
            (root / "new.txt").write_text("candidate only")
            git("add", ".")
            git("commit", "-qm", "candidate")
            candidate = git("rev-parse", "HEAD")
            expected = {"old.txt": "modified", "new.txt": "added"}
            self.assertEqual({row["filename"]: row["status"]
                              for row in exact_git_diff(baseline, candidate, root=root)}, expected)
            with patch("select_cases.api", return_value={"status": "diverged", "files": []}), \
                    patch("select_cases.exact_git_diff", return_value=[{"filename": "old.txt"}]) as diff:
                self.assertEqual(compare_files({"source_sha": candidate}, {"source_sha": baseline}),
                                 [{"filename": "old.txt"}])
                diff.assert_called_once_with(baseline, candidate)

    def test_changed_without_baseline_requires_full(self):
        files, reason = changed_selection({"source_sha": "a" * 40}, None)
        self.assertIsNone(files)
        self.assertIn("full", reason)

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
