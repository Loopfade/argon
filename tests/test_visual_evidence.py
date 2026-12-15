"""Regression evidence: never fabricate files, preserve marked log windows."""
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
import importlib.util
from io import StringIO
import ssl
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import Android
    from android_evidence import AndroidEvidence
    from android_settings import result_list
    from regression_report import evidence_index, save_case_log_windows
    from ua_fixture import UntrustedCertificateServer
finally:
    sys.path.pop(0)


class EvidenceTests(unittest.TestCase):
    def test_untrusted_certificate_listener_keeps_unexpected_errors_in_log(self):
        server = UntrustedCertificateServer.__new__(UntrustedCertificateServer)
        rejected = ssl.SSLError("Peer rejected the certificate")
        rejected.reason = "SSLV3_ALERT_CERTIFICATE_UNKNOWN"
        unexpected = ssl.SSLError("Unknown TLS error")
        output = StringIO()
        client = ("127.0.0.1", 12345)
        with redirect_stdout(output), patch.object(ThreadingHTTPServer, "handle_error") as default_handler:
            for error in (rejected, unexpected):
                try:
                    raise error
                except ssl.SSLError:
                    server.handle_error(None, client)
        self.assertIn("намеренно недоверенный сертификат (SSLV3_ALERT_CERTIFICATE_UNKNOWN)", output.getvalue())
        default_handler.assert_called_once_with(None, client)

    def test_settings_search_scrolls_the_results_and_ignores_background_rows(self):
        def screen(result):
            return ElementTree.fromstring(f'''<hierarchy>
                <node resource-id="app:id/search_query" bounds="[0,0][100,10]"/>
                <node resource-id="app:id/recycler_view" bounds="[0,10][100,200]">
                  <node resource-id="android:id/title" text="Target" bounds="[0,12][100,30]"/>
                </node>
                <node resource-id="app:id/recycler_view" bounds="[0,10][100,200]" scrollable="true">
                  <node resource-id="android:id/title" text="{result}" bounds="[0,12][100,30]"/>
                </node></hierarchy>''')

        with tempfile.TemporaryDirectory() as tmp:
            device = Android(SimpleNamespace(dir=Path(tmp)), "SEARCH-002")
            first, second = screen("Other"), screen("Target")
            with patch.object(device, "tree", side_effect=[first, second]), patch.object(device, "swipe") as swipe:
                self.assertEqual(result_list(device, "Target"), [list(second[-1])[0]])
                swipe.assert_called_once_with(first[-1], down=True)

    def test_adapter_marks_repeated_steps_once_in_plan_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = SimpleNamespace(dir=Path(tmp), marker=Mock())
            device = Android(run, "UA-001")
            for number in (1, 2, 3, 3, 2, 4):
                device.step(number)
            device.finish_step()
            self.assertEqual(device.steps, [1, 2, 3, 4])
            self.assertEqual(run.marker.call_args_list, [call("UA-001", "STEP", n) for n in range(1, 5)])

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
            save_case_log_windows(folder, log, {"cases": {"HOME-001": {"start": 2, "end": 4}}})
            self.assertEqual((folder / "HOME-001/case-log.txt").read_text(), "2: start\n3: error\n4: end\n")
            (folder / "HOME-001/empty.png").touch()
            index = evidence_index(folder, "HOME-001", "https://github.com/x/y/actions/runs/1", "1")
            self.assertEqual(index["artifact_name"], "Argon-regression-diagnostics-home-theme-1")
            self.assertEqual([x["path"] for x in index["files"]], ["android/HOME-001/case-log.txt"])

    def test_unknown_android_evidence_group_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "android"
            folder.mkdir()
            with self.assertRaisesRegex(ValueError, "No thematic evidence upload for A"):
                evidence_index(folder, "A", "https://github.com/x/y/actions/runs/1", "1")
