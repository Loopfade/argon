"""The startup reboot case must never restart the supervised Android guest."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    import start_boot as boot
finally:
    sys.path.pop(0)


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.original = "a" * 64
        self.extra = "b" * 64
        self.serial = "127.0.0.1:43000"
        self.enterContext(patch.dict(os.environ, {
            boot.CONTAINER: self.original, "ANDROID_SERIAL": self.serial}))
        self.a = Mock(case="START-005", start_guest=None)
        self.outer = self.a.run.capture
        self.outer.thread.is_alive.return_value = False
        self.a.run.root = Path("test")
        self.a.run.identity = {"candidate": {"build_run_id": 1}}
        self.counts = iter(("1", "1", "2"))
        self.addresses = iter(("127.0.0.1:43001", "127.0.0.1:43002"))
        self.a.shell.side_effect = lambda tool, *args, **kw: (
            next(self.counts) if tool == "settings" else
            {"ro.build.version.sdk": "35", "ro.product.cpu.abi": "arm64-v8a",
             "ro.dalvik.vm.native.bridge": "0"}.get(args[0] if args else "", "1"))
        self.docker = self.enterContext(patch.object(boot, "docker", side_effect=self.command))
        self.record = self.enterContext(patch.object(boot.Guest, "record"))

    def command(self, tool, *args):
        if tool == "inspect":
            return boot.pinned_image()
        if tool == "create":
            return self.extra
        if tool == "port":
            return next(self.addresses)
        self.assertIn(self.extra, args)
        self.assertNotIn(self.original, args)

    def test_only_new_container_restarted_and_reconnected(self):
        with boot.isolated_guest(self.a):
            self.assertEqual(os.environ["ANDROID_SERIAL"], "127.0.0.1:43001")
            self.a.prepare.assert_called_once()
            boot.reboot(self.a)
            self.assertEqual(os.environ["ANDROID_SERIAL"], "127.0.0.1:43002")
            self.a.run.verify_installed_bytes.assert_called_once_with(self.a.run.identity["candidate"])
        self.assertIn(call("restart", "--time", "10", self.extra), self.docker.call_args_list)
        self.assertEqual(self.record.call_args_list, [call("before-reboot"), call("after-reboot")])
        self.assert_restored()
        with self.assertRaises(boot.Unavailable):
            boot.reboot(self.a)

    def assert_restored(self):
        self.assertEqual(os.environ[boot.CONTAINER], self.original)
        self.assertEqual(os.environ["ANDROID_SERIAL"], self.serial)
        self.assertIs(self.a.run.capture, self.outer)
        self.docker.assert_called_with("rm", "--force", "--volumes", self.extra)

    def test_unknown_guest_cannot_run(self):
        self.a.shell.side_effect = None
        self.a.shell.return_value = "1"
        with self.assertRaises(boot.Unavailable):
            with boot.isolated_guest(self.a):
                self.fail("unexpected guest")
        self.a.prepare.assert_not_called()
        self.assert_restored()

    def test_no_restart_on_worker_or_physical_device(self):
        with self.assertRaises(boot.Unavailable):
            boot.reboot(self.a)
        os.environ["ANDROID_SERIAL"] = "USB"
        with self.assertRaises(boot.Unavailable), boot.isolated_guest(self.a):
            self.fail()
        self.docker.assert_not_called()

    def test_wrong_port_never_retargets_guard_device(self):
        self.addresses = iter((self.serial,))
        with self.assertRaises(boot.Unavailable), boot.isolated_guest(self.a):
            self.fail()
        self.a.adb.assert_not_called()
        self.assert_restored()

    def test_unchanged_counter_is_not_a_reboot(self):
        self.counts = iter(("1", "1", "1"))
        with self.assertRaises(boot.Unavailable), boot.isolated_guest(self.a):
            boot.reboot(self.a)
        self.a.run.verify_installed_bytes.assert_not_called()
        self.assert_restored()

    def test_cleanup_after_failed_prepare(self):
        self.a.prepare.side_effect = boot.Unavailable("prepare")
        with self.assertRaises(boot.Unavailable), boot.isolated_guest(self.a):
            self.fail()
        self.assert_restored()
