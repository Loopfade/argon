"""Conservative first-frame checks against each transition's own settled capture."""

import json
import re
import subprocess
from decimal import Decimal, InvalidOperation
from fractions import Fraction

REFERENCES = {
    "HOME-013": ("restored-amoled",),
    "THEME-001": ("cold-light", "cold-dark"),
    "EXIT-004": ("closed-session-start",),
    "EXIT-005": ("active-restored-home-0", "active-restored-home-3"),
    "HOME-008": tuple("cold-" + key for key in (
        "light", "dark", "amoled", "system-light", "system-dark", "restored-background",
        "new-tab-menu", "new-tab-plus", "new-tab-offline")),
}

SETTLED_REFERENCES = {
    "active-restored-home-0": "exit-active-0-restored-toolbar.png",
    "active-restored-home-3": "exit-active-3-restored-toolbar.png",
}

WIDTH, HEIGHT = 54, 96
SIZE = WIDTH * HEIGHT


class EmptyFrameWindow(ValueError):
    """Successful decode produced no frames in the requested interval."""


def decode(path, offset=None, duration=8):
    # Preserve decoded frames (including single-frame flashes); no fps filter.
    seek = [] if offset is None else ["-ss", str(offset)]
    limit = ["-frames:v", "1"] if offset is None else ["-t", str(duration)]
    data = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *seek, "-i", str(path),
                           *limit, "-vf", "scale=54:96:flags=area", "-vsync", "0",
                           "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                          timeout=25, capture_output=True, check=True).stdout
    if not data:
        raise EmptyFrameWindow("No frames in recording window")
    if len(data) % SIZE:
        raise ValueError("Incomplete recording")
    return [data[i:i + SIZE] for i in range(0, len(data), SIZE)]


def decode_anchors(path, request, *, timed=False, lookback="1.5"):
    """Recover the last two original frames preceding a VFR request.

    A static screenrecord sample may remain visible for more than 0.5 s.
    Decode it from the previous lookback window, but use only frames with PTS strictly
    before the request as anchors. Never repeat a sample or count it as a
    matching post-request frame. A missing post-request sample is not evidence.
    """
    # request_seconds is measured to millisecond precision. Keep decimal
    # arithmetic consistent with the numeric -ss/-t strings sent to ffmpeg.
    try:
        requested = Decimal(str(request))
    except InvalidOperation as error:
        raise ValueError("Invalid request timestamp") from error
    if not requested.is_finite() or requested < 0:
        raise ValueError("Invalid request timestamp")
    start = max(Decimal(0), requested - Decimal(lookback))
    duration = requested - start + 8
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "info", "-xerror", "-ss", str(start),
         "-i", str(path), "-t", str(duration),
         "-vf", "scale=54:96:flags=area,format=gray,showinfo", "-vsync", "0",
         "-f", "rawvideo", "-"], timeout=25, capture_output=True, check=True)
    data = result.stdout
    # pts_time is formatted with limited precision. Integer PTS and the
    # filter's time base preserve the exact ordering at both boundaries.
    bases = re.findall(rb"config in time_base:\s*(\d+)/(\d+)", result.stderr)
    samples = re.findall(rb"\bn:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:", result.stderr)
    count = len(data) // SIZE
    if not data or len(data) % SIZE or len(samples) < count:
        raise ValueError("Incomplete recording")
    if len(bases) != 1 or any(int(v) <= 0 for v in bases[0]):
        raise ValueError("Missing or ambiguous recording time base")
    time_base = Fraction(*map(int, bases[0]))
    # showinfo can log frames beyond -t; only output frames count.
    # Require aligned indices and a trailing-only omission past the limit:
    # never shift or duplicate timestamps.
    if any(int(index) != i for i, (index, _) in enumerate(samples)):
        raise ValueError("Unaligned timestamps")
    timestamps = [int(t) * time_base for _, t in samples]
    if any(y <= x for x, y in zip(timestamps, timestamps[1:])):
        raise ValueError("Non-monotonic recording")
    limit = Fraction(duration)
    # ffmpeg parses -t at microsecond precision. Allow at most this
    # quantization only at the output limit, not at the request cutoff.
    eps = Fraction(1, 1_000_000)
    if any(t < limit - eps for t in timestamps[count:]) or any(t > limit + eps for t in timestamps[:count]):
        raise ValueError("Unaligned recording limit")
    pts = timestamps[:count]
    frames = [data[i:i + SIZE] for i in range(0, len(data), SIZE)]
    cutoff = Fraction(requested - start)
    # A decoded sample can have a small negative PTS after an input seek;
    # if ffmpeg actually output its frame, it is still before the request.
    if timed:
        return [(t, f) for t, f in zip(pts, frames) if t >= cutoff]
    before = [f for t, f in zip(pts, frames) if t < cutoff]
    after = [f for t, f in zip(pts, frames) if t >= cutoff]
    return before[-2:], after


