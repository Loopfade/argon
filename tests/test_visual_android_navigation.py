"""Verify decisions made from Android UI and DevTools navigation evidence."""

import sys
import unittest
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import (Android, APP, ExpectationFailed, Unavailable,
                                 prepare_disposable_browser_role, preserving_cleanup,
                                 require_no_browser_prompt)
    from android_omnibox import MissingScrollMenu
    from android_home import (HOME_READY, HOME_URL, wait_foreground_document,
                              expect_home_omnibox_hidden, return_home_to_top,
                              stable_home_scroll, home_fling_gesture, toolbar_pin_site,
                              check_home_tap, short_home_scroll, toolbar_pin_fullscreen,
                              restore_toolbar_pin, offline_home_tab, restore_home_ethernet)
    from android_site import SITE_B, native_site
    from android_navigation import HANDLER_APP, check_phone, qualify_https_handler, resolved_package
    from https_fixture import FIRST_HOST, SECOND_HOST, CHILD_HOST, NAVIGATION_HOST, HOSTS
finally:
    sys.path.pop(0)


class PhoneReturnTests(unittest.TestCase):
    @patch("android_navigation.open_fixture")
    @patch("android_navigation.tap_link")
    @patch("android_navigation.time.sleep")
    @patch("android_navigation.foreground_packages")
    def test_waits_for_phone_window_and_checks_return(self, foreground, *_):
        for returned in ({APP}, {"contacts"}):
            with self.subTest(returned=returned):
                device = Mock(spec=Android)
                foreground.side_effect = [{"contacts"}, {"contacts"}, returned]
                device.tree.side_effect = [
                    ElementTree.fromstring(f'<hierarchy><node package="{package}"/></hierarchy>')
                    for package in (APP, "contacts")]
                if returned == {APP}:
                    self.assertTrue(check_phone(device, "fixture", True, "contacts"))
                else:
                    with self.assertRaises(Unavailable):
                        check_phone(device, "fixture", True, "contacts")
                self.assertEqual(device.tree.call_count, 2)
                device.key.assert_called_once_with("KEYCODE_BACK")
                device.browser_toolbar.assert_called_once_with()

    @patch("android_navigation.open_fixture")
    @patch("android_navigation.tap_link")
    @patch("android_navigation.foreground_packages", return_value={"contacts"})
    def test_blocked_phone_still_fails_immediately(self, *_):
        device = Mock(spec=Android)
        with self.assertRaises(ExpectationFailed):
            check_phone(device, "fixture", False, "contacts")
        device.key.assert_not_called()


class HierarchyRecoveryTests(unittest.TestCase):
    def test_invalid_dump_is_retried_with_a_new_file_not_old_screen(self):
        device = Mock(spec=Android)
        device.remote = "/data/local/tmp/test.xml"
        good = b'<hierarchy><node bounds="[0,0][100,100]"/></hierarchy>'
        with TemporaryDirectory() as folder, patch("android_adapter.time.sleep") as sleep:
            device.folder = Path(folder)
            (device.folder / "screen.xml").write_bytes(b"<old/>")
            device.shell.return_value = "UI hierarchy dumped"
            device.adb.side_effect = [b"", good]
            root = Android.tree(device)
            self.assertEqual(root.tag, "hierarchy")
            self.assertEqual((device.folder / "screen.xml").read_bytes(), good)
            self.assertIn("attempt=1", (device.folder / "uiautomator-retries.log").read_text())
            self.assertEqual(device.shell.call_args_list, [
                call("rm", "-f", device.remote), call("uiautomator", "dump", device.remote, timeout=20),
                call("rm", "-f", device.remote), call("uiautomator", "dump", device.remote, timeout=20)])
            sleep.assert_called_once_with(.5)
        device.key.assert_not_called()
        device.tap_node.assert_not_called()

    def test_three_failed_observations_do_not_return_old_or_empty_hierarchy(self):
        device = Mock(spec=Android)
        device.remote = "/data/local/tmp/test.xml"
        with TemporaryDirectory() as folder, patch("android_adapter.time.sleep"):
            device.folder = Path(folder)
            device.shell.return_value = ""
            device.adb.side_effect = [Unavailable("missing dump"), b"<hierarchy/>", b"<broken"]
            with self.assertRaisesRegex(Unavailable, "трёх новых запросов"):
                Android.tree(device)
            self.assertFalse((device.folder / "screen.xml").exists())
            self.assertEqual(device.adb.call_count, 3)
        device.key.assert_not_called()


