"""Android health loss must not turn later cases into terminal results."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    import android_health_guard as guard
finally:
    sys.path.pop(0)


class AndroidHealthGuardTests(unittest.TestCase):
    def test_system_generation_requires_boot_and_binder_services(self):
        healthy = "1\n123\nService activity: found\nService package: found\n"
        for output, code, expected in (
                (healthy, 0, "123"),
                (healthy.replace("package: found", "package: not found"), 0, None),
                (healthy.replace("activity: found", "activity: not found"), 0, None),
                (healthy.replace("123", "123 456"), 0, None),
                (healthy, 20, None), ("", 0, None)):
            with self.subTest(output=output, code=code), patch.object(
                    guard.subprocess, "run", return_value=subprocess.CompletedProcess(
                        [], code, stdout=output, stderr="")):
                self.assertEqual(guard.system_generation(), expected)
        with patch.object(guard.subprocess, "run", side_effect=subprocess.TimeoutExpired("adb", 10)):
            self.assertIsNone(guard.system_generation())

    def test_loss_keeps_only_last_healthy_progress_and_raw_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            progress = root / "android/progress.json"
            progress.parent.mkdir()
            good = {"installed": True, "cases": {"BM-005": {"status": "PASS"}}}
            bad = {"installed": True, "cases": {**good["cases"], "CA-001": {"status": "NOT_RUN"}}}
            progress.write_text(json.dumps(good))
            process = Mock()
            process.poll.side_effect = [None, 1]

            def advance(_):
                progress.write_text(json.dumps(bad))

            with (patch.object(guard, "system_generation", side_effect=["123", "123", "456"]),
                  patch.object(guard.subprocess, "Popen", return_value=process),
                  patch.object(guard, "stop_group") as stop,
                  patch.object(guard.time, "sleep", side_effect=advance)):
                self.assertEqual(guard.supervise(root, ["runner"]), 1)
            stop.assert_called_once_with(process)
            self.assertEqual(json.loads(progress.read_text()), good)
            self.assertEqual(json.loads((progress.parent / "environment-loss-progress.json").read_text()), bad)
            self.assertEqual(json.loads((progress.parent / "environment-loss.json").read_text())["reason"],
                             "ANDROID_SYSTEM_LOST")

    def test_unhealthy_initial_device_does_not_start_runner(self):
        with (tempfile.TemporaryDirectory() as tmp, patch.object(guard, "system_generation", return_value=None),
              patch.object(guard.subprocess, "Popen") as launch):
            root = Path(tmp)
            self.assertEqual(guard.supervise(root, ["runner"]), 1)
            launch.assert_not_called()
            self.assertFalse((root / "android/progress.json").exists())

    def test_healthy_runner_preserves_exit_code(self):
        with (tempfile.TemporaryDirectory() as tmp, patch.object(guard, "system_generation", return_value="123"),
              patch.object(guard.subprocess, "Popen") as launch):
            launch.return_value.poll.return_value = 7
            launch.return_value.returncode = 7
            self.assertEqual(guard.supervise(Path(tmp), ["runner"]), 7)
