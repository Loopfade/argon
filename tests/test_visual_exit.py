"""Regression tests for exit-case expectations and native UI recovery."""

from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import Android, ExpectationFailed, Unavailable
    import android_exit
finally:
    sys.path.pop(0)


FIXTURE_URL = "http://127.0.0.1:44935/"
TAB_GRID = ElementTree.fromstring(f"""
<node resource-id="app:id/tab_list_recycler_view" bounds="[0,160][720,1168]">
  <node resource-id="app:id/tab_title" text="{android_exit.FIXTURE_TITLE}" bounds="[108,288][256,368]"/>
  <node resource-id="app:id/tab_title" text="{android_exit.FIXTURE_TITLE}" bounds="[452,288][600,368]"/>
</node>
""")


class ExitTests(unittest.TestCase):
    def test_journal_probe_never_records_private_filenames_or_interrupts_without_signal(self):
        for result, readable in [(Unavailable("denied"), False), ("private.xml", True), ("argon_exit.xml", True)]:
            device = Mock(spec=Android)
            device.shell.side_effect = [result]
            with (patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                  patch.object(android_exit, "exit_settings"), patch.object(android_exit, "seed_state"),
                  self.assertRaises(Unavailable) as error):
                android_exit.exit_interrupted(device)
            self.assertEqual(error.exception.reason, "PRECONDITION")
            info = device.observe.call_args.args[1]
            self.assertEqual(info["profile_readable"], readable)
            self.assertFalse(info["interrupt_signal"])
            self.assertNotIn(".xml", str(info))
            device.shell.assert_called_once()

    def notification_surface(self, origin):
        prefix = android_exit.APP + ":id/"
        return ElementTree.fromstring(f"""
            <hierarchy>
                <node package="{android_exit.APP}" resource-id="{prefix}message_banner" bounds="[1,1][80,20]">
                    <node package="{android_exit.APP}" resource-id="{prefix}message_title"
                          text="Get notifications?" bounds="[2,2][30,10]"/>
                    <node package="{android_exit.APP}" resource-id="{prefix}message_description"
                          text="From {origin}" bounds="[2,11][30,19]"/>
                    <node package="{android_exit.APP}" resource-id="{prefix}message_secondary_button"
                          bounds="[35,2][49,19]"/>
                    <node package="{android_exit.APP}" resource-id="{prefix}message_primary_button"
                          text="Allow" bounds="[51,2][78,19]"/>
                </node>
            </hierarchy>
        """)

    def test_notification_fixture_denies_from_the_verified_banners_secondary_menu(self):
        banner = self.notification_surface(FIXTURE_URL.rstrip("/"))
        menu = ElementTree.fromstring(f"""
            <hierarchy>
                <node package="{android_exit.APP}" resource-id="{android_exit.APP}:id/menu_list"
                      bounds="[3,21][81,46]">
                    <node package="{android_exit.APP}" class="android.widget.TextView"
                          text="Don't allow" bounds="[4,23][80,31]"/>
                    <node package="{android_exit.APP}" class="android.widget.TextView"
                          text="Manage" bounds="[4,33][80,44]"/>
                </node>
            </hierarchy>
        """)
        device = Mock(spec=Android)
        device.tree.side_effect = (banner, menu)
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        device.evaluate.side_effect = ("default", 100.5, "denied")
        with (patch.object(android_exit, "tap_link"), patch("android_exit.time.sleep")):
            android_exit.seed_exit_notification(device, FIXTURE_URL)
        self.assertEqual(device.tap_node.call_args_list, [call(banner[0][2]), call(menu[0][0])])
        device.observe.assert_called_once_with("exit-notification-before-exit", {"permission": "denied"})

    def test_notification_fixture_does_not_open_a_banner_for_another_origin(self):
        device = Mock(spec=Android)
        device.tree.return_value = self.notification_surface("http://127.0.0.1:44936")
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        with self.assertRaises(Unavailable):
            android_exit.wait_exit_notification_deny(device, FIXTURE_URL, timeout=0)
        device.tap_node.assert_not_called()
        device.capture.assert_called_once_with("exit-notification-prompt-unresolved")

    def test_notification_fixture_records_an_explicit_browser_denial(self):
        deny = ElementTree.fromstring(f'<node package="{android_exit.APP}"/>')
        device = Mock(spec=Android)
        device.matches.side_effect = ([], [], [deny])
        device.evaluate.side_effect = ("default", 100.5, "denied")
        with (patch.object(android_exit, "tap_link") as tap,
              patch("android_exit.time.monotonic", side_effect=(0, 1.4)),
              patch("android_exit.time.sleep")):
            android_exit.seed_exit_notification(device, FIXTURE_URL)
        tap.assert_called_once_with(device, "notification-permission")
        device.tap_node.assert_called_once_with(deny)
        self.assertEqual(device.wait_web.call_args_list[0], call("window.argonExitNotification === 'denied'"))
        self.assertIn("performance.timeOrigin !== 100.5", device.wait_web.call_args.args[0])
        device.cdp.assert_called_once_with("Page.reload")
        device.observe.assert_called_once_with("exit-notification-before-exit", {"permission": "denied"})

    def test_notification_fixture_ignores_external_dialog_and_cancels_pending_request(self):
        device = Mock(spec=Android)
        device.matches.return_value = [ElementTree.fromstring('<node package="other.app"/>')]
        device.evaluate.side_effect = ("default", 100.5)
        with (patch.object(android_exit, "tap_link"), patch("android_exit.time.monotonic", side_effect=(0, 8)),
              self.assertRaises(Unavailable)):
            android_exit.seed_exit_notification(device, FIXTURE_URL)
        device.tap_node.assert_not_called()
        device.cdp.assert_called_once_with("Page.reload")

    def test_notification_reload_failure_keeps_the_primary_setup_error(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.evaluate.side_effect = ("default", 100.5)
        device.cdp.side_effect = Unavailable("Не завершилась перезагрузка")
        primary = Unavailable("Не нажата ссылка")
        with patch.object(android_exit, "tap_link", side_effect=primary), self.assertRaises(Unavailable) as error:
            android_exit.seed_exit_notification(device, FIXTURE_URL)
        self.assertIs(error.exception, primary)
        device.run.mark_isolation_error.assert_called_once()
        label, observation = device.observe.call_args.args
        self.assertEqual(label, "exit-notification-reload-cleanup-error")
        self.assertEqual(observation["reason"], "Не завершилась перезагрузка")

    def test_notification_state_requires_same_fixture_origin_and_expected_permission(self):
        device = Mock(spec=Android)
        device.evaluate.return_value = "denied"
        self.assertTrue(android_exit.check_exit_notification(device, FIXTURE_URL, "denied", "observed", 2))
        self.assertIn(f'location.origin === "{FIXTURE_URL.rstrip("/")}"', device.evaluate.call_args.args[0])
        with self.assertRaises(ExpectationFailed) as result:
            android_exit.check_exit_notification(device, FIXTURE_URL, "default", "observed", 2)
        self.assertEqual(result.exception.number, 2)
        device.evaluate.return_value = False
        self.assertFalse(android_exit.check_exit_notification(device, FIXTURE_URL, "default", "observed", 2))

    def test_exit_download_needs_the_expected_file_and_complete_contents(self):
        device = Mock(spec=Android)
        path = android_exit.DOWNLOAD_DIR / "argon-exit-qualified.txt"
        device.shell.return_value = path.name + "\n"
        device.adb.side_effect = (android_exit.DOWNLOAD_BODY, b"partial")
        self.assertTrue(android_exit.exit_download_matches(device, path))
        self.assertFalse(android_exit.exit_download_matches(device, path))
        device.adb.reset_mock()
        device.shell.return_value = ""
        self.assertFalse(android_exit.exit_download_matches(device, path))
        device.adb.assert_not_called()

    def test_exit_download_unavailable_observation_preserves_the_other_checks(self):
        device = Mock(spec=Android)
        path = android_exit.DOWNLOAD_DIR / "argon-exit-qualified.txt"
        device.shell.side_effect = Unavailable("Не прочитан каталог загрузок.")
        self.assertFalse(android_exit.check_preserved_exit_download(device, path, 2))
        device.observe.assert_called_once_with("exit-download-after-exit",
                                               {"preserved": None, "reason": "Не прочитан каталог загрузок."})
        device.shell.side_effect = None
        device.shell.return_value = ""
        with self.assertRaises(ExpectationFailed) as error:
            android_exit.check_preserved_exit_download(device, path, 2)
        self.assertEqual(error.exception.number, 2)

    def test_active_home_restore_observes_tab_before_requesting_native_toolbar(self):
        device = Mock(spec=Android)
        device.case = "EXIT-005"
        device.run = Mock()
        device.tabs.return_value = [{"id": "0", "url": "chrome://newtab/"}]
        self.assertEqual(android_exit.after_launch(device, require_toolbar=False), device.tabs.return_value)
        device.run.capture.mark_transition.assert_called_once()
        self.assertEqual(device.run.capture.mark_transition.call_args.args[0], "after-exit")
        device.launch.assert_called_once_with()
        device.browser_toolbar.assert_not_called()

    def run_preserved_tab_case(self, clear_history, previous, current=FIXTURE_URL + "another",
                               *, age_available=True, profile_ready=False):
        device = Mock(spec=Android)
        device.evaluate.return_value = {"origin": 1000, "now": 2000}
        stored = {"cookie": not clear_history, "storage": not clear_history}
        before = {"current": FIXTURE_URL + "another", "previous": FIXTURE_URL}
        after = {"current": current, "previous": previous}
        tabs = [{"id": "4", "url": before["current"]}, {"id": "0", "url": "chrome://argon/"}]
        with patch("android_exit.time.sleep"), patch.multiple(
            android_exit,
            fixture=Mock(return_value=nullcontext(FIXTURE_URL)),
            exit_settings=Mock(),
            seed_exit_profile=Mock(return_value={"password"} if profile_ready else set()),
            check_exit_profile=Mock(return_value={"password"} if profile_ready else set()),
            seed_exit_notification=Mock(),
            check_exit_notification=Mock(return_value=True),
            seed_state=Mock(),
            set_short_manual_period=Mock(side_effect=None if age_available else Unavailable("Период недоступен.")),
            verify_exit_fixture_age=Mock(),
            tab_navigation=Mock(side_effect=[before, after]),
            seed_http_cache=Mock(return_value="cache-response-1"),
            check_private_session=Mock(return_value=[android_exit.FIXTURE_TITLE, "Argon — New tab"]),
            site_data=Mock(side_effect=[android_exit.CONTROL_DATA, stored]),
            check_history=Mock(),
            explicit_exit=Mock(),
            after_launch=Mock(return_value=tabs),
            cache_token=Mock(return_value="cache-response-1"),
            native_new_tab=Mock(),
            preserved_home=Mock(),
        ):
            if clear_history:
                return android_exit.exit_selective(device)
            else:
                android_exit.exit_keep(device)

    def test_selective_cleanup_keeps_current_url_and_removes_back_entry(self):
        with self.assertRaises(Unavailable) as result:
            self.run_preserved_tab_case(clear_history=True, previous=None)
        self.assertEqual(result.exception.reason, "PRECONDITION")
        self.assertEqual(result.exception.passed_expectations, (2,))

    def test_selective_cleanup_accepts_complete_profile_and_age_evidence(self):
        summary = self.run_preserved_tab_case(True, None, profile_ready=True)
        self.assertIn("тестовый пароль", summary)
        with self.assertRaisesRegex(Unavailable, "данные старше ручного периода"):
            self.run_preserved_tab_case(True, None, profile_ready=True, age_available=False)

    def test_selective_cleanup_still_checks_younger_data_if_the_period_is_unavailable(self):
        with self.assertRaisesRegex(Unavailable, "Не подтверждены — данные старше ручного периода"):
            self.run_preserved_tab_case(clear_history=True, previous=None, age_available=False)
        with self.assertRaisesRegex(ExpectationFailed, "предыдущего адреса"):
            self.run_preserved_tab_case(clear_history=True, previous=FIXTURE_URL, age_available=False)

    def test_age_requires_original_document_and_sufficient_time_on_both_clocks(self):
        device = Mock(spec=Android)
        age = android_exit.EXIT_FIXTURE_AGE_SECONDS
        older = 2000 + age * 1000
        device.evaluate.return_value = {"origin": 1000, "now": older}
        with patch("android_exit.time.monotonic", return_value=10 + age):
            android_exit.verify_exit_fixture_age(device, 10, 1000, 2000)
        device.observe.assert_called_once_with("aged-exit-fixture",
                                               {"age_seconds": age, "device_age_seconds": age})
        for elapsed, origin, now in ((1, 1000, older), (age, 1001, older), (age, 1000, 3000)):
            with (self.subTest(elapsed=elapsed, origin=origin, now=now),
                  patch("android_exit.time.monotonic", return_value=10 + elapsed),
                  self.assertRaises(Unavailable) as error):
                device.evaluate.return_value = {"origin": origin, "now": now}
                android_exit.verify_exit_fixture_age(device, 10, 1000, 2000)
            self.assertEqual(error.exception.reason, "PRECONDITION")

    def test_full_cleanup_checks_the_original_extension_and_requires_its_pin(self):
        device = Mock(spec=Android)
        device.evaluate.side_effect = [FIXTURE_URL, [{"id": "test-id", "state": "ENABLED"}]]
        device.navigate.return_value = None
        with patch.object(android_exit, "set_pin") as pin:
            android_exit.check_exit_extension(device, {"id": "test-id"})
        self.assertEqual(device.navigate.call_args_list, [call("chrome://extensions/"), call(FIXTURE_URL)])
        pin.assert_called_once_with(device, android_exit.EXIT_EXTENSION_NAME, True, change=False, expectation=2)

    def test_full_cleanup_fails_when_the_original_extension_is_missing(self):
        device = Mock(spec=Android)
        device.navigate.return_value = None
        device.evaluate.side_effect = [FIXTURE_URL, [{"id": "other-id", "state": "ENABLED"}]]
        with self.assertRaises(ExpectationFailed) as result:
            android_exit.check_exit_extension(device, {"id": "test-id"})
        self.assertEqual(result.exception.number, 2)

    def test_without_history_cleanup_both_navigation_entries_are_required(self):
        self.run_preserved_tab_case(clear_history=False, previous=FIXTURE_URL)
        with self.assertRaisesRegex(ExpectationFailed, "предыдущего адреса"):
            self.run_preserved_tab_case(clear_history=False, previous=None)

    def test_cleanup_rejects_a_retained_back_entry_or_changed_current_url(self):
        with self.assertRaisesRegex(ExpectationFailed, "предыдущего адреса"):
            self.run_preserved_tab_case(clear_history=True, previous=FIXTURE_URL)
        with self.assertRaisesRegex(ExpectationFailed, "текущий адрес"):
            self.run_preserved_tab_case(clear_history=True, previous=None, current=FIXTURE_URL)

    def test_duplicate_titles_are_selected_by_confirmed_visible_devtools_target(self):
        device = Mock(spec=Android)
        device.find.side_effect = [TAB_GRID, Mock(), TAB_GRID, Mock()]
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)

        def verify(expression, *, timeout):
            self.assertEqual(expression, "document.visibilityState === 'visible'")
            self.assertLessEqual(timeout, 3)
            device.use_tab.assert_called_with("0")
            if device.tap_node.call_args == call(TAB_GRID[0]):
                raise Unavailable("Target still hidden after selecting the other card.")
            return True

        device.wait_web.side_effect = verify
        android_exit.activate_tab(device, {"id": "0", "title": android_exit.FIXTURE_TITLE})
        self.assertEqual(device.tap_node.call_args_list, [call(TAB_GRID[0]), call(TAB_GRID[1])])
        self.assertEqual(device.use_tab.call_args_list, [call("0"), call("0")])

    def test_deadline_prevents_tapping_a_card_discovered_late(self):
        device = Mock(spec=Android)
        device.find.return_value = TAB_GRID
        device.matches.return_value = list(TAB_GRID)
        with patch.object(android_exit.time, "monotonic", side_effect=[0, 0, 41]):
            with self.assertRaisesRegex(Unavailable, "активная вкладка DevTools 0"):
                android_exit.activate_tab(device, {"id": "0"})
        device.tap_node.assert_not_called()

    def test_recovery_selects_only_existing_home_with_seeded_control_page(self):
        device = Mock(spec=Android)
        home = {"id": "0", "url": "chrome://argon/"}
        site = {"id": "4", "url": FIXTURE_URL + "another"}
        with patch.object(android_exit, "activate_tab") as activate, \
                patch.object(android_exit, "expect_restored_home") as verify:
            for tabs in ([home, site], [site, home]):
                device.tabs.return_value = tabs
                android_exit.verify_recovered_home(device, FIXTURE_URL)
                activate.assert_called_once_with(device, home)
                verify.assert_called_once_with(device)
                activate.reset_mock()
                verify.reset_mock()
            for tabs in ([home], [home, home], [site], [home, dict(site, url="about:blank")]):
                device.tabs.return_value = tabs
                android_exit.verify_recovered_home(device, FIXTURE_URL)
                activate.assert_not_called()
            device.navigate.assert_not_called()
            device.home.assert_not_called()

    def test_recovery_rechecks_visible_home_only_for_unavailable_target(self):
        device = Mock(spec=Android)
        device.tabs.return_value = []
        with patch.object(android_exit, "expect_restored_home") as initial, \
                patch.object(android_exit, "wait_foreground_document") as retry:
            initial.side_effect = Unavailable("target gone")
            android_exit.verify_recovered_home(device, FIXTURE_URL)
            retry.assert_called_once_with(device, "chrome://argon/", android_exit.HOME_READY,
                                          label="interrupted-restored-home")
            retry.reset_mock()
            initial.side_effect = ExpectationFailed("wrong page", 1)
            with self.assertRaises(ExpectationFailed):
                android_exit.verify_recovered_home(device, FIXTURE_URL)
            retry.assert_not_called()

    def test_restored_home_timeout_rejects_a_proven_different_foreground_page(self):
        device = Mock(spec=Android)
        device.target = "4"
        device.wait_web.side_effect = Unavailable("Home readiness timed out.")
        state = {"url": FIXTURE_URL + "another", "visible": True, "loaded": True, "homeReady": False}
        device.evaluate.return_value = state

        with self.assertRaisesRegex(ExpectationFailed, "восстановилась другая страница") as result:
            android_exit.expect_restored_home(device)
        self.assertEqual(result.exception.number, 1)
        device.observe.assert_called_once_with("restored-home-timeout", {"target": "4", "document": state})
        device.use_tab.assert_not_called()

    def test_restored_home_timeout_without_a_ready_visible_document_is_unavailable(self):
        device = Mock(spec=Android)
        device.target = "4"
        device.wait_web.side_effect = Unavailable("Home readiness timed out.")
        for state in (
            None,
            {"url": FIXTURE_URL, "visible": False, "loaded": True},
            {"url": FIXTURE_URL, "visible": True, "loaded": False},
        ):
            with self.subTest(state=state):
                device.evaluate.return_value = state
                with self.assertRaisesRegex(Unavailable, "видимый загруженный документ вкладки 4"):
                    android_exit.expect_restored_home(device)

    def test_missing_overview_or_task_bounds_are_unavailable(self):
        device = Mock(spec=Android)
        with self.assertRaisesRegex(Unavailable, "границы системного обзора"):
            android_exit.central_argon_task(device, ElementTree.fromstring("<node/>"))
        overview = ElementTree.fromstring('<node bounds="[0,0][720,1280]"><node/></node>')
        device.matches.return_value = [overview[0]]
        with self.assertRaisesRegex(Unavailable, "карточка Argon с видимыми границами"):
            android_exit.central_argon_task(device, overview)

    def test_overview_retries_only_after_observing_the_launcher_desktop(self):
        desktop = ElementTree.fromstring("""
            <hierarchy>
                <node package="com.android.launcher3" resource-id="com.android.launcher3:id/hotseat"
                      bounds="[0,1060][720,1280]"/>
            </hierarchy>
        """)
        overview = ElementTree.fromstring('<node package="com.android.launcher3"/>')
        device = Mock(spec=Android)
        device.find.side_effect = [desktop[0], None, overview]
        device.tree.return_value = desktop
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)

        self.assertIs(android_exit.system_overview(device), overview)
        self.assertEqual(
            [event for event in device.method_calls if event[0] in {"key", "find", "tree"}],
            [
                call.key("KEYCODE_HOME"),
                call.find(resource="hotseat"),
                call.key("KEYCODE_APP_SWITCH"),
                call.find(resource="overview_panel", required=False),
                call.tree(),
                call.key("KEYCODE_APP_SWITCH"),
                call.find(resource="overview_panel", required=False),
            ],
        )
        device.launch.assert_not_called()

    def test_overview_does_not_retry_from_a_different_foreground_app(self):
        launcher_hotseat = ElementTree.fromstring('<node package="com.android.launcher3"/>')
        device = Mock(spec=Android)
        device.find.side_effect = [launcher_hotseat, None]
        device.tree.return_value = ElementTree.fromstring('<hierarchy><node package="other.app"/></hierarchy>')
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)

        with self.assertRaisesRegex(Unavailable, "системный обзор"):
            android_exit.system_overview(device)
        self.assertEqual(device.key.call_args_list, [call("KEYCODE_HOME"), call("KEYCODE_APP_SWITCH")])


    def make_journal(self, *, pending=False, explicit_exit=True, version=1, types=3, close_tabs=False):
        return {
            "pending": pending,
            "explicit_exit": explicit_exit,
            "journal_version": version,
            "snapshot_types": types,
            "snapshot_close_tabs": close_tabs,
        }

    def test_parse_exit_journal_rejects_invalid_and_cross_type_duplicates(self):
        valid = (
            '<map>'
            '<boolean name="pending" value="true" />'
            '<boolean name="explicit_exit" value="true" />'
            '<boolean name="snapshot_close_tabs" value="false" />'
            '<int name="journal_version" value="1" />'
            '<int name="snapshot_types" value="3" />'
            '<string name="profile">ignored</string>'
            '</map>'
        )
        self.assertEqual(android_exit.parse_exit_journal(valid), self.make_journal(pending=True))
        for bad in (
            "",
            "<not-map/>",
            "<map><broken",
            '<map><boolean name="pending" value="invalid" /></map>',
            '<map><boolean name="pending" value="true" /><boolean name="pending" value="false" /></map>',
            '<map><boolean name="pending" value="true" /><int name="pending" value="1" /></map>',
            '<map><int name="pending" value="0" /></map>',
            '<map><int name="journal_version" value="oops" /></map>',
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(android_exit.parse_exit_journal(bad))

    def test_initial_journal_accepts_manual_open_but_rejects_pending_or_stale_snapshot(self):
        for state in (
            self.make_journal(pending=None, explicit_exit=None, version=None, types=None, close_tabs=None),
            # Exact state from run 50630802470 on both toolbars.
            self.make_journal(pending=None, explicit_exit=False, version=None, types=None, close_tabs=None),
            self.make_journal(pending=False, explicit_exit=False, version=1, types=None, close_tabs=None),
        ):
            self.assertTrue(android_exit.is_clean_initial_exit_journal(state))
        for state in (
            None, self.make_journal(pending=True), self.make_journal(),
            self.make_journal(pending=None, explicit_exit=True, version=None, types=None, close_tabs=None),
            self.make_journal(pending=False, explicit_exit=False, version=2, types=None, close_tabs=None),
            self.make_journal(pending=None, explicit_exit=False, version=1, types=None, close_tabs=None),
            self.make_journal(pending=False, explicit_exit=False, version=None, types=None, close_tabs=None),
            self.make_journal(pending=False, explicit_exit=None, version=1, types=None, close_tabs=None),
            self.make_journal(pending=False, explicit_exit=False, version=1, types=3, close_tabs=None),
        ):
            with self.subTest(state=state):
                self.assertFalse(android_exit.is_clean_initial_exit_journal(state))

    def test_watcher_real_subprocess_receives_pid_ready_and_killed_without_race(self):
        script = (
            "import sys, time; "
            "print('PID=1234', flush=True); "
            "print('READY', flush=True); "
            "time.sleep(0.05); "
            "print('KILLED', flush=True)"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        watcher = android_exit.ExitInterruptWatcher(proc, "tok")
        self.assertTrue(watcher.wait_ready(timeout=2.0))
        self.assertEqual(watcher.remote_pid, 1234)
        self.assertEqual(watcher.wait_result(timeout=2.0), "KILLED")

    def test_watcher_real_subprocess_times_out_when_silent(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        try:
            watcher = android_exit.ExitInterruptWatcher(proc, "tok")
            self.assertFalse(watcher.wait_ready(timeout=0.1))
            self.assertIsNone(watcher.remote_pid)
        finally:
            proc.kill()
            proc.wait(timeout=5)

    def test_stop_remote_watcher_has_no_embedded_nul_bytes_and_checks_returncode(self):
        watcher = Mock()
        watcher.poll.return_value = None
        seen_args = []

        def fake_run(cmd, **_kwargs):
            seen_args.extend(cmd)
            return Mock(returncode=1)

        with patch.object(android_exit.subprocess, "run", side_effect=fake_run):
            killed = android_exit.stop_remote_watcher("a" * 64, 999, watcher, token="tok")
        self.assertFalse(killed)
        self.assertTrue(all("\x00" not in arg for arg in seen_args))
        watcher.kill.assert_called_once()

    def test_exit_process_state_never_treats_docker_error_as_gone(self):
        for result, expected in (
            (Mock(returncode=1, stdout="GONE\n"), "UNKNOWN"),
            (Mock(returncode=0, stdout="GONE\n"), "GONE"),
            (Mock(returncode=0, stdout="ALIVE\n"), "ALIVE"),
            (Mock(returncode=0, stdout=""), "UNKNOWN"),
        ):
            with patch.object(android_exit.subprocess, "run", return_value=result):
                self.assertEqual(android_exit.exit_process_state("a" * 64, 4321), expected)

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "requires procfs")
    def test_exit_pid_probe_waits_for_real_process_teardown(self):
        with patch.object(android_exit.subprocess, "run") as run:
            android_exit.exit_process_state("a" * 64, 4321)
            script = run.call_args.args[0][-3]
        with subprocess.Popen(["sleep", "0.2"]) as child:
            with subprocess.Popen(["sh", "-c", script, "probe", str(child.pid)],
                                  stdout=subprocess.PIPE, text=True) as probe:
                child.wait(timeout=3)
                self.assertEqual(probe.communicate(timeout=4)[0].strip(), "GONE")
                self.assertEqual(probe.returncode, 0)
        self.assertEqual(subprocess.check_output(
            ["sh", "-c", script, "probe", str(Path("/proc/self").resolve().name)],
            text=True, timeout=4).strip(), "ALIVE")

    def exit_menu_node(self, rect="[10,40][160,80]"):
        return ElementTree.Element("node", {"package": android_exit.APP, "enabled": "true",
                                           "text": "Exit", "bounds": rect})

    def setup_exit_menu(self, device):
        prior = self.exit_menu_node()
        updated = self.exit_menu_node("[20,50][180,100]")
        tree = ElementTree.Element("hierarchy")
        menu = ElementTree.SubElement(tree, "node", {"package": android_exit.APP,
                                      "resource-id": android_exit.APP + ":id/app_menu_list",
                                      "bounds": "[0,0][300,300]"})
        menu.append(updated)
        device.find.return_value = prior
        device.remote = "/data/local/tmp/argon-EXIT.xml"
        device.adb.return_value = ElementTree.tostring(tree, encoding="utf-8")
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        device.shell.side_effect = ["", "", "4321"]
        return prior, updated

    def test_recovery_reopens_only_finished_task_with_live_process_on_launcher(self):
        for tasks, pid, package, reopen in (
            ({}, "4321", "com.android.launcher3", True),
            ({47: {}}, "4321", "com.android.launcher3", False),
            ({}, "", "com.android.launcher3", False),
            ({}, "4321", "other", False),
        ):
            with self.subTest(tasks=tasks, pid=pid, package=package), patch.object(
                    android_exit, "exit_window_tasks", return_value=tasks):
                device = Mock(spec=Android)
                device.case = "EXIT-007"
                device.tabs.side_effect = [Unavailable("CDP"), [{"id": "home"}]]
                device.process_id.return_value = pid
                device.shell.return_value = f"mResumedActivity: ActivityRecord{{abc u0 {package}/.Main t7}}"
                if reopen:
                    android_exit.connect_recovered_home(device)
                    device.launch.assert_called_once_with()
                    self.assertEqual(device.tabs.call_count, 2)
                else:
                    with self.assertRaises(Unavailable):
                        android_exit.connect_recovered_home(device)
                    device.launch.assert_not_called()

    def test_journal_write_block_restores_mode_even_on_missing_dialog(self):
        container = "a" * 64
        with patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": container}), \
                patch.object(android_exit.subprocess, "run") as run:
            run.side_effect = [Mock(stdout=m) for m in ("directory", "2771", "", "2551", "", "2771")]
            with self.assertRaisesRegex(Unavailable, "dialog"):
                with android_exit.blocked_journal_write(container):
                    raise Unavailable("dialog")
            self.assertEqual(run.call_args_list[4].args[0][-3:], [
                "/system/bin/chmod", "2771", str(Path(android_exit.EXIT_JOURNAL_PATH).parent)])
            self.assertEqual(run.call_count, 6)
            run.reset_mock()
            with self.assertRaises(Unavailable), android_exit.blocked_journal_write("b" * 64):
                self.fail("unexpected container")
            run.assert_not_called()

    def test_retry_requires_unchanged_journal_then_explicit_exit_and_cleared_site(self):
        initial = self.make_journal(explicit_exit=False, types=None, close_tabs=None)
        done = dict(initial, explicit_exit=True)
        for failure in ("journal", "early", "pending", "retained", None):
            with self.subTest(failure=failure):
                device = Mock(spec=Android)
                device.navigate.return_value = None
                device.process_id.return_value = "4321"
                device.find.side_effect = [self.exit_menu_node() for _ in range(3)]
                states = [initial, done if failure == "journal" else initial,
                          dict(done, pending=failure == "pending")]
                data = [android_exit.CONTROL_DATA, {} if failure == "early" else android_exit.CONTROL_DATA,
                        {"cookie": failure == "retained", "storage": False}]
                with (patch.object(android_exit, "blocked_journal_write", return_value=nullcontext()),
                      patch.object(android_exit, "read_exit_journal", side_effect=states),
                      patch.object(android_exit, "site_data", side_effect=data),
                      patch.object(android_exit, "wait_foreground_document") as visible):
                    if failure:
                        with self.assertRaises(ExpectationFailed):
                            android_exit.verify_exit_retry(device, "a" * 64, FIXTURE_URL)
                        if failure in ("journal", "early"):
                            self.assertEqual(device.tap_node.call_count, 1)
                    else:
                        android_exit.verify_exit_retry(device, "a" * 64, FIXTURE_URL)
                        device.wait_process_replaced.assert_called_once_with("4321")
                        visible.assert_called_once()
                        self.assertEqual(device.tap_node.call_count, 2)

    def test_interrupted_exit_happy_path_validates_snapshot_and_writes_report(self):
        container = "a" * 64
        before = self.make_journal(pending=None, explicit_exit=False, version=None, types=None, close_tabs=None)
        after_kill = self.make_journal(pending=True)
        after_recovery = self.make_journal(pending=False, explicit_exit=False, version=1, types=None, close_tabs=None)
        with TemporaryDirectory() as tmp:
            device = Mock(spec=Android)
            device.folder = Path(tmp)
            device.tabs.return_value = [{"id": "0", "url": "chrome://argon/"}]
            device.process_id.return_value = "4321"
            exit_action, moved_action = self.setup_exit_menu(device)
            device.navigate.return_value = None
            watcher = Mock(ready=True, remote_pid=777, token="tok", process=Mock())
            watcher.wait_result.return_value = "KILLED"
            watcher.process.poll.return_value = None
            with (patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": container}),
                  patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                  patch.object(android_exit, "exit_settings"),
                  patch.object(android_exit, "seed_state", return_value={"width": 1}),
                  patch.object(android_exit, "read_exit_journal", side_effect=[before, after_kill]),
                  patch.object(android_exit, "wait_exit_journal_settled", return_value=after_recovery),
                  patch.object(android_exit, "exit_process_state", return_value="GONE"),
                  patch.object(android_exit, "site_data", side_effect=[android_exit.CONTROL_DATA,
                                                                        {"cookie": False, "storage": False}]),
                  patch.object(android_exit, "start_exit_interrupt_watcher", return_value=watcher) as watch,
                  patch.object(android_exit, "stop_remote_watcher", return_value=False) as stop,
                  patch.object(android_exit, "after_launch"),
                  patch.object(android_exit, "expect_restored_home"),
                  patch.object(android_exit, "preserved_home"),
                  patch.object(android_exit, "check_history") as check_history,
                  patch.object(android_exit, "native_new_tab"),
                  patch.object(android_exit, "verify_exit_retry") as retry):
                summary = android_exit.exit_interrupted(device)
                retry.assert_called_once_with(device, container, FIXTURE_URL)
                device.step.assert_called_with(4)
            report = json.loads((Path(tmp) / "exit-interrupted-journal.json").read_text())
        watch.assert_called_once_with(container, 4321)
        stop.assert_called_once_with(container, 777, watcher.process, "tok")
        watcher.wait_result.assert_called_once_with(timeout=20)
        device.open_menu.assert_called_once()
        device.find.assert_called_once_with(r"Exit|Выход", scroll=True, required=False)
        device.tap_node.assert_called_once()
        self.assertEqual(device.tap_node.call_args.args[0].attrib, moved_action.attrib)
        self.assertNotEqual(exit_action.get("bounds"), moved_action.get("bounds"))
        device.exit_app.assert_not_called()
        device.disconnect_devtools.assert_called_once()
        check_history.assert_called_once_with(device, False)
        self.assertTrue(report["ready_confirmed"])
        self.assertEqual(report["app_pid_state"], "GONE")
        self.assertEqual(report["watcher_result"], "KILLED")
        self.assertIn("восстановление", summary)

    def test_interrupted_exit_requires_initial_owned_nonempty_bounds(self):
        for invalid in (None, self.exit_menu_node(""), self.exit_menu_node("[0,0][0,5]"),
                        ElementTree.Element("node", {"package": "other", "enabled": "true",
                                                      "bounds": "[0,0][50,50]"})):
            with self.subTest(invalid=invalid), TemporaryDirectory() as tmp:
                device = Mock(spec=Android)
                device.folder = Path(tmp)
                device.find.return_value = invalid
                before = self.make_journal(pending=None, explicit_exit=False, version=None,
                                           types=None, close_tabs=None)
                with (patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": "a" * 64}),
                      patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                      patch.object(android_exit, "exit_settings"), patch.object(android_exit, "seed_state"),
                      patch.object(android_exit, "read_exit_journal", return_value=before),
                      patch.object(android_exit, "site_data", return_value=android_exit.CONTROL_DATA),
                      patch.object(android_exit, "start_exit_interrupt_watcher") as watch,
                      self.assertRaises(Unavailable) as error):
                    android_exit.exit_interrupted(device)
                self.assertEqual(error.exception.reason, "PRECONDITION")
                watch.assert_not_called()
                device.tap_node.assert_not_called()

    def test_interrupted_exit_fails_closed_when_menu_pid_or_watcher_changes(self):
        for defect in ("menu disappeared", "pid changed", "watcher ended"):
            with self.subTest(defect=defect), TemporaryDirectory() as tmp:
                device = Mock(spec=Android)
                device.folder = Path(tmp)
                device.process_id.return_value = "4321"
                self.setup_exit_menu(device)
                if defect == "menu disappeared":
                    device.adb.return_value = b"<hierarchy><node /></hierarchy>"
                elif defect == "pid changed":
                    device.shell.side_effect = ["", "", "9999"]
                watcher = Mock(ready=True, remote_pid=777, token="tok", process=Mock())
                watcher.process.poll.return_value = 0 if defect == "watcher ended" else None
                before = self.make_journal(pending=None, explicit_exit=False, version=None,
                                           types=None, close_tabs=None)
                with (patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": "a" * 64}),
                      patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                      patch.object(android_exit, "exit_settings"), patch.object(android_exit, "seed_state"),
                      patch.object(android_exit, "read_exit_journal", return_value=before),
                      patch.object(android_exit, "site_data", return_value=android_exit.CONTROL_DATA),
                      patch.object(android_exit, "start_exit_interrupt_watcher", return_value=watcher),
                      patch.object(android_exit, "stop_remote_watcher", return_value=True) as stop,
                      self.assertRaises(Unavailable) as error):
                    android_exit.exit_interrupted(device)
                self.assertEqual(error.exception.reason, "PRECONDITION")
                device.tap_node.assert_not_called()
                watcher.wait_result.assert_not_called()
                stop.assert_called_once_with("a" * 64, 777, watcher.process, "tok")
                report = json.loads((Path(tmp) / "exit-interrupted-journal.json").read_text())
                self.assertTrue(report["exit_action_error"])
                self.assertTrue(report["cleanup_killed_remote"])

    def test_interrupted_exit_tap_error_only_waits_with_confirmed_gone_pid(self):
        for state in ("ALIVE", "UNKNOWN", "GONE"):
            with self.subTest(state=state), TemporaryDirectory() as tmp:
                device = Mock(spec=Android)
                device.folder = Path(tmp)
                device.process_id.return_value = "4321"
                self.setup_exit_menu(device)
                device.tap_node.side_effect = Unavailable("ADB tap failed")
                watcher = Mock(ready=True, remote_pid=777, token="tok", process=Mock())
                watcher.process.poll.return_value = None
                watcher.wait_result.return_value = "MISS"
                before = self.make_journal(pending=None, explicit_exit=False, version=None,
                                           types=None, close_tabs=None)
                with (patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": "a" * 64}),
                      patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                      patch.object(android_exit, "exit_settings"), patch.object(android_exit, "seed_state"),
                      patch.object(android_exit, "read_exit_journal", return_value=before),
                      patch.object(android_exit, "site_data", return_value=android_exit.CONTROL_DATA),
                      patch.object(android_exit, "exit_process_state", return_value=state),
                      patch.object(android_exit, "start_exit_interrupt_watcher", return_value=watcher),
                      patch.object(android_exit, "stop_remote_watcher", return_value=True) as stop,
                      self.assertRaises(Unavailable) as error):
                    android_exit.exit_interrupted(device)
                self.assertEqual(error.exception.reason, "PRECONDITION")
                device.tap_node.assert_called_once()
                if state == "GONE":
                    watcher.wait_result.assert_called_once_with(timeout=20)
                else:
                    watcher.wait_result.assert_not_called()
                stop.assert_called_once()
                report = json.loads((Path(tmp) / "exit-interrupted-journal.json").read_text())
                self.assertEqual(report["exit_action_error"], "ADB tap failed")
                self.assertEqual(report["tap_error_pid_state"], state)
                self.assertTrue(report["cleanup_killed_remote"])

    def test_interrupted_exit_rejects_ambiguous_pid_without_arming_watcher(self):
        for pid in ("", "0", "4321 4322", 4321):
            with self.subTest(pid=pid), TemporaryDirectory() as tmp:
                device = Mock(spec=Android)
                device.folder = Path(tmp)
                device.process_id.return_value = pid
                device.find.return_value = self.exit_menu_node()
                before = self.make_journal(pending=None, explicit_exit=False, version=None,
                                           types=None, close_tabs=None)
                with (patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": "a" * 64}),
                      patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                      patch.object(android_exit, "exit_settings"), patch.object(android_exit, "seed_state"),
                      patch.object(android_exit, "read_exit_journal", return_value=before),
                      patch.object(android_exit, "site_data", return_value=android_exit.CONTROL_DATA),
                      patch.object(android_exit, "start_exit_interrupt_watcher") as watch,
                      self.assertRaises(Unavailable)):
                    android_exit.exit_interrupted(device)
                watch.assert_not_called()
                device.tap_node.assert_not_called()

    def test_interrupted_exit_rejects_unsettled_recovery_and_unknown_pid_state(self):
        container = "e" * 64
        with TemporaryDirectory() as tmp:
            device = Mock(spec=Android)
            device.folder = Path(tmp)
            device.process_id.return_value = "4321"
            exit_action, moved_action = self.setup_exit_menu(device)
            watcher = Mock(ready=True, remote_pid=555, token="tok", process=Mock())
            watcher.wait_result.return_value = "KILLED"
            watcher.process.poll.return_value = None
            with (patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": container}),
                  patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                  patch.object(android_exit, "exit_settings"),
                  patch.object(android_exit, "seed_state", return_value={"width": 1}),
                  patch.object(android_exit, "read_exit_journal",
                               side_effect=[self.make_journal(pending=False, explicit_exit=False, types=None, close_tabs=None),
                                            self.make_journal(pending=True)]),
                  patch.object(android_exit, "exit_process_state", return_value="UNKNOWN"),
                  patch.object(android_exit, "site_data", return_value=android_exit.CONTROL_DATA),
                  patch.object(android_exit, "start_exit_interrupt_watcher", return_value=watcher),
                  patch.object(android_exit, "stop_remote_watcher", return_value=False),
                  self.assertRaises(Unavailable) as error):
                android_exit.exit_interrupted(device)
            self.assertEqual(error.exception.reason, "PRECONDITION")

        with TemporaryDirectory() as tmp:
            device = Mock(spec=Android)
            device.folder = Path(tmp)
            device.process_id.return_value = "4321"
            exit_action, moved_action = self.setup_exit_menu(device)
            watcher = Mock(ready=True, remote_pid=555, token="tok", process=Mock())
            watcher.wait_result.return_value = "KILLED"
            watcher.process.poll.return_value = None
            with (patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": container}),
                  patch.object(android_exit, "fixture", return_value=nullcontext(FIXTURE_URL)),
                  patch.object(android_exit, "exit_settings"),
                  patch.object(android_exit, "seed_state", return_value={"width": 1}),
                  patch.object(android_exit, "read_exit_journal",
                               side_effect=[self.make_journal(pending=False, explicit_exit=False, types=None, close_tabs=None),
                                            self.make_journal(pending=True)]),
                  patch.object(android_exit, "exit_process_state", return_value="GONE"),
                  patch.object(android_exit, "wait_exit_journal_settled", return_value=self.make_journal(pending=True)),
                  patch.object(android_exit, "site_data", return_value=android_exit.CONTROL_DATA),
                  patch.object(android_exit, "start_exit_interrupt_watcher", return_value=watcher),
                  patch.object(android_exit, "stop_remote_watcher", return_value=False),
                  patch.object(android_exit, "after_launch"),
                  self.assertRaises(ExpectationFailed)):
                android_exit.exit_interrupted(device)

if __name__ == "__main__":
    unittest.main()
