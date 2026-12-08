"""Verify decisions made from Android UI and DevTools navigation evidence."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import Android, ExpectationFailed, Unavailable
    from android_home import HOME_READY, HOME_URL, wait_foreground_document
    from android_site import SITE_B, native_site
finally:
    sys.path.pop(0)


class KeyboardAndMenuTests(unittest.TestCase):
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
