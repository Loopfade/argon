"""Deterministic worker assignment and fail-closed aggregation contracts."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    import regression_workers as workers
    from toolbar_matrix import aggregate
    import select_cases
    from select_cases import select
finally:
    sys.path.pop(0)


CATALOG = json.loads((ROOT / "tests/visual/cases.json").read_text())
PLAN = json.loads((ROOT / "tests/visual/plan.json").read_text())
SHA = "a" * 40


class CatalogSelectionTests(unittest.TestCase):
    def test_controller_does_not_filter_remote_cases_by_local_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "identity.json").write_text('{"candidate": {}}')
            env = {"ARGON_CATALOG_SHA": SHA, "GITHUB_SHA": "b"*40,
                   "GITHUB_STEP_SUMMARY": str(root / "summary"), "GITHUB_OUTPUT": str(root / "output")}
            with patch.dict(os.environ, env), patch.object(select_cases, "ADAPTERS", {}), \
                    patch.object(select_cases, "catalog_inputs", return_value=(CATALOG, PLAN)) as inputs, \
                    patch.object(sys, "argv", ["select_cases", "--root", tmp, "--mode", "full"]):
                select_cases.main()
            inputs.assert_called_once_with(SHA)
            selection = workers.read(root / "selection.json")
            self.assertNotIn("unsupported", selection)
            self.assertIn("browser=true", (root / "output").read_text())
            self.assertIn("android=true", (root / "output").read_text())
            self.assertEqual(set(selection["case_ids"]), {row["id"] for row in CATALOG["cases"]})


def verified(status="PASS"):
    return {"status": status, "actual": "fixture",
            "steps": [1], "passed_expectations": [1], "position_verified": True,
            "failed_expectation": 1 if status == "FAIL" else None,
            "not_run_reason": None}


class WorkerTests(unittest.TestCase):
    def test_full_and_p0_have_exact_disjoint_assignments(self):
        for profile, expected in (("full", 8), ("p0", 4)):
            selection = select(CATALOG, PLAN, profile, scope="all")
            chosen = workers.ordered_android(CATALOG, PLAN, selection)
            shards = workers.assignments(CATALOG, PLAN, selection)
            self.assertEqual(len(shards), expected)
            self.assertEqual(shards, workers.assignments(CATALOG, PLAN, selection))
            flat = [key for shard in shards for key in shard["case_ids"]]
            self.assertCountEqual(flat, chosen)
            self.assertEqual(len(set(flat)), len(flat))
            for shard in shards:
                self.assertEqual(shard["case_ids"], [key for key in chosen if key in shard["case_ids"]])
            if {"CA-002", "CA-004"} <= set(chosen):
                self.assertTrue(any({"CA-002", "CA-004"} <= set(s["case_ids"]) for s in shards))
            self.assertFalse(any(key.startswith("WEB-") for key in flat))

    def test_targeted_threshold_and_pinned_policies(self):
        ordered = workers.ordered_android(CATALOG, PLAN, select(CATALOG, PLAN, "full"))
        previous = copy.deepcopy(PLAN)
        previous["android_worker_policy"].update(full=4, p0=2)
        for size, limit in ((4, 4), (23, 4), (24, 8)):
            chosen = select(CATALOG, PLAN, "targeted", explicit=ordered[:size], scope="android")
            self.assertEqual(len(workers.assignments(CATALOG, PLAN, chosen)), limit)
            self.assertEqual(len(workers.assignments(CATALOG, previous, chosen)), limit // 2)
        previous["android_worker_policy"]["full"] = 9
        with self.assertRaises(ValueError):
            workers.assignments(CATALOG, previous, chosen)

    def test_measured_load_balance(self):
        weights = PLAN["android_worker_policy"]["weights"]
        for mode in ("full", "p0"):
            shards = workers.assignments(CATALOG, PLAN, select(CATALOG, PLAN, mode))
            loads = [sum(weights.get(key, 1) for key in s["case_ids"]) for s in shards]
            lower_bound = max(max(weights.get(key, 1) for s in shards for key in s["case_ids"]),
                              (sum(loads) + len(loads) - 1) // len(loads))
            self.assertLessEqual(max(loads), lower_bound + 1)

    def test_targeted_legacy_and_browser_only(self):
        small = select(CATALOG, PLAN, "targeted", explicit=["EXT-005", "HOME-009"], scope="android")
        self.assertEqual(len(workers.assignments(CATALOG, PLAN, small)), 2)
        one = select(CATALOG, PLAN, "targeted", explicit=["EXT-005"], scope="android")
        self.assertEqual(len(workers.assignments(CATALOG, PLAN, one)), 1)
        browser = select(CATALOG, PLAN, "targeted", explicit=["WEB-001"], scope="all")
        self.assertEqual(workers.assignments(CATALOG, PLAN, browser), [])
        legacy = {key: value for key, value in PLAN.items() if key != "android_worker_policy"}
        self.assertEqual(len(workers.assignments(CATALOG, legacy, small)), 1)
        bad = copy.deepcopy(PLAN)
        bad["android_worker_policy"]["affinity"].append(["CA-002", "EXT-005"])
        with self.assertRaises(ValueError):
            workers.assignments(CATALOG, bad, small)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.downloads = Path(self.temp.name) / "downloads"
        self.downloads.mkdir()
        (self.root / "candidate").mkdir(parents=True)
        apk = self.root / "candidate/test.apk"
        apk.write_bytes(b"fixture APK")
        self.identity = {"candidate": {"apk_sha256": hashlib.sha256(apk.read_bytes()).hexdigest()},
                         "baseline": None}
        workers.write(self.root / "identity.json", self.identity)
        self.selection = select(CATALOG, PLAN, "targeted", explicit=["HOME-009", "EXT-005"], scope="android")
        workers.write(self.root / "selection.json", self.selection)
        env = patch.dict(os.environ, {"GITHUB_RUN_ID": "50", "GITHUB_RUN_ATTEMPT": "1",
                                      "ARGON_PWA_PERMISSIONS_FIXTURE": "fixture"})
        env.start()
        self.addCleanup(env.stop)
        catalog = patch.object(workers, "catalog_data", return_value=(CATALOG, PLAN))
        catalog.start()
        self.addCleanup(catalog.stop)
        self.manifest = workers.make_manifest(self.root, self.root, SHA)
        self.digest = workers.sha256(self.root / workers.MANIFEST)

    def create_worker(self, index, *, finished=True, status="PASS", tamper=None):
        worker = self.manifest["workers"][index]
        local = Path(self.temp.name) / worker["id"]
        shutil.copytree(self.root, local)
        workers.prepare_worker(local, self.root, SHA, self.digest, worker["id"])
        case = worker["case_ids"][0]
        if finished:
            raw = {case: aggregate({"top": verified(), "bottom": verified(status)})}
        else:
            raw = {}
            workers.write(local / "android/time-budget.json", {"next_case": case, "reason": "TIME_BUDGET"})
        workers.write(local / "android/progress.json", {"installed": True, "cases": raw})
        log = local / "android/logcat.txt"
        log.write_text(f"ARGON_VISUAL report=r case={case} event=BEGIN\n"
                       + (f"ARGON_VISUAL report=r case={case} event=END\n" if finished else "FATAL EXCEPTION\n"))
        evidence = local / "android" / case / "top/evidence"
        evidence.mkdir(parents=True)
        (evidence / "frame.png").write_bytes(b"fixture")
        (evidence / "never-copy.apk").write_bytes(b"fixture")
        workers.finish_worker(local, "success")
        artifact = self.downloads / f"{workers.ARTIFACT}-1-{worker['id']}"
        artifact.mkdir()
        shutil.copyfile(local / workers.RECEIPT, artifact / workers.RECEIPT)
        shutil.copytree(local / "android", artifact / "android")
        if tamper:
            tamper(artifact, case)
        return case

    def flatten_worker(self, index):
        worker = self.manifest["workers"][index]
        folder = self.downloads / f"{workers.ARTIFACT}-1-{worker['id']}"
        for path in folder.iterdir():
            path.rename(self.downloads / path.name)
        folder.rmdir()

    def test_single_worker_download_is_flattened(self):
        self.selection = select(CATALOG, PLAN, "targeted", explicit=["EXT-005"], scope="android")
        workers.write(self.root / "selection.json", self.selection)
        self.manifest = workers.make_manifest(self.root, self.root, SHA)
        self.digest = workers.sha256(self.root / workers.MANIFEST)
        case = self.create_worker(0)
        self.flatten_worker(0)
        self.assertEqual(workers.merge(self.root, self.downloads, self.root, SHA, self.digest), "success")
        self.assertEqual(workers.read(self.root / "android/progress.json")["cases"][case]["status"], "PASS")

    def test_flattened_partial_download_preserves_missing_worker(self):
        case = self.create_worker(1)
        self.flatten_worker(1)
        self.assertEqual(workers.merge(self.root, self.downloads, self.root, SHA, self.digest), "failure")
        self.assertEqual(set(workers.read(self.root / "android/progress.json")["cases"]), {case})
        ledger = workers.read(self.root / "reports/worker-ledger.json")["workers"]
        self.assertEqual(ledger[0]["outcome"], "MISSING_ARTIFACT")

    def test_flattened_receipt_must_still_match_manifest(self):
        self.create_worker(0)
        self.flatten_worker(0)
        receipt = workers.read(self.downloads / workers.RECEIPT)
        receipt["manifest_sha256"] = "0" * 64
        workers.write(self.downloads / workers.RECEIPT, receipt)
        with self.assertRaisesRegex(ValueError, "Wrong worker receipt"):
            workers.merge(self.root, self.downloads, self.root, SHA, self.digest)

    def test_mixed_flat_and_nested_download_rejected(self):
        self.create_worker(0)
        self.create_worker(1)
        self.flatten_worker(0)
        with self.assertRaisesRegex(ValueError, "Unexpected flattened worker artifact"):
            workers.merge(self.root, self.downloads, self.root, SHA, self.digest)

    def test_merge_complete_results_and_boundaries(self):
        a = self.create_worker(0)
        b = self.create_worker(1, status="FAIL")
        self.assertEqual(workers.merge(self.root, self.downloads, self.root, SHA, self.digest), "success")
        progress = workers.read(self.root / "android/progress.json")
        self.assertTrue(progress["installed"])
        self.assertEqual(progress["cases"][a]["status"], "PASS")
        self.assertEqual(progress["cases"][b]["status"], "FAIL")
        self.assertEqual(list(progress["cases"]), self.selection["case_ids"])
        self.assertTrue((self.root / "android" / a / "top/evidence/frame.png").is_file())
        self.assertFalse((self.root / "android" / a / "top/evidence/never-copy.apk").exists())
        self.assertEqual((self.root / "android/logcat.txt").read_text().count(workers.BOUNDARY), 2)
        self.assertEqual(len(workers.read(self.root / "reports/worker-ledger.json")["workers"]), 2)

    def test_missing_and_partial_are_not_fabricated_pass(self):
        case = self.create_worker(0, finished=False)
        self.assertEqual(workers.merge(self.root, self.downloads, self.root, SHA, self.digest), "failure")
        progress = workers.read(self.root / "android/progress.json")
        self.assertTrue(progress["installed"])
        self.assertEqual(progress["cases"], {})
        self.assertTrue((self.root / "android" / case / "top/evidence/frame.png").is_file())
        ledger = workers.read(self.root / "reports/worker-ledger.json")
        self.assertEqual(ledger["workers"][1]["outcome"], "MISSING_ARTIFACT")

    def test_wrong_receipt_and_case_rejected(self):
        def tamper(artifact, case):
            path = artifact / workers.RECEIPT
            row = workers.read(path)
            row["manifest_sha256"] = "0"*64
            workers.write(path, row)
        self.create_worker(0, tamper=tamper)
        with self.assertRaisesRegex(ValueError, "Wrong worker receipt"):
            workers.merge(self.root, self.downloads, self.root, SHA, self.digest)

    def test_unassigned_result_rejected(self):
        def tamper(artifact, case):
            path = artifact / "android/progress.json"
            row = workers.read(path)
            row["cases"]["HOME-001"] = row["cases"][case]
            workers.write(path, row)
        self.create_worker(0, tamper=tamper)
        with self.assertRaisesRegex(ValueError, "Unexpected or duplicate Android result"):
            workers.merge(self.root, self.downloads, self.root, SHA, self.digest)

    def test_manifest_and_apk_are_checked_before_worker_execution(self):
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            workers.prepare_worker(self.root, self.root, SHA, "0"*64, "worker-1")
        (self.root / "candidate/test.apk").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Pinned APK digest mismatch"):
            workers.prepare_worker(self.root, self.root, SHA, self.digest, "worker-1")
        self.assertEqual(workers.read(self.root / "selection.json"), self.selection)

    def test_workflow_fanout_is_read_only_and_single_aggregate(self):
        workflow = (ROOT / ".github/workflows/visual-regression.yml").read_text()
        read, _ = workflow.split("  publish:\n", 1)
        self.assertIn("needs: [prepare, android_workers]", read)
        self.assertIn("fail-fast: false", read)
        self.assertIn("max-parallel: 8", read)
        self.assertIn("fromJSON(needs.prepare.outputs.matrix)", read)
        self.assertIn("!cancelled() && needs.prepare.result == 'success'", read)
        self.assertNotIn("actions: write", read)
        self.assertNotIn("contents: write", read)
        self.assertNotIn("secrets.", read)
        self.assertEqual(read.count("regression_report.py generate"), 1)
        self.assertEqual(read.count("regression_resume.py create"), 1)


if __name__ == "__main__":
    unittest.main()