def home_fade(samples, target, features, base):
    """Recognize only a short, monotone reveal of the same dark Home."""
    if not 2 <= len(samples) <= 4 or base > 100:
        return False
    if not 0 < samples[-1][0] - samples[0][0] <= Fraction(1, 4):
        return False
    previous = None
    for _, pixels in samples:
        if max(x - y for x, y in zip(pixels, target)) > 22:
            return False
        if previous is not None:
            if max(x - y for x, y in zip(previous, pixels)) > 18:
                return False
            if sum(pixels[i] for i in features) <= sum(previous[i] for i in features):
                return False
        if previous is None and max(pixels) <= 45:
            # Only a nearly black onset, never a blank intermediate screen.
            if len(samples) < 3 or sum(x > 16 for x in pixels) > len(target) // 50:
                return False
        else:
            bright = [i for i, x in enumerate(pixels) if x > 35]
            if (len(bright) < 12 or sum(target[i] > base + 12 for i in bright) < .85 * len(bright)
                    or sum(pixels[i] > 12 for i in features) < .6 * len(features)):
                return False
        previous = pixels
    return True


def scrollbar_pixels(target, base):
    """Recognize a single narrow scrollbar against a flat dark right margin."""
    edge = list(range(WIDTH - 1, len(target), WIDTH))
    if base > 100:
        return []
    stripe = [i for i in edge if abs(target[i] - target[i - 1]) > 6]
    if any(abs(target[i - 1] - base) > 6 for i in stripe):
        return []
    if not 12 <= len(stripe) < len(edge) or stripe != edge[:len(stripe)]:
        return []
    if not 24 < target[stripe[0]] - base <= 48:
        return []
    if any(abs(target[i] - target[stripe[0]]) > 4 for i in stripe[:-1]):
        return []
    return stripe if base <= target[stripe[-1]] <= target[stripe[0]] + 4 else []


