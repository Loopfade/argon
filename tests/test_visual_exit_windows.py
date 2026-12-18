"""Verify that EXIT-008 distinguishes native browser tasks from tab records."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import APP, Android, ExpectationFailed, Unavailable
    import android_exit
finally:
    sys.path.pop(0)


def task_dump(task, state, *, visible=True, attached=True, activity="ChromeTabbedActivity"):
    flag = "true" if visible else "false"
    process = f"ProcessRecord{{aca3 7632:{APP}/u0a87}}" if attached else "null"
    return f"""
  * Task{{ed289 #{task} type=standard U=0 visible={flag} visibleRequested={flag} mode=fullscreen}}
    * Hist  #0: ActivityRecord{{ed298 u0 {APP}/org.chromium.chrome.browser.{activity} t{task}}}
      app={process}
      state={state} delayedResume=false finishing=false
"""


class ExitWindowTests(unittest.TestCase):
    def test_activity_dump_accepts_live_background_and_ignores_settings_tasks(self):
        device = Mock(spec=Android)
        device.shell.return_value = (task_dump(4, "STOPPED", visible=False) + task_dump(7, "RESUMED")
                                     + task_dump(9, "RESUMED", activity="SettingsActivity"))
        with patch("android_exit.time.monotonic", return_value=0):
            self.assertEqual(android_exit.wait_second_exit_window(device, 4, {4: {}}), 7)
        device.shell.assert_called_once_with("dumpsys", "activity", "-a", "activities")
        observed_tasks = device.observe.call_args.args[1]
        self.assertEqual(set(observed_tasks), {4, 7})
        self.assertTrue(observed_tasks[4]["live"])
        self.assertFalse(observed_tasks[4]["visible"])

    def test_activity_dump_rejects_detached_original_and_hidden_destination(self):
        for original_attached, destination_visible in ((False, True), (True, False)):
            with self.subTest(original_attached=original_attached, destination_visible=destination_visible):
                device = Mock(spec=Android)
                device.shell.return_value = (
                    task_dump(4, "STOPPED", visible=False, attached=original_attached)
                    + task_dump(7, "RESUMED", visible=destination_visible)
                )
                with patch("android_exit.time.monotonic", side_effect=[0, 13]):
                    with self.assertRaises(Unavailable) as error:
                        android_exit.wait_second_exit_window(device, 4, {4: {}})
                self.assertEqual(error.exception.reason, "PRECONDITION")
                device.capture.assert_called_once_with("exit-windows-unqualified")

    def test_exit_must_close_the_background_window_and_prevent_autostart(self):
        for original_attached, process_present in ((True, False), (False, True)):
            with self.subTest(original_attached=original_attached, process_present=process_present):
                device = Mock(spec=Android)
                device.shell.return_value = task_dump(4, "STOPPED", visible=False, attached=original_attached)
                device.process_id.return_value = "8421" if process_present else ""
                with self.assertRaises(ExpectationFailed):
                    android_exit.verify_exit_windows_closed(device, 4, 7)


if __name__ == "__main__":
    unittest.main()
