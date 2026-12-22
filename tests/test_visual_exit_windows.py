"""Verify that EXIT-008 distinguishes native browser tasks from tab records."""

import sys
import unittest
from contextlib import nullcontext
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from android_adapter import APP, Android, ExpectationFailed, Unavailable
    import android_exit
    import https_fixture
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
    def test_isolated_window_worker_requests_tls(self):
        self.assertIn("EXIT-008", https_fixture.HTTPS_CASES)

    def test_login_is_served_with_named_post_inputs(self):
        device = Mock(spec=Android)
        device.reverse.return_value = nullcontext()
        with android_exit.fixture(device) as url:
            connection = HTTPConnection(url.split("/")[2], timeout=5)
            connection.request("GET", "/login")
            form = connection.getresponse().read().split(b"<form")[1]
            connection.close()
            self.assertIn(b'current-password', form)
            self.assertEqual(form.count(b'<input'), 2)
            self.assertIn(b'method="post"', form)
            self.assertIn(b'name="username"', form)
            self.assertIn(b'name="password"', form)

    def test_buffered_prefix_is_not_a_started_download(self):
        device = Mock(spec=Android)
        device.matches.return_value = []
        transfer = android_exit.ExitTransfer()
        transfer._sent = 245760
        with (patch.object(android_exit, "tap_link") as tap,
              patch("android_exit.time.monotonic", side_effect=[0, 1, 21, 41]),
              patch("android_exit.time.sleep")):
            self.assertFalse(transfer.start(device))
        tap.assert_called_once_with(device, "slow-download")
        device.capture.assert_called_once()
        self.assertEqual(device.tree.call_count, 2)

    def test_real_transfer_streams_then_detects_disconnect_and_supports_resume(self):
        device = Mock(spec=Android)
        device.reverse.return_value = nullcontext()
        transfer = android_exit.ExitTransfer()
        with android_exit.fixture(device, transfer=transfer) as url:
            connection = HTTPConnection(url.split("/")[2], timeout=5)
            connection.request("GET", "/slow-download")
            response = connection.getresponse()
            self.assertIn(transfer.name, response.getheader("Content-Disposition"))
            self.assertEqual(len(response.read(16384)), 16384)
            self.assertTrue(transfer.active())
            first = transfer.snapshot()
            self.assertGreater(first["sent"], 0)
            self.assertEqual(first["offsets"], [0])
            response.close()
            connection.close()
            self.assertTrue(transfer.disconnected.wait(4))
            device.process_id.return_value = ""
            self.assertTrue(transfer.check_before_launch(device))
            first["offsets"].clear()
            self.assertEqual(transfer.snapshot()["offsets"], [0])
            connection.request("GET", "/slow-download", headers={"Range": "bytes=16384-"})
            response = connection.getresponse()
            self.assertEqual(response.status, 206)
            self.assertEqual(response.getheader("Content-Range"),
                             f"bytes 16384-{transfer.size-1}/{transfer.size}")
            with self.assertRaises(ExpectationFailed) as error:
                transfer.check_before_launch(device)
            self.assertEqual(error.exception.number, 2)
            response.close()
            connection.close()

    def test_pause_waits_for_the_download_list_to_populate(self):
        device = Mock(spec=Android)
        transfer = android_exit.ExitTransfer()
        with (patch.object(transfer, "snapshot", return_value={"offsets": [0]}),
              patch.object(android_exit, "paused_download_row", side_effect=[False, True]),
              patch("android_exit.time.sleep")):
            self.assertTrue(transfer.paused_after_launch(device))
        self.assertEqual(device.tree.call_count, 2)
        device.key.assert_called_once_with("KEYCODE_BACK")
        device.browser_toolbar.assert_called_once()

    def test_paused_status_must_belong_to_the_correct_download(self):
        device = Mock(spec=Android)
        device.matches.side_effect = lambda *args, **kwargs: Android.matches(device, *args, **kwargs)
        tree = ElementTree.fromstring("""
            <node class="androidx.recyclerview.widget.RecyclerView">
              <node><node resource-id="app:id/title" text="exit.txt" bounds="[1,1][70,20]"/></node>
              <node><node resource-id="app:id/caption" text="1.2 MB / 32 MB • Paused" bounds="[1,21][70,40]"/></node>
            </node>""")
        self.assertFalse(android_exit.paused_download_row(device, tree, "exit.txt"))
        tree.set("class", "android.widget.FrameLayout")
        self.assertFalse(android_exit.paused_download_row(device, tree, "exit.txt"))
        tree.set("class", "androidx.recyclerview.widget.RecyclerView")
        tree[0].append(tree[1][0])
        tree.remove(tree[1])
        self.assertTrue(android_exit.paused_download_row(device, tree, "exit.txt"))
        tree[0][1].set("text", "1.2 MB / 32 MB • Download failed")
        self.assertFalse(android_exit.paused_download_row(device, tree, "exit.txt"))

    def test_background_audio_requires_focus_transfer_progress_and_android_playback(self):
        device = Mock(spec=Android)
        playing = f"package={APP}\nstate=PlaybackState {{state=3, position=2000}}"
        device.shell.return_value = playing
        device.navigate.return_value = None
        device.evaluate.return_value = True
        states = ({"time": 0.5, "paused": False, "muted": False}, {"time": 2, "paused": False, "muted": False})
        with (patch.object(android_exit, "open_media") as start,
              patch.object(android_exit, "native_new_tab", return_value="front"),
              patch.object(android_exit, "media_state", side_effect=states),
              patch("android_exit.time.sleep")):
            android_exit.start_exit_background_audio(device, 443, "audio", "http://127.0.0.1:8000/")
        start.assert_called_once_with(device, 443, android_exit.FIRST_HOST)
        self.assertEqual(device.use_tab.call_args_list, [call("audio"), call("audio"), call("front"), call("front")])
        device.navigate.assert_called_once_with("http://127.0.0.1:8000/")
        self.assertIn("#slow-download", device.wait_web.call_args_list[1].args[0])
        self.assertIn("!document.hasFocus()", device.wait_web.call_args.args[0])
        self.assertIn("document.hasFocus()", device.evaluate.call_args.args[0])
        self.assertEqual(device.observe.call_args.args[1]["sessions"], [3])
        with self.assertRaises(ExpectationFailed):
            android_exit.verify_exit_audio_stopped(device)

    def test_audible_player_without_focus_transfer_is_not_background_proof(self):
        device = Mock(spec=Android)
        device.navigate.return_value = None
        device.shell.return_value = f"package={APP}\nstate=PlaybackState {{state=3, position=2000}}"
        device.evaluate.side_effect = (False, True)
        states = ({"time": 0.5, "paused": False, "muted": False}, {"time": 2, "paused": False, "muted": False})
        with (patch.object(android_exit, "open_media"),
              patch.object(android_exit, "native_new_tab", return_value="front"),
              patch.object(android_exit, "media_state", side_effect=states),
              patch("android_exit.time.sleep"), self.assertRaises(Unavailable)):
            android_exit.start_exit_background_audio(device, 443, "audio", "http://127.0.0.1:8000/")
        device.use_tab.assert_called_with("front")

    def test_unqualified_audio_restores_the_explicit_exit_target(self):
        device = Mock(spec=Android)
        device.navigate.return_value = None
        states = ({"time": 0.5, "paused": False}, {"time": 0.5, "paused": True})
        device.shell.return_value = ""
        with (patch.object(android_exit, "open_media"),
              patch.object(android_exit, "native_new_tab", return_value="front"),
              patch.object(android_exit, "media_state", side_effect=states),
              patch("android_exit.time.sleep"), self.assertRaises(Unavailable)):
            android_exit.start_exit_background_audio(device, 443, "audio", "http://127.0.0.1:8000/")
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

    def test_restart_job_is_a_failure_even_without_a_visible_window(self):
        device = Mock(spec=Android)
        device.process_id.return_value = "185569"
        device.shell.side_effect = (
            f"am_proc_start: [0,185569,10087,{APP},service,{{{APP}/a.BackgroundTaskJobService}}]",
            "cr_BkgrdTaskJS: Starting background task (jobId=58)")
        with (patch.object(android_exit, "exit_window_tasks", return_value={}),
              self.assertRaises(ExpectationFailed) as failure):
            android_exit.verify_exit_windows_closed(device, 64, 67)
        self.assertEqual(failure.exception.number, 2)
        details = device.observe.call_args.args[1]["process"]
        self.assertTrue(details["background_job_service"])
        self.assertEqual(details["job_ids"], ["58"])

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
        device.shell.return_value = ""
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
        device.shell.return_value = ""
        device.observe.side_effect = OSError("Итоговый файл недоступен")
        with (patch.object(android_exit, "exit_window_tasks", return_value={}),
              self.assertRaisesRegex(ExpectationFailed, "процесс запустился сам")):
            android_exit.verify_exit_windows_closed(device, 4, 7)


if __name__ == "__main__":
    unittest.main()
