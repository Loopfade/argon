"""Qualification cannot turn an expired, redirected or unapproved server into a positive oracle."""
from pathlib import Path
from datetime import datetime, timedelta, timezone
import hashlib
import json
import shutil
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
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


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL is required")
class RealChainTests(unittest.TestCase):
    def test_expired_leaf_only_requires_exact_locked_issuer_and_correct_hostname(self):
        # Ephemeral test PKI. No network calls, real signatures and exact
        # certificate validity intervals, never changes any system trust.
        with TemporaryDirectory() as working:
            folder = Path(working)
            def openssl(*args):
                subprocess.run(["openssl", *args], cwd=folder, check=True,
                               capture_output=True, timeout=15)
            def der(file):
                return ssl.PEM_cert_to_DER_cert((folder / file).read_text())
            def digest(file):
                return hashlib.sha256(der(file)).hexdigest()

            root = "russian_trusted_root_ca.pem"
            openssl("req", "-new", "-x509", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "30",
                    "-subj", "/CN=Fixture Root", "-addext", "basicConstraints=critical,CA:TRUE,pathlen:1",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                    "-keyout", "root.key", "-out", root)
            (folder / "issuer.ext").write_text("basicConstraints=critical,CA:TRUE,pathlen:0\n"
                                              "keyUsage=critical,keyCertSign,cRLSign\n"
                                              "subjectKeyIdentifier=hash\n"
                                              "authorityKeyIdentifier=keyid,issuer\n")
            issuers = ("issuer.pem", "other.pem")
            for index, file in enumerate(issuers):
                openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-subj", "/CN=Fixture Issuer", "-keyout", f"issuer{index}.key",
                        "-out", f"issuer{index}.csr")
                openssl("x509", "-req", "-in", f"issuer{index}.csr", "-CA", root,
                        "-CAkey", "root.key", "-set_serial", str(index+1), "-days", "20",
                        "-extfile", "issuer.ext", "-out", file)
            lock = {"der_sha256": digest(root), "intermediates":
                    [{"file": name, "der_sha256": digest(name)} for name in issuers]}
            (folder / "ministry-ca-lock.json").write_text(json.dumps(lock))
            (folder / "index.txt").write_text("")
            (folder / "serial").write_text("1000\n")
            (folder / "ca.cnf").write_text(
                "[ca]\ndefault_ca=issuer\n[issuer]\n"
                "database=index.txt\nserial=serial\nnew_certs_dir=.\n"
                "certificate=issuer.pem\nprivate_key=issuer0.key\n"
                "default_md=sha256\npolicy=policy\nx509_extensions=leaf\n"
                "[policy]\ncommonName=supplied\n[leaf]\n"
                "basicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
                "subjectAltName=DNS:expired.example.test\n")
            openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-subj", "/CN=expired.example.test", "-keyout", "leaf.key", "-out", "leaf.csr")
            now = datetime.now(timezone.utc)
            date = lambda delta: (now + timedelta(days=delta)).strftime("%Y%m%d%H%M%SZ")
            openssl("ca", "-batch", "-config", "ca.cnf", "-startdate", date(-5),
                    "-enddate", date(-1), "-in", "leaf.csr", "-notext", "-out", "leaf.pem")
            presented = [der("leaf.pem")]
            exact = tls.inspect_chain(presented, "expired.example.test", folder, allow_pinned_hint=True)
            self.assertTrue(exact["expired_only"], exact)
            self.assertTrue(exact["issuer_from_lock"])
            self.assertFalse(exact["valid"])
            self.assertEqual(exact["fingerprints"], [digest("leaf.pem")])
            self.assertEqual(exact["verified_fingerprints"], [digest("leaf.pem"), digest("issuer.pem"), digest(root)])
            self.assertFalse(tls.inspect_chain(presented, "expired.example.test", folder)["expired_only"])
            self.assertFalse(tls.inspect_chain(presented, "different.example.test", folder,
                                               allow_pinned_hint=True)["expired_only"])
            self.assertFalse(tls.inspect_chain([presented[0], der("other.pem")], "expired.example.test", folder,
                                               allow_pinned_hint=True)["expired_only"])
            lock["intermediates"][0]["der_sha256"] = "0"*64
            (folder / "ministry-ca-lock.json").write_text(json.dumps(lock))
            with self.assertRaises(RuntimeError):
                tls.inspect_chain(presented, "expired.example.test", folder, allow_pinned_hint=True)
