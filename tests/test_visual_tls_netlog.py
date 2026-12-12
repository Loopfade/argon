"""The generic Chromium certificate error is not itself proof of a policy refusal."""
from pathlib import Path
import hashlib
import json
import ssl
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_tls_netlog import scoped_policy_failure, fresh_netlog, netlog_locations, netlog_snapshot, assert_quiet_tabs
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
                    {"type": 1, "phase": 1, "source": source, "params": {"host": host, "certificates": pems}},
                    {"type": 2, "phase": 2, "source": source if same_source else {"id": 10, "type": 9},
                     "params": {"is_valid": False, "certificates": pems, "errors": error}},
                    {"type": 1, "phase": 2, "source": source, "params": {"net_error": code, "cert_status": 128 if code == -207 else 16384, "verified_cert": {"certificates": pems}}}]},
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


    def test_android_netlog_locations_are_confined_to_test_app(self):
        locations = netlog_locations()
        self.assertIn("/data/media/0/Android/data/app.titaniumru.browser.test/files/Download/net-export/chrome-net-export-log.json",
                      locations["private-download"])
        self.assertEqual(len(locations["private-download"]), 2)
        self.assertTrue(all("app.titaniumru.browser.test/" in path
                            for aliases in locations.values() for path in aliases))

    def test_only_one_changed_complete_netlog_is_accepted(self):
        raw = b'{"events":[],"constants":{"logEventTypes":{"CERT_VERIFY_PROC":1}}}'
        record = {"path": "/test", "sha256": hashlib.sha256(raw).hexdigest(), "raw": raw, "size": len(raw)}
        files = {"private-download": record}
        self.assertIsNone(fresh_netlog(files, {"private-download": record["sha256"]}))
        report, identity = fresh_netlog(files, {"private-download": "old"})
        self.assertEqual(report["events"], [])
        self.assertNotIn("raw", identity)
        self.assertIsNone(fresh_netlog({**files, "legacy-cache": {**record, "path": "/cache"}}, {}))
        self.assertIsNone(fresh_netlog({"private-download": {**record, "raw": b'{"events":['}}, {}))

    def test_malformed_netlog_cannot_override_the_navigation_result(self):
        valid = {"logEventTypes": {"CERT_VERIFY_PROC": 1}}
        for constants, events in ((1, []), ({"logEventTypes": [1]}, []),
                                  ({"logEventTypes": {"a": []}}, []),
                                  ({**valid, "logEventPhase": None}, []),
                                  (valid, [None]), (valid, [{"type": []}])):
            with self.subTest(constants=constants, events=events):
                raw = json.dumps({"constants": constants, "events": events})
                self.assertIsNone(fresh_netlog({"new": {"sha256": "new", "raw": raw}}, {}))

    def test_android_external_alias_is_read_only_once(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        def docker(*args):
            command, path = args[0], args[-1]
            if "/data/media/0/" in path:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"not visible")
            if "/storage/emulated/0/" in path:
                return SimpleNamespace(returncode=0, stdout=b"3\n" if command.endswith("stat") else b"abc", stderr=b"")
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"missing")
        with patch("android_tls_netlog.docker_command", side_effect=docker) as command:
            files, diagnostics = netlog_snapshot()
        self.assertEqual(list(files), ["private-download"])
        self.assertEqual(files["private-download"]["raw"], b"abc")
        self.assertEqual(sum(call.args[0].endswith("head") for call in command.call_args_list), 1)
        self.assertEqual(len(diagnostics), 3)

    def test_netlog_size_limit_is_checked_before_reading(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        with patch("android_tls_netlog.docker_command",
                   return_value=SimpleNamespace(returncode=0, stdout=b"33554433\n", stderr=b"")) as command:
            with self.assertRaises(Unavailable):
                netlog_snapshot()
        self.assertEqual(command.call_count, 1)

    def test_end_only_log_cannot_prove_name_constraint(self):
        report, fingerprints = self.report()
        report["events"] = report["events"][-1:]
        self.assertEqual(scoped_policy_failure(report, "mkb.ru", fingerprints), [])

    def test_final_verifier_chain_must_match_path(self):
        report, fingerprints = self.report()
        report["events"][-1]["params"]["verified_cert"]["certificates"] = [
            ssl.DER_cert_to_PEM_cert(b"other"), *report["events"][-1]["params"]["verified_cert"]["certificates"][1:]]
        self.assertEqual(scoped_policy_failure(report, "mkb.ru", fingerprints), [])

    def test_unrelated_begin_on_same_source_clears_previous_host(self):
        report, fingerprints = self.report()
        report["events"].insert(1, {**report["events"][0],
            "params": {**report["events"][0]["params"], "host": "other.invalid"}})
        self.assertEqual(scoped_policy_failure(report, "mkb.ru", fingerprints), [])

    def test_restored_remote_tab_blocks_new_capture(self):
        device = Mock()
        device.tabs.return_value = [{"id": "home", "url": "chrome://argon/"},
                                    {"id": "restored", "url": "https://mkb.ru/"}]
        with self.assertRaises(Unavailable):
            assert_quiet_tabs(device, "before")
        device.tabs.return_value = [{"id": "home", "url": "chrome://argon/"},
                                    {"id": "restored", "url": "about:blank"}]
        assert_quiet_tabs(device, "before")

    def test_generic_status_plus_another_certificate_error_is_not_policy_proof(self):
        report, fingerprints = self.report()
        for status in (0, 130, 192, None):
            report["events"][-1]["params"]["cert_status"] = status
            self.assertEqual(scoped_policy_failure(report, "mkb.ru", fingerprints), [])

    def test_path_built_in_none_phase_is_supported_with_same_complete_lifecycle(self):
        report, fingerprints = self.report()
        report["events"][1]["phase"] = 0
        self.assertEqual(len(scoped_policy_failure(report, "mkb.ru", fingerprints)), 1)

    def test_completed_export_is_reset_using_start_over_before_new_capture(self):
        from android_tls_netlog import prepare_netlog_start, START, STOPPED
        for state in ("start", "completed"):
            with self.subTest(state=state):
                device = Mock()
                device.wait_web.side_effect = [state, True]
                with patch("android_tls_netlog.button_ready") as ready:
                    prepare_netlog_start(device, "phase")
                ready.assert_called_once_with(device, START)
                if state == "completed":
                    device.web_click.assert_called_once_with(STOPPED)
                else:
                    device.web_click.assert_not_called()
                self.assertIn("strip-private-data-button", device.wait_web.call_args.args[0])

    def test_existing_active_export_is_not_adopted(self):
        from android_tls_netlog import prepare_netlog_start
        device = Mock()
        device.wait_web.return_value = "recording"
        with self.assertRaises(Unavailable):
            prepare_netlog_start(device, "phase")
        device.web_click.assert_not_called()
