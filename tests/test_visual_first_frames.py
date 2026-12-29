"""Review pointers must not manufacture evidence across recording gaps."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from startup_frames import (assess, decode, decode_anchors, EmptyFrameWindow,
                                inspect_transition, verify_startup, SIZE, WIDTH)
    from android_adapter import Android, APP, ExpectationFailed, Unavailable
    import android_expanded as expanded
    import android_cases
    from startup_frames import restored_content
    from android_evidence import AndroidEvidence, recorded_transitions
finally:
    sys.path.pop(0)


class FirstFramesTests(unittest.TestCase):
    def test_restored_amoled_ignores_toolbar_and_rejects_empty_reference(self):
        blank = bytearray(SIZE)
        blank[-5 * WIDTH:] = bytes([220]) * (5 * WIDTH)
        home = blank.copy()
        home[23 * WIDTH:24 * WIDTH] = bytes([120]) * WIDTH
        self.assertEqual(restored_content(blank, home), "blank")
        self.assertEqual(restored_content(home, home), "matched")
        self.assertEqual(restored_content(blank, blank), "ambiguous-reference")

    def test_bottom_toolbar_is_not_home_content(self):
        home = bytearray(SIZE)
        home[23*WIDTH:25*WIDTH] = bytes([120]) * (2*WIDTH)
        actual = home.copy()
        actual[80*WIDTH:] = bytes([248]) * (16*WIDTH)
        self.assertEqual(restored_content(actual, home), "matched")
        actual[23*WIDTH:25*WIDTH] = bytes(2*WIDTH)
        self.assertEqual(restored_content(actual, home), "blank")

    @patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="worker")
    def test_recording_clock_restores_worker_after_error(self):
        for original in ("null", "0"):
            device = Mock()
            device.shell.side_effect = [original, "", "1", "", original]
            with self.assertRaisesRegex(ValueError, "primary"):
                with android_cases.recording_clock(device, "HOME-013"):
                    raise ValueError("primary")
            restore = ("delete", "secure", "clock_seconds") if original == "null" else (
                "put", "secure", "clock_seconds", "0")
            device.shell.assert_any_call("settings", *restore)
            device.run.mark_isolation_error.assert_not_called()
        device = Mock()
        device.shell.side_effect = ["0", "", "1", "", "1"]
        with self.assertRaises(Unavailable):
            with android_cases.recording_clock(device, "HOME-013"):
                pass
        device.run.mark_isolation_error.assert_called_once()

    @patch.dict(os.environ, ARGON_VISUAL_REDRIOD_CONTAINER="")
    def test_recording_clock_does_not_change_personal_device(self):
        device = Mock()
        with android_cases.recording_clock(device, "HOME-013"):
            pass
        device.shell.assert_not_called()

    def test_wait_for_new_segment_only_near_rollover(self):
        self.capture.thread = Mock()
        self.capture.segment_started = 1
        with patch("android_evidence.time.monotonic", side_effect=[119, 119, 123]), (
                patch.object(self.capture.stop, "wait", side_effect=lambda _: setattr(
                    self.capture, "segment_started", 121))) as wait:
            self.capture.wait_for_transition()
        wait.assert_called_once()
        with patch("android_evidence.time.monotonic", return_value=125):
            self.capture.wait_for_transition()

    def test_restored_home_requires_video_content_after_launch(self):
        item = {"label": "restored-amoled", "request_in_recording_window": True,
                "segments": [{"contains_request": True, "file": "screen.mp4", "request_seconds": 4}]}
        home = bytes(WIDTH * 25) + bytes([90]) * WIDTH + bytes(SIZE - WIDTH * 26)
        for frames, expected in (([bytes(SIZE)], "missing-restored-content"), ([home], "missing-restored-content"),
                                 ([home, home, bytes(SIZE), home], "missing-restored-content"),
                                 ([home] * 3, "matched")):
            with patch("startup_frames.decode", side_effect=[[home], frames]) as decoder:
                self.assertEqual(inspect_transition(self.root, "HOME-013", "restored-amoled", item), expected)
                decoder.assert_called_with(self.root / "screen.mp4", 4, 10)
        item["request_in_recording_window"] = False
        self.assertEqual(inspect_transition(self.root, "HOME-013", "restored-amoled", item), "recording-gap")

    def test_home_requires_ordered_frame_release(self):
        wait = ("wait", "first-frame")
        release = ("release", "frame-ready")
        expanded.verify_home_events([wait, wait, release, release])
        for events in ([release, wait], [wait, ("release", "timeout-compositor-frame")],
                       [wait, ("reload", "other"), release], [wait, wait, release], []):
            with self.assertRaises(Unavailable):
                expanded.verify_home_events(events)

    def test_stalled_home_and_reload_loop_cannot_pass(self):
        home = bytes(WIDTH * 25) + bytes([90]) * WIDTH + bytes(SIZE - WIDTH * 26)
        for frame, reloads in ((bytes(SIZE), 0), (home, 2), (home, 1)):
            a = Mock(folder=self.root)
            a.process_id.side_effect = ["", "123", "123"]
            a.shell.side_effect = ["mResumedActivity: " + APP + "/Main",
                "event=wait reason=first-frame\n" + "event=reload reason=missing-swap\n" * reloads
                + "event=release reason=frame-ready"]
            a.find.return_value = {"focused": "true"}
            with (patch.object(expanded, "exit_settings"), patch.object(expanded, "theme"),
                  patch.object(expanded, "explicit_exit"), patch.object(expanded, "wait_foreground_document"),
                  patch.object(expanded, "return_home_to_top"), patch.object(expanded, "settled_amoled_reference", return_value=home),
                  patch.object(expanded.time, "sleep"),
                  patch.object(expanded.time, "monotonic", side_effect=[0, 0, 7, 7, 9]),
                  patch("startup_frames.decode", side_effect=[[frame], [frame]])):
                if reloads == 1:
                    with self.assertRaises(Unavailable) as error:
                        expanded.CASES["HOME-013"](a)
                    self.assertEqual(error.exception.reason, "MANUAL_REVIEW")
                    a.cdp.assert_called_once()
                else:
                    with self.assertRaises(ExpectationFailed) as error:
                        expanded.CASES["HOME-013"](a)
                    self.assertEqual(error.exception.number, 1)

    def test_restored_home_without_video_is_not_exempt_from_targeted_gate(self):
        for matched in (False, True):
            run = Mock(active_case="HOME-013", isolation_error=None)
            device = Mock(folder=self.root, steps=[1, 2, 3])
            pending = Mock(side_effect=Unavailable("video", reason="MANUAL_REVIEW",
                                                   passed_expectations=(2,)))
            with (patch.object(android_cases, "Android", return_value=device),
                  patch.dict(android_cases.CASES, {"HOME-013": pending}),
                  patch.object(android_cases, "verify_startup", return_value=matched)):
                android_cases.run_adapter(run, "HOME-013")
            self.assertEqual(run.record.call_args.args[1], "PASS" if matched else "NOT_RUN")
            self.assertEqual(run.record.call_args.kwargs["not_run_reason"],
                             None if matched else "MISSING_RESULT")

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.capture = AndroidEvidence(self.root / "evidence")
        self.capture.note("video", "SAVED", file="one.mp4", started_at="1970-01-01T00:00:00+00:00",
                          ended_at="1970-01-01T00:00:10+00:00")
        self.capture.note("video", "SAVED", file="two.mp4", started_at="1970-01-01T00:00:11+00:00",
                          ended_at="1970-01-01T00:00:20+00:00")

    def index(self):
        self.capture.finish()
        return json.loads((self.capture.folder / "first-frames.json").read_text())

    @patch("android_evidence.shutil.which", return_value=None)
    def test_cold_observations_reference_original_recordings_without_ffmpeg(self, _):
        for case, key in (("THEME-001", "launch_requested_at_ns"), ("HOME-008", "requested_at_ns")):
            device = Android(Mock(dir=self.root, capture=self.capture), case)
            device.observe("cold-light", {key: 8_000_000_000})
            device.observe("cold-toolbar", {"color": [0, 0, 0]})
        items = self.index()
        self.assertEqual(len(items), 2)
        for item in items:
            self.assertTrue(item["request_in_recording_window"])
            self.assertEqual(item["segments"], [{"file": "one.mp4", "approx_start_seconds": 7.5, "contains_request": True, "request_seconds": 8.0},
                                                {"file": "two.mp4", "approx_start_seconds": 0, "contains_request": False, "request_seconds": 0}])

    @patch("android_evidence.shutil.which", return_value=None)
    def test_neighboring_clip_is_not_enough(self, _):
        self.capture.mark_transition("after-exit", 9_000_000_000)
        self.index()
        folder = self.capture.folder
        (folder / "two.mp4").touch()
        self.assertFalse(recorded_transitions(folder))
        (folder / "one.mp4").touch()
        self.assertTrue(recorded_transitions(folder))
        self.capture.mark_transition("after-exit", 10_300_000_000)
        self.index()
        self.assertFalse(recorded_transitions(folder))

    def test_repeated_exit_and_gap_survive_failed_preview(self):
        self.capture.mark_transition("after-exit", 10_200_000_000)
        self.capture.mark_transition("after-exit", 22_000_000_000)
        with (patch("android_evidence.shutil.which", return_value="ffmpeg"),
              patch("android_evidence.subprocess.run", side_effect=subprocess.TimeoutExpired("ffmpeg", 10))):
            gap, missing = self.index()
        self.assertFalse(gap["request_in_recording_window"])
        self.assertEqual([s["file"] for s in gap["segments"]], ["one.mp4", "two.mp4"])
        self.assertNotIn("preview", gap["segments"][0])
        self.assertFalse(missing["request_in_recording_window"])
        self.assertEqual(missing["segments"], [])

class StartupFrameTests(unittest.TestCase):
    def test_light_launch_requires_icon_and_preserves_flash(self):
        target = bytearray([240])*SIZE
        target[16*WIDTH:18*WIDTH] = bytes([60])*(2*WIDTH)
        blank = bytes([250])*SIZE
        splash = bytearray(blank)
        for y in range(45, 51):
            splash[y*WIDTH+24:y*WIDTH+30] = bytes([80])*6
        for case in ("HOME-008", "THEME-001"):
            item = {"label": "cold-light", "request_in_recording_window": True,
                    "segments": [{"contains_request": True, "file": "test.mp4", "request_seconds": 1}]}
            for prefix, expected in (([blank], "incomplete-transition"), ([splash]*2, "matched"),
                                     ([splash, blank], "unexpected-layout"),
                                     ([splash, target, target, target, bytes(SIZE)], "opposite-background"),
                                     ([splash, bytes(SIZE)], "opposite-background"),
                                     ([splash, target, splash], "splash-returned")):
                with self.subTest(case=case, expected=expected), patch(
                        "startup_frames.decode", side_effect=[[target], prefix + [target]*3]):
                    self.assertEqual(inspect_transition(Path("."), case, "cold-light", item), expected)

    def test_strict_transition(self):
        target = bytearray([20]) * SIZE
        target[16*WIDTH:18*WIDTH] = bytes([180]) * (2*WIDTH)
        splash = bytearray(SIZE)
        splash[44*WIDTH:46*WIDTH] = bytes([230]) * (2*WIDTH)
        flash = bytes([255]) * SIZE
        dim = bytearray(SIZE)
        dim[25*WIDTH] = 45
        self.assertEqual(assess([splash, dim, flash] + [target]*3, target), "opposite-background")
        self.assertEqual(assess([splash, dim] + [target]*3, target), "unexpected-layout")
        self.assertEqual(assess([splash, target, target, target], target), "matched")
        self.assertNotEqual(assess([target]*5, target), "matched")
        self.assertNotEqual(assess([splash, flash, target, target, target], target), "matched")
        self.assertNotEqual(assess([flash, target, target, target], target, True), "matched")

    def test_exit_restored_home_waits_for_the_actual_scrollbar(self):
        splash = bytearray(SIZE)
        splash[44*WIDTH:46*WIDTH] = bytes([230]) * (2*WIDTH)
        home = bytearray([20]) * SIZE
        home[23*WIDTH:23*WIDTH+40] = bytes([180])*40
        home[80*WIDTH:83*WIDTH] = bytes(3*WIDTH)  # bottom toolbar spans both edge columns
        final = home.copy()
        for row in range(13, 65):
            final[(row + 1)*WIDTH - 1] = 52
        def review(sequence, restored=True):
            frames = [splash, *sequence]
            return assess(frames, final, exit_pts=[i * .06 for i in range(len(frames))],
                          restored_exit=restored)
        reveal = [bytes(x // 3 for x in home), *([home]*6)]
        self.assertEqual(review(reveal + [final]*3), "matched")
        self.assertNotEqual(review(reveal + [final]*3, False), "matched")
        self.assertNotEqual(review(reveal + [final]*2), "matched")
        self.assertNotEqual(review(reveal + [final, home] + [final]*3), "matched")
        self.assertEqual(review(reveal + [bytes([255])*SIZE] + [final]*3), "opposite-background")
        self.assertEqual(review(reveal + [splash] + [final]*3), "splash-returned")
        wrong = home.copy()
        wrong[23*WIDTH:23*WIDTH+40] = bytes([20])*40
        self.assertNotEqual(review(reveal + [wrong] + [final]*3), "matched")
        final[24*WIDTH - 1] = 20  # broken stripe is not a scrollbar
        self.assertNotEqual(review(reveal + [final]*3), "matched")

    def test_exit_fade_needs_ordered_matching_content_and_bounded_time(self):
        target = bytearray([20]) * SIZE
        target[16*WIDTH:18*WIDTH] = bytes([180]) * (2*WIDTH)
        splash = bytearray(SIZE)
        splash[44*WIDTH:46*WIDTH] = bytes([230]) * (2*WIDTH)
        dim = bytes(x // 3 for x in target)
        onset = bytearray(SIZE)
        onset[16*WIDTH] = 41
        wrong = dim[5*WIDTH:] + dim[:5*WIDTH]
        def review(sequence, interval=.067):
            frames = [splash, *sequence, target, target, target]
            return assess(frames, target, exit_pts=[i * interval for i in range(len(frames))])
        self.assertEqual(review([onset, dim]), "matched")
        self.assertEqual(review([onset, dim], .2), "unexpected-layout")
        self.assertEqual(review([onset, dim, bytes([240])*SIZE]), "opposite-background")
        for sequence in ([onset, wrong], [onset, dim, dim], [onset, dim, onset],
                         [onset, dim, splash], [onset, dim, bytes(SIZE)], [onset]):
            self.assertNotEqual(review(sequence), "matched")
        self.assertNotEqual(assess([splash, onset, dim] + [target]*3, target), "matched")

    def test_analysis_explains_incomplete_evidence(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        index = folder / "first-frames.json"
        for data, reason in ((None, "index-error"), ([], "unexpected-transition-count"),
                             ([{"label": "after-exit", "request_in_recording_window": False,
                                "segments": []}], "recording-gap"), ([{}], "transition-error")):
            if data is not None:
                index.write_text(json.dumps(data))
            self.assertFalse(verify_startup(folder, "EXIT-004"))
            self.assertEqual(json.loads((folder / "startup-analysis.json").read_text())[0]["result"], reason)

    def test_pre_request_frames_can_only_supply_the_anchor(self):
        name = "cold-new-tab-plus"
        item = {"label": name, "request_in_recording_window": True, "segments": [
            {"file": "clip.mp4", "contains_request": True, "request_seconds": 2,
             "approx_start_seconds": 1.5}]}
        target = bytearray([20]) * SIZE
        target[16*WIDTH:18*WIDTH] = bytes([180]) * (2*WIDTH)
        previous = bytearray([150]) * SIZE
        previous[16*WIDTH:18*WIDTH] = bytes([50]) * (2*WIDTH)
        for count, expected in ((3, "matched"), (2, "missing-anchor")):
            with patch("startup_frames.decode", side_effect=[[target], [target]*count,
                                                             [previous]*2]) as decode:
                self.assertEqual(inspect_transition(Path("."), "HOME-008", name, item), expected)
                decode.assert_called_with(Path("clip.mp4"), 1.5, .5)

    def test_exit_reference_is_settled_toolbar_not_initial_surface(self):
        item = {"label": "after-exit", "request_in_recording_window": True, "segments": [
            {"file": "clip.mp4", "contains_request": True, "request_seconds": 2}]}
        with (patch("startup_frames.decode", return_value=[bytes(SIZE)]) as decode,
              patch("startup_frames.decode_anchors", return_value=[]) as samples):
            inspect_transition(Path("."), "EXIT-005", "active-restored-home-0", item)
        self.assertEqual(decode.call_args_list[0].args, (Path("exit-active-0-restored-toolbar.png"),))
        samples.assert_called_once_with(Path("clip.mp4"), 2, timed=True)

    def test_missing_vfr_anchor_uses_actual_preserved_frames_only(self):
        name = "cold-new-tab-plus"
        item = {"label": name, "request_in_recording_window": True, "segments": [
            {"file": "clip.mp4", "contains_request": True, "request_seconds": 2,
             "approx_start_seconds": 1.5}]}
        target = bytearray([20]) * SIZE
        target[16*WIDTH:18*WIDTH] = bytes([180]) * (2*WIDTH)
        previous = bytearray([150]) * SIZE
        previous[16*WIDTH:18*WIDTH] = bytes([50]) * (2*WIDTH)
        flash = bytes([255]) * SIZE
        for post, expected in (([target]*3, "matched"), ([target]*2, "missing-anchor"),
                               ([flash]+[target]*3, "opposite-background")):
            with patch("startup_frames.decode", side_effect=[[target], post,
                                                             EmptyFrameWindow("No frame in short seek")]), \
                 patch("startup_frames.decode_anchors", return_value=([previous]*2, post)):
                self.assertEqual(inspect_transition(Path("."), "HOME-008", name, item), expected)

    def test_corrupt_pre_request_decode_is_transition_error_not_missing_anchor(self):
        name = "cold-new-tab-plus"
        item = {"label": name, "request_in_recording_window": True, "segments": [
            {"file": "clip.mp4", "contains_request": True, "request_seconds": 2,
             "approx_start_seconds": 1.5}]}
        folder = Path(self.enterContext(TemporaryDirectory()))
        (folder / "first-frames.json").write_text(json.dumps([item]))
        for error in (ValueError("Incomplete recording"), subprocess.CalledProcessError(1, "ffmpeg"),
                      subprocess.TimeoutExpired("ffmpeg", 25)):
            with self.subTest(error=type(error).__name__), \
                 patch.dict("startup_frames.REFERENCES", {"HOME-008": (name,)}), \
                 patch("startup_frames.decode", side_effect=[[bytes(SIZE)], [bytes(SIZE)]*3, error]), \
                 patch("startup_frames.decode_anchors") as fallback:
                issues = []
                self.assertFalse(verify_startup(folder, "HOME-008", issues=issues))
                self.assertEqual(issues, [name + ": transition-error"])
                fallback.assert_not_called()
            self.assertEqual(json.loads((folder / "startup-analysis.json").read_text())[0], {
                "reference": name, "result": "transition-error", "error": type(error).__name__})

    def test_empty_decode_distinguished_from_partial_frame(self):
        for data, error in ((b"", EmptyFrameWindow), (b"x", ValueError)):
            with patch("startup_frames.subprocess.run", return_value=Mock(stdout=data)), \
                 self.assertRaises(error) as caught:
                decode(Path("clip.mp4"), 1.5, .5)
            self.assertIs(type(caught.exception), error)

    def test_vfr_timestamps_separate_two_anchors_from_post_request_frames(self):
        frames = [bytes([v])*SIZE for v in (1, 2, 3, 4)]
        pts = [100000, 200000, 1500000, 1600000]
        config = "[Parsed_showinfo] config in time_base: 1/1000000, frame_rate: 15/1"
        lines = [config] + [
            f"[Parsed_showinfo] n:{i} pts: {t} pts_time:{t / 1000000}"
            for i, t in enumerate(pts)]
        # A filter may log frames after the output limit; they have no
        # corresponding rawvideo bytes and must not enter the output.
        lines.extend(("[Parsed_showinfo] n:4 pts: 10000000 pts_time:10",
                      "[Parsed_showinfo] n:5 pts: 10100000 pts_time:10.1"))
        result = Mock(stdout=b"".join(frames), stderr="\n".join(lines).encode())
        with patch("startup_frames.subprocess.run", return_value=result):
            self.assertEqual(decode_anchors(Path("clip.mp4"), 2), (frames[:2], frames[2:]))
        result.stderr = "\n".join(lines[:2] + lines[3:]).encode()
        with patch("startup_frames.subprocess.run", return_value=result):
            with self.assertRaises(ValueError):
                decode_anchors(Path("clip.mp4"), 2)

    def test_exact_vfr_pts_with_negative_anchor_and_rounded_output_limit(self):
        frames = [bytes([v])*SIZE for v in (1, 2, 3, 4)]
        config = "[Parsed_showinfo] config in time_base: 1/1000000, frame_rate: 15/1"
        # First two samples strictly precede the request even if pts_time
        # rounds a negative sample to zero or rounds the second to cutoff.
        # The last emitted frame rounds up to -t, while the next filtered
        # but not emitted frame is just past the limit.
        rows = [(-1, "-0.000001"), (1499999, "1.5"), (1500000, "1.5"),
                (9499999, "9.5"), (9500001, "9.5")]
        def report(rows):
            return "\n".join([config] + [
                f"[Parsed_showinfo] n:{i} pts: {t} pts_time:{rounded}"
                for i, (t, rounded) in enumerate(rows)]).encode()
        result = Mock(stdout=b"".join(frames), stderr=report(rows))
        with patch("startup_frames.subprocess.run", return_value=result) as run:
            self.assertEqual(decode_anchors(Path("clip.mp4"), 2.3), (frames[:2], frames[2:]))
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("-ss") + 1], "0.8")
            self.assertEqual(command[command.index("-t") + 1], "9.5")
        for bad in [
                # A non-emitted frame significantly before -t is corruption.
                rows[:-1] + [(9499000, "9.499")],
                # A recorded frame significantly after -t is corruption.
                rows[:3] + [(9502000, "9.502"), (9503000, "9.503")],
                rows[:1] + [rows[0]] + rows[2:]]:
            result.stderr = report(bad)
            with patch("startup_frames.subprocess.run", return_value=result), self.assertRaises(ValueError):
                decode_anchors(Path("clip.mp4"), 2)

    def test_sparse_clock_ticks_before_new_tab(self):
        frames = [bytes([v])*SIZE for v in (1, 2, 3)]
        result = Mock(stdout=b"".join(frames), stderr=(
            b"config in time_base: 1/1000\n"
            b"n:0 pts:600 pts_time:0.6\nn:1 pts:1600 pts_time:1.6\n"
            b"n:2 pts:2500 pts_time:2.5\n"))
        with patch("startup_frames.subprocess.run", return_value=result) as run:
            self.assertEqual(decode_anchors(Path("clip.mp4"), 5, lookback="2.5"),
                             (frames[:2], frames[2:]))
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("-ss") + 1], "2.5")

    def test_invalid_request_timestamp_fails_before_decoding(self):
        for request in (None, float("nan"), float("inf"), -0.01):
            with self.subTest(request=request), patch("startup_frames.subprocess.run") as run:
                with self.assertRaises(ValueError):
                    decode_anchors(Path("clip.mp4"), request)
                run.assert_not_called()

    def test_request_at_recording_start_has_no_pre_request_anchor(self):
        name = "cold-new-tab-plus"
        item = {"label": name, "request_in_recording_window": True, "segments": [
            {"file": "clip.mp4", "contains_request": True, "request_seconds": 0,
             "approx_start_seconds": 0}]}
        with patch("startup_frames.decode", side_effect=[[bytes(SIZE)], [bytes(SIZE)]*5]):
            self.assertEqual(inspect_transition(Path("."), "HOME-008", name, item), "missing-anchor")


class StartupBlackoutTests(unittest.TestCase):
    def test_only_early_return_to_black_after_light_content_is_classified(self):
        target = bytearray([240]) * SIZE
        target[23*WIDTH:25*WIDTH] = bytes([50]) * (2*WIDTH)
        splash = bytearray(SIZE)
        splash[44*WIDTH:46*WIDTH] = bytes([230]) * (2*WIDTH)
        black = bytes(SIZE)
        item = {"label": "cold-light", "request_in_recording_window": True,
                "segments": [{"contains_request": True, "file": "test.mp4", "request_seconds": 1}]}
        for count in (0, 1, 2, 3):
            frames = [target, splash, black] + [target]*count + [black] + [target]*3
            with patch("startup_frames.decode", side_effect=[[target], frames]):
                result = inspect_transition(Path("."), "HOME-008", "cold-light", item)
            self.assertEqual(result, "black-after-content" if count in (1, 2) else "opposite-background")
        for case in ("HOME-008", "THEME-001"):
            for count in (0, 1, 3):
                frames = [target, splash, black] + [target]*count + [bytes([120])*SIZE, black] + [target]*3
                with self.subTest(case=case, count=count), patch("startup_frames.decode", side_effect=[[target], frames]):
                    result = inspect_transition(Path("."), case, "cold-light", item)
                self.assertEqual(result, "black-after-content" if count == 1 else "opposite-background")

    def test_limit_review_to_current_launch(self):
        folder = Path(self.enterContext(TemporaryDirectory())) / "evidence"
        folder.mkdir()
        state = folder.parent / "cold-light.json"
        item = {"label": "cold-light", "request_in_recording_window": True,
                "segments": [{"contains_request": True, "file": "test.mp4", "request_seconds": 1}]}
        for seconds in (2, 9):
            state.write_text(json.dumps({"launch_requested_at_ns": 10, "page_ready_at_ns": 10+seconds*10**9}))
            with patch("startup_frames.decode", side_effect=[[bytes(SIZE)], []]) as decode_mock:
                result = inspect_transition(folder, "THEME-001", "cold-light", item)
                if seconds == 2:
                    self.assertEqual(decode_mock.call_args.args[2], 2.5)
                else:
                    self.assertEqual(result, "launch-window-too-long")
