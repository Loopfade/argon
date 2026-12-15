#!/usr/bin/env python3
"""Supervise the pinned Android runner without modifying its code or APK."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

CHECK = "getprop sys.boot_completed; pidof system_server; service check activity; service check package"


def system_generation():
    """Require the same live system_server and essential binder services."""
    try:
        answer = subprocess.run(["adb", "shell", CHECK], capture_output=True,
                                text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = answer.stdout.splitlines()
    if (answer.returncode or len(lines) != 4 or lines[0].strip() != "1"
            or not re.fullmatch(r"[1-9][0-9]*", lines[1].strip())
            or lines[2].strip() != "Service activity: found"
            or lines[3].strip() != "Service package: found"):
        return None
    return lines[1].strip()


def progress_snapshot(path):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    data = json.loads(raw)
    if type(data.get("installed")) is not bool or not isinstance(data.get("cases"), dict):
        raise ValueError("Invalid Android progress")
    return raw


def stop_group(process):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        if sig == signal.SIGTERM:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    process.wait()


def preserve_interrupted_progress(root, snapshot):
    """Keep raw observations but resume only from the last healthy checkpoint."""
    android = root / "android"
    android.mkdir(parents=True, exist_ok=True)
    progress = android / "progress.json"
    if progress.exists():
        progress.rename(android / "environment-loss-progress.json")
    if snapshot is not None:
        temporary = android / "environment-loss-progress.tmp"
        temporary.write_bytes(snapshot)
        temporary.replace(progress)
    (android / "environment-loss.json").write_text(json.dumps({
        "reason": "ANDROID_SYSTEM_LOST",
        "checkpoint_retained": snapshot is not None
    }) + "\n")
    print("Android environment lost; worker stopped without accepting unchecked results.", flush=True)


def supervise(root, command):
    generation = system_generation()
    if generation is None:
        preserve_interrupted_progress(root, None)
        return 1
    progress = root / "android/progress.json"
    snapshot = None
    process = subprocess.Popen(command, start_new_session=True)
    try:
        while True:
            # Read the atomic checkpoint before probing health. If the device
            # has failed, never promote results written after the last good probe.
            observed = progress_snapshot(progress)
            if system_generation() != generation:
                stop_group(process)
                preserve_interrupted_progress(root, snapshot)
                return 1
            if observed is not None:
                snapshot = observed
            if process.poll() is not None:
                # The child may have saved progress during the probe.
                if progress_snapshot(progress) != observed:
                    continue
                return process.returncode
            time.sleep(1)
    finally:
        if process.poll() is None:
            stop_group(process)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("Missing Android runner command")
    raise SystemExit(supervise(args.root, command))


if __name__ == "__main__":
    main()