class KeyboardAndMenuTests(unittest.TestCase):
    @staticmethod
    def native_tree(*resources):
        root = ElementTree.Element("hierarchy")
        for resource in resources:
            ElementTree.SubElement(root, "node", package="app.titaniumru.browser.test",
                                   attrib={"resource-id": "app.titaniumru.browser.test:id/" + resource,
                                           "bounds": "[0,0][100,100]", "enabled": "true"})
        return root

    def test_toolbar_dismisses_context_then_unwinds_only_confirmed_settings(self):
        device = Mock(spec=Android)
        context = self.native_tree("context_menu_list_view")
        settings = self.native_tree("settings_activity", "menu_button")
        browser = self.native_tree("compositor_view_holder", "menu_button")
        device.tree.side_effect = [context, settings, browser]
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        with patch("android_adapter.time.sleep"):
            self.assertIs(Android.browser_toolbar(device), browser[1])
        device.dismiss_native_popup.assert_called_once_with("context_menu_list_view")
        device.key.assert_called_once_with("KEYCODE_BACK")

    def test_toolbar_waits_for_compositor_without_history_back(self):
        device = Mock(spec=Android)
        compositor = self.native_tree("compositor_view_holder")
        browser = self.native_tree("compositor_view_holder", "menu_button")
        device.tree.side_effect = [compositor, compositor, browser]
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        with patch("android_adapter.time.sleep"):
            self.assertIs(Android.browser_toolbar(device), browser[1])
        device.key.assert_not_called()

    def test_clipped_home_toolbar_reveal_requires_visible_home_and_real_geometry(self):
        device = Mock(spec=Android)
        screen = self.native_tree("toolbar", "url_bar", "compositor_view_holder")
        screen[0].set("bounds", "[0,48][720,160]")
        screen[1].set("bounds", "[144,156][688,160]")
        screen[2].set("bounds", "[0,160][720,1168]")
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        device.evaluate.return_value = True
        self.assertTrue(Android.reveal_home_toolbar(device, screen))
        device.shell.assert_called_once_with("input", "swipe", 360, 412, 360, 916, 380)
        device.key.assert_not_called()
        device.shell.reset_mock()
        device.evaluate.return_value = False
        self.assertFalse(Android.reveal_home_toolbar(device, screen))
        device.shell.assert_not_called()

    def test_scrolled_home_toolbar_reveal_accepts_a_full_height_address_bar(self):
        device = Mock(spec=Android)
        screen = self.native_tree("toolbar", "url_bar", "compositor_view_holder")
        screen[0].set("bounds", "[0,1072][720,1184]")
        screen[1].set("bounds", "[144,1072][688,1184]")
        screen[2].set("bounds", "[0,48][720,1184]")
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        device.evaluate.return_value = True
        self.assertTrue(Android.reveal_home_toolbar(device, screen))
        condition = device.evaluate.call_args.args[0]
        for expected in ("chrome://argon/", "visibilityState === 'visible'", "!document.querySelector('.dialog')",
                         "window.scrollY > 0"):
            self.assertIn(expected, condition)
        device.shell.assert_called_once_with("input", "swipe", 360, 332, 360, 900, 380)
        device.key.assert_not_called()
        device.evaluate.return_value = False
        device.shell.reset_mock()
        self.assertFalse(Android.reveal_home_toolbar(device, screen))
        device.shell.assert_not_called()

    def test_airplane_mode_records_the_remaining_default_transport(self):
        device = Mock(spec=Android)
        device.shell.side_effect = ("0", "", "  Active default network: 102\n"
                                    " NetworkAgentInfo{network{101} Transports: WIFI Capabilities: INTERNET}\n"
                                    " NetworkAgentInfo{network{102} Transports: ETHERNET Capabilities: INTERNET}\n", "")
        device.wait_web.side_effect = Unavailable("Navigator stayed online")
        device.evaluate.return_value = True
        capture = Mock()
        with patch.dict("os.environ", {}, clear=True):
            self.assertIn("продолжил сообщать о сети", offline_home_tab(device, capture))
        capture.assert_not_called()
        device.wait_web.assert_called_once_with("navigator.onLine === false", timeout=10)
        device.observe.assert_called_once_with("home-offline-default-network",
                                               {"navigator_online": True, "transports": "ETHERNET"})
        self.assertEqual(device.shell.call_args_list[-1], call("cmd", "connectivity", "airplane-mode", "disable"))

    def test_home_offline_restores_ethernet_if_opening_the_tab_fails(self):
        device = Mock(spec=Android)
        device.shell.side_effect = ("0", "", "")
        device.evaluate.return_value = True
        device.wait_web.side_effect = (Unavailable("still online"), True)
        env = {"ARGON_VISUAL_REDRIOD_CONTAINER": "test-guest", "ARGON_VISUAL_OFFLINE_ETHERNET": "1"}
        with (patch.dict("os.environ", env, clear=True),
              patch("android_home.home_default_network", return_value="ETHERNET"),
              patch("android_home.home_ethernet") as link,
              patch("android_home.open_home_tab") as open_tab):
            def open_failed(*_, measured):
                self.assertTrue(measured)
                self.assertEqual(link.call_args_list, [call("test-guest", "down")])
                self.assertEqual(device.wait_web.call_count, 2)
                raise Unavailable("missing tab")
            open_tab.side_effect = open_failed
            with self.assertRaisesRegex(Unavailable, "missing tab"):
                offline_home_tab(device, Mock())
        self.assertEqual(link.call_args_list, [call("test-guest", "down"), call("test-guest", "up")])
        self.assertEqual(device.shell.call_args_list[-1], call("cmd", "connectivity", "airplane-mode", "disable"))

    def test_home_offline_retries_transient_route_observation_failure(self):
        device = Mock(spec=Android)
        with (patch("android_home.home_ethernet") as link,
              patch("android_home.home_default_network",
                    side_effect=(Unavailable("dumpsys timeout"), None, "ETHERNET")) as network,
              patch("android_home.time.sleep")):
            restore_home_ethernet(device, "test-guest")
        link.assert_called_once_with("test-guest", "up")
        self.assertEqual(network.call_args_list, [call(device)] * 3)

    def test_menu_does_not_use_hardware_menu_fallback(self):
        device = Mock(spec=Android)
        device.tree.return_value = self.native_tree("compositor_view_holder", "menu_button")
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        device.find.return_value = None
        with self.assertRaisesRegex(Unavailable, "штатного меню"):
            Android.open_menu(device, dismiss_keyboard=False)
        self.assertEqual(device.tap_node.call_count, 3)
        device.key.assert_not_called()
        device.capture.assert_called_once_with("native-app-menu-unavailable")

    def test_context_dismiss_requires_native_popup(self):
        device = Mock(spec=Android)
        device.tree.return_value = self.native_tree("compositor_view_holder", "menu_button")
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        self.assertFalse(Android.dismiss_native_popup(device, "context_menu_list_view"))
        device.key.assert_not_called()

    def test_system_browser_prompt_is_not_a_product_assertion(self):
        device = Mock(spec=Android)
        root = ElementTree.fromstring(
            '<hierarchy><node package="com.android.permissioncontroller" '
            'text="Set Argon Test as your default browser app?" bounds="[0,0][100,100]"/></hierarchy>')
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        with self.assertRaises(Unavailable) as error:
            require_no_browser_prompt(device, root, "home")
        self.assertEqual(error.exception.reason, "PRECONDITION")
        device.capture.assert_called_once_with("home-system-browser-role")
        device.key.assert_not_called()
        device.tap_node.assert_not_called()
        root[0].set("package", "com.google.android.permissioncontroller")
        with self.assertRaises(Unavailable) as error:
            require_no_browser_prompt(device, root, "home")
        self.assertEqual(error.exception.reason, "PRECONDITION")
        root[0].set("package", "app.titaniumru.browser.test")
        require_no_browser_prompt(device, root, "home")

    def test_toolbar_cancels_only_system_role_dialog_for_both_packages(self):
        for package in ("com.android.permissioncontroller", "com.google.android.permissioncontroller"):
            with self.subTest(package=package):
                device = Mock(spec=Android)
                dialog = ElementTree.fromstring(
                    f'<hierarchy><node package="{package}" text="Set Argon Test as your default browser app?" '
                    'bounds="[0,0][100,100]"/>'
                    f'<node package="{package}" text="Cancel" resource-id="android:id/button2" '
                    'bounds="[0,0][100,100]"/>'
                    '<node package="app.titaniumru.browser.test" text="Cancel" resource-id="android:id/button2" '
                    'bounds="[0,0][100,100]"/></hierarchy>')
                browser = self.native_tree("menu_button")
                device.tree.side_effect = [dialog, browser]
                device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
                with patch("android_adapter.time.sleep"):
                    self.assertIs(Android.browser_toolbar(device), browser[0])
                device.tap_node.assert_called_once_with(dialog[1])
                device.key.assert_not_called()

    def test_home_scroll_requires_valid_compositor_geometry(self):
        for node in (None, ElementTree.fromstring('<node bounds="[0,0][0,0]"/>')):
            with self.subTest(node=node):
                device = Mock(spec=Android)
                device.evaluate.return_value = 22
                device.matches.side_effect = lambda tree, *args, **kwargs: (
                    [node] if kwargs.get("resource") == "compositor_view_holder" and node is not None else [])
                with self.assertRaises(Unavailable) as error:
                    return_home_to_top(device, "home")
                self.assertEqual(error.exception.reason, "PRECONDITION")
                device.capture.assert_called_once_with("home-compositor-unavailable")
                device.tree.assert_called_once()
                device.find.assert_not_called()
                device.shell.assert_not_called()

    def test_home_rest_cannot_pass_at_nonzero_scroll_even_without_native_field(self):
        device = Mock(spec=Android)
        device.matches.return_value = []
        device.evaluate.return_value = 22
        with patch("android_home.time.monotonic", side_effect=[0, 7]):
            with self.assertRaises(Unavailable) as error:
                expect_home_omnibox_hidden(device, "rest", number=1)
        self.assertEqual(error.exception.reason, "PRECONDITION")
        device.key.assert_not_called()
        device.shell.assert_not_called()
        device.evaluate.return_value = 0
        expect_home_omnibox_hidden(device, "rest", number=1)

    def test_home_waits_for_scroll_to_settle_and_rejects_non_numeric_zero(self):
        device = Mock(spec=Android)
        device.matches.return_value = []
        device.evaluate.side_effect = [0.25, 0]
        with patch("android_home.time.monotonic", side_effect=[0, 1]), patch("android_home.time.sleep"):
            expect_home_omnibox_hidden(device, "rest", number=1)
        self.assertEqual(device.evaluate.call_count, 2)
        for value in (False, None, float("nan"), float("inf"), -1):
            with self.subTest(value=value):
                device.evaluate.side_effect = None
                device.evaluate.return_value = value
                with patch("android_home.time.monotonic", side_effect=[0, 7]):
                    with self.assertRaises(Unavailable) as error:
                        expect_home_omnibox_hidden(device, "rest", number=1)
                self.assertEqual(error.exception.reason, "PRECONDITION")

    def test_fast_scroll_requires_four_stable_numeric_samples(self):
        for offset in (0, 130.5):
            self.assertEqual(stable_home_scroll([(0, offset), (.26, offset),
                                                (.52, offset), (.78, offset)]), offset)
        for offsets in ([0, 1, 2, 3], [0, 1, 1, 1], [False]*4, [None]*4, [float("nan")]*4):
            self.assertIsNone(stable_home_scroll(list(zip((0, .26, .52, .78), offsets))))
        self.assertIsNone(stable_home_scroll([(0, 1), (.1, 1), (.2, 1), (.3, 1)]))

    def test_fast_scroll_cannot_pass_without_actual_movement(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.evaluate.return_value = 0
        with patch("android_home.home_compositor_bounds", return_value=(0, 0, 200, 400)), \
                patch("android_home.wait_home_fling_settled", return_value=0), \
                patch("android_home.expect_home_omnibox_hidden") as hidden, patch("android_home.check_hidden"), \
                self.assertRaises(Unavailable):
            home_fling_gesture(device, {}, "top", "fast", (("up", 50),), require_up=True)
        hidden.assert_not_called()
        device.shell.assert_called_once_with("sh", "-c", "input swipe 100 320 100 80 50")

    def test_autohide_requires_controls_outside_the_screen(self):
        ref = {"size": (200, 400), "menu": (150, 0, 199, 40), "field": (10, 0, 140, 40)}
        for control, visible in (
            ('<node resource-id="app:id/menu_button" bounds="[151,0][199,40]"/>', True),
            ('<node resource-id="app:id/menu_button" enabled="false" bounds="[150,0][199,40]"/>', True),
            ('<node resource-id="app:id/url_bar" bounds="[10,399][140,439]"/>', True),
            ('<node resource-id="app:id/toolbar" bounds="[0,-40][200,0]"/>', False),
            ('<node resource-id="app:id/toolbar" bounds="[0,400][200,440]"/>', False),
            ('<node resource-id="app:id/url_bar" bounds="[0,0][0,0]"/>', False),
            ('<node resource-id="app:id/toolbar" bounds="invalid"/>', False),
            ("", False),
        ):
            with self.subTest(control=control):
                device = Mock(spec=Android)
                device.run = Mock()
                device.evaluate.side_effect = [0, 200]
                device.tree.return_value = ElementTree.fromstring(
                    '<root><node resource-id="app:id/compositor_view_holder" bounds="[0,0][200,400]"/>'
                    + control + '</root>')
                device.matches.side_effect = Android.matches.__get__(device)
                with (patch("android_home.foreground_fixture"),
                      patch("android_home.calibrate", return_value=ref),
                      patch("android_home.require_no_browser_prompt"),
                      patch("android_home.time.sleep")):
                    if visible:
                        with self.assertRaises(ExpectationFailed):
                            toolbar_pin_site(device, "https://example.test", "off", pinned=False)
                    else:
                        self.assertEqual(toolbar_pin_site(device, "https://example.test", "off",
                                                          pinned=False), ref)

    def test_fullscreen_rejects_disabled_or_partly_visible_native_controls(self):
        for control, visible in (
            ('<node resource-id="app:id/menu_button" enabled="false" bounds="[150,0][199,40]"/>', True),
            ('<node resource-id="app:id/url_bar" enabled="false" bounds="[10,399][140,439]"/>', True),
            ('<node resource-id="app:id/toolbar" bounds="[0,0][200,40]"/>', True),
            ('<node resource-id="app:id/toolbar" bounds="[0,-40][200,0]"/>', False),
            ('<node resource-id="app:id/url_bar" bounds="[0,0][0,0]"/>', False),
            ("", False),
        ):
            with self.subTest(control=control):
                device = Mock(spec=Android)
                device.run = Mock()
                device.evaluate.return_value = True
                device.tree.return_value = ElementTree.fromstring("<root>" + control + "</root>")
                device.matches.side_effect = Android.matches.__get__(device)
                with patch("android_home.require_no_browser_prompt"), patch("android_home.time.sleep"):
                    if visible:
                        with self.assertRaises(ExpectationFailed):
                            toolbar_pin_fullscreen(device, {"size": (200, 400)})
                    else:
                        toolbar_pin_fullscreen(device, {"size": (200, 400)})
                device.wait_web.assert_any_call("!document.fullscreenElement")

    def test_fullscreen_failure_survives_exit_failure(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.evaluate.side_effect = [True, Unavailable("exit failed")]
        device.tree.return_value = ElementTree.fromstring(
            '<root><node resource-id="app:id/toolbar" bounds="[0,0][200,40]"/></root>')
        device.matches.side_effect = Android.matches.__get__(device)
        with patch("android_home.require_no_browser_prompt"), patch("android_home.time.sleep"):
            with self.assertRaisesRegex(ExpectationFailed, "полноэкранный"):
                toolbar_pin_fullscreen(device, {"size": (200, 400)})
        device.run.mark_isolation_error.assert_called_once()
        device.observe.assert_called_once_with("toolbar-pin-fullscreen-cleanup-error",
                                               {"reason": "exit failed", "type": "Unavailable"})

    def test_cleanup_keeps_primary_and_never_grants_pass_on_failure(self):
        for primary in (ExpectationFailed(2, "primary"), Unavailable("primary"), None):
            with self.subTest(primary=primary):
                device = Mock(spec=Android)
                device.run = Mock()
                cleanup = Mock(side_effect=Unavailable("cleanup"))
                expected = type(primary) if primary else Unavailable
                with self.assertRaises(expected) as result:
                    with preserving_cleanup(device, "test", cleanup):
                        if primary:
                            raise primary
                if primary:
                    self.assertIs(result.exception, primary)
                else:
                    self.assertEqual(result.exception.reason, "MISSING_RESULT")
                cleanup.assert_called_once_with()
                device.run.mark_isolation_error.assert_called_once()
                device.observe.assert_called_once_with("test-cleanup-error",
                                                       {"reason": "cleanup", "type": "Unavailable"})

    def test_cleanup_observation_error_does_not_replace_primary(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.observe.side_effect = OSError("no evidence")
        primary = ExpectationFailed(2, "primary")
        with self.assertRaises(ExpectationFailed) as result:
            with preserving_cleanup(device, "test", Mock(side_effect=Unavailable("cleanup"))):
                raise primary
        self.assertIs(result.exception, primary)
        self.assertEqual(device.run.mark_isolation_error.call_count, 2)

    def test_restore_toolbar_pin_requires_confirmed_off(self):
        device = Mock(spec=Android)
        with patch("android_home.foreground_fixture"), patch("android_home.set_toolbar_pin", return_value=True):
            with self.assertRaises(Unavailable):
                restore_toolbar_pin(device, "https://example.test")

    def test_short_home_tap_needs_native_focus_and_keyboard(self):
        for focus, ime, error in (("true", True, None), ("true", False, Unavailable),
                                  ("false", False, ExpectationFailed)):
            with self.subTest(focus=focus, ime=ime):
                device = Mock(spec=Android)
                node = ElementTree.fromstring('<node focused="false" bounds="[10,400][180,440]"/>')
                after = ElementTree.fromstring(f'<node focused="{focus}" bounds="[10,400][180,440]"/>')
                device.matches.side_effect = [[node]] + [[after]] * 4
                device.keyboard_shown.side_effect = [False] + [ime] * 4
                device.evaluate.return_value = True
                with patch("android_home.require_no_browser_prompt"), patch("android_home.time.sleep"):
                    if error:
                        with self.assertRaises(error):
                            check_home_tap(device, "short", 1)
                    else:
                        check_home_tap(device, "short", 1)
                device.tap_node.assert_called_once_with(node)
                device.web_click.assert_not_called()
                device.swipe.assert_not_called()

    def test_transient_focus_is_not_proof_of_an_inert_field(self):
        device = Mock(spec=Android)
        normal = ElementTree.fromstring('<node focused="false" bounds="[10,400][180,440]"/>')
        focused = ElementTree.fromstring('<node focused="true" bounds="[10,400][180,440]"/>')
        device.matches.side_effect = [[normal], [focused], [normal], [normal], [normal]]
        device.keyboard_shown.return_value = False
        device.evaluate.return_value = True
        with (patch("android_home.require_no_browser_prompt"), patch("android_home.time.sleep"),
              self.assertRaises(Unavailable)):
            check_home_tap(device, "short", 1)

    def test_missing_menu_allows_tap_but_never_turns_into_pass(self):
        for error in (MissingScrollMenu("menu"), Unavailable("unstable")):
            with self.subTest(error=error), ExitStack() as stack:
                device = Mock(spec=Android)
                device.find.return_value = None
                for name in ("return_home_to_top", "expect_home_omnibox_hidden", "check_hidden"):
                    stack.enter_context(patch("android_home." + name))
                stack.enter_context(patch("android_home.import_home_tiles", side_effect=[(0, 600), (1, 600)]))
                stack.enter_context(patch("android_home.home_fling_gesture", side_effect=error))
                stack.enter_context(patch("android_home.wait_home_fling_settled", return_value=1))
                tap = stack.enter_context(patch("android_home.check_home_tap"))
                with self.assertRaises(Unavailable) as result:
                    short_home_scroll(device, {}, "bottom")
                self.assertIs(result.exception, error)
                if isinstance(error, MissingScrollMenu):
                    tap.assert_called_once_with(device, "home-short", 1)
                else:
                    tap.assert_not_called()

    def test_short_page_rejects_flat_or_long_fixtures(self):
        for travel in (0, 301):
            device = Mock(spec=Android)
            with (patch("android_home.import_home_tiles", return_value=(travel, 600)),
                  self.assertRaises(Unavailable)):
                short_home_scroll(device, {}, "bottom")
            device.tap_node.assert_not_called()

    def test_fast_scroll_rejects_movement_during_geometry_check(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.evaluate.side_effect = [0, {"offset": 240}, 241]
        with (patch("android_home.home_compositor_bounds", return_value=(0, 0, 200, 400)),
              patch("android_home.wait_home_fling_settled", return_value=240),
              patch("android_home.check_scrolled"),
              self.assertRaisesRegex(Unavailable, "Смещение изменилось")):
            home_fling_gesture(device, {}, "top", "fast", (("up", 50),), require_up=True)

    def test_fast_scroll_checks_settled_state_without_recovery(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.evaluate.side_effect = [0, {"offset": 240}, 240]
        with patch("android_home.home_compositor_bounds", return_value=(0, 0, 200, 400)), \
                patch("android_home.wait_home_fling_settled", return_value=240), \
                patch("android_home.check_scrolled") as check:
            self.assertEqual(home_fling_gesture(device, {"control": True}, "bottom", "burst",
                                                (("up", 50), ("up", 100)), require_up=True), 240)
        check.assert_called_once_with(device, "burst", position="bottom", reference={"control": True})
        device.shell.assert_called_once_with("sh", "-c",
                                            "input swipe 100 320 100 80 50 && input swipe 100 320 100 80 100")

    def test_prepare_browser_retries_only_confirmed_system_dialog(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.case = "PWA-002"
        device.run.flow.side_effect = [1, 0]
        dialog = ElementTree.fromstring(
            '<hierarchy><node package="com.google.android.permissioncontroller" '
            'text="Set Argon Test as your default browser app?" bounds="[0,0][100,100]"/>'
            '<node package="com.google.android.permissioncontroller" text="Cancel" '
            'resource-id="android:id/button2" bounds="[0,0][100,100]"/>'
            '<node package="app.titaniumru.browser.test" text="Accept &amp; continue" '
            'bounds="[0,0][100,100]"/></hierarchy>')
        device.tree.return_value = dialog
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        with patch("android_adapter.time.sleep"):
            Android.prepare_browser(device, "start")
        device.tap_node.assert_called_once_with(dialog[1])
        device.browser_toolbar.assert_not_called()
        device.tree.assert_called_once()
        self.assertEqual(device.run.flow.call_args_list, [
            call("PWA-002", "start", "start-browser"),
            call("PWA-002", "start-after-role-dialog", "start-browser")])
        device.run.flow.side_effect = [1]
        dialog[0].set("package", "app.titaniumru.browser.test")
        with self.assertRaises(Unavailable):
            Android.prepare_browser(device, "start")
        self.assertEqual(device.tap_node.call_count, 1)
        device.browser_toolbar.assert_not_called()

    def test_web_click_does_not_center_an_already_visible_control(self):
        device = Mock(spec=Android)
        Android.web_click(device, "#settings-button")
        predicate = device.wait_web.call_args.args[0]
        self.assertIn('block: "nearest"', predicate)
        self.assertNotIn('block: "center"', predicate)
        self.assertIn("node.click()", predicate)

    def test_passive_ime_wait_never_sends_back(self):
        device = Mock(spec=Android)
        device.keyboard_shown.side_effect = [True, False, False]
        with patch("android_adapter.time.sleep"):
            Android.wait_keyboard_hidden(device)
        device.key.assert_not_called()

    def test_dismiss_menu_does_not_send_back_to_visible_document(self):
        device = Mock(spec=Android)
        device.matches.return_value = []
        Android.dismiss_menu(device)
        device.wait_keyboard_hidden.assert_called_once_with()
        device.key.assert_not_called()

    def test_dismiss_confirmed_menu_sends_single_back(self):
        device = Mock(spec=Android)
        device.matches.return_value = [Mock()]
        device.find.return_value = None
        Android.dismiss_menu(device)
        device.key.assert_called_once_with("KEYCODE_BACK")


class NavigationHandlerTests(unittest.TestCase):
    def test_browser_role_setup_never_changes_a_manual_device(self):
        device = Mock(spec=Android)
        with patch.dict("os.environ", {}, clear=True):
            prepare_disposable_browser_role(device, "prepare")
        device.shell.assert_not_called()
        device.observe.assert_not_called()

    def test_disposable_role_is_verified_not_assumed_from_command_success(self):
        for resolved, confirmed in ((APP, True), ("android", False)):
            with self.subTest(resolved=resolved):
                device = Mock(spec=Android)
                device.shell.side_effect = ["", "priority=0\n" + resolved + "/Activity\n"]
                with patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": "test-guest"}):
                    prepare_disposable_browser_role(device, "prepare")
                device.shell.assert_has_calls([
                    call("cmd", "role", "add-role-holder", "--user", "0", "android.app.role.BROWSER", APP),
                    call("cmd", "package", "resolve-activity", "--user", "0", "--brief", "-a",
                         "android.intent.action.VIEW", "-c", "android.intent.category.BROWSABLE",
                         "-d", "https://argon-role-probe.invalid/")])
                device.observe.assert_called_once_with("prepare-browser-role",
                                                      {"confirmed": confirmed, "resolved": resolved})

    def test_disposable_role_failure_remains_explicit_and_does_not_prevent_preparation(self):
        device = Mock(spec=Android)
        device.run = Mock()
        device.case = "HOME-008"
        device.run.flow.return_value = 0
        device.shell.side_effect = Unavailable("role unavailable")
        with patch.dict("os.environ", {"ARGON_VISUAL_REDRIOD_CONTAINER": "test-guest"}):
            Android.prepare_browser(device, "prepare")
        device.observe.assert_called_once_with("prepare-browser-role",
                                               {"confirmed": False, "reason": "role unavailable"})
        device.run.flow.assert_called_once_with("HOME-008", "prepare", "start-browser")

    def test_handler_runtime_rejects_resolver_and_records_read_only_evidence(self):
        url = f"https://{NAVIGATION_HOST}:40883/?case=external-handler"
        app_link = ("--user", "0", "--brief", "--query-flags", "0x10000", "-a",
                    "android.intent.action.VIEW", "-c", "android.intent.category.BROWSABLE", "-d", url)
        device = Mock(spec=Android)
        device.shell.side_effect = ["android/ResolverActivity", "approved", HANDLER_APP + "/Activity"]
        self.assertIsNone(qualify_https_handler(device, url))
        device.observe.assert_has_calls([
            call("https-handler-resolution", {"url": url, "resolved": "android"}),
            call("https-handler-unqualified", {"app_links": "approved",
                                                "activities": HANDLER_APP + "/Activity"})])
        self.assertEqual(device.shell.call_args_list, [
            call("cmd", "package", "resolve-activity", *app_link),
            call("pm", "get-app-links", "--user", "0", HANDLER_APP),
            call("cmd", "package", "query-activities", *app_link),
        ])
        device.shell.reset_mock(side_effect=True)
        device.shell.return_value = HANDLER_APP + "/Activity"
        self.assertEqual(qualify_https_handler(device, url), url)
        device.shell.assert_called_once_with("cmd", "package", "resolve-activity", *app_link)

    def test_https_resolver_requires_the_exact_fixture_package(self):
        device = Mock(spec=Android)
        device.shell.return_value = "priority=0\n" + HANDLER_APP + "/android.app.Activity\n"
        self.assertEqual(resolved_package(device, "https://argon-visual.example.com/"), HANDLER_APP)
        device.shell.return_value = "No activity found"
        self.assertIsNone(resolved_package(device, "https://argon-visual.example.com/"))

    def test_fixture_manifest_has_only_synthetic_https_destination(self):
        manifest = ElementTree.parse(ROOT / "tests/android/fixtures/navigation/AndroidManifest.xml").getroot()
        ns = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual(manifest.get("package"), HANDLER_APP)
        self.assertFalse(manifest.findall("uses-permission"))
        self.assertEqual(manifest.find("application").get(ns + "hasCode"), "false")
        data = manifest.findall(".//intent-filter/data")
        self.assertEqual([(node.get(ns + "scheme"), node.get(ns + "host")) for node in data],
                         [("https", NAVIGATION_HOST)])
        self.assertIn(NAVIGATION_HOST, HOSTS)
        self.assertNotIn(NAVIGATION_HOST, (FIRST_HOST, SECOND_HOST, CHILD_HOST))


class ForegroundDocumentTests(unittest.TestCase):
    def test_virtual_new_tab_url_requires_the_ready_foreground_argon_document(self):
        device = Mock(spec=Android)
        device.tabs.return_value = [
            {"id": "incognito", "url": "chrome-native://newtab/"},
            {"id": "background", "url": "chrome://newtab/"},
            {"id": "foreground", "url": "chrome://newtab/"},
        ]
        device.evaluate.side_effect = [False, True]

        wait_foreground_document(device, HOME_URL, HOME_READY, label="cold-light")

        self.assertEqual(device.use_tab.call_args_list, [call("background"), call("foreground")])
        predicate = device.evaluate.call_args.args[0]
        self.assertIn('location.href === "chrome://argon/"', predicate)
        self.assertIn("document.visibilityState === 'visible'", predicate)
        self.assertIn(HOME_READY, predicate)

    def test_virtual_homepage_url_does_not_match_an_ordinary_https_document(self):
        device = Mock(spec=Android)
        device.tabs.return_value = [{"id": "home", "url": "chrome://newtab/"}]
        with patch("android_home.time.monotonic", side_effect=[0, 0, 2]), patch("android_home.time.sleep"):
            with self.assertRaises(Unavailable):
                wait_foreground_document(device, SITE_B, "true", label="site", timeout=1)
        device.evaluate.assert_not_called()
        device.observe.assert_called_once_with("site-targets", device.tabs.return_value)


class PrivateSiteTests(unittest.TestCase):
    def device(self, context):
        device = Mock(spec=Android)
        device.tabs.return_value = [{"id": "https-target", "url": SITE_B}]
        device.evaluate.side_effect = [
            True,
            {"url": SITE_B, "secure": True, "visible": True, "ready": True,
             "content": "Example Domain", "hasLayout": True},
        ]
        device.cdp.return_value = {"targetInfo": {"browserContextId": context}}
        bar = ElementTree.Element("node", text="example.com")
        connection = ElementTree.Element("node", text="Connection is secure")
        device.find.side_effect = [bar, connection]
        device.matches.return_value = [connection]
        return device

    def test_private_context_keeps_document_and_native_https_checks(self):
        device = self.device("private")

        native_site(device, SITE_B, "private-address", regular_context="regular")

        device.cdp.assert_called_once_with("Target.getTargetInfo")
        device.find.assert_has_calls([
            call(resource="url_bar", required=False), call(resource="page_info_row_wrapper"),
        ])
        device.tap.assert_called_once_with(resource="location_bar_status_icon")
        device.observe.assert_any_call("private-address-browser-context", {"regular": "regular", "observed": "private"})

    def test_visible_https_document_in_regular_context_is_rejected(self):
        with self.assertRaises(ExpectationFailed) as failure:
            native_site(self.device("regular"), SITE_B, "private-address", regular_context="regular")
        self.assertEqual(failure.exception.number, 2)

    def test_missing_private_context_is_unavailable(self):
        with self.assertRaises(Unavailable):
            native_site(self.device(None), SITE_B, "private-address", regular_context="regular")

    def test_private_context_does_not_replace_native_connection_check(self):
        device = self.device("private")
        device.matches.return_value = []
        with self.assertRaisesRegex(ExpectationFailed, "защищённое соединение"):
            native_site(device, SITE_B, "private-address", regular_context="regular")

    def test_https_page_without_visible_content_is_rejected(self):
        device = self.device("private")
        device.evaluate.side_effect = [
            True,
            {"url": SITE_B, "secure": True, "visible": True, "ready": True,
             "content": "Example Domain", "hasLayout": False},
        ]
        with self.assertRaisesRegex(ExpectationFailed, "видимый контрольный HTTPS-документ"):
            native_site(device, SITE_B, "private-address", regular_context="regular")
