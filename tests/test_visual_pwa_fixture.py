"""Exercise the local PWA over real TLS and keep deployment checks strict."""

from contextlib import nullcontext
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET


sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    import android_platform as adapter
    from android_adapter import APP, Android, Unavailable
    from https_fixture import FIRST_HOST, HTTPS_CASES, make_identity
    from pwa_fixture import pwa_site
finally:
    sys.path.pop(0)


class PwaFixtureTests(unittest.TestCase):
    def test_isolated_case_serves_installable_assets_over_trusted_tls(self):
        self.assertIn("PWA-005", HTTPS_CASES)
        with TemporaryDirectory() as work, patch.dict(os.environ, ARGON_VISUAL_TLS_DIR=work):
            directory = Path(work)
            context = ssl.create_default_context(cafile=str(directory / make_identity(directory)))
            device = Mock(folder=directory)
            device.reverse.return_value = nullcontext()
            with pwa_site(device) as url:
                endpoint = urlsplit(url)
                self.assertEqual(endpoint.hostname, FIRST_HOST)
                device.reverse.assert_called_once_with(endpoint.port)

                def fetch(path, mime):
                    connection = HTTPConnection(endpoint.hostname, endpoint.port, timeout=5)
                    with socket.create_connection(("127.0.0.1", endpoint.port), timeout=5) as raw:
                        with context.wrap_socket(raw, server_hostname=endpoint.hostname) as sock:
                            connection.sock = sock
                            connection.request("GET", path)
                            response = connection.getresponse()
                            self.assertEqual(response.status, 200)
                            self.assertEqual(response.headers.get_content_type(), mime)
                            return response.read()

                page = fetch(endpoint.path, "text/html")
                self.assertIn(b"background:#fff", page)
                self.assertNotIn(b"prefers-color-scheme", page)
                self.assertIn(b"manifest.webmanifest", page)
                self.assertIn(b"serviceWorker.register", page)
                self.assertIn(b"respondWith", fetch("/pwa/sw.js", "text/javascript"))
                manifest = json.loads(fetch("/pwa/manifest.webmanifest", "application/manifest+json"))
                self.assertEqual(manifest["display"], "standalone")
                self.assertEqual(manifest["scope"], endpoint.path)
                self.assertEqual(manifest["start_url"], endpoint.path)
                self.assertEqual({i["sizes"] for i in manifest["icons"]}, {"192x192", "512x512"})
                for icon in manifest["icons"]:
                    image = fetch(icon["src"], "image/png")
                    self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
                    self.assertEqual(struct.unpack_from(">II", image, 16),
                                     tuple(map(int, icon["sizes"].split("x"))))

    def test_configured_endpoint_takes_precedence_and_invalid_url_is_rejected(self):
        with patch.object(adapter, "pwa_site") as local:
            with patch.dict(os.environ, ARGON_PWA_PERMISSIONS_FIXTURE="http://example.org/"):
                with self.assertRaises(Unavailable):
                    adapter.pwa_permissions(Mock())
            with patch.dict(os.environ, ARGON_PWA_PERMISSIONS_FIXTURE="https://example.org/"):
                with patch.object(adapter, "check_pwa_permissions") as check:
                    device = Mock()
                    adapter.pwa_permissions(device)
                    check.assert_called_once_with(device, "https://example.org/")
            local.assert_not_called()

    def test_same_host_on_other_port_cannot_confirm_webapk_launch(self):
        device = Mock()
        device.shell.return_value = ""
        device.tabs.return_value = [{"url": "https://example.org:8080/", "id": "other"},
                                    {"url": "https://example.org:8443/", "id": "expected"}]
        device.evaluate.return_value = True
        self.assertEqual(adapter.launch_webapk(device, "pkg", "https://example.org:8443/"), "expected")
        device.evaluate.assert_called_once()

    def test_persistent_grant_is_scoped_to_native_site_prompt(self):
        tree = ET.Element("hierarchy")
        def node(parent, resource, text="", kind="Button", package=APP):
            return ET.SubElement(parent, "node", {"text": text, "package": package,
                                 "resource-id": package + ":id/" + resource if resource else "",
                                 "bounds": "[0,0][200,40]", "class": "android.widget." + kind,
                                 "enabled": "true", "clickable": "true"})
        device = Android.__new__(Android)
        url = "https://argon-visual.example.com:36803/pwa/"
        node(tree, "text", "argon-visual.example.com:36803 wants to use your microphone", "TextView")
        group = node(tree, "button_group", kind="LinearLayout")
        grant = node(group, "", "Allow while visiting the site")
        node(group, "", "Allow this time")
        node(group, "", "Never allow")
        node(tree, "", "Allow")
        self.assertIs(adapter.pwa_permission_control(device, tree, url, "microphone"), grant)
        self.assertIsNone(adapter.pwa_permission_control(device, tree, url, "camera"))
        self.assertIsNone(adapter.pwa_permission_control(device, tree, url.replace(":36803", ""), "microphone"))
        grant.set("enabled", "false")
        self.assertIsNone(adapter.pwa_permission_control(device, tree, url, "microphone"))
        android = node(tree, "permission_allow_foreground_only_button", package="com.android.permissioncontroller")
        self.assertIsNone(adapter.pwa_permission_control(device, tree, url, "microphone"))
        message = node(tree, "permission_message", "Allow Argon Test to send notifications?",
                       "TextView", "com.android.permissioncontroller")
        self.assertIsNone(adapter.pwa_permission_control(device, tree, url, "microphone"))
        message.set("text", "Allow another app to record audio?")
        self.assertIsNone(adapter.pwa_permission_control(device, tree, url, "microphone"))
        message.set("text", "Allow Argon Test to record audio?")
        self.assertIs(adapter.pwa_permission_control(device, tree, url, "microphone"), android)

    def test_webapk_denials_are_measured_without_answering_prompts(self):
        device = Mock()
        device.wait_web.return_value = "denied"
        results = adapter.pwa_permission_requests(device, "https://example.org", "webapk")
        self.assertEqual(results, {key: "denied" for key in adapter.PWA_PERMISSIONS})
        device.tap_node.assert_not_called()
        device.tree.assert_not_called()



    def test_permission_snapshot_requires_same_trusted_origin_and_records_grants_separately(self):
        device = Mock()
        device.evaluate.return_value = False
        with self.assertRaises(Unavailable):
            adapter.pwa_permission_snapshot(device, "https://example.org")
        device.evaluate.assert_called_once()
        device.reset_mock()
        snapshot = {"grants": {"camera": "prompt", "microphone": "granted",
                               "geolocation": "granted"},
                    "devices": {"camera": 0, "microphone": 1}}
        device.evaluate.side_effect = [True, snapshot]
        self.assertEqual(adapter.pwa_permission_snapshot(device, "https://example.org"), snapshot)
        expression = device.evaluate.call_args.args[0]
        self.assertIn("navigator.permissions.query", expression)
        self.assertIn("enumerateDevices()", expression)
        self.assertNotIn("getUserMedia", expression)


    def synthetic_location_setup(self, *, mode="Uid mode: MOCK_LOCATION: allow", fail="", twice=False):
        runner = (Path(__file__).resolve().parent / "android" / "run-on-arm64.sh").read_text()
        start = runner.index("    configure_test_location() {")
        end = runner.index("\n    }", start) + len("\n    }")
        definition = runner[start:end]
        # Execute the production shell routine, recording calls and simulating
        # AOSP's replacement semantics; never start a guest or alter the host.
        fake = """
set -euo pipefail
declare -A configured
adb() {
    printf '%s\\n' "$*" >&2
    if [[ "$1 $2 $3 $4" = "shell cmd appops set" ]]; then
        [[ "$FAIL" != "set" ]]
    elif [[ "$1 $2 $3 $4" = "shell cmd appops get" ]]; then
        printf '%s\\n' "$MOCK_MODE"
        [[ "$FAIL" != "get" ]]
    elif [[ "$1 $2 $3 $4 $5" = "shell cmd location providers add-test-provider" ]]; then
        [[ "$FAIL" != "add" ]] || return 1
        configured[$6]=1
    elif [[ "$1 $2 $3 $4 $5" = "shell cmd location providers set-test-provider-enabled" ]]; then
        [[ "$FAIL" != "enable" && "${configured[$6]:-}" = "1" ]]
    elif [[ "$1 $2 $3 $4 $5" = "shell cmd location providers set-test-provider-location" ]]; then
        [[ "$FAIL" != "location" && "${configured[$6]:-}" = "1" ]]
    fi
}
"""
        return subprocess.run(["bash", "-c", fake + definition +
                               "\nconfigure_test_location" * (2 if twice else 1)],
                              capture_output=True, text=True,
                              env={**os.environ, "MOCK_MODE": mode, "FAIL": fail})

    def test_synthetic_location_requires_exact_uid_mock_appops_before_providers(self):
        for mode, failure in (("Uid mode: MOCK_LOCATION: allow", "set"),
                              ("Uid mode: MOCK_LOCATION: allow", "get"),
                              ("Uid mode: MOCK_LOCATION: default", ""),
                              ("Uid mode: MOCK_LOCATION: deny", ""),
                              ("Uid mode: MOCK_LOCATION: foreground", ""),
                              ("MOCK_LOCATION: allow", ""),
                              ("Uid mode: CAMERA: allow", ""),
                              ("Uid mode: MOCK_LOCATION: allowed", ""),
                              ("Uid mode: MOCK_LOCATION: deny; reason=allow", ""),
                              ("Uid mode: MOCK_LOCATION: allow\nUid mode: MOCK_LOCATION: deny", ""),
                              ("No operations.", ""), ("", "")):
            with self.subTest(mode=mode, failure=failure):
                result = self.synthetic_location_setup(mode=mode, fail=failure)
                lines = result.stderr.splitlines()
                self.assertEqual(lines[:2], [
                    "shell cmd location set-location-enabled true --user 0",
                    "shell cmd appops set --uid 2000 android:mock_location allow"])
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(lines), 2 if failure == "set" else 3)
                self.assertFalse(any("location providers" in line for line in lines))

    def test_synthetic_location_setup_replaces_providers_without_removal(self):
        for mode in ("Uid mode: MOCK_LOCATION: allow", "Uid mode: MOCK_LOCATION: allow\r"):
            with self.subTest(mode=mode):
                result = self.synthetic_location_setup(mode=mode, twice=True)
                lines = result.stderr.splitlines()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(lines), 24)
                for provider in ("gps", "network", "fused"):
                    self.assertEqual(sum(line.startswith(
                        f"shell cmd location providers add-test-provider {provider} ")
                                         for line in lines), 2)
                    self.assertEqual(lines.count(f"shell cmd location providers set-test-provider-enabled {provider} true"), 2)
                    self.assertEqual(lines.count(f"shell cmd location providers set-test-provider-location {provider} --location 0.0,0.0 --accuracy 5"), 2)
                self.assertFalse(any("remove-test-provider" in line for line in lines))

    def test_synthetic_location_setup_propagates_provider_failures(self):
        for failure, length in (("add", 4), ("enable", 5), ("location", 6)):
            with self.subTest(failure=failure):
                result = self.synthetic_location_setup(fail=failure)
                lines = result.stderr.splitlines()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(lines), length)
                self.assertFalse(any("location providers" in line and "network" in line for line in lines))

    @patch.dict(os.environ, ARGON_VISUAL_SYNTHETIC_LOCATION="0")
    def test_geolocation_result_budget_extends_past_js_timeout_after_late_grant(self):
        device = Mock()
        device.evaluate.return_value = True
        device.wait_web.return_value = "allowed"
        button = Mock()
        with patch.object(adapter, "PWA_PERMISSIONS", {"geolocation": "Location"}), \
                patch.object(adapter, "pwa_permission_control", return_value=button), \
                patch.object(adapter, "refresh_pwa_location"), \
                patch.object(adapter.time, "monotonic", side_effect=[0, 13.9, 13.95, 13.99, 14]), \
                patch.object(adapter.time, "sleep"):
            result = adapter.pwa_permission_requests(device, "https://example.org", "before", allow_prompt=True)
        self.assertEqual(result, {"geolocation": "allowed"})
        device.tap_node.assert_called_once_with(button)
        request = " ".join(device.evaluate.call_args_list[1].args[0].split())
        self.assertIn("{timeout: 20000, maximumAge: 0, enableHighAccuracy: false}", request)
        device.wait_web.assert_called_once_with(
            '(isSecureContext && location.origin === new URL("https://example.org").origin) && window.argonPermissionResult',
            timeout=25)

    def test_slow_or_completed_native_prompt_is_never_tapped(self):
        for times, evaluations in (([0, 13, 14], [True, True, True]),
                                   ([0, 13, 13.5], [True, True, True, False]),
                                   ([0, 13, 13.5, 14], [True, True, True, True])):
            with self.subTest(times=times):
                device = Mock()
                device.evaluate.side_effect = evaluations
                device.wait_web.return_value = "allowed"
                with patch.object(adapter, "PWA_PERMISSIONS", {"geolocation": "Location"}), \
                        patch.object(adapter, "pwa_permission_control", return_value=Mock()), \
                        patch.object(adapter, "refresh_pwa_location"), \
                        patch.object(adapter.time, "monotonic", side_effect=times), \
                        patch.object(adapter.time, "sleep"):
                    adapter.pwa_permission_requests(device, "https://example.org", "before", allow_prompt=True)
                device.tree.assert_called_once()
                device.tap_node.assert_not_called()
                self.assertEqual(device.wait_web.call_args.kwargs["timeout"], 25)

    def test_geolocation_timeout_is_not_a_permission_denial_or_grant(self):
        device = Mock()
        device.evaluate.return_value = True
        device.wait_web.return_value = "error-3"
        with patch.object(adapter, "PWA_PERMISSIONS", {"geolocation": "Location"}), \
                patch.object(adapter, "refresh_pwa_location"):
            for phase in ("webapk", "after"):
                self.assertEqual(adapter.pwa_permission_requests(device, "https://example.org", phase),
                                 {"geolocation": "error-3"})
            with self.assertRaises(Unavailable):
                adapter.require_ordinary_permissions({"geolocation": "error-3"})
        self.assertEqual([call.kwargs["timeout"] for call in device.wait_web.call_args_list], [25, 25])
        device.tap_node.assert_not_called()
        device.tree.assert_not_called()

    def test_device_errors_cannot_confirm_ordinary_permission_requests(self):
        for outcomes in (
                {"camera": "NotFoundError", "microphone": "allowed", "geolocation": "error-2"},
                {"camera": "granted", "microphone": "allowed", "geolocation": "allowed"},
                {"microphone": "allowed", "geolocation": "allowed"}):
            with self.subTest(outcomes=outcomes), self.assertRaises(Unavailable) as error:
                adapter.require_ordinary_permissions(outcomes)
            self.assertEqual(error.exception.reason, "DEPENDENCY")
        adapter.require_ordinary_permissions(dict.fromkeys(adapter.PWA_PERMISSIONS, "allowed"))


    @patch.dict(os.environ, ARGON_VISUAL_SYNTHETIC_LOCATION="1")
    def test_synthetic_fixes_do_not_override_unavailable_web_position(self):
        device = Mock()
        device.evaluate.return_value = True
        device.wait_web.return_value = "error-2"
        with patch.object(adapter, "PWA_PERMISSIONS", {"geolocation": "Location"}):
            result = adapter.pwa_permission_requests(device, "https://example.org", "after")
            self.assertEqual(result, {"geolocation": "error-2"})
            with self.assertRaises(Unavailable) as error:
                adapter.require_ordinary_permissions(result)
        self.assertEqual(error.exception.reason, "DEPENDENCY")
        self.assertIn("enableHighAccuracy: true", device.evaluate.call_args_list[1].args[0])
        self.assertEqual([cmd.args[4] for cmd in device.shell.call_args_list],
                         ["gps", "network", "fused"] * 2)

    @patch.dict(os.environ, ARGON_VISUAL_SYNTHETIC_LOCATION="1")
    @patch.object(adapter, "PWA_PERMISSIONS", {"geolocation": "Location"})
    def test_granted_but_unavailable_position_is_reacquired_once(self):
        for final in ("allowed", "error-2", "denied", "error-3"):
            with self.subTest(final=final):
                device = Mock()
                device.shell.return_value = ("android.permission.ACCESS_FINE_LOCATION: granted=true, flags=[]"
                                             " private diagnostic text")
                device.evaluate.side_effect = [True, True, ["granted", "provider"], True, ["granted", "empty"]]
                device.wait_web.side_effect = ["error-2", final]
                result = adapter.pwa_permission_requests(device, "https://example.org", "before")
                self.assertEqual(result, {"geolocation": final})
                self.assertEqual(device.wait_web.call_count, 2)
                self.assertEqual(device.evaluate.call_args_list[1], device.evaluate.call_args_list[3])
                device.observe.assert_any_call("pwa-before-location-unavailable-1", {
                    "grant": "granted", "cause": "provider", "fine": "true", "coarse": "unknown"})
                self.assertNotIn("private diagnostic text", str(device.observe.call_args_list))
                device.tap_node.assert_not_called()

    @patch.dict(os.environ, ARGON_VISUAL_SYNTHETIC_LOCATION="1")
    @patch.object(adapter, "PWA_PERMISSIONS", {"geolocation": "Location"})
    def test_no_location_retry_without_an_unambiguous_ordinary_grant(self):
        for phase, result, status in (
                ("before", "error-2", ["prompt", "provider"]),
                ("before", "error-2", ["denied", "provider"]),
                ("after", "error-2", ["granted", "permission"]),
                ("before", "denied", None), ("before", "error-3", None),
                ("webapk", "error-2", None)):
            with self.subTest(phase=phase, result=result, status=status):
                device = Mock()
                device.shell.return_value = ""
                device.evaluate.side_effect = [True, True] + ([status] if status else [])
                device.wait_web.return_value = result
                self.assertEqual(adapter.pwa_permission_requests(device, "https://example.org", phase),
                                 {"geolocation": result})
                device.wait_web.assert_called_once()
                device.tap_node.assert_not_called()
                if phase == "webapk":
                    device.shell.assert_not_called()

    def test_synthetic_location_refresh_is_worker_and_ordinary_phase_only(self):
        device = Mock()
        with patch.dict(os.environ, ARGON_VISUAL_SYNTHETIC_LOCATION=""):
            adapter.refresh_pwa_location(device, "before")
        device.shell.assert_not_called()
        with patch.dict(os.environ, ARGON_VISUAL_SYNTHETIC_LOCATION="1"):
            adapter.refresh_pwa_location(device, "webapk")
            device.shell.assert_not_called()
            adapter.refresh_pwa_location(device, "before")
        self.assertEqual(device.shell.call_count, 3)
        for provider, call in zip(("gps", "network", "fused"), device.shell.call_args_list):
            self.assertEqual(call.args, ("cmd", "location", "providers", "set-test-provider-location",
                                         provider, "--location", "0.0,0.0", "--accuracy", "5"))
