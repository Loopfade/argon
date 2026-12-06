"""Regression selection must not infer the source of a historical APK from main."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("select_pr_apk", ROOT / "tests/visual/select_pr_apk.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class RegressionSelectionTests(unittest.TestCase):
    def setUp(self):
        self.run = {"id": 12, "run_number": 3, "path": mod.WORKFLOW, "head_branch": "main",
                    "event": "workflow_dispatch", "status": "completed", "run_attempt": 2}
        self.source = {"schema": 1, "workflow": mod.WORKFLOW, "repository": "a/b",
                       "run_id": 12, "run_number": 3, "pr_number": 42, "sha": "a" * 40}

    def test_pinned_source(self):
        self.assertEqual(mod.valid_source(self.source, self.run, "a/b", 42), self.source)
        with self.assertRaises(ValueError):
            mod.valid_source(self.source, self.run, "a/b", 43)
        with self.assertRaises(ValueError):
            mod.valid_source({**self.source, "run_id": 99}, self.run, "a/b", 42)

    def test_select_final_only_or_signed(self):
        final = {"name": mod.FINAL, "id": 1}
        signed = {"name": "Argon-arm64-" + "a" * 40 + "-" + "b" * 64, "id": 2}
        self.assertEqual(mod.artifact_for_run(self.run, [final, signed]), final)
        self.assertEqual(mod.artifact_for_run(self.run, [signed]), signed)
        with self.assertRaises(ValueError):
            mod.artifact_for_run(self.run, [final, final])
        with self.assertRaises(ValueError):
            mod.artifact_for_run({**self.run, "status": "in_progress"}, [final])

    def test_workflow_manual_and_split_permissions(self):
        text = (ROOT / ".github/workflows/visual-regression.yml").read_text()
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("build_run_id:", text)
        self.assertIn("baseline_run_id:", text)
        read, write = text.split("  publish:\n", 1)
        self.assertIn("runs-on: ubuntu-24.04-arm", read)
        self.assertLess(read.index("run-on-arm64.sh"), read.index("run_regression.py browser"))
        self.assertNotIn("contents: write", read)
        self.assertIn("contents: write", write)
        self.assertNotIn("_regression_source", write)
