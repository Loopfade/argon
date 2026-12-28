"""Best-effort Android screen recordings and failure snapshots for an isolated emulator."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid


def utc():
    return datetime.now(timezone.utc).isoformat()


def adb(args, timeout=20):
    return subprocess.run(["adb", *args], capture_output=True, timeout=timeout, check=False)


class AndroidEvidence:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.stop = threading.Event()
        self.thread = None
        self.segment_started = None
        self.events = []
        self.transitions = []
        self.lock = threading.Lock()
        self.token = "argon-" + uuid.uuid4().hex

    def note(self, kind, status, **fields):
        with self.lock:
            self.events.append({"kind": kind, "status": status, "at": utc(), **fields})
            (self.folder / "capture.json").write_text(json.dumps(self.events, indent=2) + "\n")

    def snapshot(self, label, dump=False, *, png=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", label):
            raise ValueError("Invalid snapshot label")
        try:
            if png is None:
                result = adb(["exec-out", "screencap", "-p"])
                png = result.stdout if result.returncode == 0 else b""
            if png.startswith(b"\x89PNG\r\n\x1a\n"):
                path = self.folder / (label + ".png")
                path.write_bytes(png)
                self.note("screenshot", "SAVED", file=path.name)
            else:
                self.note("screenshot", "MISSING", label=label)
        except (OSError, subprocess.SubprocessError) as exc:
            self.note("screenshot", "MISSING", label=label, reason=str(exc)[:200])
        if dump:
            remote = "/data/local/tmp/" + self.token + "-" + label + ".xml"
            try:
                result = adb(["shell", "uiautomator", "dump", remote], timeout=30)
                if result.returncode:
                    raise RuntimeError("UIAutomator dump failed")
                result = adb(["exec-out", "cat", remote])
                if result.returncode or b"<hierarchy" not in result.stdout:
                    raise RuntimeError("UI hierarchy unavailable")
                path = self.folder / (label + ".xml")
                path.write_bytes(result.stdout)
                self.note("hierarchy", "SAVED", file=path.name)
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                self.note("hierarchy", "MISSING", label=label, reason=str(exc)[:200])
            finally:
                try:
                    adb(["shell", "rm", "-f", remote])
                except (OSError, subprocess.SubprocessError):
                    pass

    def start(self):
        self.thread = threading.Thread(target=self.record, daemon=True)
        self.thread.start()

    def wait_for_transition(self):
        """Keep the request and its evidence window in one screenrecord segment."""
        deadline = time.monotonic() + 30
        while self.thread and self.thread.is_alive() and not self.stop.is_set():
            now = time.monotonic()
            start = self.segment_started
            if start is not None and 1 <= now - start <= 107:
                return
            if now >= deadline:
                break  # Capture remains best-effort. The verifier still checks gaps.
            self.stop.wait(.25)

    def record(self):
        index = 0
        while not self.stop.is_set():
            index += 1
            base = "/sdcard/" + self.token + "-" + str(index)
            remote, pidfile = base + ".mp4", "/data/local/tmp/" + self.token + ".pid"
            local = self.folder / f"screen-{index:03d}.mp4"
            started = utc()
            proc = None
            try:
                # The remote PID belongs only to this recorder, not another app.
                cmd = f"echo $$ > {pidfile}; exec screenrecord --bit-rate 4000000 --time-limit 120 {remote}"
                with (self.folder / "screenrecord.log").open("ab") as log:
                    proc = subprocess.Popen(["adb", "shell", cmd], stdout=log, stderr=log)
                    self.segment_started = time.monotonic()
                    deadline = self.segment_started + 135
                    while proc.poll() is None and not self.stop.wait(0.2) and time.monotonic() < deadline:
                        pass
                    if proc.poll() is None:
                        # SIGINT lets screenrecord finalize its MP4.
                        adb(["shell", f"p=$(cat {pidfile}); [ -n \"$p\" ] && kill -INT \"$p\""], timeout=10)
                        try:
                            proc.wait(timeout=12)
                        except subprocess.TimeoutExpired:
                            proc.terminate()
                            proc.wait(timeout=5)
                self.segment_started = None
                ended = utc()
                result = adb(["pull", remote, str(local)], timeout=45)
                valid = result.returncode == 0 and local.is_file() and local.stat().st_size > 32
                if valid:
                    with local.open("rb") as stream:
                        valid = stream.read(8)[4:] == b"ftyp"
                if valid and shutil.which("ffprobe"):
                    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                            "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(local)],
                                           capture_output=True, timeout=20)
                    valid = probe.returncode == 0 and b"video" in probe.stdout
                if valid:
                    self.note("video", "SAVED", file=local.name, started_at=started, ended_at=ended,
                              bytes=local.stat().st_size)
                else:
                    local.unlink(missing_ok=True)
                    self.note("video", "MISSING", started_at=started, ended_at=ended,
                              reason="screenrecord/pull/MP4 validation failed")
                    if self.stop.wait(1):
                        break
            except (OSError, subprocess.SubprocessError) as exc:
                local.unlink(missing_ok=True)
                self.note("video", "MISSING", started_at=started, reason=str(exc)[:200])
                if self.stop.wait(1):
                    break
            finally:
                self.segment_started = None
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait()
                try:
                    adb(["shell", "rm", "-f", remote, pidfile], timeout=10)
                except (OSError, subprocess.SubprocessError):
                    pass

    def mark_transition(self, label, requested_ns):
        self.transitions.append((label, requested_ns / 1e9))

    def first_frames(self):
        # Host launch and screenrecord command timestamps are only approximate
        # video offsets. Keep the originals and flag gaps between MP4 segments.
        videos = [event for event in self.events if event["kind"] == "video" and event["status"] == "SAVED"]
        review = []
        for index, (label, requested) in enumerate(self.transitions, 1):
            item = {"label": label, "requested_at": datetime.fromtimestamp(requested, timezone.utc).isoformat(),
                    "segments": [], "request_in_recording_window": False}
            for video in videos:
                start = datetime.fromisoformat(video["started_at"]).timestamp()
                end = datetime.fromisoformat(video["ended_at"]).timestamp()
                if end <= requested - .5 or start >= requested + 4:
                    continue
                item["request_in_recording_window"] |= start <= requested < end
                offset = max(0, requested - .5 - start)
                segment = {"file": video["file"], "approx_start_seconds": round(offset, 3),
                           "contains_request": start <= requested < end,
                           "request_seconds": round(max(0, requested - start), 3)}
                item["segments"].append(segment)
                if shutil.which("ffmpeg"):
                    sheet = self.folder / f"first-frames-{index:02d}-{len(item['segments'])}.jpg"
                    try:
                        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y",
                                        "-ss", f"{offset:.3f}", "-i", str(self.folder / video["file"]),
                                        "-vf", "fps=8,scale=160:-2,tile=6x6", "-frames:v", "1",
                                        "-update", "1", str(sheet)], capture_output=True, timeout=10, check=True)
                        if sheet.is_file() and sheet.stat().st_size:
                            segment["preview"] = sheet.name
                    except (OSError, subprocess.SubprocessError):
                        sheet.unlink(missing_ok=True)
            review.append(item)
        (self.folder / "first-frames.json").write_text(json.dumps(review, indent=2) + "\n")

    def finish(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=100)
            if self.thread.is_alive():
                self.note("video", "PARTIAL", reason="Recorder did not finish in time")
                return
        if self.transitions:
            try:
                self.first_frames()
            except OSError:
                # A preview must not override a measured case outcome.
                pass


def recorded_transitions(folder):
    """Only original recordings overlapping each request qualify for review."""
    try:
        index = json.loads((folder / "first-frames.json").read_text())
        return bool(index) and all(
            item["request_in_recording_window"] and any(
                segment["contains_request"] and (folder / segment["file"]).is_file()
                for segment in item["segments"])
            for item in index)
    except (OSError, ValueError, TypeError, KeyError):
        return False
