"""Reboot only a second disposable reDroid guest. The worker guard stays on the first."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import subprocess
import time

from android_adapter import Unavailable, preserving_cleanup
from android_evidence import AndroidEvidence

CONTAINER = "ARGON_VISUAL_REDRIOD_CONTAINER"


def require(condition, message):
    if not condition:
        raise Unavailable(message, reason="PRECONDITION")


def docker(*args):
    try:
        return subprocess.check_output(["docker", *args], text=True, timeout=60,
                                       stderr=subprocess.PIPE).strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable(f"Не удалось выполнить docker {args[0]} для гостя START-005.",
                          reason="PRECONDITION") from error


def pinned_image():
    # Use exactly the immutable, already downloaded worker image, never an input tag.
    launcher = Path(__file__).resolve().parents[1] / "android/run-on-arm64.sh"
    match = re.search(r"^image='(docker.io/redroid/redroid@sha256:[0-9a-f]{64})'$",
                      launcher.read_text(), re.M)
    require(match, "Нет закреплённого образа reDroid.")
    return match[1]


def boot_count(a):
    count = a.shell("settings", "get", "global", "boot_count").strip()
    require(re.fullmatch(r"[1-9][0-9]*", count), "Счётчик загрузок Android недоступен.")
    return int(count)


class Guest:
    def __init__(self, a, container, original_serial):
        self.a = a
        self.container = container
        self.original_serial = original_serial
        self.serial = None
        self.recording = ExitStack()

    def disconnect(self):
        if self.serial:
            self.a.disconnect_devtools()
            self.a.adb("disconnect", self.serial, timeout=10)
            self.serial = None

    def connect(self):
        serial = docker("port", self.container, "5555/tcp")
        require(re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", serial)
                and serial != self.original_serial, "Нет отдельного loopback-порта ADB.")
        self.serial = os.environ["ANDROID_SERIAL"] = serial
        end = time.monotonic() + 180
        while time.monotonic() < end:
            try:
                self.a.adb("connect", serial, timeout=8)
                if self.a.shell("getprop", "sys.boot_completed", timeout=8).strip() == "1":
                    break
            except Unavailable:
                pass
            time.sleep(2)
        else:
            raise Unavailable("Не подтверждена загрузка второго reDroid.", reason="PRECONDITION")
        require(self.a.shell("getprop", "ro.build.version.sdk").strip() == "35"
                and self.a.shell("getprop", "ro.product.cpu.abi").strip() == "arm64-v8a"
                and self.a.shell("getprop", "ro.dalvik.vm.native.bridge").strip() == "0",
                "Не подтверждён Android 15 ARM64 без Native Bridge.")
        self.a.shell("input", "keyevent", "KEYCODE_WAKEUP")
        self.a.shell("wm", "dismiss-keyguard")
        return boot_count(self.a)

    def record(self, phase):
        a = self.a
        # The worker log is append-only. Preserve the same case and step markers.
        with a.run.log.open("ab") as stream:
            collector = subprocess.Popen(["adb", "logcat", "-b", "all", "-v", "epoch", "-T", "1"],
                                         stdout=stream, stderr=subprocess.STDOUT)

        def stop():
            alive = collector.poll() is None
            collector.terminate()
            try:
                collector.wait(timeout=10)
            except subprocess.TimeoutExpired:
                collector.kill()
                collector.wait()
            require(alive, "Logcat второго гостя завершился преждевременно.")

        self.recording.callback(stop)
        capture = a.run.capture = AndroidEvidence(a.folder / "evidence" / phase)
        self.recording.callback(capture.finish)
        capture.start()
        self.recording.callback(capture.snapshot, "last")
        capture.snapshot("first")

    def close(self):
        try:
            self.recording.close()
        finally:
            try:
                self.disconnect()
            finally:
                docker("rm", "--force", "--volumes", self.container)


@contextmanager
def isolated_guest(a):
    """Maintain the original device for the external health guard and subsequent cases."""
    original = os.environ.get(CONTAINER, "")
    serial = os.environ.get("ANDROID_SERIAL", "")
    require(a.case == "START-005" and re.fullmatch(r"[a-f0-9]{64}", original)
            and re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", serial),
            "Нужен изолированный воркер reDroid.")
    image = pinned_image()
    require(docker("inspect", "--format", "{{.Config.Image}}", original) == image,
            "Не подтверждён исходный контейнер reDroid.")
    a.disconnect_devtools()
    outer = a.run.capture
    outer.finish()
    require(not outer.thread.is_alive(), "Запись основного устройства ещё активна.")
    container = docker("create", "--pull=never", "--platform", "linux/arm64", "--privileged",
                       "--volume", "/data", "--publish", "127.0.0.1::5555", image, "androidboot.redroid_gpu_mode=guest")
    require(re.fullmatch(r"[a-f0-9]{64}", container) and container != original,
            "Не подтверждён отдельный контейнер START-005.")
    guest = Guest(a, container, serial)
    try:
        with preserving_cleanup(a, "startup-guest", guest.close):
            os.environ[CONTAINER] = container
            docker("start", container)
            guest.connect()
            guest.record("before-reboot")
            a.run.verify_install(a.run.root / "candidate/test.apk", a.run.identity["candidate"])
            a.prepare()
            a.start_guest = guest
            yield
    finally:
        a.start_guest = None
        a.run.capture = outer
        os.environ[CONTAINER], os.environ["ANDROID_SERIAL"] = original, serial


def reboot(a):
    """Restart the dedicated Android userspace, never the host or the worker's guest."""
    guest = getattr(a, "start_guest", None)
    require(isinstance(guest, Guest) and guest.a is a and guest.container == os.environ.get(CONTAINER)
            and guest.serial == os.environ.get("ANDROID_SERIAL") and guest.serial,
            "Для рестарта нужен выделенный гость START-005.")
    before = boot_count(a)
    a.shell("sync")
    guest.recording.close()
    guest.disconnect()
    docker("restart", "--time", "10", guest.container)
    after = guest.connect()
    guest.record("after-reboot")
    a.observe("guest-reboot", {"boot_count_before": before, "boot_count_after": after})
    require(after == before + 1, "Не подтверждена ровно одна новая загрузка Android.")
    a.run.verify_installed_bytes(a.run.identity["candidate"])
