"""Qualification cannot turn an expired, redirected or unapproved server into a positive oracle."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    import ministry_tls_probe as tls
    import android_certificates as certificates
    from android_adapter import Unavailable
finally:
    sys.path.pop(0)


def row(url, *, valid=True, eligible=True, final=None):
    return {"url": url, "eligible": eligible, "chain": {"valid": valid}, "final_url": final or url}


class MinistryProbeTests(unittest.TestCase):
    def test_expired_endpoint_never_selected_even_if_marked_valid(self):
        self.assertIsNone(tls.choose([row(tls.EXPIRED_URL)]))

    def test_selection_rejects_unverified_and_cross_host_redirects(self):
        self.assertIsNone(tls.choose([row(tls.CANDIDATES[0], valid=False),
            row(tls.CANDIDATES[1], final="https://sberbank.ru/"),
            row(tls.CANDIDATES[2], eligible=False)]))

    def test_selection_deterministic_and_exact_host(self):
        first, second = tls.CANDIDATES[:2]
        self.assertEqual(tls.choose([row(second), row(first)]), first)
        self.assertFalse(tls.same_host(first, second))
        self.assertFalse(tls.known_endpoint("https://sberbank.com/"))

    def test_no_browser_actions_if_expiry_not_independently_proven(self):
        device = Mock()
        with patch.object(certificates, "cert_directory"), patch.object(certificates, "probe",
                return_value={"chain": {"expired_only": False}}):
            with self.assertRaises(Unavailable):
                certificates.expired_certificate(device)
        device.step.assert_not_called()

    def test_expired_chain_requires_both_zone_and_exact_rule(self):
        device = Mock()
        evidence = {"chain": {"expired_only": True, "fingerprints": ["leaf", "issuer"]}}
        denial = {"errorText": "net::ERR_CERT_DATE_INVALID", "lastRequestUrl": tls.EXPIRED_URL}
        device.wait_web.return_value = "NET::ERR_CERT_DATE_INVALID"
        with (patch.object(certificates, "cert_directory"),
              patch.object(certificates, "probe", return_value=evidence),
              patch.object(certificates, "configure_zones"),
              patch.object(certificates, "restart"),
              patch.object(certificates, "settings_page"),
              patch.object(certificates, "add_ca") as add,
              patch.object(certificates, "remove_ca") as remove,
              patch.object(certificates, "fresh_certificate_navigation", return_value=denial) as navigate):
            certificates.expired_certificate(device)
        self.assertEqual([x.args[1] for x in navigate.call_args_list], [tls.EXPIRED_URL]*2)
        add.assert_called_once_with(device, "check.russian-trusted.ru")
        remove.assert_called_once_with(device, "check.russian-trusted.ru")

    def test_expired_peer_cannot_be_substituted_mid_case(self):
        device = Mock()
        first = {"chain": {"expired_only": True, "fingerprints": ["leaf"], "verified_fingerprints": ["leaf", "issuer", "root"]}}
        second = {"chain": {"expired_only": True, "fingerprints": ["leaf"], "verified_fingerprints": ["leaf", "different", "root"]}}
        denial = {"errorText": "net::ERR_CERT_DATE_INVALID", "lastRequestUrl": tls.EXPIRED_URL}
        with (patch.object(certificates, "cert_directory"),
              patch.object(certificates, "probe", side_effect=[first, second]),
              patch.object(certificates, "configure_zones"), patch.object(certificates, "restart"),
              patch.object(certificates, "fresh_certificate_navigation", return_value=denial)):
            with self.assertRaises(Unavailable):
                certificates.expired_certificate(device)
