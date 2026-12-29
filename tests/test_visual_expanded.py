"""Qualify the expanded regression catalog and its local fixture oracles."""
from contextlib import nullcontext
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch
from urllib.request import HTTPRedirectHandler, build_opener
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_expanded import CASES, invalid_backup_payloads, activate_theme_tab, click_destination, startup_home
    from android_adapter import ExpectationFailed, Unavailable
    from android_settings import domain_label_pattern, domain_action_pattern
    from https_fixture import HTTPS_CASES
    from publish_dashboard import catalog_index
    from select_cases import select, ADAPTERS
    from ua_fixture import Fixture
finally:
    sys.path.pop(0)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ExpandedTests(unittest.TestCase):
    def test_amoled_reference_requires_two_consecutive_rendered_frames(self):
        from android_expanded import settled_amoled_reference
        from startup_frames import SIZE
        light = bytes([247]) * SIZE
        dark = bytearray(SIZE)
        dark[1000:1100] = bytes([180]) * 100
        with tempfile.TemporaryDirectory() as root, patch("android_expanded.time.sleep"):
            device = Mock(folder=Path(root))
            folder = device.folder / "evidence"
            folder.mkdir()
            frames = iter([light, dark, light, dark, dark])

            def sample(label):
                (folder / (label + ".png")).write_bytes(label.encode())
                return next(frames), 0

            self.assertEqual(settled_amoled_reference(device, sample), dark)
            device.run.capture.snapshot.assert_called_once_with("restored-amoled", png=b"amoled-probe-4")
            for frames in (iter([light] * 6), iter([bytes(SIZE)] * 6), iter([dark, light] * 3)):
                with self.assertRaises(Unavailable):
                    settled_amoled_reference(device, sample)
            self.assertEqual(device.run.capture.snapshot.call_count, 1)

    def test_startup_home_requires_the_same_bookmark_after_exit(self):
        url = "http://127.0.0.1:12345/?restore=control"
        original = {"id": "42", "url": url}
        for restored in (original, {"id": "43", "url": url}, {"id": "42", "url": url + "-other"}):
            with self.subTest(restored=restored):
                device = Mock(folder=Path("/fixture"))
                device.navigate.return_value = None
                device.reverse.return_value = nullcontext()
                device.evaluate.return_value = "amoled"
                with patch.multiple("android_expanded",
                                    Fixture=Mock(return_value=nullcontext(12345)),
                                    exit_settings=Mock(), ready_site=Mock(), home_toolbar_reference=Mock(),
                                    native_new_tab=Mock(), theme=Mock(), native_add=Mock(return_value=original),
                                    wait_bookmark=Mock(side_effect=[original, restored]),
                                    assert_restored=Mock(), explicit_exit=Mock(), ready_home=Mock(),
                                    record_home_toolbar=Mock()):
                    if restored == original:
                        startup_home(device)
                    else:
                        with self.assertRaisesRegex(ExpectationFailed, "идентификатор или адрес"):
                            startup_home(device)
                device.observe.assert_any_call("startup-bookmark-after-exit", restored)

    def test_renderer_link_requires_original_generation_and_hit_test(self):
        device = Mock()
        url = "https://argon-visual.example.com:12345/redirect-307"
        point = {"x": 40, "y": 120, "source": "https://argon-visual.example.org:12345/",
                 "document": "abc", "time_origin": 123.5, "destination": url}
        device.wait_web.return_value = point
        click_destination(device, url, 123.5)
        predicate = device.wait_web.call_args.args[0]
        self.assertIn("performance.timeOrigin !== 123.5", predicate)
        self.assertIn("document.elementFromPoint(x, y)", predicate)
        self.assertIn(json.dumps(url), predicate)
        self.assertEqual(device.cdp.call_args_list, [
            call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 40, "y": 120,
                 "button": "left", "clickCount": 1}),
            call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": 40, "y": 120,
                 "button": "left", "clickCount": 1})])
        device.web_click.assert_not_called()

    def test_renderer_link_does_not_click_when_origin_is_unavailable(self):
        device = Mock()
        device.wait_web.side_effect = Unavailable("stale generation")
        with self.assertRaises(Unavailable):
            click_destination(device, "https://argon-visual.example.com/redirect-307", 123)
        device.cdp.assert_not_called()


    def theme_device(self):
        device = Mock()
        device.tabs.return_value = [{"id": "home"}, {"id": "control"}]
        device.use_tab.side_effect = lambda target: setattr(device, "target", target)
        return device

    def test_theme_tab_uses_native_shortcut_and_proves_target(self):
        device = self.theme_device()
        device.evaluate.side_effect = [False, True]
        activate_theme_tab(device, "home", "theme")
        device.shell.assert_called_once_with("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_TAB")
        device.wait_web.assert_called_once_with("document.visibilityState === 'visible'", timeout=8)
        device.observe.assert_called_once_with("theme-activation", {"target": "home", "action": "native-ctrl-tab"})

    def test_theme_tab_can_fall_back_to_overview(self):
        device = self.theme_device()
        device.evaluate.side_effect = [False, True]
        device.wait_web.side_effect = Unavailable("shortcut unavailable")
        with patch("android_expanded.activate_tab") as overview:
            activate_theme_tab(device, "control", "theme")
        overview.assert_called_once_with(device, {"id": "control"})
        device.observe.assert_called_once_with("theme-activation", {"target": "control", "action": "overview"})

    def test_theme_tab_rejects_hidden_or_missing_target(self):
        device = self.theme_device()
        device.evaluate.return_value = False
        with self.assertRaises(Unavailable):
            activate_theme_tab(device, "home", "theme")
        device.observe.assert_not_called()
        device.shell.reset_mock()
        with self.assertRaises(Unavailable):
            activate_theme_tab(device, "missing", "theme")
        device.shell.assert_not_called()


    def test_backup_rejection_mutates_real_schema_and_envelope_without_touching_original(self):
        original = {"app": "argon-start", "version": 1, "state": {"schemaVersion": 2, "theme": "amoled"}}
        payloads = dict(invalid_backup_payloads(original))
        with self.assertRaises(json.JSONDecodeError):
            json.loads(payloads["truncated.json"])
        schema = json.loads(payloads["future-schema.json"])
        envelope = json.loads(payloads["future-envelope.json"])
        self.assertEqual(schema["state"]["schemaVersion"], 999999)
        self.assertEqual(schema["version"], 1)
        self.assertEqual(envelope["version"], 999999)
        self.assertEqual(envelope["state"], original["state"])
        self.assertEqual(original["state"]["schemaVersion"], 2)
        self.assertNotIn("schemaVersion", schema)

    def test_catalog_has_executable_unique_cases_and_https_setup(self):
        catalog = json.loads((ROOT / "tests/visual/cases.json").read_text())
        plan = json.loads((ROOT / "tests/visual/plan.json").read_text())
        index = catalog_index(catalog, plan)
        result = select(catalog, plan, "targeted", list(CASES))
        self.assertEqual(set(result["case_ids"]), set(CASES))
        self.assertFalse(result["unsupported"])
        self.assertTrue(all(callable(CASES[case]) and ADAPTERS[case] == "android" for case in CASES))
        self.assertTrue({"UA-007", "UA-008", "CA-009", "HOME-018", "MEDIA-004"} <= HTTPS_CASES)

    def test_idn_matches_only_equivalent_labels_and_correct_actions(self):
        unicode_name = "пример.рф"
        ascii_name = unicode_name.encode("idna").decode("ascii")
        pattern = domain_label_pattern(ascii_name)
        for name in (unicode_name, ascii_name):
            self.assertIsNotNone(re.fullmatch(pattern, name))
            self.assertIsNotNone(re.fullmatch(domain_action_pattern(ascii_name), "Actions for " + name))
            self.assertIsNotNone(re.fullmatch(domain_action_pattern(ascii_name), "Действия с доменом " + name))
        self.assertIsNone(re.fullmatch(pattern, "sub." + ascii_name))
        self.assertIsNone(re.fullmatch(domain_action_pattern(ascii_name), "Actions for " + ascii_name + ".example"))

    def test_redirect_is_configured_by_fixture_not_untrusted_request(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory) / "traffic.jsonl"
            redirects = {"/go": (307, "https://example.org/target")}
            with Fixture(journal, redirects=redirects) as port:
                opener = build_opener(NoRedirect())
                with self.assertRaises(HTTPError) as error:
                    opener.open(f"http://127.0.0.1:{port}/go", timeout=5)
                self.assertEqual(error.exception.code, 307)
                self.assertEqual(error.exception.headers["Location"], "https://example.org/target")
                with opener.open(f"http://127.0.0.1:{port}/go?target=https://invalid.example", timeout=5) as response:
                    self.assertEqual(response.status, 200)
                rows = [json.loads(line) for line in journal.read_text().splitlines()]
                self.assertEqual([row["path"] for row in rows], ["/go", "/go?target=https://invalid.example"])
