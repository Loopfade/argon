import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
from android_platform import refresh_pwa_location, synthetic_pwa_media


class MediaScopeTests(unittest.TestCase):
    def test_restore_and_recover(self):
        for original in (None, b"chrome --existing\r\n"):
            for interrupted in (False, True):
                with self.subTest(original=original, interrupted=interrupted), tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "chrome-command-line"
                    backup = path.with_name(path.name + ".argon-pwa-backup")
                    if original is not None:
                        path.write_bytes(original)
                    if interrupted:
                        if original is None:
                            Path(str(backup) + ".absent").touch()
                        else:
                            path.rename(backup)
                        path.write_text("chrome --stale")
                    device = Mock()
                    def shell(*args):
                        if args[:2] == ("sh", "-c"):
                            subprocess.run(["sh", "-c", args[2].replace("/data/local/tmp/chrome-command-line", str(path))], check=True)
                    device.shell.side_effect = shell
                    with self.assertRaisesRegex(ValueError, "scenario"):
                        with synthetic_pwa_media(device):
                            self.assertEqual(path.read_bytes(), (original or b"chrome").rstrip(b"\r\n") +
                                             b" --use-fake-device-for-media-stream\n")
                            device.launch.side_effect = RuntimeError("restart")
                            raise ValueError("scenario")
                    self.assertEqual(path.read_bytes() if path.exists() else None, original)
                    self.assertFalse(backup.exists())
                    self.assertFalse(Path(str(backup) + ".absent").exists())


class LocationScopeTests(unittest.TestCase):
    def test_refresh_only_synthetic_ordinary_tab(self):
        device = Mock()
        with patch.dict("os.environ", {"ARGON_VISUAL_SYNTHETIC_LOCATION": "1"}):
            refresh_pwa_location(device, "webapk")
            device.shell.assert_not_called()
            refresh_pwa_location(device, "before")
        self.assertEqual(device.shell.call_count, 3)
        for provider, call in zip(("gps", "network", "fused"), device.shell.call_args_list):
            self.assertEqual(call.args, ("cmd", "location", "providers",
                "set-test-provider-location", provider, "--location", "0.0,0.0", "--accuracy", "5"))
        device.reset_mock()
        with patch.dict("os.environ", {"ARGON_VISUAL_SYNTHETIC_LOCATION": "0"}):
            refresh_pwa_location(device, "after")
        device.shell.assert_not_called()
