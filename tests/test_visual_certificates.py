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
    def test_mode_reload_precedes_each_independent_certificate_navigation(self):
        device = Mock()
        events = []
        def navigate(a, url, label, **kwargs):
            events.append(label)
            self.assertEqual(kwargs["target"], "active")
            return {"timeOrigin": len(events), "ua": "Desktop" if label == "desktop" else "Android"}

        def wait(expression, timeout):
            self.assertIn(f"performance.timeOrigin > {len(events)} ", expression)
            self.assertIn("document.visibilityState === 'visible'", expression)
            self.assertIn("['interactive', 'complete'].includes(document.readyState)", expression)
            events.append("native-reload")
            return len(events)

        device.wait_web.side_effect = wait
        with (patch.object(certificates, "configure_zones"),
              patch.object(certificates, "native_new_tab", return_value="active"),
              patch.object(certificates, "desktop", return_value=True),
              patch.object(certificates, "connection_panel"),
              patch.object(certificates, "chrome_navigation", side_effect=navigate),
              patch.object(certificates, "require_ministry_connection") as verify):
            certificates.live_certificate(device, "https://example.ru/", "ru")
        self.assertEqual(events, ["mobile-initial", "native-reload", "desktop", "native-reload", "mobile-return"])
        self.assertEqual(verify.call_count, 3)

    def test_unconfirmed_mode_reload_blocks_independent_navigation(self):
        device = Mock()
        device.wait_web.side_effect = Unavailable("reload timeout")
        with (patch.object(certificates, "configure_zones"),
              patch.object(certificates, "native_new_tab", return_value="active"),
              patch.object(certificates, "desktop", return_value=True),
              patch.object(certificates, "connection_panel"),
              patch.object(certificates, "chrome_navigation", return_value={"timeOrigin": 1}) as navigate,
              patch.object(certificates, "require_ministry_connection") as verify):
            with self.assertRaisesRegex(Unavailable, "reload timeout"):
                certificates.live_certificate(device, "https://example.ru/", "ru")
        navigate.assert_called_once_with(device, "https://example.ru/", "mobile-initial", target="active")
        verify.assert_called_once()

    def test_aborted_navigation_is_not_a_valid_tls_observation(self):
        with self.assertRaisesRegex(Unavailable, "ERR_ABORTED"):
            certificates.require_ministry_connection(Mock(), {"errorText": "net::ERR_ABORTED"}, "https://example.ru/")

    def test_primary_live_ministry_endpoint_is_exact_and_https(self):
        self.assertEqual(certificates.MINISTRY_CHECK_RU, "https://check.russian-trusted.ru/")
        self.assertTrue(certificates.known_ministry_endpoint(certificates.MINISTRY_CHECK_RU))
        self.assertTrue(certificates.known_ministry_endpoint("https://26.ctlog.digital.gov.ru/2026/ct/v1/get-sth"))
        self.assertFalse(certificates.known_ministry_endpoint("https://sberbank.ru/"))
        self.assertFalse(certificates.known_ministry_endpoint("https://sberbank.com/"))
        self.assertFalse(certificates.known_ministry_endpoint("https://sbrf.ru/"))
        for url in ("http://check.russian-trusted.ru/", "https://russian-trusted.ru/",
                    "https://check.russian-trusted.ru.example.org/",
                    "https://check.russian-trusted.ru:8443/",
                    "https://user@check.russian-trusted.ru/", "https://rosreestr.gov.ru/",
                    "https://xn--b1afabzvcegckfhg.xn--p1ai/", "https://example.com/"):
            with self.subTest(url=url):
                self.assertFalse(certificates.known_ministry_endpoint(url))


    @unittest.skipUnless(shutil.which("node"), "Node.js is required for DevTools protocol tests")
    def test_navigation_correlation(self):
        subprocess.run(["node", "--test", str(VISUAL / "android_cdp_navigation.test.mjs")], timeout=45, check=True)

    def test_timeout_remains_unknown_without_corroborating_transport_failure(self):
        for independent in ({"http_status": 200, "exit_code": 0}, {"http_status": 0, "exit_code": 60}):
            with self.subTest(independent=independent):
                device = Mock()
                device.cdp.return_value = {
                    "navigationCommandTimedOut": True, "elapsedMs": 35000,
                    "documentProgress": [{"mainFrame": True, "url": certificates.MINISTRY_CHECK_RU}],
                }
                with patch.object(certificates, "foreground_ua_document") as foreground, patch.object(
                        certificates, "cert_directory"), patch.object(
                        certificates, "direct_https_probe", return_value=independent) as probe:
                    with self.assertRaisesRegex(Unavailable, "Page.navigate") as error:
                        certificates.chrome_navigation(device, certificates.MINISTRY_CHECK_RU, "observation")
                foreground.assert_called_once_with(device, target=None, allow_interactive=True, timeout=10)
                self.assertIsNone(error.exception.reason)
                self.assertEqual(probe.call_args.args[0], certificates.MINISTRY_CHECK_RU)
                device.capture.assert_called_once_with("observation")

    def test_dependency_requires_the_same_observed_main_frame_request(self):
        for progress in ([], [{"mainFrame": True, "url": certificates.MINISTRY_CHECK_RU}]):
            with self.subTest(progress=progress):
                device = Mock()
                device.cdp.return_value = {
                    "navigationCommandTimedOut": True, "elapsedMs": 35000, "documentProgress": progress,
                }
                with patch.object(certificates, "foreground_ua_document") as foreground, patch.object(
                        certificates, "cert_directory"), patch.object(
                        certificates, "direct_https_probe", return_value={"http_status": 0, "exit_code": 28}) as probe:
                    with self.assertRaises(Unavailable) as error:
                        certificates.chrome_navigation(device, certificates.MINISTRY_CHECK_RU, "observation")
                self.assertEqual(error.exception.reason, "DEPENDENCY" if progress else None)
                self.assertEqual(probe.call_count, int(bool(progress)))

    def test_real_certificate_refusal_uses_the_peer_of_the_failed_request(self):
        attempted = certificates.MINISTRY_CHECK_RU
        with patch.object(certificates, "cert_directory"), patch.object(certificates, "direct_ministry_peer", return_value=True) as peer:
            with self.assertRaises(ExpectationFailed):
                certificates.require_ministry_connection(Mock(), {"errorText": "net::ERR_CERT_AUTHORITY_INVALID",
                                                                  "lastRequestUrl": attempted}, certificates.MINISTRY_CHECK_RU)
        self.assertEqual(peer.call_args.args[0], attempted)

    def test_unconfirmed_transport_error_is_not_an_allowed_precondition(self):
        with self.assertRaises(Unavailable) as error:
            certificates.require_ministry_connection(Mock(), {"errorText": "net::ERR_CONNECTION_TIMED_OUT"}, certificates.MINISTRY_CHECK_RU)
        self.assertIsNone(error.exception.reason)

    def test_fresh_navigation_never_reuses_previous_target(self):
        device = Mock()
        with patch.object(certificates, "native_new_tab", return_value="fresh") as new, patch.object(
                certificates, "chrome_navigation") as navigation:
            certificates.fresh_certificate_navigation(device, certificates.MINISTRY_CHECK_RU, "next")
        new.assert_called_once_with(device)
        navigation.assert_called_once_with(device, certificates.MINISTRY_CHECK_RU, "next", target="fresh")

    def test_single_site_matrix_uses_only_exact_host_for_all_seven_cells(self):
        device = Mock()
        url = "https://26.ctlog.digital.gov.ru/2026/ct/v1/get-sth"
        denied = {"all-zones-denied", "other-zones-denied", "unrelated-rule-denied", "exact-rule-revoked"}
        fingerprints = ["leaf", "issuer", "root"]
        def navigate(device, url, label):
            if label in denied:
                return {"errorText": "net::ERR_CERT_AUTHORITY_INVALID", "lastRequestUrl": url}
            return {"final": url, "lockedChain": True, "fingerprints": fingerprints}
        with (patch.object(certificates, "select_live_endpoint", return_value=url),
              patch.object(certificates, "capture_navigation", side_effect=lambda a, label, navigate: (navigate(), None)),
              patch.object(certificates, "quiesce_matrix_tabs"),
              patch.object(certificates, "matrix_restart"),
              patch.object(certificates, "verify_matrix_policy"),
              patch.object(certificates, "configure_zones"),
              patch.object(certificates, "fresh_certificate_navigation", side_effect=navigate) as call,
              patch.object(certificates, "require_ministry_connection"),
              patch.object(certificates, "restart"),
              patch.object(certificates, "settings_page"),
              patch.object(certificates, "add_ca") as add,
              patch.object(certificates, "remove_ca") as remove,
              patch.object(certificates, "cert_directory"),
              patch.object(certificates, "probe", return_value={"chain": {"valid": True, "verified_fingerprints": fingerprints}}),
              patch.object(certificates, "authority_warning") as warning):
            certificates.ca_sites(device)
        self.assertEqual([x.args[1] for x in call.call_args_list], [url] * 7)
        self.assertEqual([x.args[2] for x in call.call_args_list],
                         ["ru-allowed", "all-zones-denied", "other-zones-denied",
                          "unrelated-rule-denied", "exact-rule-allowed", "exact-rule-revoked", "ru-restored"])
        self.assertEqual([x.args[1] for x in add.call_args_list],
                         ["example.org", "26.ctlog.digital.gov.ru"])
        self.assertEqual([x.args[1] for x in remove.call_args_list],
                         ["26.ctlog.digital.gov.ru", "example.org"])
        self.assertEqual(warning.call_count, 4)
        self.assertEqual(len([x for x in device.observe.call_args.args[1] if x["status"] == "PASS"]), 7)

    def test_single_site_matrix_stops_if_baseline_is_unavailable(self):
        device = Mock()
        with (patch.object(certificates, "select_live_endpoint", return_value="https://bspb.ru/"),
              patch.object(certificates, "configure_zones"),
              patch.object(certificates, "quiesce_matrix_tabs"),
              patch.object(certificates, "matrix_restart"),
              patch.object(certificates, "verify_matrix_policy"),
              patch.object(certificates, "fresh_certificate_navigation",
                           side_effect=Unavailable("transport", reason="DEPENDENCY")) as nav):
            with self.assertRaises(Unavailable) as error:
                certificates.ca_sites(device)
        self.assertEqual(error.exception.reason, "DEPENDENCY")
        nav.assert_called_once_with(device, "https://bspb.ru/", "ru-allowed")

    def test_single_site_denied_chain_is_a_failure_not_an_unavailable_case(self):
        device = Mock()
        def navigate(device, url, label):
            return {"final": url, "lockedChain": True, "fingerprints": ["leaf", "issuer", "root"]}
        with (patch.object(certificates, "select_live_endpoint", return_value="https://bspb.ru/"),
              patch.object(certificates, "configure_zones"),
              patch.object(certificates, "quiesce_matrix_tabs"),
              patch.object(certificates, "matrix_restart"),
              patch.object(certificates, "verify_matrix_policy"),
              patch.object(certificates, "capture_navigation", side_effect=lambda a, label, navigate: (navigate(), None)),
              patch.object(certificates, "settings_page"), patch.object(certificates, "add_ca"),
              patch.object(certificates, "remove_ca"),
              patch.object(certificates, "fresh_certificate_navigation", side_effect=navigate),
              patch.object(certificates, "require_ministry_connection")):
            with self.assertRaises(ExpectationFailed):
                certificates.ca_sites(device)

    def test_matrix_cleanup_does_not_replace_confirmed_failure(self):
        url = "https://bspb.ru/"
        fingerprints = ["leaf", "issuer", "root"]
        denied = {"all-zones-denied", "other-zones-denied",
                  "unrelated-rule-denied", "exact-rule-revoked"}

        for failure_label in ("ru-allowed", "unrelated-rule-denied", None):
            with self.subTest(failure_label=failure_label):
                device = Mock()
                failure = ExpectationFailed(2, "confirmed policy failure")
                cleanup = Unavailable("cleanup unavailable")

                def verify(a, label, *args):
                    if label == failure_label:
                        raise failure

                def navigate(a, url, label):
                    if label in denied:
                        return {"errorText": "net::ERR_CERT_AUTHORITY_INVALID",
                                "lastRequestUrl": url}
                    return {"final": url, "lockedChain": True,
                            "fingerprints": fingerprints}

                def configure(a, enabled):
                    if enabled == set(certificates.ZONES):
                        raise cleanup

                with (patch.object(certificates, "select_live_endpoint", return_value=url),
                      patch.object(certificates, "quiesce_matrix_tabs"),
                      patch.object(certificates, "matrix_restart"),
                      patch.object(certificates, "verify_matrix_policy", side_effect=verify),
                      patch.object(certificates, "configure_zones", side_effect=configure) as zones,
                      patch.object(certificates, "capture_navigation",
                                   side_effect=lambda a, label, navigate: (navigate(), None)),
                      patch.object(certificates, "fresh_certificate_navigation", side_effect=navigate),
                      patch.object(certificates, "require_ministry_connection"),
                      patch.object(certificates, "settings_page"),
                      patch.object(certificates, "add_ca"),
                      patch.object(certificates, "remove_ca"),
                      patch.object(certificates, "cert_directory"),
                      patch.object(certificates, "probe", return_value={"chain": {
                          "valid": True, "verified_fingerprints": fingerprints}}),
                      patch.object(certificates, "authority_warning")):
                    expected_type = ExpectationFailed if failure_label else Unavailable
                    # A caller's handled assertion is not a CA matrix failure.
                    # Run under that exception context to guard against using
                    # sys.exc_info() in an otherwise successful matrix.
                    try:
                        raise AssertionError("unrelated caller assertion")
                    except AssertionError:
                        with self.assertRaises(expected_type) as caught:
                            certificates.ca_sites(device)
                zones.assert_called_with(device, set(certificates.ZONES))
                if failure_label:
                    self.assertIs(caught.exception, failure)
                    self.assertEqual(caught.exception.number, 2)
                    self.assertIs(caught.exception.__cause__, cleanup)
                else:
                    self.assertIs(caught.exception, cleanup)

    def test_pinned_chain_on_other_final_host_is_not_the_control_site(self):
        with self.assertRaises(Unavailable) as error:
            certificates.require_ministry_connection(Mock(), {"lockedChain": True,
                "final": "https://other.invalid/"}, certificates.MINISTRY_CHECK_RU)
        self.assertEqual(error.exception.reason, "PRECONDITION")

    def test_incomplete_constraint_cell_does_not_skip_later_matrix_states(self):
        device = Mock()
        url = "https://mkb.ru/"
        fingerprints = ["leaf", "issuer", "root"]
        def navigate(device, url, label):
            if label == "other-zones-denied":
                return {"errorText": "net::ERR_CERT_INVALID", "lastRequestUrl": url}
            if label in ("all-zones-denied", "unrelated-rule-denied", "exact-rule-revoked"):
                return {"errorText": "net::ERR_CERT_AUTHORITY_INVALID", "lastRequestUrl": url}
            return {"final": url, "lockedChain": True, "fingerprints": fingerprints}
        with (patch.object(certificates, "select_live_endpoint", return_value=url),
              patch.object(certificates, "capture_navigation", side_effect=lambda a, label, navigate: (navigate(), None)),
              patch.object(certificates, "quiesce_matrix_tabs"),
              patch.object(certificates, "matrix_restart"),
              patch.object(certificates, "verify_matrix_policy"),
              patch.object(certificates, "configure_zones"), patch.object(certificates, "settings_page"),
              patch.object(certificates, "add_ca"), patch.object(certificates, "remove_ca"),
              patch.object(certificates, "fresh_certificate_navigation", side_effect=navigate) as call,
              patch.object(certificates, "require_ministry_connection"), patch.object(certificates, "cert_directory"),
              patch.object(certificates, "probe", return_value={"chain": {"valid": True, "verified_fingerprints": fingerprints}}),
              patch.object(certificates, "authority_warning")):
            with self.assertRaisesRegex(Unavailable, "Матрица CA-004 неполна"):
                certificates.ca_sites(device)
        self.assertEqual(len(call.call_args_list), 7)
        self.assertEqual(call.call_args_list[-1].args[2], "ru-restored")
