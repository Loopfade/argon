"""Contract tests for the two manual Android entry points."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/ci"))
try:
    import quick_launch as launch
finally:
    sys.path.pop(0)


class QuickLaunchTests(unittest.TestCase):
    build = {"id": 13, "run_attempt": 2, "created_at": "2026-01-01T00:00:00Z"}

    def test_only_one_local_pr_across_pages(self):
        item = {"number": 7, "head": {"repo": {"full_name": "a/b"}}}
        with patch.object(launch, "api", return_value=[[{"head": {"repo": None}}], [item]]):
            self.assertEqual(launch.current_pr("a/b"), 7)
        for pages in ([[]], [[item], [item]]):
            with patch.object(launch, "api", return_value=pages), self.assertRaises(ValueError):
                launch.current_pr("a/b")

    def test_build_defaults(self):
        for mode in ("full", "p0", "none", "failed"):
            workflow, inputs, build = launch.request("build", 7, mode, "")
            self.assertEqual(workflow, "build-test-branch.yml")
            self.assertEqual(inputs, dict(pr_number="7", regression_mode=mode,
                                          runner="ubuntu-24.04", auto_continue="true"))
            self.assertIsNone(build)

    def test_validate_targeted(self):
        for mode, ids in (("full", "A-001"), ("targeted", ""), ("targeted", "A-1;ls")):
            with self.assertRaises(ValueError):
                launch.request("test", 7, mode, ids)

    def test_active_only(self):
        inputs = dict(pr_number="7", mode="full", case_ids="")
        for marker in ("APK 13", "авто APK 13/2"):
            run = {"display_title": f"Регрессия · PR №7 · {marker} · full",
                   "status": "queued", "html_url": "link"}
            with patch.object(launch, "api", return_value=[{"workflow_runs": [run]}]):
                self.assertEqual(launch.find_run("v", inputs, self.build), "link")
                run["status"] = "completed"
                self.assertIsNone(launch.find_run("v", inputs, self.build))

    def test_single_post(self):
        env = dict(GITHUB_REPOSITORY="a/b", GITHUB_REF="refs/heads/main", GITHUB_RUN_ATTEMPT="1",
                   MODE="targeted", CASES="B-001, A-002,B-001")
        with patch.dict(os.environ, env), patch.object(sys, "argv", ["launch", "test"]), \
                patch.object(launch, "current_pr", return_value=7), \
                patch.object(launch, "latest_run", return_value=self.build), \
                patch.object(launch, "find_run", side_effect=[None, "link", "link"]), \
                patch("subprocess.run") as post:
            post.return_value.stdout = '{"workflow_run_id": 321}'
            launch.main()
            launch.main()
            post.assert_called_once()
            self.assertEqual(json.loads(post.call_args.kwargs["input"]), {"ref": "main", "inputs": {
                "mode": "targeted", "pr_number": "7", "scope": "android", "auto_baseline": "true",
                "build_run_id": "13", "case_ids": "A-002,B-001"}})

    def test_incomplete_inventory_stops_dispatch(self):
        with patch.object(launch, "api", return_value=[{"workflow_runs": [{}] * 1000}]):
            with self.assertRaises(ValueError):
                launch.find_run("v", dict(pr_number="7", mode="full", case_ids=""), self.build)

    def test_quick_build_confirms_exact_child(self):
        env = dict(GITHUB_REPOSITORY="a/b", GITHUB_REF="refs/heads/main",
                   GITHUB_RUN_ATTEMPT="1", MODE="full", CASES="")
        with patch.dict(os.environ, env), patch.object(sys, "argv", ["launch", "build"]), \
                patch.object(launch, "current_pr", return_value=7), patch("subprocess.run") as post:
            post.return_value.stdout = '{"workflow_run_id": 57}'
            launch.main()
            post.assert_called_once()
            self.assertIn("repos/a/b/actions/workflows/build-test-branch.yml/dispatches", post.call_args.args[0])
            self.assertEqual(json.loads(post.call_args.kwargs["input"])["inputs"]["regression_mode"], "full")
