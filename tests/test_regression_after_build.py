"""Guard the automatic dispatch request and trust boundary."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("after_build", ROOT / ".github/ci/regression-after-build.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class AndroidCatalogTests(unittest.TestCase):
    def test_catalog_dispatch_matrix(self):
        workflow = (ROOT / ".github/workflows/visual-regression.yml").read_text()
        prepare, jobs = workflow.split("  android_workers:", 1)
        self.assertLess(prepare.index("select_pr_apk.py"), prepare.index("id: catalog"))
        self.assertIn("SOURCE: ${{ steps.select.outputs.sha }}", prepare)
        self.assertIn("PINNED: ${{ steps.resume.outputs.catalog_sha }}", prepare)
        self.assertIn("catalog_sha: ${{ steps.catalog.outputs.sha }}", prepare)
        self.assertIn("ARGON_CATALOG_SHA: ${{ steps.catalog.outputs.sha }}", prepare)
        self.assertNotIn("working-directory:", prepare)
        script = prepare.split("id: catalog", 1)[1].split("run: |", 1)[1].split("\n      - name:", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "outputs"
            env = dict(GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=os.devnull,
                       GITHUB_SHA="b"*40, SOURCE="a"*40, PINNED="")
            for branch in ("main", "fix/test"):
                env["GITHUB_REF"] = "refs/heads/" + branch
                for mode in ("full", "p0", "targeted", "changed", "failed", "resume"):
                    with self.subTest(branch=branch, mode=mode):
                        output.write_text("")
                        subprocess.run(["bash", "-c", script], check=True,
                                       env=dict(env, MODE=mode, PINNED="c"*40 if mode == "resume" else ""))
                        expected = "c" if mode == "resume" else "a" if branch == "main" else "b"
                        self.assertEqual(output.read_text(), "sha=" + expected*40 + "\n")
            for mode in ("resume", "full"):
                bad = dict(env, GITHUB_REF="refs/heads/main", SOURCE="main", MODE=mode)
                self.assertNotEqual(subprocess.run(["bash", "-c", script], env=bad).returncode, 0)
        read, write = jobs.split("  publish:", 1)
        self.assertEqual(read.count("ref: ${{ needs.prepare.outputs.catalog_sha }}"), 2)
        self.assertNotIn("ref: ${{ needs.prepare.outputs.catalog_sha }}", write)
        self.assertNotIn("_regression_catalog", write)


class RegressionAfterBuildTests(unittest.TestCase):
    def setUp(self):
        self.data = {"schema": 1, "repository": "a/b", "build_run_id": 12,
                     "pr_number": 42, "source_sha": "a" * 40, "mode": "p0",
                     "case_ids": "", "baseline_run_id": "", "previous_reports": ""}

    def test_manual_and_auto_dispatch_share_queue_and_active_run(self):
        for workflow in ("quick-test", "regression-after-build"):
            text = (ROOT / f".github/workflows/{workflow}.yml").read_text()
            self.assertIn("group: argon-android-dispatch-main", text)
        run = {"display_title": "Регрессия · PR №42 · APK 12 · p0", "status": "queued"}
        with patch.object(mod, "api", return_value=[{"workflow_runs": [run]}]):
            self.assertEqual(mod.existing(42, 12, 2, request_data=self.data), [run])
            self.assertFalse(mod.existing(42, 12, 2, request_data=dict(self.data, mode="full")))
            run["status"] = "completed"
            self.assertFalse(mod.existing(42, 12, 2, request_data=self.data))
            run["display_title"] = mod.title(42, 12, 2) + " · p0"
            self.assertEqual(mod.existing(42, 12, 2), [run])

    def test_request_modes_and_invalid_inputs(self):
        self.assertEqual(mod.validate_request(self.data, "a/b", 12), self.data)
        for change in ({"mode": "unknown"}, {"case_ids": "UA-001"}, {"source_sha": "main"},
                       {"build_run_id": 13}, {"baseline_run_id": "12"},
                       {"previous_reports": "old"}, {"mode": "targeted"},
                       {"mode": "targeted", "case_ids": "UA-001;$(echo x)"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                mod.validate_request({**self.data, **change}, "a/b", 12)
        self.assertEqual(mod.validate_request({**self.data, "mode": "targeted",
                        "case_ids": "UA-001, UA-001"}, "a/b", 12)["case_ids"], "UA-001")

    def test_only_successful_same_repository_main_build(self):
        run = {"path": mod.BUILD, "head_branch": "main", "event": "workflow_dispatch",
               "status": "completed", "conclusion": "success", "head_repository": {"full_name": "a/b"}}
        self.assertTrue(mod.eligible(run, "a/b"))
        for change in ({"conclusion": "failure"}, {"head_branch": "pr"},
                       {"status": "in_progress"}, {"path": mod.REGRESSION},
                       {"head_repository": {"full_name": "other/repo"}}):
            self.assertFalse(mod.eligible({**run, **change}, "a/b"))

    def test_dedup_title_distinguishes_attempts(self):
        self.assertNotEqual(mod.title(42, 12, 1), mod.title(42, 12, 2))
        with patch.object(mod, "api", return_value=[{"workflow_runs": [
                {"id": 1, "display_title": mod.title(42, 12, 1)},
                {"id": 2, "display_title": mod.title(42, 12, 2)}]}]):
            self.assertEqual([x["id"] for x in mod.existing(42, 12, 2)], [2])

    def test_dispatch_only_once_and_pins_exact_inputs(self):
        run = {"id": 12, "run_attempt": 2, "path": mod.BUILD, "head_branch": "main",
               "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
               "head_repository": {"full_name": "a/b"},
               "display_title": "Тестовая сборка Argon — PR №42 · запуск №3 · регрессия p0",
               "created_at": "2026-01-01T00:00:00Z"}
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            event.write_text(json.dumps({"workflow_run": run}))
            env = {"GITHUB_REPOSITORY": "a/b", "GITHUB_REF": "refs/heads/main",
                   "GITHUB_EVENT_PATH": str(event), "GITHUB_RUN_ATTEMPT": "1"}
            with patch.dict(os.environ, env), patch.object(mod, "api", return_value=run), \
                    patch.object(mod, "read_request", return_value=self.data), \
                    patch.object(mod, "existing", side_effect=[[], [{"id": 99}]]), \
                    patch.object(mod.subprocess, "run") as post:
                mod.dispatch()
                post.assert_called_once()
                body = json.loads(post.call_args.kwargs["input"])
                self.assertEqual(body["ref"], "main")
                self.assertEqual(body["inputs"]["build_run_id"], "12")
                self.assertEqual(body["inputs"]["auto_build_attempt"], "2")
                self.assertEqual(body["inputs"]["expected_source_sha"], "a" * 40)
                self.assertEqual(body["inputs"]["scope"], "android")
            with patch.dict(os.environ, env), patch.object(mod, "api", return_value=run), \
                    patch.object(mod, "read_request", return_value=self.data), \
                    patch.object(mod, "existing", return_value=[{"id": 99}]), \
                    patch.object(mod.subprocess, "run") as post:
                mod.dispatch()
                post.assert_not_called()
            with patch.dict(os.environ, {**env, "GITHUB_RUN_ATTEMPT": "2"}), \
                    patch.object(mod, "api", return_value=run), \
                    patch.object(mod, "read_request", return_value=self.data), \
                    patch.object(mod, "existing", return_value=[]), \
                    patch.object(mod.subprocess, "run") as post:
                with self.assertRaises(RuntimeError):
                    mod.dispatch()
                post.assert_not_called()

    def test_workflows_keep_build_and_regression_separate(self):
        build = (ROOT / mod.BUILD).read_text()
        dispatch = (ROOT / ".github/workflows/regression-after-build.yml").read_text()
        self.assertIn("default: p0", build)
        self.assertIn("name: argon-regression-request", build)
        self.assertNotIn("/dispatches", build)
        self.assertIn("types: [completed]", dispatch)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", dispatch)
        self.assertNotIn("contents: write", dispatch)
        self.assertNotIn("head_sha }}", dispatch)
