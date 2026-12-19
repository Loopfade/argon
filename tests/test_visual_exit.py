"""Regression tests for exit-case expectations and native UI recovery."""

from contextlib import nullcontext
from pathlib import Path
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
        device.tabs.return_value = [{"id": "0", "url": "chrome://newtab/"}]
        self.assertEqual(android_exit.after_launch(device, require_toolbar=False), device.tabs.return_value)
        device.launch.assert_called_once_with()
        device.browser_toolbar.assert_not_called()

    def run_preserved_tab_case(self, clear_history, previous, current=FIXTURE_URL + "another",
                               *, age_available=True):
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
                android_exit.exit_selective(device)
            else:
                android_exit.exit_keep(device)

    def test_selective_cleanup_keeps_current_url_and_removes_back_entry(self):
        with self.assertRaises(Unavailable) as result:
            self.run_preserved_tab_case(clear_history=True, previous=None)
        self.assertEqual(result.exception.reason, "PRECONDITION")
        self.assertEqual(result.exception.passed_expectations, (2,))

    def test_selective_cleanup_still_checks_younger_data_if_the_period_is_unavailable(self):
        with self.assertRaisesRegex(Unavailable, "Очистка данных старше ручного периода не подтверждена"):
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


if __name__ == "__main__":
    unittest.main()
