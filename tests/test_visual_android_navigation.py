"""Verify decisions made from Android UI and DevTools navigation evidence."""

import sys
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import Android, ExpectationFailed, Unavailable
    from android_home import HOME_READY, HOME_URL, wait_foreground_document
    from android_site import SITE_B, native_site
    from android_navigation import HANDLER_APP, resolved_package
finally:
    sys.path.pop(0)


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
        self.assertTrue(Android.reveal_clipped_home_toolbar(device, screen))
        device.shell.assert_called_once_with("input", "swipe", 360, 412, 360, 916, 380)
        device.key.assert_not_called()
        device.shell.reset_mock()
        device.evaluate.return_value = False
        self.assertFalse(Android.reveal_clipped_home_toolbar(device, screen))
        device.shell.assert_not_called()
        screen[1].set("bounds", "[144,48][688,160]")
        self.assertFalse(Android.reveal_clipped_home_toolbar(device, screen))
        device.shell.assert_not_called()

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
                         [("https", "argon-visual.example.com")])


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
