"""Restoration must not be manufactured by reopening the expected URLs."""
from contextlib import nullcontext
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    import start_session as session
finally:
    sys.path.pop(0)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.a = Mock(folder=Path("test"), case="START-002")
        self.a.navigate.return_value = None
        self.a.reverse.return_value = nullcontext()
        self.pages = ["http://localhost/start-0", "http://localhost/start-1"]

    def scenario(self):
        boot = Mock()
        self.enterContext(patch.dict(sys.modules, android_start=boot))
        self.enterContext(patch.object(session, "Fixture", return_value=nullcontext(1234)))
        self.enterContext(patch.object(session, "native_new_tab"))
        verify = self.enterContext(patch.object(session, "check_document"))
        self.a.matches.return_value = [{"text": title} for title in reversed(session.TITLES)]
        boot.cold_launch.side_effect = lambda *_: setattr(self.a.navigate, "side_effect",
                                                         AssertionError("Reopened tab"))
        return boot, verify

    def test_both_local_pages_serve_distinct_titles_and_controls(self):
        pages = session.session_pages()
        with TemporaryDirectory() as tmp, session.Fixture(Path(tmp) / "session.jsonl", resources=pages) as port:
            for path, title in zip(pages, session.TITLES, strict=True):
                with urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as response:
                    body = response.read().decode()
                self.assertIn(f"<title>{title}</title>", body)
                self.assertIn("<button onclick=", body)

    def test_verifies_active_before_switching_and_never_renavigates(self):
        boot, verify = self.scenario()
        session.restore_session(self.a)
        boot.cold_launch.assert_called_once_with(self.a, "session")
        self.assertEqual(self.a.navigate.call_count, 2)
        self.a.open.assert_not_called()
        self.assertEqual([x.args[2:] for x in verify.call_args_list][-3:],
                         [(1, "restored-active"), (0, "restored-0"), (1, "restored-1")])
        self.assertEqual([x.args[0]["text"] for x in self.a.tap_node.call_args_list],
                         ["Argon Start B", "Argon Start A", "Argon Start B"])
        self.assertEqual(self.a.step.call_args_list, [call(1), call(2), call(3)])

    def test_extensions_are_exercised_before_and_after_without_reinstallation(self):
        boot, _ = self.scenario()
        self.a.case = "START-003"
        items = [{"id": str(i), "marker": f"probe-{i}"} for i in range(2)]
        with patch.object(session, "install_action_fixture", side_effect=items) as install, \
                patch.object(session, "popup") as popup:
            boot.cold_launch.side_effect = lambda *_: self.assertEqual(popup.call_count, 2)
            session.restore_session(self.a)
        self.assertEqual(install.call_count, 2)
        self.assertEqual(popup.call_args_list, [call(self.a, item, set()) for item in items * 2])
        self.assertEqual(self.a.shell.call_count, 2)

    def test_missing_popup_uses_single_expectation_and_cleans_both_directories(self):
        self.scenario()
        self.a.case = "START-003"
        items = [{"id": str(i), "marker": str(i)} for i in range(2)]
        with patch.object(session, "install_action_fixture", side_effect=items), \
                patch.object(session, "popup", side_effect=[None, None, session.ExpectationFailed(3, "missing")]):
            with self.assertRaises(session.ExpectationFailed) as err:
                session.restore_session(self.a)
        self.assertEqual(err.exception.number, 1)
        self.assertEqual(self.a.shell.call_count, 2)

    def test_two_duplicate_titles_cannot_pass(self):
        self.a.matches.return_value = [{"text": session.TITLES[0]}] * 2
        with patch.object(session.time, "sleep"), self.assertRaises(session.ExpectationFailed):
            session.switch_card(self.a, self.pages, 1, "after")

    def test_wrong_active_page_fails_but_unavailable_devtools_does_not_invent_loss(self):
        with patch.object(session, "wait_foreground_document", side_effect=session.Unavailable("no match")):
            self.a.tabs.return_value = [{"url": self.pages[0], "id": "first"}]
            self.a.evaluate.return_value = True
            with self.assertRaises(session.ExpectationFailed):
                session.check_document(self.a, self.pages, 1, "after")
            self.a.tabs.return_value = [{"url": "chrome://newtab/", "id": "home"}]
            with self.assertRaises(session.ExpectationFailed):
                session.check_document(self.a, self.pages, 1, "after")
            self.a.tabs.return_value = []
            with self.assertRaises(session.Unavailable):
                session.check_document(self.a, self.pages, 1, "after")

    def test_inert_page_cannot_pass(self):
        with patch.object(session, "wait_foreground_document"), self.assertRaises(session.ExpectationFailed):
            self.a.evaluate.side_effect = [0, 0]
            session.check_document(self.a, self.pages, 0, "after")
