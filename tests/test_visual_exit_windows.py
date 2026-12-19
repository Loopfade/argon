"""Verify that EXIT-008 distinguishes native browser tasks from tab records."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch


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
    component = activity if "." in activity else f"org.chromium.chrome.browser.{activity}"
    return f"""
  * Task{{ed289 #{task} type=standard U=0 visible={flag} visibleRequested={flag} mode=fullscreen}}
    * Hist  #0: ActivityRecord{{ed298 u0 {APP}/{component} t{task}}}
      app={process}
      state={state} delayedResume=false finishing=false
"""


class ExitWindowTests(unittest.TestCase):
    def test_background_audio_requires_advancing_hidden_target_and_android_playback(self):
        device = Mock(spec=Android)
        playing = f"package={APP}\nstate=PlaybackState {{state=3, position=2000}}"
        device.shell.return_value = playing
        states = ({"time": 0.5, "paused": False}, {"time": 2, "paused": False})
        with (patch.object(android_exit, "open_media") as start,
              patch.object(android_exit, "native_new_tab", return_value="front"),
              patch.object(android_exit, "media_state", side_effect=states),
              patch("android_exit.time.sleep")):
            android_exit.start_exit_background_audio(device, 443, "audio")
        start.assert_called_once_with(device, 443, android_exit.FIRST_HOST)
        self.assertEqual(device.use_tab.call_args_list, [call("audio"), call("audio"), call("front")])
        device.wait_web.assert_called_once_with("document.visibilityState === 'hidden'")
        self.assertEqual(device.observe.call_args.args[1]["sessions"], [3])
        with self.assertRaises(ExpectationFailed):
            android_exit.verify_exit_audio_stopped(device)

    def test_unqualified_audio_restores_the_explicit_exit_target(self):
        device = Mock(spec=Android)
        states = ({"time": 0.5, "paused": False}, {"time": 0.5, "paused": True})
        device.shell.return_value = ""
        with (patch.object(android_exit, "open_media"),
              patch.object(android_exit, "native_new_tab", return_value="front"),
              patch.object(android_exit, "media_state", side_effect=states),
              patch("android_exit.time.sleep"), self.assertRaises(Unavailable)):
            android_exit.start_exit_background_audio(device, 443, "audio")
        device.use_tab.assert_called_with("front")

    def test_resize_waits_for_regular_launcher_alias_to_resume(self):
        device = Mock(spec=Android)
        main = "com.google.android.apps.chrome.Main"
        private = task_dump(18, "STOPPED", visible=False)
        device.shell.side_effect = (
            task_dump(17, "STOPPED", visible=False, activity=main) + private,
            task_dump(17, "RESUMED", activity=main) + private,
        )
        with (patch("android_exit.time.monotonic", side_effect=[0, 0.1]),
              patch("android_exit.time.sleep")):
            original, tasks = android_exit.wait_original_exit_window(device, "after-resize", expected=17)
        self.assertEqual(original, 17)
        self.assertEqual(tasks[17]["activity"], main)
        self.assertFalse(tasks[18]["visible"])
        self.assertEqual(len(device.observe.call_args.args[1]["samples"]), 2)
        device.launch.assert_not_called()

    def test_resize_does_not_substitute_a_different_foreground_task(self):
        device = Mock(spec=Android)
        device.shell.return_value = (
            task_dump(17, "STOPPED", visible=False, activity="com.google.android.apps.chrome.Main")
            + task_dump(18, "RESUMED")
        )
        with (patch("android_exit.time.monotonic", side_effect=[0, 13]),
              self.assertRaises(Unavailable) as error):
            android_exit.wait_original_exit_window(device, "after-resize", expected=17)
        self.assertEqual(error.exception.reason, "PRECONDITION")
        device.capture.assert_called_once_with("after-resize-unqualified")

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
                device.shell.return_value = task_dump(4, "STOPPED", visible=False, attached=original_attached,
                                                      activity="com.google.android.apps.chrome.Main")
                device.process_id.return_value = "8421" if process_present else ""
                with self.assertRaises(ExpectationFailed):
                    android_exit.verify_exit_windows_closed(device, 4, 7)

    def test_exit_observation_retains_the_samples_before_an_autostart(self):
        device = Mock(spec=Android)
        device.process_id.side_effect = ("", "8421")
        with (patch.object(android_exit, "exit_window_tasks", return_value={}),
              patch("android_exit.time.monotonic", side_effect=(10, 10.1, 10.5)),
              patch("android_exit.time.sleep"), self.assertRaises(ExpectationFailed)):
            android_exit.verify_exit_windows_closed(device, 4, 7)
        device.observe.assert_called_once()
        label, observation = device.observe.call_args.args
        self.assertEqual(label, "exit-windows-after-exit")
        self.assertEqual(observation["expected_closed_tasks"], [4, 7])
        self.assertEqual([sample["process_present"] for sample in observation["samples"]], [False, True])
        self.assertEqual(observation["samples"][-1]["elapsed_seconds"], 0.5)

    def test_exit_observation_write_failure_does_not_replace_an_autostart(self):
        device = Mock(spec=Android)
        device.process_id.return_value = "8421"
        device.observe.side_effect = OSError("Итоговый файл недоступен")
        with (patch.object(android_exit, "exit_window_tasks", return_value={}),
              self.assertRaisesRegex(ExpectationFailed, "процесс запустился сам")):
            android_exit.verify_exit_windows_closed(device, 4, 7)


if __name__ == "__main__":
    unittest.main()
