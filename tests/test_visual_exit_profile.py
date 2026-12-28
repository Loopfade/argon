"""Profile checks never count a missing password or address screen as deletion."""

from contextlib import nullcontext
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree


sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_adapter import APP, Android, ExpectationFailed, Unavailable
    import android_exit_profile as profile
    from android_exit import fixture as exit_fixture
    from ua_fixture import Fixture
finally:
    sys.path.pop(0)


def screen(*labels, package=APP):
    root = ElementTree.Element("hierarchy")
    for label in labels:
        ElementTree.SubElement(root, "node", {"text": label, "package": package,
                              "resource-id": "android:id/title", "bounds": "[0,0][80,20]"})
    return root


class ExitProfileTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock(spec=Android)
        self.device.folder = Path(self.enterContext(TemporaryDirectory()))
        self.device.reverse.return_value = nullcontext()
        self.enterContext(patch.object(profile.time, 'monotonic', side_effect=iter(range(10000))))
        # Coordinate lookup for a trusted browser input hit.
        self.device.wait_web.return_value = {"x": 40, "y": 50}
        self.device.matches.side_effect = lambda *args, **kwargs: Android.matches(self.device, *args, **kwargs)
        self.device.find.return_value = screen("Password Manager")[0]
        self.device.find.return_value.set("enabled", "true")
        self.enterContext(patch.object(profile.time, "sleep"))

    def test_password_state_needs_the_expected_origin_or_explicit_empty_message(self):
        self.device.tree.return_value = screen("Save passwords", "127.0.0.1:49123", profile.LOGIN)
        self.assertTrue(profile.read_profile(self.device, "password"))
        self.device.tree.return_value = screen("Save passwords", "Saved passwords will appear here.")
        self.assertFalse(profile.read_profile(self.device, "password"))
        for tree in (screen("Save passwords"), screen("Save passwords", "example.org", profile.LOGIN),
                     screen("Save passwords", "Saved passwords will appear here.", package="another")):
            self.device.tree.return_value = tree
            with self.assertRaises(Unavailable):
                profile.read_profile(self.device, "password")

    def test_manager_can_be_a_direct_settings_entry(self):
        manager = self.device.find.return_value
        self.device.find.side_effect = [None, manager]
        profile.open_profile_page(self.device, profile.MANAGER)
        self.device.tap_node.assert_called_once_with(manager)

    def test_autofill_requires_the_loaded_address_list(self):
        self.device.tree.return_value = screen("Contact info", "Add address", profile.PROFILE_NAME)
        self.assertTrue(profile.read_profile(self.device, "autofill"))
        self.device.tree.return_value = screen("Contact info", "Add address")
        self.assertFalse(profile.read_profile(self.device, "autofill"))
        self.device.tree.return_value = screen("Add address")
        with self.assertRaises(Unavailable):
            profile.read_profile(self.device, "autofill")

    def test_dead_password_manager_does_not_prevent_testing_autofill(self):
        with (patch.object(profile, "select_local_autofill"),
              patch.object(profile, "read_profile", side_effect=[Unavailable("no backend"), False, True]),
              patch.object(profile, "seed_autofill") as create):
            self.assertEqual(profile.seed_exit_profile(self.device, "http://127.0.0.1:49123/", full=True),
                             {"autofill"})
            create.assert_called_once_with(self.device)

    def test_profile_mismatch_is_a_failure_and_a_missing_observation_is_incomplete(self):
        for full in (True, False):
            with (patch.object(profile, "read_profile", return_value=full),
                  self.assertRaises(ExpectationFailed) as result):
                profile.check_exit_profile(self.device, {"password"}, full=full)
            self.assertEqual(result.exception.number, 2 if full else 1)
        with patch.object(profile, "read_profile", side_effect=Unavailable("missing")):
            self.assertEqual(profile.check_exit_profile(self.device, {"password"}, full=False), set())

    def test_login_requires_tls_fixture(self):
        with patch.dict(profile.os.environ, ARGON_VISUAL_TLS_DIR=""), self.assertRaises(Unavailable):
            profile.seed_password(self.device)
        self.device.cdp.assert_not_called()

    def test_address_keyboard_is_hidden_before_looking_for_save(self):
        tree = screen("Name", "Save")
        tree[0].set("class", "android.widget.EditText")
        tree[1].set("enabled", "true")
        entered = screen(profile.PROFILE_NAME, "Save")
        entered[0].set("class", "android.widget.AutoCompleteTextView")
        entered[1].set("class", "android.widget.Button")
        entered[1].set("enabled", "true")
        self.device.tree.side_effect = [tree, entered]
        self.device.find.side_effect = [tree[0], tree[0]]
        profile.seed_autofill(self.device)
        self.assertEqual(self.device.wait_keyboard_hidden.call_count, 2)
        self.device.tap_node.assert_called_with(entered[1])

    def test_address_save_scrolls_only_the_editor_and_requires_real_button(self):
        tree = ElementTree.Element("hierarchy")
        editor = ElementTree.SubElement(tree, "node", {"package": APP, "class": "android.widget.ScrollView",
                                         "resource-id": APP + ":id/editor", "scrollable": "true",
                                         "bounds": "[0,50][360,750]"})
        ElementTree.SubElement(editor, "node", {"package": APP, "class": "android.widget.EditText",
                               "text": profile.PROFILE_NAME, "bounds": "[0,100][300,150]"})
        spinner = ElementTree.SubElement(editor, "node", {"package": APP, "class": "android.widget.Spinner",
                                           "scrollable": "true", "bounds": "[0,50][360,90]"})
        after = screen("Save")
        after[0].set("class", "android.widget.Button")
        after[0].set("enabled", "true")
        self.device.tree.return_value = after
        self.assertIs(profile.address_save_button(self.device, tree), after[0])
        self.device.shell.assert_called_once_with("input", "swipe", 180, 662, 180, 400, 380)
        spinner.set("package", "other")
        self.device.tree.return_value = screen("not save")
        with self.assertRaises(Unavailable):
            profile.address_save_button(self.device, tree)

    def test_address_label_must_be_scoped_to_one_empty_field(self):
        tree = screen("Name", "")
        tree.tag = "node"
        tree.set("package", APP)
        tree[0].set("class", "android.widget.TextView")
        tree[1].set("class", "android.widget.EditText")
        self.assertIs(profile.address_name_field(self.device, tree), tree[1])
        tree.append(ElementTree.Element("node", dict(tree[1].attrib)))
        with self.assertRaises(Unavailable):
            profile.address_name_field(self.device, tree)

    def test_address_suggestion_field_is_scoped_to_app_and_name(self):
        tree = screen("Name", "Organization")
        for field in tree:
            field.set("class", "android.widget.AutoCompleteTextView")
        self.assertIs(profile.address_name_field(self.device, tree), tree[0])
        tree[0].set("package", "other")
        with self.assertRaises(Unavailable):
            profile.address_name_field(self.device, tree)

    def test_secure_login_uses_the_local_tls_origin_and_post_form(self):
        controls = screen("save", "switch")
        controls[1].set("checked", "true")
        with (patch.dict(profile.os.environ, ARGON_VISUAL_TLS_DIR="fixture"),
              patch.object(profile, "switch_control", return_value=controls),
              patch.object(profile, "Fixture", return_value=nullcontext(8123)) as fixture,
              patch.object(profile, "submit_local_login") as submit):
            profile.seed_password(self.device)
        password = fixture.call_args.kwargs["login"][1]
        self.assertEqual(fixture.call_args.kwargs["tls_dir"], Path("fixture"))
        submit.assert_called_once_with(self.device, f"https://{profile.FIRST_HOST}:8123/", password)
        form = fixture.call_args.kwargs["resources"]["/login"][0]
        self.assertIn(b'method="post"', form)
        self.assertIn(b'name="username"', form)
        self.assertIn(b'name="password"', form)
        self.device.tree.return_value = screen("Save passwords", profile.FIRST_HOST + ":8123", profile.LOGIN)
        self.assertTrue(profile.read_profile(self.device, "password"))

    @patch.dict(profile.os.environ, ARGON_VISUAL_TLS_DIR="fixture")
    def test_seed_only_saves_from_the_local_native_password_banner(self):
        controls = screen("save", "switch")
        controls[1].set("checked", "true")
        banner = screen("Save password?", "Save")
        banner.tag = "node"
        for node, resource in zip(banner.iter("node"), ("message_banner", "message_title", "message_primary_button")):
            node.set("package", APP)
            node.set("resource-id", APP + ":id/" + resource)
            node.set("bounds", "[0,0][80,20]")
        self.device.tree.return_value = banner
        self.device.navigate.return_value = None
        with (patch.object(profile, "switch_control", return_value=controls),
              patch.object(profile, "Fixture", return_value=nullcontext(49123))):
            profile.seed_password(self.device)
        self.device.tap_node.assert_called_once_with(banner[1])
        self.device.navigate.assert_called_once_with(f"https://{profile.FIRST_HOST}:49123/login")
        self.device.web_click.assert_not_called()
        self.device.evaluate.assert_called_once_with("document.activeElement?.blur(); true")
        self.device.hide_keyboard.assert_not_called()
        self.device.key.assert_not_called()
        self.assertEqual(self.device.text.call_args_list[0], call(profile.LOGIN))
        self.assertRegex(self.device.text.call_args_list[1].args[0], r"^[0-9a-f]{32}$")
        self.assertEqual(self.device.cdp.call_args_list, [
            call("clickAt", {"x": 40, "y": 50}) for _ in range(3)
        ])
        self.device.wait_keyboard_hidden.assert_called_once()
        self.assertIn("exit-password-save-action", [c.args[0] for c in self.device.observe.call_args_list])
        banner[1].set("enabled", "false")
        with (patch.object(profile, "switch_control", return_value=controls),
              patch.object(profile, "Fixture", return_value=nullcontext(49123)),
              self.assertRaises(Unavailable)):
            profile.seed_password(self.device)
        self.device.tap_node.assert_called_once()
        observations = self.device.observe.call_args.args[1]
        self.assertEqual(observations[-1], {"banners": 1, "password_prompts": 1, "save_actions": 0})

    def provider_screen(self, local):
        tree = screen("Built-in", "Android")
        for row, name, checked in zip(tree, ("default", "opt_in"), (local, not local)):
            row.set("resource-id", APP + ":id/autofill_third_party_filling_" + name)
            row.set("enabled", "true")
            ElementTree.SubElement(row, "node", {
                "package": APP, "resource-id": APP + ":id/radio_button", "bounds": "[0,0][40,20]",
                "checked": str(checked).lower(), "checkable": "true"})
        return tree

    def test_local_provider_needs_no_restart(self):
        self.device.tree.return_value = self.provider_screen(True)
        with patch.object(profile, "open_profile_page") as open_page:
            profile.select_local_autofill(self.device)
        open_page.assert_called_once_with(self.device, profile.AUTOFILL_OPTIONS)
        self.device.tap_node.assert_not_called()
        self.device.wait_process_replaced.assert_not_called()

    def test_system_provider_requires_restart_and_confirmed_local_choice(self):
        initial = self.provider_screen(False)
        self.device.tree.side_effect = [initial, self.provider_screen(True)]
        self.device.process_id.return_value = "123"
        confirm = screen("Restart Argon")[0]
        confirm.set("enabled", "true")
        self.device.find.return_value = confirm
        with patch.object(profile, "open_profile_page") as open_page:
            profile.select_local_autofill(self.device)
        self.assertEqual(open_page.call_count, 2)
        self.device.find.assert_called_once_with(profile.RESTART_AUTOFILL, resource="positive_button")
        self.assertEqual(self.device.tap_node.call_args_list, [call(initial[0]), call(confirm)])
        self.device.disconnect_devtools.assert_called_once()
        self.device.wait_process_replaced.assert_called_once_with("123")
        self.device.shell.assert_not_called()

    def test_missing_ambiguous_or_foreign_provider_is_not_selected(self):
        ambiguous = self.provider_screen(False)
        ambiguous[0][0].set("checked", "true")
        foreign = self.provider_screen(False)
        foreign[0].set("package", "external")
        for tree in (screen(), ambiguous, foreign):
            self.device.tree.return_value = tree
            with patch.object(profile, "open_profile_page"), self.assertRaises(Unavailable):
                profile.select_local_autofill(self.device)
        self.device.tap_node.assert_not_called()

    def test_unsaved_provider_choice_blocks_login(self):
        self.device.tree.return_value = self.provider_screen(False)
        self.device.process_id.return_value = "123"
        with (patch.object(profile, "open_profile_page"),
              patch.object(profile, "seed_password") as login):
            self.assertEqual(profile.seed_exit_profile(self.device, "http://127.0.0.1/", full=False), set())
        login.assert_not_called()
        self.device.wait_process_replaced.assert_called_once_with("123")

    def test_confirmed_login_without_native_prompt_cannot_seed_password(self):
        self.device.navigate.return_value = None
        self.device.tree.return_value = screen()
        with self.assertRaisesRegex(Unavailable, "единственная кнопка"):
            profile.submit_local_login(self.device, f"https://{profile.FIRST_HOST}:8123/", "a" * 32)
        self.assertIn("location.pathname === '/account'", self.device.wait_web.call_args.args[0])
        self.device.tap_node.assert_not_called()
        self.device.evaluate.assert_called_once_with("document.activeElement?.blur(); true")

    def test_password_input_error_hides_adb_command(self):
        import traceback
        password = "synthetic-secret"
        self.device.text.side_effect = Unavailable("input text synthetic-secret")
        try:
            profile.enter_test_password(self.device, password)
        except Unavailable:
            self.assertNotIn("synthetic-secret", traceback.format_exc())
        else:
            self.fail("ADB failure ignored")

    def test_ascii_synthetic_password_uses_adb_and_not_maestro_evidence(self):
        # Android.text routes ASCII via adb without the Maestro command artifacts.
        synthetic = "0123456789abcdef0123456789abcdef"
        Android.text(self.device, synthetic)
        self.device.shell.assert_called_once_with("input", "text", synthetic)
        self.device.observe.assert_not_called()

    def test_password_dialog_requires_unique_owned_enabled_button(self):
        self.device.navigate.return_value = None
        tree = ElementTree.Element("hierarchy")
        dialog = screen("Save password?", "Save")
        dialog.tag = "node"
        dialog.set("package", APP)
        dialog.set("resource-id", APP + ":id/modal_dialog_view")
        dialog[0].set("class", "android.widget.TextView")
        dialog[1].set("class", "android.widget.Button")
        dialog[1].set("enabled", "true")
        tree.append(dialog)
        self.device.tree.return_value = tree
        profile.submit_local_login(self.device, "http://127.0.0.1:49123/", "0" * 32)
        self.device.tap_node.assert_called_once_with(dialog[1])
        calls = self.device.method_calls
        account = self.device.wait_web.call_args.args[0]
        self.assertIn("location.pathname === '/account'", account)
        self.assertLess(calls.index(call.tap_node(dialog[1])), calls.index(call.wait_web(account)))
        for attribute, value in (("package", "other"), ("enabled", "false")):
            with self.subTest(attribute=attribute):
                original = dialog[1].get(attribute)
                dialog[1].set(attribute, value)
                self.device.tap_node.reset_mock()
                with self.assertRaises(Unavailable):
                    profile.submit_local_login(self.device, "http://127.0.0.1:49123/", "0" * 32)
                self.device.tap_node.assert_not_called()
                dialog[1].set(attribute, original)
        dialog.append(ElementTree.Element("node", dict(dialog[1].attrib)))
        with self.assertRaises(Unavailable):
            profile.submit_local_login(self.device, "http://127.0.0.1:49123/", "0" * 32)
        self.device.tap_node.assert_not_called()

    def test_password_dialog_fallback_ignores_unrelated_password_banner_and_save(self):
        tree = ElementTree.Element("hierarchy")
        banner = screen("Update your password", "Save")
        banner.tag = "node"
        banner.set("package", APP)
        banner.set("resource-id", APP + ":id/message_banner")
        banner[0].set("resource-id", APP + ":id/message_title")
        banner[0].set("class", "android.widget.TextView")
        banner[1].set("class", "android.widget.Button")
        banner[1].set("enabled", "true")
        dialog = screen("Save password?", "Save")
        dialog.tag = "node"
        dialog.set("package", APP)
        dialog.set("resource-id", APP + ":id/modal_dialog_view")
        dialog[0].set("class", "android.widget.TextView")
        dialog[1].set("class", "android.widget.Button")
        dialog[1].set("enabled", "true")
        tree.extend((banner, dialog))
        button, _ = profile.password_save_action(self.device, tree)
        self.assertIs(button, dialog[1])
        dialog.remove(dialog[1])
        button, _ = profile.password_save_action(self.device, tree)
        self.assertIsNone(button)
        banner[0].set("text", "Save password?")
        button, _ = profile.password_save_action(self.device, tree)
        self.assertIsNone(button)

    def test_http_exit_fixture_accepts_login_post(self):
        self.device.reverse.return_value = nullcontext()
        with exit_fixture(self.device) as url:
            with urlopen(url + "login", timeout=5) as response:
                self.assertIn(b'method="post"', response.read())
            with urlopen(Request(url + "login-complete", data=b"username=test&password=synthetic"), timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertIn(b"Signed in", response.read())
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            for route, data, status in (("login-complete", b"", 400),
                                        ("login-complete", b"x" * 8193, 400),
                                        ("unknown", b"x", 405)):
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(url + route, data=data), timeout=5)
                self.assertEqual(error.exception.code, status)
                error.exception.close()

    def test_resource_post_does_not_log_credentials(self):
        with TemporaryDirectory() as working:
            traffic = Path(working) / "traffic.jsonl"
            with Fixture(traffic, resources={"/login-complete": (b"Signed in", "text/html")}) as port:
                request = Request(f"http://127.0.0.1:{port}/login-complete",
                                  data=b"username=private-user&password=private-secret")
                with urlopen(request, timeout=5) as response:
                    self.assertEqual(response.read(), b"Signed in")
            log = traffic.read_text()
            self.assertIn('"method": "POST"', log)
            self.assertIn('"path": "/login-complete"', log)
            self.assertNotIn("private-user", log)
            self.assertNotIn("private-secret", log)


if __name__ == "__main__":
    unittest.main()
