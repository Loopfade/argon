import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("cleanup_dashboard_runs",
    Path(__file__).resolve().parents[1] / ".github/ci/cleanup-dashboard-runs.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class DashboardRetentionTest(unittest.TestCase):
    def test_retains_recent_active_and_protected(self):
        runs = [dict(id=i, created_at=f"2026-01-{i:02d}", path=".github/workflows/update-dashboard.yml",
                     status="completed", conclusion="success") for i in range(1, 31)]
        runs[0]["status"] = "in_progress"
        runs[1]["conclusion"] = "failure"
        self.assertEqual(cleanup.candidates(runs, "update-dashboard.yml", {3}), [5, 4, 2])

    def test_rejects_other_workflow(self):
        with self.assertRaises(ValueError):
            cleanup.candidates([{"path": ".github/workflows/build-all.yml"}],
                               "update-dashboard.yml", set())
