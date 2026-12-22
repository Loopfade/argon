"""Preserve local refusal evidence and require the selected public video."""

from pathlib import Path
import sys
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from android_adapter import ExpectationFailed, Unavailable
    import android_certificates as ca
    import android_platform as media
finally:
    sys.path.pop(0)


class ExternalControlsTests(unittest.TestCase):
    def test_local_refusal_is_bound_to_the_fresh_path_and_server_log(self):
        device = Mock()
        url = "https://127.0.0.1:8123/zones-on"
        result = {"lastRequestUrl": url, "errorText": "net::ERR_CERT_AUTHORITY_INVALID"}
        device.wait_web.return_value = "ERR_CERT_AUTHORITY_INVALID"
        with tempfile.TemporaryDirectory() as folder, patch.object(ca, "fresh_certificate_navigation",
                                                                  return_value=result):
            traffic = Path(folder) / "traffic.jsonl"
            ca.check_local_refusal(device, url, "zones-on", traffic)
            device.capture.assert_called_once_with("zones-on-warning")
            with self.assertRaises(Unavailable):
                ca.check_local_refusal(device, url + "-other", "other", traffic)
            traffic.write_text('{"host":"127.0.0.1:8123","path":"/zones-on","method":"GET"}\n')
            with self.assertRaises(ExpectationFailed):
                ca.check_local_refusal(device, url, "zones-on", traffic)

    def test_mobile_redirect_stays_on_selected_video(self):
        device = Mock()
        device.navigate.return_value = None
        url = "https://m.youtube.com/watch?v=selected"
        device.wait_web.return_value = {"secure": True, "url": "https://www.youtube.com/watch?t=4&v=selected"}
        media.open_youtube_watch(device, url, "selected")
        expression = device.wait_web.call_args.args[0]
        self.assertIn("location.pathname === '/watch'", expression)
        self.assertIn("searchParams.get('v')", expression)
        for bad in ("http://m.youtube.com/watch?v=selected", "https://m.youtube.com/watch?v=other",
                    "https://youtube.com.example.org/watch?v=selected", url + "&v=other"):
            device.wait_web.return_value["url"] = bad
            with self.assertRaises(Unavailable) as error:
                media.open_youtube_watch(device, url, "selected")
            self.assertEqual(error.exception.reason, "DEPENDENCY")
            self.assertEqual(error.exception.passed_expectations, (1,))

    def test_ad_silent_player_and_login_gate_do_not_count_as_playback(self):
        device = Mock()
        video = dict(time=2, duration=500, paused=False, muted=False, volume=1, error=None)
        for ad, volume, gate in ((True, 1, False), (False, 0, False), (False, 1, True)):
            device.evaluate.return_value = dict(signInRequired=gate, adPlaying=ad, video=dict(video, volume=volume))
            with patch.object(media.time, "monotonic", side_effect=[0, 31]), self.assertRaises(Unavailable) as error:
                media.start_media(device)
            self.assertEqual(error.exception.reason, "DEPENDENCY")
            self.assertEqual(error.exception.passed_expectations, (1,))



