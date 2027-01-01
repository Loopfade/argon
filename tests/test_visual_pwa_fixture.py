"""Exercise the local PWA over real TLS and keep deployment checks strict."""

from contextlib import nullcontext
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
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
    import run_regression as runner
    from android_adapter import APP, Android, Unavailable
    from https_fixture import FIRST_HOST, HTTPS_CASES, make_identity
    from pwa_fixture import pwa_site
finally:
    sys.path.pop(0)


class PwaFixtureTests(unittest.TestCase):
    @patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="worker")
    def test_local_upgrade_survives_replace_only_with_both_markers(self):
        apps = (("local-first", "https://a.test/pwa/", "First"),
                ("local-second", "https://b.test/pwa/", "Second"))
        for lost in (None, 0, 1):
            device = Mock(case="PWA-006")
            run = device.run
            run.root = Path("apk")
            run.identity = {"baseline": {"build_run_id": 72}, "candidate": {"build_run_id": 73}}
            run.webapks.return_value = set()
            run.toolbar_position = None
            def install(path, identity, *, replace=False):
                self.assertEqual(replace, identity == run.identity["candidate"])
                run.candidate_ready = replace
            run.verify_install.side_effect = install
            device.tabs.return_value = [{"id": "a"}, {"id": "b"}]
            markers = []
            baseline_reads = []
            def evaluate(expr):
                if "setItem" in expr:
                    value = expr.split('"')[1]
                    markers.append(value)
                    return value
                index = 2 - len(markers)
                if "getItem" in expr:
                    if len(baseline_reads) < 2:
                        pos = len(baseline_reads)
                        baseline_reads.append(pos)
                        self.assertEqual(run.verify_install.call_count, 1)
                        device.exit_app.assert_called_once()
                        return dict(href=apps[pos][1], marker=markers[pos])
                    value = markers.pop(0)
                    return dict(href=apps[index][1], marker=None if index == lost else value)
                return dict(href=apps[index][1], dark=bool(index),
                            ua="Android Mobile" if not index else "X11")
            device.evaluate.side_effect = evaluate
            pair = nullcontext((apps, {item[0]: None for item in apps}))
            with (patch.object(adapter, "local_installed_pair", return_value=pair),
                  patch.object(adapter, "settings_page"), patch.object(adapter, "pwa_setting") as settings,
                  patch.object(adapter, "launcher_permission_app", side_effect=["x", "y", "cold-a", "cold-b", "a", "b"])):
                if lost is None:
                    self.assertIn("без очистки", adapter.pwa_local_upgrade(device))
                    self.assertEqual(sum(bool(c.kwargs.get("verify")) for c in settings.call_args_list), 12)
                else:
                    with self.assertRaisesRegex(runner.ExpectationFailed, "маркер"):
                        adapter.pwa_local_upgrade(device)
            self.assertEqual([c.args[0] for c in device.step.call_args_list], [1, 2, 3, 4])
            device.prepare.assert_called_once()
            self.assertEqual(run.verify_install.call_count, 2)
            run.restore_candidate.assert_not_called()

    @patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="worker")
    def test_local_upgrade_requires_baseline_and_restores_after_interruption(self):
        self.assertIn("PWA-006", HTTPS_CASES)
        device = Mock(case="PWA-006")
        run = device.run
        run.root = Path("apk")
        run.webapks.return_value = set()
        run.identity = {"candidate": {"build_run_id": 3}}
        with self.assertRaises(Unavailable):
            adapter.pwa_local_upgrade(device)
        device.adb.assert_not_called()
        run.identity["baseline"] = {"build_run_id": 2}
        run.verify_install.side_effect = RuntimeError("installation failed")
        with self.assertRaisesRegex(RuntimeError, "installation failed"):
            adapter.pwa_local_upgrade(device)
        run.restore_candidate.assert_called_once_with("PWA-006")

    def test_missing_cold_marker_blocks_update(self):
        apps = [("first", "https://a.test/", "A"), ("second", "https://b.test/", "B")]
        a = Mock()
        a.evaluate.side_effect = ["01", "02", dict(href=apps[0][1], marker="01"),
                                  dict(href=apps[1][1], marker=None)]
        with patch.object(adapter, "launcher_permission_app"), patch.object(
                adapter.os, "urandom", side_effect=[bytes([1]), bytes([2])]):
            with self.assertRaisesRegex(Unavailable, "second: маркер отсутствует") as exc:
                adapter.upgrade_local_pair(a, apps)
        self.assertEqual(exc.exception.reason, "PRECONDITION")
        a.run.verify_install.assert_not_called()
        a.observe.assert_called_with("upgrade-baseline-second", {"url_matches": True, "marker": "missing"})

    def test_candidate_address_and_marker_fail_separately(self):
        a = Mock()
        for href, marker, reason in (("other", "same", "адрес"), ("url", "other", "маркер изменился"),
                                     ("url", None, "маркер отсутствует")):
            a.evaluate.return_value = dict(href=href, marker=marker)
            with self.assertRaisesRegex(runner.ExpectationFailed, reason):
                adapter.check_upgrade_marker(a, "second", "url", "same", before=False)

    def test_shortcut_diagnosis_is_scoped_to_native_install_log_and_site(self):
        source = "https://example.org/"
        with TemporaryDirectory() as work:
            reports = Path(work)
            flow = reports / "install-demo"
            log = flow / "attempt" / "install-pwa" / "logs" / "device-logcat.txt"
            self.assertIn("не подтверждена", runner.shortcut_diagnostic(flow, source))
            log.parent.mkdir(parents=True)
            log.write_text(f"I chromium: [INFO:CONSOLE:0] Failed to install WebAPK for '{source}' private text")
            for folder, baseline in ((reports, True), (flow, False)):
                details = runner.shortcut_diagnostic(folder, source, baseline=baseline)
                self.assertIn("ошибке установки", details)
                self.assertNotIn("private text", details)
                root = reports / "baseline" if baseline else reports
                root.mkdir(exist_ok=True)
                name = "demo" if baseline else "install-demo"
                evidence = root / f"{name}-installability.json"
                evidence.write_text('{"webapk_error":"SERVER_URL_INVALID"}')
                self.assertIn("SERVER_URL_INVALID", runner.shortcut_diagnostic(folder, source, baseline=baseline))
                evidence.write_text('{"webapk_error":"private text"}')
                self.assertEqual(details, runner.shortcut_diagnostic(folder, source, baseline=baseline))
                other = runner.shortcut_diagnostic(folder, source + "other", baseline=baseline)
                self.assertIn("не подтверждена", other)

    @patch.object(runner, "prepare_install")
    @patch.object(runner, "execute", return_value=0)
    def test_shortcut_probe_is_scoped_to_disposable_permission_fixture(self, execute, prepare):
        with TemporaryDirectory() as work:
            run = Mock(dir=Path(work))
            run.flow.return_value = 0
            for case, label, container, opt_in, allowed in (
                    ("PWA-005", "permission-fixture", "worker", True, True),
                    ("PWA-005", "permission-fixture", "", True, False),
                    ("PWA-005", "permission-fixture", "worker", False, False),
                    ("PWA-004", "permission-fixture", "worker", True, False),
                    ("PWA-005", "other", "worker", True, False)):
                folder = run.dir / case / label
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "pwa-shortcut-fallback.png").touch()
                with patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER=container):
                    args = (run, case, label, "https://example.org/")
                    if allowed:
                        self.assertIsNone(runner.Run.install_pwa(*args, standalone_probe=opt_in))
                    else:
                        with self.assertRaises(Unavailable):
                            runner.Run.install_pwa(*args, standalone_probe=opt_in)
                    self.assertEqual(run.flow.call_args.args[-1],
                                     "ARGON_STANDALONE_PROBE=" + ("yes" if allowed else "no"))

    @patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="isolated")
    @patch.object(adapter.time, "sleep")
    def test_pin_only_the_matching_local_app_and_require_its_own_window(self, sleep):
        source = "https://argon-visual.example.com:4443/pwa/"
        device = Mock(case="PWA-005")
        device.matches.side_effect = lambda *args, **kw: Android.matches(device, *args, **kw)
        def tree(*labels):
            root = ET.Element("hierarchy")
            for label in labels:
                ET.SubElement(root, "node", text=label, package="com.android.launcher3",
                              bounds="[10,10][100,100]")
            return root
        title = "Argon PWA abcdef"
        device.tree.return_value = tree("Argon Test", "Other", "Add to home screen")
        with self.assertRaises(Unavailable):
            adapter.launcher_permission_app(device, title, source, pin=True)
        device.tap_node.assert_not_called()
        dialog = tree("Argon Test", "Add to home screen")
        ET.SubElement(dialog, "node", package="com.android.launcher3", bounds="[10,10][100,100]",
                      **{"resource-id": "com.android.launcher3:id/widget_cell"})
        device.tree.side_effect = [dialog, tree(title)]
        device.tabs.return_value = [{"url": source + "other", "id": "wrong"},
                                    {"url": source, "id": "ordinary"}, {"url": source, "id": "app"}]
        device.evaluate.side_effect = [False, True]
        self.assertEqual(adapter.launcher_permission_app(device, title, source, pin=True), "app")
        self.assertEqual(device.tap_node.call_count, 2)
        self.assertEqual(device.evaluate.call_count, 2)
        self.assertIn("display-mode", device.evaluate.call_args.args[0])

    @patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="")
    def test_launcher_is_not_used_outside_worker(self):
        device = Mock(case="PWA-005")
        with self.assertRaises(Unavailable):
            adapter.launcher_permission_app(device, "Test", "https://example.org/", pin=True)
        device.tree.assert_not_called()

    def test_ordinary_tab_cannot_replace_standalone(self):
        source = "https://example.org/pwa/"
        device = Mock()
        device.tabs.return_value = [{"url": source, "id": "ordinary"}]
        device.evaluate.return_value = False
        with patch.object(adapter.time, "monotonic", side_effect=[0, 1, 21]), patch.object(adapter.time, "sleep"):
            with self.assertRaises(Unavailable) as error:
                adapter.wait_webapp_window(device, source, local_launcher=True)
        self.assertEqual(error.exception.reason, "DEPENDENCY")

    @patch.object(adapter.time, "sleep")
    def test_disappearing_webapp_target_is_reacquired_without_replaying_launch(self, sleep):
        source = "https://example.org:4443/pwa/"
        device = Mock()
        stale = [{"url": source, "id": "stale"}]
        fresh = [{"url": source + "other", "id": "other"}, {"url": source, "id": "ordinary"},
                 {"url": source, "id": "app"}]
        device.tabs.side_effect = [stale, fresh, fresh]
        device.evaluate.side_effect = [Unavailable("target replaced"), False, True]
        self.assertEqual(adapter.wait_webapp_window(device, source, local_launcher=True), "app")
        self.assertEqual(device.evaluate.call_count, 3)
        device.use_tab.assert_called_with("app")
        self.assertIn('location.href === "' + source + '"', device.evaluate.call_args.args[0])
        self.assertIn("display-mode", device.evaluate.call_args.args[0])
        device.shell.assert_not_called()
        sleep.assert_called_once()

    def test_missing_target_can_reappear_before_list_refresh(self):
        source = "https://example.org/pwa/"
        with TemporaryDirectory() as work:
            device = Android(Mock(dir=Path(work)), "PWA-004")
            device.port = 1234
            device.tabs = Mock(return_value=[{"url": source, "id": key}
                                             for key in ("stale", "loading", "frozen", "ordinary", "app")])
            missing = subprocess.CompletedProcess([], 1, "", "Error: No matching inspectable Android tab\n")
            loading = subprocess.CompletedProcess([], 1, "", "Error: Cannot find default execution context\n")
            frozen = subprocess.CompletedProcess([], 1, "", "CommandTimeout [Error]: DevTools Runtime.evaluate timed out\n")
            def answer(value):
                return subprocess.CompletedProcess([], 0, json.dumps({"result": {"value": value}}), "")
            replies = [missing, loading, frozen, answer(False), answer(True)]
            with patch.object(adapter.subprocess, "run", side_effect=replies) as run:
                self.assertEqual(adapter.wait_webapp_window(device, source, local_launcher=True), "app")
            requests = [json.loads(call.kwargs["input"]) for call in run.call_args_list]
            self.assertEqual([r["target"] for r in requests], ["stale", "loading", "frozen", "ordinary", "app"])
            self.assertTrue(all("display-mode" in r["params"]["expression"] for r in requests))

    def test_persistent_window_timeout_remains_an_execution_error(self):
        source = "https://example.org/pwa/"
        device = Mock()
        device.tabs.return_value = [{"url": source, "id": "stalled"}]
        device.evaluate.side_effect = adapter.TargetNotReady("timeout")
        with patch.object(adapter.time, "monotonic", side_effect=[0, 1, 21]):
            with self.assertRaisesRegex(adapter.TargetNotReady, "timeout"):
                adapter.wait_webapp_window(device, source, local_launcher=True)
        device.use_tab.assert_called_with(None)
        device.evaluate.assert_called_once()

    def test_pwa_choices_returns_to_list_via_toolbar_after_picker_closes(self):
        device = Mock(case="PWA-004")
        apps = (("a", "https://example.org/", "First"), ("b", "https://example.com/", "Second"))
        device.evaluate.side_effect = [{"ua": "Android Mobile", "dark": False}, {"ua": "X11", "dark": True}]
        pair = nullcontext((apps, {"a": "package.a", "b": "package.b"}))
        with (patch.object(adapter, "installed_pair", return_value=pair),
              patch.object(adapter, "settings_page"), patch.object(adapter, "pwa_setting"),
              patch.object(adapter, "launch_webapk", side_effect=["window-a", "window-b"])):
            adapter.pwa_choices(device)
        device.key.assert_not_called()
        device.find.assert_called_once_with(adapter.PWA_VERSION)
        up, second = device.tap.call_args_list[-2:]
        self.assertIn("Navigate up", up.args[0])
        self.assertEqual(up.kwargs["kind"], "ImageButton")
        self.assertEqual(second.args, ("Second",))

    def test_webapp_evaluation_failure_on_live_target_is_not_retried(self):
        source = "https://example.org/pwa/"
        device = Mock()
        device.tabs.return_value = [{"url": source, "id": "live"}]
        device.evaluate.side_effect = Unavailable("live evaluation failed")
        with self.assertRaisesRegex(Unavailable, "live evaluation failed"):
            adapter.wait_webapp_window(device, source)
        device.evaluate.assert_called_once()
        device.use_tab.assert_called_with(None)

    @patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="worker")
    def test_pair_requires_two_verified_distinct_apps_on_separate_hosts(self):
        for case in ("PWA-002", "PWA-004"):
            for targets in (("app-a", "app-b"), ("same", "same")):
                device = Mock(case=case)
                device.run.install_pwa.side_effect = [
                    adapter.WebApkServerUnavailable("no server"), None, None]
                titles = []

                def site(a, label, title, host):
                    titles.append(title)
                    return nullcontext(f"https://{host}:4443/pwa/")

                with (patch.object(adapter, "pwa_site", side_effect=site),
                      patch.object(adapter, "verify_https"),
                      patch.object(adapter, "manifest_names", side_effect=lambda a: [titles[-1]]),
                      patch.object(adapter, "launcher_permission_app", side_effect=targets) as launch):
                    if targets[0] == targets[1]:
                        with self.assertRaises(Unavailable), adapter.installed_pair(device):
                            self.fail("duplicate window accepted")
                    else:
                        with adapter.installed_pair(device) as (apps, packages):
                            self.assertEqual(len(set(titles)), 2)
                            self.assertEqual(len({urlsplit(url).hostname for _, url, _ in apps}), 2)
                            self.assertTrue(all(adapter.local_pair_site(case, key, url)
                                                for key, url, _ in apps))
                            self.assertEqual(list(packages.values()), [None, None])
                    self.assertEqual(launch.call_count, 2)
                    self.assertEqual(device.wait_web.call_count, 2)

    def test_pair_never_substitutes_for_upgrade_or_unrelated_failure(self):
        for case, worker, error in (
                ("PWA-003", "worker", adapter.WebApkServerUnavailable("no server")),
                ("PWA-002", "", adapter.WebApkServerUnavailable("no server")),
                ("PWA-004", "worker", Unavailable("site down"))):
            device = Mock(case=case)
            device.run.install_pwa.side_effect = error
            with (patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER=worker),
                  patch.object(adapter, "pwa_site") as site,
                  self.assertRaises(Unavailable), adapter.installed_pair(device)):
                self.fail("external requirement lost")
            site.assert_not_called()
        for case, label, url in (
                ("PWA-002", "local-first", "https://example.org:4443/pwa/"),
                ("PWA-003", "local-first", "https://argon-visual.example.com:4443/pwa/"),
                ("PWA-004", "local-second", "https://argon-visual.example.com:4443/pwa/")):
            self.assertFalse(adapter.local_pair_site(case, label, url))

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

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    @patch.dict(os.environ, ARGON_VISUAL_SYNTHETIC_LOCATION="1")
    @patch.object(adapter, "PWA_PERMISSIONS", {"geolocation": "Location"})
    def test_approximate_retry_needs_position_and_releases_watcher(self):
        device = Mock()
        device.shell.return_value = ""
        device.evaluate.side_effect = [True, True, ["granted", "approximate"], True]
        device.wait_web.side_effect = ["error-2", "allowed"]
        adapter.pwa_permission_requests(device, "https://example.org", "before")
        retry = device.evaluate.call_args_list[3].args[0]
        subprocess.run(["node", "-e", """
            const assert = require('assert');
            const window = {}, location = {origin:'https://example.org'}, isSecureContext = true;
            for (const expected of ['allowed', 'denied', 'error-2', 'error-3']) {
                let success, failure, timeout, cleared = 0;
                const navigator = {geolocation:{
                    watchPosition(ok, fail, options) {
                        assert(options.enableHighAccuracy);
                        success = ok; failure = fail; return 7;
                    },
                    clearWatch(id) { assert.equal(id, 7); cleared++; }
                }};
                const setTimeout = fn => { timeout = fn; return 1; };
                const clearTimeout = id => assert.equal(id, 1);
                """ + retry + """;
                failure({code:2, message:'Cannot generate approximate location.'});
                assert.strictEqual(window.argonPermissionResult, null);
                if (expected === 'allowed') success();
                else if (expected === 'error-3') timeout();
                else failure({code:expected === 'denied' ? 1 : 2});
                success();
                assert.equal(window.argonPermissionResult, expected);
                assert.equal(cleared, 1);
            }
        """], check=True)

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
