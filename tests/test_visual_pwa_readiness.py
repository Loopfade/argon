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
