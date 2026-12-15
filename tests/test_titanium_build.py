"""Exercise the Titanium M159 build edits independently of the full checkout."""
from pathlib import Path
import tempfile
import unittest

from scripts import apply_titanium as patch


class TitaniumBuildTests(unittest.TestCase):
    def test_anchors_and_repeat_application(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gn, cc = root / patch.BUILD, root / patch.TRIALS
            gn.parent.mkdir(parents=True)
            cc.parent.mkdir(parents=True)
            assets = patch.ASSETS + "\n"
            header = patch.AUTOFILL + "\n"
            apk = patch.APK + "\n"
            for a, b, c in ((0, 1, 1), (2, 1, 1), (1, 0, 1), (1, 2, 1), (1, 1, 0), (1, 1, 2)):
                gn.write_text(assets * a + apk * c)
                cc.write_text(header * b)
                with self.assertRaises(ValueError):
                    patch.apply(root)
                self.assertEqual((gn.read_text(), cc.read_text()), (assets * a + apk * c, header * b))
            gn.write_text(assets + apk)
            cc.write_text(header)
            for _ in range(2):
                patch.apply(root)
                self.assertEqual(gn.read_text(), assets + patch.EXTENSION + "\n" + patch.TEST_APK + "\n")
                self.assertEqual(cc.read_text(), header + patch.DOWNLOAD + "\n")
                self.assertIn('if (argon_test_version_code != "")', gn.read_text())
                self.assertEqual(gn.read_text().count("version_code = argon_test_version_code"), 1)
