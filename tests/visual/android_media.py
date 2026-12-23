"""Measure audio playback through Argon's actual HTML media element."""

import re
import time

from android_adapter import APP, Unavailable, expect
from android_fixture import open_fixture


# Commons keeps the lazy poster in the DOM while a second video plays.
# Keep the same selection rule during Android pause, resume and expiry.
MEDIA_ELEMENT = """(() => {
    if (location.hostname !== 'commons.wikimedia.org') return document.querySelector('audio,video');
    const videos = [...document.querySelectorAll('video')];
    const loaded = videos.filter(v => v.currentSrc && !v.error);
    const active = loaded.filter(v => !v.paused);
    if (active.length === 1) return active[0];
    if (loaded.length > 1) return null;
    return loaded[0] ?? videos[0] ?? null;
})()"""


def media_state(device):
    return device.evaluate("""(() => {
        const media = """ + MEDIA_ELEMENT + """;
        return media ? {time:media.currentTime, duration:media.duration, paused:media.paused, muted:media.muted} : null;
    })()""")


def open_media(device, port, host):
    url = f"https://{host}:{port}/media"
    open_fixture(device, url, "Argon media fixture")
    play(device)


def play(device):
    device.evaluate("(() => { document.querySelector('audio').play().catch(() => {}); return true; })()")
    wait_state(device, playing=True)
    state = media_state(device)
    if state["muted"] or not state["duration"] or state["duration"] < 300:
        raise Unavailable("Контрольный медиаплеер не подтвердил готовность аудио длительностью от 5 минут.",
                          reason="DEPENDENCY")


def wait_state(device, *, playing, timeout=12):
    condition = "!media.paused && media.currentTime > 0.1" if playing else "media.paused"
    device.wait_web(f"(() => {{ const media = {MEDIA_ELEMENT}; return media && {condition}; }})()",
                    timeout=timeout)
    return media_state(device)


def moves(before, after, *, minimum=0.8):
    return after["time"] - before["time"] >= minimum


def sample_background(device, *, seconds=10, label):
    before = media_state(device)
    device.key("KEYCODE_HOME")
    try:
        time.sleep(seconds)
        after = media_state(device)
    finally:
        device.launch()
        device.browser_toolbar()
    result = {"before": before, "after": after}
    device.observe(label, result)
    return result


def browser_media_session_states(dump):
    states = []
    browser_session = False
    for line in dump.splitlines():
        key, _, value = line.strip().partition("=")
        if key == "ownerPid":
            browser_session = False
        elif key == "package":
            browser_session = value == APP
        elif key == "state" and browser_session:
            state = re.match(r"PlaybackState\s*\{state=(?:[A-Z_]+\()?([0-9]+)\)?[,}]", value)
            if state:
                states.append(int(state[1]))
    return states


def check_deadline(device, *, minutes, expectation=1, reload=True):
    """Keep the tab in the background through a pause, reload and measured expiry."""
    budget = 60 * minutes
    before = media_state(device)
    started = time.monotonic()
    device.key("KEYCODE_HOME")
    timeline = []

    def sample(label):
        state = media_state(device)
        timeline.append({"phase": label, "elapsed": time.monotonic() - started, **state})
        device.observe("media-limit-timeline", timeline)
        return state

    try:
        time.sleep(8)
        running = sample("playing-in-background")
        expect(not running["paused"] and moves(before, running), "Разрешённое аудио не продолжилось в фоне.", expectation)
        device.shell("cmd", "media_session", "dispatch", "pause")
        wait_state(device, playing=False)
        sample("paused-by-android")
        time.sleep(12)
        device.shell("cmd", "media_session", "dispatch", "play")
        wait_state(device, playing=True)
        sample("resumed-by-android")

        if reload:
            old_document = device.evaluate("performance.timeOrigin")
            device.cdp("Page.reload")
            device.wait_web(f"performance.timeOrigin > {old_document} && document.readyState === 'complete' && "
                            "document.title === 'Argon media fixture'")
            play(device)
            sample("reloaded-in-background")

        # Start observing before the nominal deadline and retain every sample so a
        # saved short limit or a timer reset cannot look like the expected stop.
        time.sleep(max(0, budget - 15 - (time.monotonic() - started)))
        while time.monotonic() - started < budget + 12:
            state = sample("deadline-poll")
            if state["paused"]:
                break
            time.sleep(2)
        else:
            expect(False, "Аудио не остановилось после истечения трёхминутного лимита.", expectation)
        expect(timeline[-1]["elapsed"] >= budget - 8,
               "Аудио остановилось до истечения сохранённого лимита.", expectation)
        device.shell("cmd", "media_session", "dispatch", "play")
        for _ in range(3):
            time.sleep(2)
            after = sample("play-after-deadline")
            expect(not moves(state, after),
                   "Повторная команда Play возобновила истёкший фоновый сеанс.", expectation)
        sessions = browser_media_session_states(device.shell("dumpsys", "media_session"))
        device.observe("media-sessions-after-deadline", sessions)
        # HTMLMediaElement.paused can briefly clear even when Android keeps the session suspended.
        # Android PlaybackState defines 1 as STOPPED, 2 as PAUSED and 3 as PLAYING.
        expect(3 not in sessions, "После лимита системная медиасессия продолжает играть в фоне.", expectation)
        if not after["paused"] and (not sessions or any(state not in {1, 2} for state in sessions)):
            raise Unavailable("Позиция после Play не изменилась, но Android не подтвердил остановку медиасессии.")
    finally:
        device.launch()
        device.browser_toolbar()