def light_launch_icon(pixels):
    # A light Android launch surface must have a distinct, centered icon.
    # Uniform white frames and pages with content outside the icon are not anchors.
    icon = [i for i, value in enumerate(pixels) if value < 170]
    return (len(icon) > 20 and all(28 <= i // WIDTH < 42 and 19 <= i % WIDTH < 35 for i in icon)
            and min(i % WIDTH for i in icon) < WIDTH//2 < max(i % WIDTH for i in icon)
            and min(pixels[:10*WIDTH]) > 220 and min(pixels[-10*WIDTH:]) > 220)


def assess(frames, reference, new_tab=False, *, exit_pts=None, restored_exit=False, cold_launch=False):
    # Ignore status/navigation bars. The center and outer bands distinguish
    # Android's dark launch screen with a centered icon from a blank WebUI.
    body = slice(13 * WIDTH, 83 * WIDTH)
    target = reference[body]
    base = sorted(target)[len(target) // 2]
    features = [i for i, pixel in enumerate(target) if abs(pixel - base) > 24]
    if len(features) < 12 or 100 < base < 165:
        return "ambiguous-reference"
    if new_tab:
        # Without a distinct pre-action screen even a single white flash
        # could be mistaken for the previous page.
        if len(frames) < 5:
            return "missing-anchor"
        anchor = frames[0][body]
        if (max(anchor) - min(anchor) < 50
                or sum(abs(x - y) > 24 for x, y in zip(anchor, target)) <= len(target) // 6):
            return "missing-anchor"
    stripe = scrollbar_pixels(target, base) if restored_exit else []
    content = [i for i in features if i not in stripe]
    started = False
    light_launch = False
    entered = False
    fade = []
    unexpected = False
    awaiting_scrollbar = False
    settled = 0
    for index, frame in enumerate(frames):
        pixels = frame[body]
        if new_tab and not started:
            if sum(abs(x - y) > 15 for x, y in zip(anchor, pixels)) < len(target) // 100:
                continue
            if index < 2:
                return "missing-anchor"
            started = True
        if not started:
            if cold_launch and base >= 165 and light_launch_icon(pixels) and not light_launch_icon(target):
                started = light_launch = True
                continue
            center = frame[41 * WIDTH:55 * WIDTH]
            if (max(pixels[:10 * WIDTH]) < 40 and max(pixels[-10 * WIDTH:]) < 40
                    and sum(x > 130 for x in center) > 20):
                started = True
            continue
        if light_launch and light_launch_icon(pixels):
            if entered:
                return "splash-returned"
            continue
        if not new_tab and not light_launch and max(pixels[:10 * WIDTH]) < 40 and max(pixels[-10 * WIDTH:]) < 40:
            if sum(x > 130 for x in frame[41 * WIDTH:55 * WIDTH]) > 20:
                if settled or fade or awaiting_scrollbar:
                    return "splash-returned"
                continue
        # A uniform dark surface before the first painted content is
        # compatible only with a dark reference.
        if not entered and not new_tab and base <= 100 and max(pixels) < 40:
            continue
        entered = True
        if ((base <= 100 and sum(x > 190 for x in pixels) > len(pixels) * .65)
                or (base >= 165 and sum(x < 65 for x in pixels) > len(pixels) * .65)):
            return "opposite-background"
        close = sum(abs(x - y) <= 16 for x, y in zip(target, pixels)) / len(target)
        layout = sum(abs(target[i] - pixels[i]) <= 26 for i in features) / len(features)
        # EXIT-005 can paint the scroll thumb after the restored Home.
        # Verify the reveal against content only while the whole stripe
        # is still background. Never count that state as a settled frame.
        pending = (stripe and not settled and len(content) >= 12
                   and all(abs(pixels[i] - base) <= 6 for i in stripe))
        if pending:
            layout = sum(abs(target[i] - pixels[i]) <= 26 for i in content) / len(content)
        stripe_ready = pending or all(abs(pixels[i] - target[i]) <= 16 for i in stripe)
        if close >= .96 and layout >= .82 and stripe_ready:
            if fade:
                if not home_fade(fade + [(exit_pts[index], pixels)], target,
                                 content if pending else features, base):
                    unexpected = True
                fade.clear()
            if pending:
                awaiting_scrollbar = True
                continue
            settled += 1
            if settled >= 3:
                if cold_launch:
                    # Layout can keep changing while bookmarks load. A later
                    # opposite surface still invalidates the first paint.
                    for later in frames[index+1:]:
                        area = later[body]
                        if ((base <= 100 and sum(x > 190 for x in area) > len(area)*.65)
                                or (base >= 165 and sum(x < 65 for x in area) > len(area)*.65)):
                            return "opposite-background"
                return "unexpected-layout" if unexpected else "matched"
        elif awaiting_scrollbar:
            unexpected = True
            settled = 0
        elif exit_pts is not None and not settled and not unexpected and len(fade) < 3:
            fade.append((exit_pts[index], pixels))
        elif light_launch or fade or settled or new_tab or close < .94 or max(pixels) - min(pixels) > 35:
            # Keep looking for a flash without forgiving the earlier layout error.
            unexpected = True
            settled = 0
    return "unexpected-layout" if unexpected else "incomplete-transition"


def restored_content(frame, reference):
    # Exclude browser/system bars. A true black AMOLED background is valid,
    # but the search field and shortcuts must retain their contrast.
    # On a 96-row frame the bottom toolbar starts on row 80. Its
    # background must not be counted as a Home search/grid feature.
    body = slice(13 * WIDTH, 80 * WIDTH)
    target, pixels = reference[body], frame[body]
    if len(frame) != SIZE or len(reference) != SIZE:
        return "invalid-frame"
    base = sorted(target)[len(target) // 2]
    features = [i for i, value in enumerate(target) if value > base + 24]
    if base > 60 or len(features) < 12:
        return "ambiguous-reference"
    if max(pixels) - min(pixels) <= 8:
        return "blank"
    same = sum(abs(pixels[i] - target[i]) <= 26 for i in features)
    close = sum(abs(x - y) <= 16 for x, y in zip(target, pixels))
    return "matched" if same >= .82 * len(features) and close >= .96 * len(target) else "different"


def inspect_transition(folder, case, name, item):
    label = "after-exit" if case.startswith("EXIT-") else name
    if item["label"] != label:
        return "unexpected-label"
    if not item["request_in_recording_window"]:
        return "recording-gap"
    videos = [s for s in item["segments"] if s["contains_request"]]
    if len(videos) != 1:
        return "ambiguous-recording"
    video = videos[0]
    suffix = "-toolbar.png" if case == "HOME-008" else ".png"
    reference, = decode(folder / SETTLED_REFERENCES.get(name, name + suffix))
    path = folder / video["file"]
    request = video["request_seconds"]
    if case == "HOME-013":
        # A transient single frame cannot establish a stable Home. Never
        # manufacture duplicate frames for a sparse VFR recording.
        consecutive = 0
        for frame in decode(path, request, 10):
            consecutive = consecutive + 1 if restored_content(frame, reference) == "matched" else 0
            if consecutive == 3:
                return "matched"
        return "missing-restored-content"
    if case in {"EXIT-004", "EXIT-005"}:
        samples = decode_anchors(path, request, timed=True)
        return assess([f for _, f in samples], reference, exit_pts=[t for t, _ in samples],
                      restored_exit=case == "EXIT-005")
    new_tab = name.startswith("cold-new-tab-")
    cold_launch = not new_tab and case in ("HOME-008", "THEME-001")
    observation = folder.parent / (name + ".json")
    if cold_launch and observation.is_file():
        state = json.loads(observation.read_text())
        if not isinstance(state, dict):
            return "invalid-launch-window"
        start = state.get("launch_requested_at_ns", state.get("requested_at_ns"))
        end = state.get("page_ready_at_ns", state.get("ready_at_ns"))
        if not isinstance(start, int) or not isinstance(end, int) or end <= start:
            return "invalid-launch-window"
        # Include a short settling interval, without following the next action.
        duration = (end-start)/1e9 + .5
        if duration > 8:
            return "launch-window-too-long"
        frames = decode(path, request, duration)
    else:
        frames = decode(path, request)
    if new_tab:
        # Only the previous screen may come from the pre-request interval.
        # All three matching frames must follow the actual request.
        start = max(0, request - .5, video["approx_start_seconds"])
        if start >= request:
            return "missing-anchor"
        try:
            before = decode(path, start, request - start)
        except EmptyFrameWindow:
            before = []
        if len(before) < 2:
            # On a static screen two real clock ticks can span almost two seconds.
            before, frames = decode_anchors(path, request, lookback="2.5")
        if len(before) < 2:
            return "missing-anchor"
        frames = before[-2:] + frames
    result = assess(frames, reference, new_tab, cold_launch=cold_launch)
    if result == "opposite-background" and case in ("HOME-008", "THEME-001") and not new_tab:
        # A dark splash can mask a later blackout in the first-error report.
        # Only refine an existing rejection, never turn it into a match.
        body = slice(13 * WIDTH, 83 * WIDTH)
        target = reference[body]
        if sum(x > 190 for x in target) > len(target) * .65:
            painted = 0
            seen_content = False
            launched = False
            base = sorted(target)[len(target) // 2]
            features = [i for i, pixel in enumerate(target) if abs(pixel - base) > 24]
            for frame in frames:
                pixels = frame[body]
                if not launched:
                    launched = (max(pixels[:10 * WIDTH]) < 40 and max(pixels[-10 * WIDTH:]) < 40
                                and sum(x > 130 for x in frame[41 * WIDTH:55 * WIDTH]) > 20)
                    continue
                if seen_content and sum(x < 32 for x in pixels) > len(target) * .9:
                    return "black-after-content"
                if (sum(abs(x - y) <= 16 for x, y in zip(target, pixels)) >= len(target) * .96
                        and sum(abs(target[i] - pixels[i]) <= 26 for i in features) >= len(features) * .82):
                    seen_content = True
                    painted += 1
                    if painted == 3:
                        break
                else:
                    painted = 0
    return result


ANALYSIS_ERRORS = (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError)


def verify_startup(folder, case, *, issues=None):
    results = []
    try:
        index = json.loads((folder / "first-frames.json").read_text())
        names = REFERENCES[case]
        if not isinstance(index, list) or len(index) != len(names):
            results.append({"result": "unexpected-transition-count"})
        else:
            for item, name in zip(index, names):
                row = {"reference": name}
                try:
                    row["result"] = inspect_transition(folder, case, name, item)
                    row["recording"] = next((s["file"] for s in item["segments"]
                                             if s["contains_request"]), None)
                except ANALYSIS_ERRORS as error:
                    row.update(result="transition-error", error=type(error).__name__)
                results.append(row)
    except ANALYSIS_ERRORS as error:
        results.append({"result": "index-error", "error": type(error).__name__})
    if issues is not None:
        issues.extend(f"{row.get('reference', 'index')}: {row['result']}"
                      for row in results if row["result"] != "matched")
    try:
        (folder / "startup-analysis.json").write_text(json.dumps(results, indent=2) + "\n")
    except OSError:
        return False
    return bool(results) and all(item["result"] == "matched" for item in results)
