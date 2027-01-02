"""Contract checks for the startup series. No device results are inferred here."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

VISUAL = Path(__file__).parent / "visual"
sys.path.insert(0, str(VISUAL))
try:
    import android_start as start
    import start_boot
    from android_adapter import ExpectationFailed, Unavailable
    from select_cases import select, ADAPTERS
finally:
    sys.path.pop(0)


class StartTests(unittest.TestCase):
    def setUp(self):
        self.a = Mock(case="START-004")
        self.a.run.root = Path("root")
        self.a.run.identity = {"candidate": {"build_run_id": 2, "apk_sha256": "b"*64},
                               "baseline": {"build_run_id": 1, "apk_sha256": "a"*64}}
        self.enterContext(patch.dict(start.os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="guest"))

    def stub(self, name, **kwargs):
        return self.enterContext(patch.object(start, name, **kwargs))

    def test_selection(self):
        cases, plan = [json.loads((VISUAL / name).read_text()) for name in ("cases.json", "plan.json")]
        ids = [f"START-{i:03}" for i in range(1, 6)]
        for mode in ("full", "changed", "targeted", "failed", "p0"):
            rows = [{"case_id": key, "status": "NOT_RUN"} for key in ids]
            result = select(cases, plan, mode, ids, [{"results": rows, "report_id": "old"}],
                            ["ArgonHomeStartup.java"], scope="android")
            self.assertEqual([k for k in result["case_ids"] if k.startswith("START-")],
                             ids if mode != "p0" else [ids[1], ids[3]])
        self.assertTrue(all(ADAPTERS[key] == "android" for key in ids))

    def test_cold_start_no_relaunch(self):
        self.a.process_id.side_effect = ["", "777", "777"]
        self.a.shell.side_effect = ["", "Status: ok\n"]
        self.a.matches.return_value = [{"package": start.APP, "enabled": "true", "bounds": "[1,2][3,4]"}]
        self.assertEqual(start.cold_launch(self.a, "once"), ("777", (1, 2, 3, 4)))
        self.assertEqual(self.a.shell.call_count, 2)
        self.a.launch.assert_not_called()
        self.a.browser_toolbar.assert_not_called()

    def test_process_loss(self):
        self.a.process_id.side_effect = ["777", ""]
        self.a.shell.return_value = "Status: ok"
        self.a.matches.return_value = []
        with self.assertRaises(ExpectationFailed):
            start.launch_once(self.a, "crash")
        self.a.shell.assert_called_once()

    def test_failed_stop_is_not_a_cold_start(self):
        self.a.process_id.return_value = "777"
        with self.assertRaises(Unavailable):
            start.cold_launch(self.a, "warm")
        self.a.shell.assert_called_once_with("am", "force-stop", start.APP)

    def test_blank_content_despite_bright_system_bars(self):
        black = bytes(4*60)
        white = bytes([255])*len(black)
        self.assertFalse(start.has_content((60, 60, white*10 + black*40 + white*10)))
        self.assertTrue(start.has_content((60, 60, white*30 + black*30)))

    def test_series_checks_each_cycle(self):
        self.stub("seed")
        ready = self.stub("home_ready")
        cold = self.stub("cold_launch")
        saved = self.stub("saved_theme")
        cold.return_value = ("777", None)
        self.a.process_id.return_value = "777"
        start.repeated(self.a)
        self.assertEqual((cold.call_count, ready.call_count, saved.call_count), (50, 50, 50))
        self.a.prepare.assert_not_called()
        self.a.tap.assert_called_once_with(resource="menu_button")

    def test_stop_on_first_bad_cycle(self):
        self.stub("seed")
        cold = self.stub("cold_launch")
        self.stub("home_ready", side_effect=[None, ExpectationFailed(1, "blank")])
        self.stub("saved_theme")
        with self.assertRaises(ExpectationFailed):
            start.repeated(self.a)
        self.assertEqual(cold.call_count, 2)

    def test_upgrade_refuses_identical_apk(self):
        self.a.run.identity["baseline"]["apk_sha256"] = "b"*64
        with self.assertRaises(Unavailable):
            start.upgrade(self.a)
        self.a.adb.assert_not_called()

    def test_upgrade_over_profile(self):
        self.stub("seed")
        self.stub("launch_once")
        self.stub("cold_launch")
        self.stub("home_ready")
        self.stub("saved_theme")
        run = self.a.run
        run.verify_install.side_effect = lambda *args, **kw: setattr(run, "candidate_ready", bool(kw))
        start.upgrade(self.a)
        self.assertEqual(run.verify_install.call_args_list, [
            call(run.root / "baseline/test.apk", run.identity["baseline"]),
            call(run.root / "candidate/test.apk", run.identity["candidate"], replace=True)])
        self.a.prepare.assert_called_once()
        run.restore_candidate.assert_not_called()

    def test_restore_when_update_fails(self):
        self.stub("seed")
        self.a.run.verify_install.side_effect = [None, RuntimeError("update")]
        with self.assertRaisesRegex(RuntimeError, "update"):
            start.upgrade(self.a)
        self.a.run.restore_candidate.assert_called_once_with("START-004")

    def test_idle_then_reboot(self):
        self.stub("seed")
        self.stub("launch_once")
        ready = self.stub("home_ready")
        self.stub("saved_theme")
        self.a.tree.return_value.iter.return_value = []
        with patch.object(start_boot, "isolated_guest", return_value=nullcontext()), \
                patch.object(start_boot, "reboot") as reboot, \
                patch.object(start.time, "sleep") as sleep, \
                patch.object(start.time, "monotonic", side_effect=[1, 901]):
            start.idle_reboot(self.a)
        sleep.assert_called_once_with(900)
        reboot.assert_called_once_with(self.a)
        self.assertEqual([c.args[1] for c in ready.call_args_list], ["after-idle", "after-boot"])
