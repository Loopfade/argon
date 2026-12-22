"""Keep HTTPS user-agent samples tied to their actual navigation."""

from itertools import chain, repeat
from pathlib import Path
import re
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen
from xml.etree import ElementTree


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests/visual"))
try:
    import android_platform as adapter
    from android_adapter import ExpectationFailed, Unavailable
    from ua_fixture import Fixture
finally:
    sys.path.pop(0)


class UserAgentMeasurementTests(unittest.TestCase):
    def test_native_duplicate_uses_real_tab_action_and_never_new_tab(self):
        device = Mock()
        strip = object()
        device.tap.return_value = True
        self.assertEqual(adapter.native_duplicate_tab(device, strip), "tab-strip")
        device.long_press.assert_called_once_with(strip)
        device.tap.assert_called_once_with(adapter.DUPLICATE_TAB, required=False)
        device.open_menu.assert_not_called()

    def test_native_duplicate_missing_strip_tries_menu_then_preserves_unavailable(self):
        device = Mock()
        device.tap.return_value = False
        self.assertIsNone(adapter.native_duplicate_tab(device, None))
        device.long_press.assert_not_called()
        device.open_menu.assert_called_once_with(dismiss_keyboard=False)
        device.tap.assert_called_once_with(adapter.DUPLICATE_TAB, scroll=True, required=False)
        device.dismiss_menu.assert_called_once_with()
        device.key.assert_not_called()

    def test_native_duplicate_uses_rendered_tab_only_if_its_shape_is_unique(self):
        device = Mock()
        width, height, top = 120, 100, 44
        toolbar = ElementTree.Element("node", bounds=f"[0,{top}][{width},64]")
        compositor = ElementTree.Element("node", bounds=f"[0,10][{width},{height}]")
        device.matches.side_effect = lambda _, **kw: {
            "toolbar_tablet_layout": [toolbar], "compositor_view_holder": [compositor],
        }[kw["resource"]]
        active = bytes((250, 248, 255, 255))
        tinted = bytes((248, 251, 254, 255))
        inactive = bytes((227, 226, 233, 255))
        for spans in ([(50, 80)], [(15, 35), (70, 90)]):
            with self.subTest(spans=spans):
                pixels = bytearray(inactive * (width * height))
                for y in (top - 10, top - 6, top + 1, top + 2, top + 3):
                    row_spans = spans if y < top else [(0, width)]
                    rgb = tinted if y < top else active
                    for left, right in row_spans:
                        pixels[(y * width + left) * 4:(y * width + right) * 4] = rgb * (right - left)
                device.adb.return_value = struct.pack("<III", width, height, 1) + bytes(pixels)
                device.long_press.reset_mock()
                device.tap.return_value = len(spans) == 1
                result = adapter.native_duplicate_tab(device, None, allow_rendered=True)
                if len(spans) == 1:
                    self.assertEqual(result, "tab-strip")
                    device.long_press.assert_called_once_with({"bounds": "[50,34][80,39]"})
                else:
                    self.assertIsNone(result)
                    device.long_press.assert_not_called()
                    label, observation = device.observe.call_args.args
                    self.assertEqual(label, "ua-duplicate-rendered-strip-after-menu-unavailable")
                    self.assertEqual([line["segments"] for line in observation["scanlines"]], [spans, spans])

    def test_native_duplicate_rechecks_the_strip_after_dismissing_the_menu(self):
        device = Mock()
        hit = {"bounds": "[592,67][863,72]"}
        device.tap.side_effect = (False, True)
        confirm = Mock(side_effect=lambda: device.dismiss_menu.assert_called_once_with())

        def find_strip(_, *, label):
            if label.endswith("-after-menu"):
                confirm.assert_called_once_with()
                return hit
            return None

        with patch.object(adapter, "rendered_active_tab", side_effect=find_strip):
            self.assertEqual(adapter.native_duplicate_tab(device, None, allow_rendered=True,
                                                          confirm_foreground=confirm), "tab-strip")
        device.long_press.assert_called_once_with(hit)
        device.capture.assert_not_called()

    def test_rendered_tab_rejects_short_toolbar_before_sampling(self):
        device = Mock()
        device.matches.side_effect = [[{"bounds": "[0,20][80,23]"}], [{"bounds": "[0,0][80,100]"}]]
        with (patch.object(adapter, "decode_frame", return_value=(80, 100, b"")),
              patch.object(adapter, "screen_color") as sample):
            self.assertIsNone(adapter.rendered_active_tab(device))
        sample.assert_not_called()
        self.assertEqual(device.observe.call_args.args[1]["toolbar_bounds"], (0, 20, 80, 23))

    def test_rendered_tab_records_missing_tablet_geometry(self):
        device = Mock()
        device.matches.return_value = []
        self.assertIsNone(adapter.rendered_active_tab(device))
        device.adb.assert_not_called()
        label, observation = device.observe.call_args.args
        self.assertEqual(label, "ua-duplicate-rendered-strip-unavailable")
        self.assertEqual(observation["toolbar_count"], 0)
        self.assertEqual(observation["compositor_count"], 0)

    def test_native_navigation_tracks_the_visible_home_target_even_if_it_is_not_listed_first(self):
        background_url = "https://example.com/background"
        destination = "https://example.com/fixture"
        device = Mock(target=None)
        device.tabs.return_value = [{"id": "background", "url": background_url},
                                    {"id": "home", "url": "chrome://argon/"}]
        states = {"background": {"url": background_url, "time_origin": 9999, "ready": True, "visible": False},
                  "home": {"url": "chrome://argon/", "time_origin": 123, "ready": True, "visible": True}}
        device.use_tab.side_effect = lambda tab_id: setattr(device, "target", tab_id)
        device.evaluate.side_effect = lambda _: states[device.target or "background"]
        device.find.side_effect = [None, {"focused": "true"}]

        def loaded(expression, *, timeout):
            if timeout == 5:
                self.assertIn("performance.timeOrigin === 124", expression)
                return True
            self.assertEqual(timeout, 25)
            self.assertEqual(device.target, "home")
            self.assertIn(f'location.href === "{destination}"', expression)
            self.assertIn("document.visibilityState === 'visible'", expression)
            self.assertIn("performance.timeOrigin > 123", expression)
            return 124

        device.wait_web.side_effect = loaded
        self.assertEqual(adapter.open_ua_site(device, destination), 124)
        device.web_click.assert_called_once_with("#search-input")
        device.text.assert_called_once_with(destination)
        device.key.assert_called_once_with("KEYCODE_ENTER")
        device.wait_keyboard_hidden.assert_called_once_with()

    def test_tablet_home_uses_native_address_bar_without_hidden_search(self):
        device = Mock(target="home")
        bar = {"focused": "false"}
        device.find.side_effect = [bar, {"focused": "true"}]
        with patch.object(adapter, "foreground_ua_document",
                          return_value={"url": "chrome://argon/", "time_origin": 123}), patch.object(
                              adapter, "wait_for_ua_navigation", return_value=124) as wait:
            self.assertEqual(adapter.open_ua_site(device, "https://example.com/fixture"), 124)
        device.web_click.assert_not_called()
        device.tap_node.assert_called_once_with(bar)
        wait.assert_called_once_with(device, "https://example.com/fixture", 123, "Argon UA fixture", foreground=True)

    def test_an_explicit_background_target_does_not_reload_the_foreground_tab(self):
        url = "https://example.com/fixture"
        device = Mock(target="background")
        device.tabs.return_value = [{"id": "foreground", "url": url}, {"id": "background", "url": url}]
        device.evaluate.return_value = {"url": url, "time_origin": 100, "ready": True, "visible": False}
        clock = Mock()
        clock.monotonic.side_effect = (0, 1, 11)
        with patch.object(adapter, "time", clock), self.assertRaises(Unavailable):
            adapter.reload_ua_document(device, url)
        device.open_menu.assert_not_called()
        device.use_tab.assert_called_with("background")
        device.observe.assert_called_once_with("foreground-document-timeout", {
            "target": "background", "requested_url": url, "timeout_seconds": 10,
            "tab_ids": ["foreground", "background"], "documents": {"background": device.evaluate.return_value},
        })

    def test_slow_interactive_document_still_has_to_belong_to_the_requested_tab(self):
        url = "https://example.com/fixture"
        device = Mock(target="control")
        device.tabs.return_value = [{"id": "other", "url": url}, {"id": "control", "url": url}]
        loading = {"url": url, "ready": False, "interactive": False, "visible": True}
        interactive = {**loading, "interactive": True}
        device.evaluate.side_effect = [loading, interactive]
        clock = Mock()
        clock.monotonic.side_effect = (0, 1, 11)
        with patch.object(adapter, "time", clock):
            self.assertEqual(adapter.foreground_ua_document(
                device, target="control", allow_interactive=True, timeout=25), interactive)
        self.assertTrue(all(call.args == ("control",) for call in device.use_tab.call_args_list))
        device.observe.assert_not_called()

    def test_reload_uses_icon_outside_menu_list(self):
        from xml.etree import ElementTree
        from android_adapter import Android
        screen = ElementTree.fromstring('''<hierarchy>
            <node resource-id="app.titaniumru.browser.test:id/app_menu_list" bounds="[0,0][100,100]"/>
            <node resource-id="app.titaniumru.browser.test:id/reload_menu_id" enabled="true" bounds="[0,100][100,150]"/>
            </hierarchy>''')
        device = Mock()
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        device.tree.return_value = screen
        self.assertEqual(adapter.native_reload(device), "native-button")
        device.tap_node.assert_called_once_with(screen[-1])
        device.key.assert_not_called()

    def test_missing_reload_button_uses_native_shortcut_not_cdp(self):
        device = Mock()
        device.matches.return_value = []
        self.assertEqual(adapter.native_reload(device), "native-ctrl-r")
        device.shell.assert_called_once_with("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_R")
        device.cdp.assert_not_called()

    def test_desktop_noop_dismisses_only_a_confirmed_menu(self):
        device = Mock()
        with patch.object(adapter, "desktop_menu", return_value=("item", True)):
            self.assertFalse(adapter.desktop(device, True))
        device.dismiss_menu.assert_called_once_with()
        device.key.assert_not_called()
        device.tap_node.assert_not_called()

    def test_selects_current_document_even_if_an_old_subresource_arrived_last(self):
        with TemporaryDirectory() as working:
            traffic = Path(working) / "ua.jsonl"
            with Fixture(traffic) as port:
                origin = f"http://127.0.0.1:{port}"
                url = origin + "/?case=race"

                def navigate(ua):
                    with urlopen(Request(url, headers={"User-Agent": ua}), timeout=5) as response:
                        return re.search(rb"argonFixtureDocument = '([a-f0-9]{32})'", response.read())[1].decode()

                def resource(document_id, ua):
                    headers = {"User-Agent": ua, "X-Argon-Document": document_id}
                    with urlopen(Request(origin + "/subresource?case=race", headers=headers), timeout=5) as response:
                        self.assertEqual(response.status, 200)

                mobile, desktop = navigate("Mobile"), navigate("Desktop")
                self.assertNotEqual(mobile, desktop)
                resource(desktop, "Desktop")
                resource(mobile, "Mobile")

            navigation, resources = adapter.ua_traffic(traffic, url)
            current_dom = {"url": url, "document_id": desktop, "ready": True, "ua": "Desktop"}
            sample = adapter.ua_document_sample(current_dom, url, navigation, resources, (1, 0))
            self.assertTrue(adapter.coherent_user_agent(sample))
            self.assertEqual(sample["resource"]["document_id"], desktop)
            self.assertIsNone(adapter.ua_document_sample(current_dom, url, navigation, resources, (2, 0)))

    def test_race_waits_for_a_committed_generation_and_rejects_a_persistent_wrong_mode(self):
        url = "https://example.com/?case=race"
        mobile = {"url": url, "document_id": "mobile", "ready": True, "ua": "Mobile"}
        desktop = {"url": url, "document_id": "desktop", "ready": True, "ua": "Desktop"}
        requests = [{"document_id": sample["document_id"], "ua": sample["ua"]} for sample in (mobile, desktop)]

        def measure(documents):
            clock = Mock()
            clock.monotonic.side_effect = (index / 4 for index in range(500))
            device = Mock()
            device.evaluate.side_effect = documents
            with patch.object(adapter, "time", clock), patch.object(adapter, "ua_traffic", return_value=(requests, requests)):
                return adapter.race_user_agent(device, None, url, (0, 0), "Desktop", "race")

        final = measure(chain([mobile] * 4, repeat(desktop)))
        self.assertEqual(final["document_id"], "desktop")
        with self.assertRaisesRegex(ExpectationFailed, "промежуточного выбора"):
            measure(repeat(mobile))
