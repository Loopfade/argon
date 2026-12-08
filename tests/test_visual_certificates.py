"""Check TLS result classification and the DevTools navigation correlation."""

from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch


VISUAL = Path(__file__).resolve().parent / "visual"
sys.path.insert(0, str(VISUAL))
try:
    import android_certificates as certificates
    from android_adapter import ExpectationFailed, Unavailable
finally:
    sys.path.pop(0)


class CertificateTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for DevTools protocol tests")
    def test_navigation_correlation(self):
        subprocess.run(["node", "--test", str(VISUAL / "android_cdp_navigation.test.mjs")], timeout=45, check=True)

    def test_timeout_remains_unknown_without_corroborating_transport_failure(self):
        for independent in ({"http_status": 200, "exit_code": 0}, {"http_status": 0, "exit_code": 60}):
            with self.subTest(independent=independent):
                device = Mock()
                device.cdp.return_value = {
                    "navigationCommandTimedOut": True, "elapsedMs": 35000,
                    "documentProgress": [{"mainFrame": True, "url": certificates.ROSREESTR}],
                }
                with patch.object(certificates, "foreground_ua_document") as foreground, patch.object(
                        certificates, "cert_directory"), patch.object(
                        certificates, "direct_https_probe", return_value=independent) as probe:
                    with self.assertRaisesRegex(Unavailable, "Page.navigate") as error:
                        certificates.chrome_navigation(device, certificates.ROSREESTR, "observation")
                foreground.assert_called_once_with(device)
                self.assertIsNone(error.exception.reason)
                self.assertEqual(probe.call_args.args[0], certificates.ROSREESTR)
                device.capture.assert_called_once_with("observation")

    def test_dependency_requires_the_same_observed_main_frame_request(self):
        for progress in ([], [{"mainFrame": True, "url": certificates.ROSREESTR}]):
            with self.subTest(progress=progress):
                device = Mock()
                device.cdp.return_value = {
                    "navigationCommandTimedOut": True, "elapsedMs": 35000, "documentProgress": progress,
                }
                with patch.object(certificates, "foreground_ua_document") as foreground, patch.object(
                        certificates, "cert_directory"), patch.object(
                        certificates, "direct_https_probe", return_value={"http_status": 0, "exit_code": 28}) as probe:
                    with self.assertRaises(Unavailable) as error:
                        certificates.chrome_navigation(device, certificates.ROSREESTR, "observation")
                self.assertEqual(error.exception.reason, "DEPENDENCY" if progress else None)
                self.assertEqual(probe.call_count, int(bool(progress)))

    def test_real_certificate_refusal_uses_the_peer_of_the_failed_redirect(self):
        attempted = certificates.IDN
        with patch.object(certificates, "cert_directory"), patch.object(certificates, "direct_ministry_peer", return_value=True) as peer:
            with self.assertRaises(ExpectationFailed):
                certificates.require_ministry_connection(Mock(), {"errorText": "net::ERR_CERT_AUTHORITY_INVALID",
                                                                  "lastRequestUrl": attempted}, certificates.ROSREESTR)
        self.assertEqual(peer.call_args.args[0], attempted)

    def test_unconfirmed_transport_error_is_not_an_allowed_precondition(self):
        with self.assertRaises(Unavailable) as error:
            certificates.require_ministry_connection(Mock(), {"errorText": "net::ERR_CONNECTION_TIMED_OUT"}, certificates.ROSREESTR)
        self.assertIsNone(error.exception.reason)

    def test_two_site_baseline_checks_the_second_host_after_a_transport_failure(self):
        reason = Unavailable("transport", reason="DEPENDENCY")
        with (patch.object(certificates, "configure_zones"),
              patch.object(certificates, "chrome_navigation", side_effect=[reason, {"final": certificates.IDN}]) as navigate,
              patch.object(certificates, "require_ministry_connection")):
            with self.assertRaises(Unavailable) as error:
                certificates.ca_sites(Mock())
        self.assertIs(error.exception, reason)
        self.assertEqual([call.args[1] for call in navigate.call_args_list], [certificates.ROSREESTR, certificates.IDN])
