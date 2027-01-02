"""Installability is a readiness signal, never proof of a WebAPK."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    import pwa_readiness as pwa
finally:
    sys.path.pop(0)


class PwaReadinessTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.device.tabs.return_value = [{"url": "https://example.org:9000/", "id": "unrelated"},
                                         {"url": "https://example.org/", "id": "site"}]
        self.device.evaluate.return_value = dict(visible=True, complete=True, secure=True, linked=True)
        self.device.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.device.shell.return_value = "package:com.google.android.gms.test\n"
        self.enterContext(patch.object(pwa.time, "sleep"))

    def test_waits_until_chromium_can_read_manifest(self):
        self.device.cdp.side_effect = [{}, {"data": "private manifest"}, {"installabilityErrors": []}]
        evidence = {}
        self.assertTrue(pwa.inspect_site(self.device, "https://example.org/", evidence))
        self.assertNotIn("private manifest", str(evidence))
        self.assertEqual(self.device.use_tab.call_count, 2)
        self.device.use_tab.assert_called_with("site")

    def test_first_navigation_waits_for_worker_without_reloading_or_requiring_control(self):
        for active in (True, False):
            with self.subTest(active=active):
                self.device.evaluate.side_effect = [
                    dict(visible=True, complete=True, secure=True, linked=True, worker=False), active]
                self.device.cdp.side_effect = [{"data": "{}"}, {"installabilityErrors": []}]
                evidence = {}
                self.assertTrue(pwa.inspect_site(self.device, "https://example.org/", evidence))
                self.assertIs(evidence["active_registration"], active)
                self.assertIn("serviceWorker.ready", self.device.evaluate.call_args.args[0])
                self.device.navigate.assert_not_called()

    def test_squoosh_upgrade_records_baseline_histogram(self):
        self.assertIn("squoosh", pwa.INSTALL_LABELS)
        snapshot = {"pid": "321", "count": 0, "sum": 0}
        with patch.object(pwa, "Android", return_value=self.device), \
                patch.object(pwa, "inspect_site", return_value=True) as inspect, \
                patch.object(pwa, "install_snapshot", return_value=snapshot):
            pwa.prepare_install(Mock(), "baseline", "squoosh", "https://squoosh.app/")
        inspect.assert_called_once_with(self.device, "https://squoosh.app/", unittest.mock.ANY)
        evidence = json.loads((self.device.folder / "squoosh-installability.json").read_text())
        self.assertEqual(evidence["webapk_before"], snapshot)

    def test_unavailable_devtools_does_not_replace_native_installation(self):
        self.device.tabs.side_effect = pwa.Unavailable("missing")
        with patch.object(pwa, "Android", return_value=self.device):
            pwa.prepare_install(Mock(), "PWA-004", "demo", "https://example.org/")
        self.device.disconnect_devtools.assert_called_once()
        data = json.loads((self.device.folder / "demo-installability.json").read_text())
        self.assertFalse(data["com.google.android.gms"])
        self.assertFalse(data["ready"])

    def test_installability_error_keeps_diagnostic_without_parameters(self):
        self.device.cdp.side_effect = [{"data": "{}"}, {"installabilityErrors": [
            {"errorId": "no-icon", "errorArguments": ["unneeded"]}]}]
        evidence = {}
        with patch.object(pwa.time, "monotonic", side_effect=[0, 1, 31]):
            self.assertFalse(pwa.inspect_site(self.device, "https://example.org/", evidence))
        self.assertEqual(evidence["installability_errors"], ["no-icon"])
        self.assertNotIn("unneeded", str(evidence))

    def test_histogram_uses_exact_name_and_handles_first_install(self):
        self.device.process_id.return_value = "123"
        self.device.cdp.return_value = {"histograms": [{"name": pwa.INSTALL_HISTOGRAM + ".Other"}]}
        self.assertEqual(pwa.install_snapshot(self.device), {"pid": "123", "count": 0, "sum": 0})
        self.device.process_id.side_effect = ["123", "456"]
        self.assertIsNone(pwa.install_snapshot(self.device))

    def test_shortcut_records_only_single_failure_for_same_browser(self):
        run = Mock(dir=self.device.folder)
        folder = run.dir / "PWA-002"
        folder.mkdir()
        path = folder / "airhorner-installability.json"
        before = {"pid": "123", "count": 2, "sum": 7}
        for pid, count, total, expected in (
                ("123", 3, 11, "SERVER_URL_INVALID"), ("123", 3, 10, "NO_INSTALLER"),
                ("123", 3, 7, None), ("123", 2, 7, None), ("123", 4, 11, None),
                ("456", 3, 11, None), ("123", 3, 90, None)):
            with self.subTest(pid=pid, count=count, total=total):
                path.write_text(json.dumps({"webapk_before": before}))
                self.device.process_id.return_value = pid
                self.device.cdp.return_value = {"histograms": [
                    {"name": pwa.INSTALL_HISTOGRAM, "count": count, "sum": total}]}
                with patch.object(pwa, "Android", return_value=self.device):
                    pwa.record_install_failure(run, "PWA-002", "airhorner")
                self.assertEqual(json.loads(path.read_text()).get("webapk_error"), expected)
        with patch.object(pwa, "Android", return_value=self.device):
            self.device.cdp.side_effect = pwa.Unavailable("no connection")
            pwa.record_install_failure(run, "PWA-002", "airhorner")
            self.assertNotIn("webapk_error", json.loads(path.read_text()))
