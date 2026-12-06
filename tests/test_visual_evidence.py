"""Regression evidence: never fabricate files, preserve marked log windows."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_evidence import AndroidEvidence
    from regression_report import evidence_index, save_case_log_windows
finally:
    sys.path.pop(0)


class EvidenceTests(unittest.TestCase):
    def test_bad_screenshot_not_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            capture = AndroidEvidence(tmp)
            with patch("android_evidence.adb", return_value=subprocess.CompletedProcess([], 0, b"not png", b"")):
                capture.snapshot("before")
            self.assertFalse((Path(tmp) / "before.png").exists())
            self.assertEqual(capture.events[0]["status"], "MISSING")

    def test_log_windows_and_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "android"
            folder.mkdir()
            log = folder / "logcat.txt"
            log.write_text("outside\nstart\nerror\nend\noutside2\n")
            save_case_log_windows(folder, log, {"cases": {"A": {"start": 2, "end": 4}}})
            self.assertEqual((folder / "A/case-log.txt").read_text(), "2: start\n3: error\n4: end\n")
            (folder / "A/empty.png").touch()
            index = evidence_index(folder, "A", "https://github.com/x/y/actions/runs/1", "1")
            self.assertEqual([x["path"] for x in index["files"]], ["android/A/case-log.txt"])
