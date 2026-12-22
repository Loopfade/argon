import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from scripts import prepare_foss as foss


class FossTests(unittest.TestCase):
    def test_locked_inputs_and_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins = {}
            for module in foss.MODULES:
                jar = io.BytesIO()
                with zipfile.ZipFile(jar, "w") as archive:
                    archive.writestr(module + ".class", b"fixture")
                path = root / f"play-services-{module}-1.0.aar"
                with zipfile.ZipFile(path, "w") as aar:
                    aar.writestr("classes.jar", jar.getvalue())
                    aar.writestr("proguard.txt", "-keepattributes InnerClasses")
                pins[module] = hashlib.sha256(path.read_bytes()).hexdigest()
            lock = root / "lock.json"
            lock.write_text(json.dumps({"version": "1.0", "sha256": pins}))
            inputs = foss.stage(lock, root / "inputs")
            foss.assemble(inputs, root)
            with zipfile.ZipFile(root / "microg.jar") as archive:
                self.assertEqual(set(archive.namelist()), {m + ".class" for m in pins})
            self.assertIn("EnclosingMethod", (root / "microg-proguard.txt").read_text())
            foss.replace_binary(path, "fixture")
            with zipfile.ZipFile(path) as aar:
                with zipfile.ZipFile(io.BytesIO(aar.read("classes.jar"))) as jar:
                    self.assertFalse(jar.namelist())
            with self.assertRaisesRegex(ValueError, "Checksum"):
                foss.stage(lock, root / "changed")
            del pins[module]
            lock.write_text(json.dumps({"version": "1.0", "sha256": pins}))
            with self.assertRaisesRegex(ValueError, "module set"):
                foss.stage(lock, root / "missing")

    def test_placeholder_scope(self):
        for name in ("com_google_firebase_installations", "com_google_android_gms_play_services_base"):
            self.assertRegex(name, foss.NONFREE)
        for name in ("com_google_guava_guava", "androidx_core_core", "com_google_android_material"):
            self.assertNotRegex(name, foss.NONFREE)
