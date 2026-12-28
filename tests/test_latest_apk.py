"""New regressions must never silently use an older PR APK."""
import importlib.util
import io
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("apk", Path(__file__).parent / "visual/select_pr_apk.py")
apk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apk)


class LatestBuildTests(unittest.TestCase):
    def test_latest_success_from_main_and_requested_pr_across_pages(self):
        def run(number, **kwargs):
            return dict({"display_title": "PR №42", "head_branch": "main", "conclusion": "success",
                         "run_number": number, "status": "completed", "id": number + 100}, **kwargs)

        pages = [{"workflow_runs": [run(9, head_branch="other"), run(8, conclusion="failure"),
                                    run(7, display_title="PR №421"), run(3)]},
                 {"workflow_runs": [run(6), run(4)]}]
        with patch.object(apk, "api", return_value=pages):
            self.assertEqual(apk.latest_run(42)["id"], 106)
            with self.assertRaisesRegex(ValueError, "No successful"):
                apk.latest_run(1)

    def test_expired_or_invalid_latest_never_falls_back(self):
        with patch.object(apk, "matching_runs", return_value=[{"id": 6}, {"id": 5}]), \
                patch.object(apk, "select", side_effect=ValueError("invalid APK")) as select:
            with self.assertRaisesRegex(ValueError, "invalid APK"):
                apk.select_candidate(42, None, "test.apk")
            select.assert_called_once_with(42, 6, "test.apk")

    def test_reject_stale_pin_and_preserve_resume(self):
        with patch.object(apk, "latest_run", return_value={"id": 6}) as latest, \
                patch.object(apk, "select", return_value={"build_conclusion": "success"}) as select:
            with self.assertRaisesRegex(ValueError, "stale"):
                apk.select_candidate(42, 5, "test.apk")
            select.assert_not_called()
            apk.select_candidate(42, 5, "test.apk", resume=True)
            latest.assert_called_once_with(42)
            select.assert_called_once_with(42, 5, "test.apk")

    def test_reject_failed_rerun_after_discovery(self):
        with patch.object(apk, "latest_run", return_value={"id": 6}), \
                patch.object(apk, "select", return_value={"build_conclusion": "failure"}):
            with self.assertRaisesRegex(ValueError, "no longer successful"):
                apk.select_candidate(42, 6, "test.apk")


class RetryTests(unittest.TestCase):
    def test_retry_replaces_partial_download(self):
        stream = io.BytesIO()

        def run(cmd, *, stdout, **kwargs):
            if not stdout.getvalue() and not attempts:
                attempts.append(1)
                stdout.write(b"partial data")
                raise subprocess.CalledProcessError(1, cmd, stderr=b"HTTP 503")
            stdout.write(b"good")
            return subprocess.CompletedProcess(cmd, 0)

        attempts = []
        with patch.object(apk.subprocess, "run", side_effect=run), patch.object(apk.time, "sleep") as sleep:
            apk.github_get(["gh"], stream)
            sleep.assert_called_once()
            self.assertEqual(stream.getvalue(), b"good")

    def test_bounded_retries_and_no_retry_on_permanent_failures(self):
        for error, calls in [(b"HTTP 502", 3), (b"HTTP 403", 1), (b"HTTP 404", 1)]:
            failure = subprocess.CalledProcessError(1, ["gh"], stderr=error)
            with patch.object(apk.subprocess, "run", side_effect=failure) as run, patch.object(apk.time, "sleep"):
                with self.assertRaises(subprocess.CalledProcessError):
                    apk.github_get(["gh"])
                self.assertEqual(run.call_count, calls)
