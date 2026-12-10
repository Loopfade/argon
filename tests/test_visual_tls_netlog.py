"""The generic Chromium certificate error is not itself proof of a policy refusal."""
from pathlib import Path
import hashlib
import ssl
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_tls_netlog import scoped_policy_failure
    from android_certificates import verify_visible_document
    from android_adapter import Unavailable
finally:
    sys.path.pop(0)


class TLSNetLogTests(unittest.TestCase):
    def report(self, *, host="mkb.ru", error="ERROR: Not permitted by name constraints",
               code=-207, same_source=True):
        pems = [ssl.DER_cert_to_PEM_cert(data) for data in (b"leaf", b"issuer", b"root")]
        source = {"id": 8, "type": 9}
        return ({"constants": {"logEventTypes": {"CERT_VERIFY_PROC": 1, "CERT_VERIFY_PROC_PATH_BUILT": 2}},
                 "events": [
                    {"type": 1, "phase": 1, "source": source, "params": {"host": host}},
                    {"type": 2, "phase": 2, "source": source if same_source else {"id": 10, "type": 9},
                     "params": {"is_valid": False, "certificates": pems, "errors": error}},
                    {"type": 1, "phase": 2, "source": source, "params": {"net_error": code}}]},
                [hashlib.sha256(data).hexdigest() for data in (b"leaf", b"issuer", b"root")])

    def test_exact_host_path_and_specific_constraint(self):
        report, fingerprints = self.report()
        self.assertEqual(len(scoped_policy_failure(report, "mkb.ru", fingerprints)), 1)
        self.assertEqual(scoped_policy_failure(report, "mkb.ru", ["wrong", *fingerprints[1:]]), [])

    def test_rejects_unrelated_or_ambiguous_failures(self):
        for kwargs in ({"host": "other.invalid"}, {"code": 0}, {"code": -212}, {"same_source": False},
                       {"error": "ERROR: Certificate expired"},
                       {"error": "ERROR: Not permitted by name constraints\nERROR: Invalid signature"}):
            with self.subTest(kwargs=kwargs):
                report, fingerprints = self.report(**kwargs)
                self.assertEqual(scoped_policy_failure(report, "mkb.ru", fingerprints), [])

    def test_same_url_but_stale_document_cannot_confirm_tls_document(self):
        device = Mock()
        device.target = "tab"
        snapshot = {"final": "https://mkb.ru/", "timeOrigin": 100}
        state = {**snapshot, "visible": True, "ready": "interactive"}
        for update in ({"timeOrigin": 101}, {"visible": False}, {"final": "https://other.invalid/"},
                       {"ready": "loading"}):
            device.evaluate.return_value = {**state, **update}
            with self.assertRaises(Unavailable):
                verify_visible_document(device, snapshot, "tab", "check")
        device.evaluate.return_value = state
        verify_visible_document(device, snapshot, "tab", "check")
        device.target = "other"
        with self.assertRaises(Unavailable):
            verify_visible_document(device, snapshot, "tab", "check")
