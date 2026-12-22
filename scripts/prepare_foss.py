"""Prepare the experimental GMS replacement in a fresh Chromium checkout."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODULES = "vision-common vision tasks phenotype location fido clearcut basement base auth-api-phone".split()
NONFREE = re.compile(r"com_google_(?:android_(?:gms|play|datatransport|libraries|recaptcha)|firebase|mlkit|ar)_")


def stage(lock, dest):
    pins = json.loads(lock.read_text())
    version = pins["version"]
    if not re.fullmatch(r"[0-9][A-Za-z0-9.+_-]*", version) or set(pins["sha256"]) != set(MODULES):
        raise ValueError("Invalid microG version or module set")
    dest.mkdir()
    archives = []
    for name in MODULES:
        filename = f"play-services-{name}-{version}.aar"
        data = (lock.parent / filename).read_bytes()
        if hashlib.sha256(data).hexdigest() != pins["sha256"][name]:
            raise ValueError(f"Checksum mismatch: {filename}")
        path = dest / filename
        path.write_bytes(data)
        archives.append(path)
    return archives


def assemble(archives, out):
    rules = []
    classes = {}
    for path in archives:
        with zipfile.ZipFile(path) as aar:
            if "proguard.txt" in aar.namelist():
                rules.append(aar.read("proguard.txt").decode())
            with zipfile.ZipFile(io.BytesIO(aar.read("classes.jar"))) as jar:
                for name in jar.namelist():
                    if name.endswith(".class"):
                        data = jar.read(name)
                        if classes.setdefault(name, data) != data:
                            raise ValueError(f"Conflicting microG class: {name}")
    if not classes:
        raise ValueError("Empty microG")
    with zipfile.ZipFile(out / "microg.jar", "w") as jar:
        for name, data in sorted(classes.items()):
            jar.writestr(zipfile.ZipInfo(name), data)
    rules = re.sub(r"(?m)^-keepattributes InnerClasses$", r"\g<0>,EnclosingMethod", "\n".join(rules))
    (out / "microg-proguard.txt").write_text(rules + "\n")


def replace_binary(path, package):
    # Break any hard links to the dependency cache before replacing a library.
    path.unlink()
    with zipfile.ZipFile(path, "w") as archive:
        if path.suffix == ".aar":
            empty = io.BytesIO()
            with zipfile.ZipFile(empty, "w"):
                pass
            archive.writestr("classes.jar", empty.getvalue())
            archive.writestr("R.txt", "")
            archive.writestr("AndroidManifest.xml", f'<manifest package="org.foss.{package}"/>')


def discover_targets(root):
    """Scan GN files only. A partial target set would produce invalid stubs."""
    def fail(error):
        raise error

    pattern = re.compile(r"\$google_play_services_package:(\w+)", re.ASCII)
    targets = set()
    for folder, dirs, names in os.walk(root, onerror=fail):
        dirs[:] = [name for name in dirs if name not in ("out", ".git")]
        for name in names:
            if name.endswith((".gn", ".gni")):
                targets.update(pattern.findall((Path(folder) / name).read_text(encoding="utf-8")))
    if not targets:
        raise ValueError("No Google Play services GN targets found")
    return sorted(targets)


def prepare(lock):
    out = Path("foss")
    out.mkdir()
    archives = stage(lock, out / "inputs")
    assemble(archives, out)
    shutil.copytree(ROOT / "foss/com", out / "com")
    shutil.copy(ROOT / "foss/BUILD.gn", out)
    libs = Path("third_party/android_deps/cipd/libs")
    originals = []
    for module in ("cast", "cast_framework", "identity_credentials", "basement", "base"):
        aar, = (libs / ("com_google_android_gms_play_services_" + module)).glob("*.aar")
        originals.append(aar)
    subprocess.run([sys.executable, ROOT / "foss/gen_stubs.py", out, *originals,
                    "--exclude", *archives], check=True)
    sources = sorted(str(p.relative_to(out)) for p in (out / "com").rglob("*.java"))
    (out / "sources.txt").write_text("\n".join(sources) + "\n")
    subprocess.run(["bash", "-eu", ROOT / "foss/patch.sh"], check=True)
    targets = discover_targets(Path("."))
    (out / "targets.txt").write_text("\n".join(targets) + "\n")
    for folder in (libs, Path("third_party/androidx/cipd/libs")):
        for path in folder.glob("*/*"):
            if path.suffix in (".aar", ".jar") and NONFREE.match(path.parent.name):
                replace_binary(path, path.parent.name)
    arcore = Path("third_party/arcore-android-sdk-client")
    for path in arcore.rglob("*.aar"):
        replace_binary(path, "com_google_ar_core")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lock", type=Path, help="Local microG lock file")
    args = parser.parse_args()
    if not args.lock.is_file():
        parser.error(f"Expected a microG lock file: {args.lock}")
    prepare(args.lock)