class WikimediaPlaybackTests(unittest.TestCase):
    def page(self, video=None, **changes):
        return {**dict(url=media.PUBLIC_MEDIA_URL, secure=True, visible=True,
                       play=None, video=video), **changes}

    def video(self, **changes):
        return {**dict(time=3, duration=889, paused=False, muted=False, volume=1,
                       readyState=4, networkState=2, error=None, sourceSelected=True), **changes}

    def test_lazy_placeholder_with_paused_false_uses_real_play_control(self):
        device = Mock()
        point = dict(x=90, y=200)
        placeholder = self.video(time=0, duration=None, readyState=0, sourceSelected=False)
        playing = self.video()
        with patch.object(media, "public_video_state", side_effect=[
                self.page(placeholder, play=point), self.page(playing)]), \
                patch.object(media.time, "sleep"):
            self.assertEqual(media.start_public_video(device), playing)
        device.cdp.assert_called_once_with("clickAt", point)
        device.evaluate.assert_not_called()

    def test_two_stage_wikimedia_overlay_clicks_each_distinct_control_once(self):
        device = Mock()
        poster = dict(x=90, y=200, kind=".mw-tmh-play-button")
        big_play = dict(x=100, y=210, kind=".vjs-big-play-button")
        placeholder = self.video(time=0, duration=None, readyState=0, sourceSelected=False)
        loaded_paused = self.video(time=0, paused=True, readyState=2)
        playing = self.video()
        with patch.object(media, "public_video_state", side_effect=[
                self.page(placeholder, play=poster),
                self.page(loaded_paused, play=big_play),
                self.page(loaded_paused, play=big_play),
                self.page(playing)]) as state, patch.object(media.time, "sleep"):
            self.assertEqual(media.start_public_video(device), playing)
        self.assertEqual(device.cdp.call_args_list, [
            (("clickAt", {"x": 90, "y": 200}),),
            (("clickAt", {"x": 100, "y": 210}),),
        ])
        self.assertEqual(state.call_args_list[1].args[1], (poster["kind"],))
        self.assertEqual(state.call_args_list[2].args[1], (poster["kind"], big_play["kind"]))
        device.evaluate.assert_called_once()

    def test_repeated_control_times_out_without_more_clicks(self):
        device = Mock()
        poster = dict(x=90, y=200, kind=".mw-tmh-play-button")
        page = self.page(self.video(time=0, duration=None, readyState=0,
                                    sourceSelected=False), play=poster)
        with patch.object(media, "public_video_state", return_value=page), \
                patch.object(media.time, "monotonic", side_effect=[0, 1, 2, 55]), \
                patch.object(media.time, "sleep"), self.assertRaises(Unavailable) as error:
            media.start_public_video(device)
        self.assertEqual(error.exception.reason, "DEPENDENCY")
        device.cdp.assert_called_once_with("clickAt", {"x": 90, "y": 200})
        device.evaluate.assert_not_called()

    def test_at_most_three_distinct_gestures_per_start(self):
        device = Mock()
        placeholder = self.video(time=0, duration=None, readyState=0, sourceSelected=False)
        kinds = ("video-poster", ".mw-tmh-play-button", ".vjs-big-play-button",
                 ".vjs-play-control.vjs-paused")
        pages = [self.page(placeholder, play=dict(x=i, y=200, kind=kind))
                 for i, kind in enumerate(kinds)]
        with patch.object(media, "public_video_state", side_effect=pages + [pages[-1]]), \
                patch.object(media.time, "monotonic", side_effect=[0, 1, 2, 3, 4, 55]), \
                patch.object(media.time, "sleep"), self.assertRaises(Unavailable):
            media.start_public_video(device)
        self.assertEqual([call.args[1] for call in device.cdp.call_args_list],
                         [{"x": i, "y": 200} for i in range(3)])
        device.evaluate.assert_not_called()

    def test_buffering_loaded_playing_video_is_not_clicked(self):
        device = Mock()
        page = self.page(self.video(time=0, readyState=1),
                         play=dict(x=100, y=210, kind=".vjs-big-play-button"))
        with patch.object(media, "public_video_state", side_effect=[page, self.page(self.video())]), \
                patch.object(media.time, "sleep"):
            self.assertEqual(media.start_public_video(device), self.video())
        device.cdp.assert_not_called()
        device.evaluate.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_visible_previous_overlay_does_not_hide_next_stage(self):
        device = Mock()
        media.public_video_state(device)
        first = device.evaluate.call_args.args[0]
        media.public_video_state(device, (".mw-tmh-play-button",))
        second = device.evaluate.call_args.args[0]
        media.public_video_state(device, (".mw-tmh-play-button", ".vjs-big-play-button"))
        third = device.evaluate.call_args.args[0]
        script = """
import assert from "node:assert/strict";
function control(x) {
    return {getBoundingClientRect: () => ({x, y: 0, width: 10, height: 10}),
            contains: hit => hit?.x === x};
}
const poster = control(0), posterAlias = control(20), next = control(40);
const groups = {
  video: [],
  '.mw-tmh-play-button, .mw-tmh-play': [poster, posterAlias],
  '.vjs-big-play-button': [next],
  '.vjs-play-control.vjs-paused': [],
};
globalThis.document = {
    querySelector: () => null,
    querySelectorAll: selector => groups[selector],
    elementFromPoint: x => ({x: x - 5}),
    visibilityState: 'visible',
};
globalThis.getComputedStyle = () => ({visibility: 'visible'});
globalThis.location = {hostname: 'commons.wikimedia.org', href: 'https://commons.wikimedia.org/wiki/File:Sintel_movie_4K.webm'};
globalThis.isSecureContext = true;
assert.deepEqual(eval(process.argv[1]).play, {x: 5, y: 5, kind: '.mw-tmh-play-button'});
assert.deepEqual(eval(process.argv[2]).play, {x: 45, y: 5, kind: '.vjs-big-play-button'});
assert.equal(eval(process.argv[3]).play, null);
const player = {currentSrc:'movie.webm', currentTime:17, paused:false, readyState:4};
groups.video = [{currentSrc:'', readyState:0, paused:true}, player];
assert.equal(eval(process.argv[3]).video.time, 17);
player.paused = true;
assert.equal(eval(process.argv[3]).video.time, 17);
groups.video.push({...player});
assert.equal(eval(process.argv[3]).video, null);
"""
        subprocess.run(["node", "--input-type=module", "-e", script, first, second, third], check=True)

    def test_paused_loaded_native_video_is_explicitly_started(self):
        device = Mock()
        playing = self.video()
        with patch.object(media, "public_video_state", side_effect=[
                self.page(self.video(paused=True)), self.page(playing)]), \
                patch.object(media.time, "sleep"):
            self.assertEqual(media.start_public_video(device), playing)
        device.evaluate.assert_called_once()
        self.assertIn("video.play()", device.evaluate.call_args.args[0])
        device.cdp.assert_not_called()

    def test_only_selected_https_video_with_playback_counts(self):
        for page in [self.page(self.video(), secure=False),
                     self.page(self.video(), visible=False),
                     self.page(self.video(), url=media.PUBLIC_MEDIA_URL.replace(
                         "commons.wikimedia.org", "commons.wikimedia.org.example.com")),
                     self.page(self.video(), url="https://commons.wikimedia.org/wiki/File:Other.webm"),
                     self.page(self.video(time=0)),
                     self.page(self.video(duration=479)),
                     self.page(self.video(volume=0)),
                     self.page(self.video(muted=True)),
                     self.page(self.video(sourceSelected=False)),
                     self.page(self.video(error=2)),
                     self.page(self.video(readyState=1))]:
            with self.subTest(page=page):
                device = Mock()
                with patch.object(media, "public_video_state", return_value=page), \
                        patch.object(media.time, "monotonic", side_effect=[0, 60]), \
                        self.assertRaises(Unavailable) as error:
                    media.start_public_video(device)
                self.assertEqual(error.exception.reason, "DEPENDENCY")
                self.assertEqual(error.exception.passed_expectations, (1,))
                device.cdp.assert_not_called()

    def test_play_control_on_other_page_is_never_clicked(self):
        device = Mock()
        page = self.page(self.video(time=0), url="https://commons.wikimedia.org/wiki/File:Other.webm",
                         play={"x": 90, "y": 200})
        with patch.object(media, "public_video_state", return_value=page), \
                patch.object(media.time, "monotonic", side_effect=[0, 1, 60]), \
                patch.object(media.time, "sleep"), self.assertRaises(Unavailable):
            media.start_public_video(device)
        device.cdp.assert_not_called()
        device.evaluate.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_cdp_click_sends_complete_ordered_gesture_and_rejects_bad_points(self):
        module = (Path(__file__).resolve().parent / "visual" / "android_cdp_input.mjs").as_uri()
        script = """
import assert from "node:assert/strict";
const {clickAt} = await import(process.argv[1]);
const calls = [];
const command = async (method, params) => { calls.push([method, params]); return {}; };
await clickAt(command, {x: 90, y: 200});
assert.deepEqual(calls, [
  ["Input.dispatchMouseEvent", {x: 90, y: 200, button: "left", clickCount: 1, type: "mousePressed", buttons: 1}],
  ["Input.dispatchMouseEvent", {x: 90, y: 200, button: "left", clickCount: 1, type: "mouseReleased", buttons: 0}],
]);
for (const point of [{x: -1, y: 200}, {x: 1, y: NaN}, {x: "1", y: 10}, {}]) {
  await assert.rejects(() => clickAt(command, point), /Invalid input point/);
}
assert.equal(calls.length, 2);
"""
        subprocess.run(["node", "--input-type=module", "-e", script, module], check=True)
