"""Guard the automatic dispatch request and trust boundary."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("after_build", ROOT / ".github/ci/regression-after-build.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class AndroidCatalogTests(unittest.TestCase):
    def test_auto_catalog_matches_objects_not_commit_ids(self):
        spec = importlib.util.spec_from_file_location("apk_selector", ROOT / "tests/visual/select_pr_apk.py")
        selector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(selector)
        source = "a" * 40
        trees = {source: {"tests": "tests", ".github": "github"},
                 "tests": {"visual": "v", "android": "a"},
                 "github": {"workflows": "flows"}, "flows": {"visual-regression.yml": "w"}}

        def read(path):
            entries = trees[path.split("/")[-1]]
            return {"tree": [{"path": k, "sha": v} for k, v in entries.items()]}

        for local in (["v", "a", "w"], ["old"], ["v", "old"], ["v", "a", "old"]):
            with self.subTest(local=local), patch.object(selector, "api", side_effect=read), \
                    patch.object(selector.subprocess, "check_output", side_effect=local):
                if "old" in local:
                    with self.assertRaisesRegex(ValueError, "ветки PR"):
                        selector.check_android_catalog(source)
                else:
                    selector.check_android_catalog(source)


class RegressionAfterBuildTests(unittest.TestCase):
    def setUp(self):
        self.data = {"schema": 1, "repository": "a/b", "build_run_id": 12,
                     "pr_number": 42, "source_sha": "a" * 40, "mode": "p0",
                     "case_ids": "", "baseline_run_id": "", "previous_reports": ""}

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
