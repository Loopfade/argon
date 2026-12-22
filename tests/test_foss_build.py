import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from foss import gen_stubs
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

    def test_target_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "out").mkdir()
            (root / "out/BUILD.gn").write_text("$google_play_services_package:ignored")
            (root / "example.txt").write_text("$google_play_services_package:ignored")
            with self.assertRaisesRegex(ValueError, "No Google Play services"):
                foss.discover_targets(root)
            (root / "BUILD.gn").write_text("$google_play_services_package:base")
            (root / "args.gni").write_text(
                '"$google_play_services_package:base", "$google_play_services_package:auth_2"')
            self.assertEqual(foss.discover_targets(root), ["auth_2", "base"])

    def test_prepare_requires_one_existing_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            for args in ([], ["missing.json"], [tmp], ["one", "two"]):
                with self.subTest(args=args):
                    result = subprocess.run(
                        [sys.executable, foss.ROOT / "scripts/prepare_foss.py", *args],
                        cwd=tmp, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertFalse((Path(tmp) / "foss").exists())

    def test_stub_generator_keeps_referenced_types_and_skips_supplied_ones(self):
        classes = gen_stubs.parse_javap("""
            public class com.google.android.gms.Api {
              public static final int VALUE = 7;
              public com.google.android.gms.Result call(com.google.android.gms.Base);
            }
            public class com.google.android.gms.Result {
            }
            public class com.google.android.gms.Base {
            }
            public class com.google.android.gms.Other {
            }
        """)
        api, result, base, _ = classes
        known = {base.name}
        selected = gen_stubs.reachable({c.name: c for c in classes}, [api.name], known)
        self.assertEqual(set(selected), {api.name, result.name})
        code = "\n".join(gen_stubs.Generator(known, selected).emit(api, {}))
        self.assertIn("public static final int VALUE = 7;", code)
        self.assertIn("com.google.android.gms.Result call(com.google.android.gms.Base p0)", code)
        self.assertIn("throw new UnsupportedOperationException()", code)

    def test_build_rejects_incompatible_foss_modes_before_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            for name in ("build.sh", "common.sh", "scripts/configure_build.py"):
                shutil.copyfile(foss.ROOT / name, root / name)
            lock = root / "missing.json"
            env = {"PATH": os.environ["PATH"], "ARGON_FOSS_LOCK": str(lock), "CCACHE_DIR": tmp}
            for overrides in ({"SIGNING_MODE": "release"}, {"BUILD_MODE": "prepare"},
                              {"BUILD_MODE": "checkpoint"}, {"BUILD_MODE": "finish"},
                              {"ARGON_PREPATCHED_SOURCES": "1"}):
                with self.subTest(overrides=overrides):
                    result = subprocess.run(["bash", "build.sh"], cwd=root,
                                            env={**env, **overrides}, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("FOSS requires a fresh test APK build", result.stderr)
            missing = subprocess.run(["bash", "build.sh"], cwd=root, env=env, capture_output=True, text=True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn(str(lock), missing.stderr)
            (root / "chromium/src/foss").mkdir(parents=True)
            del env["ARGON_FOSS_LOCK"]
            reused = subprocess.run(["bash", "build.sh"], cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(reused.returncode, 2)
            self.assertIn("Do not reuse experimental FOSS sources", reused.stderr)
