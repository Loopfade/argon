#!/usr/bin/env python3
"""Check inputs and available resources before a full Chromium build."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess

from apply_scoped_ca import ROOT, load_root, root_header, validate_intermediate_header
from configure_build import TARGET_ABIS, render_gn_args, target_cpu


VANADIUM_RELEASE_TAG = re.compile(r"([0-9]+(?:\.[0-9]+){3})\.[0-9]+")


def validate_release_revision(lock: dict) -> int:
    revision = lock.get("argon_revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("argon_revision must be a positive integer")
    return revision


def validate_vanadium(lock: dict) -> None:
    git = ["git", "-C", str(ROOT / "vanadium")]
    revision = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
    if revision != lock["vanadium_commit"]:
        raise ValueError("Vanadium submodule differs from build-lock.json")
    args = subprocess.check_output(git + ["show", f"{revision}:args.gn"], text=True)
    legacy_version = re.search(r'^\s*android_default_version_name\s*=\s*"([^"]+)"',
                               args, re.MULTILINE)
    versions = {legacy_version[1]} if legacy_version else set()

    if "vanadium_release" in lock:
        release = lock["vanadium_release"]
        if not isinstance(release, dict) or release.get("commit") != revision:
            raise ValueError("Vanadium release metadata must identify the pinned commit")
        tag = release.get("tag")
        match = VANADIUM_RELEASE_TAG.fullmatch(tag) if isinstance(tag, str) else None
        if not match:
            raise ValueError("Invalid Vanadium release tag in build-lock.json")
        # A shallow fetch by SHA often omits tags. Check the upstream tag's
        # recorded commit offline and verify the tag itself when it is present.
        if subprocess.check_output(git + ["tag", "--list", tag], text=True).strip():
            ref = f"refs/tags/{tag}^{{commit}}"
            target = subprocess.check_output(git + ["rev-parse", "--verify", ref],
                                             text=True).strip()
            if target != revision:
                raise ValueError(f"Vanadium release tag {tag} points to a different commit")
        versions.add(match[1])
    elif not versions:
        tags = subprocess.check_output(git + ["tag", "--points-at", revision], text=True)
        versions = {match[1] for tag in tags.splitlines()
                    if (match := VANADIUM_RELEASE_TAG.fullmatch(tag))}

    if not versions:
        raise ValueError("Add the upstream vanadium_release tag and commit to build-lock.json")
    if versions != {lock["chromium_version"]}:
        raise ValueError("Vanadium/Chromium versions differ: "
                         f'{", ".join(sorted(versions))} vs {lock["chromium_version"]}')


def validate_inputs(arch: str = "arm64") -> dict:
    cpu = target_cpu(arch)
    lock = json.loads((ROOT / "build-lock.json").read_text())
    validate_release_revision(lock)
    filter_lists = lock.get("filter_lists")
    if not isinstance(filter_lists, list) or not filter_lists:
        raise ValueError("Filter lists are not pinned")
    names = set()
    for entry in filter_lists:
        required = {"name", "url", "sha256"}
        if not required.issubset(entry) or not set(entry).issubset(
            required | {"strip_volatile_headers"}
        ):
            raise ValueError(
                "Each filter-list pin must contain name, url and sha256 only, "
                "with optional strip_volatile_headers"
            )
        if entry["name"] in names:
            raise ValueError(f'Duplicate filter-list pin: {entry["name"]}')
        names.add(entry["name"])
        if not entry["url"].startswith("https://"):
            raise ValueError(f'Filter-list URL must use HTTPS: {entry["url"]}')
        if re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) is None:
            raise ValueError(f'Invalid filter-list SHA-256: {entry["name"]}')
        if not isinstance(entry.get("strip_volatile_headers", False), bool):
            raise ValueError(
                f'Invalid strip_volatile_headers flag: {entry["name"]}'
            )
    validate_vanadium(lock)
    der = load_root()
    if (ROOT / "chromium_overlay/net/cert/titanium_ru_root.h").read_text() != root_header(der):
        raise ValueError("Root header differs from the pinned certificate")
    validate_intermediate_header()
    args = render_gn_args(cpu)
    for required in [f'target_cpu = "{cpu}"', 'target_os = "android"',
                     'enable_android_secondary_abi = false', 'is_desktop_android = true',
                     f'chrome_public_manifest_package = "{lock["application_id"]}"']:
        if required not in args:
            raise ValueError(f"Required build argument missing: {required}")
    return lock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs-only", action="store_true")
    parser.add_argument("--arch", type=target_cpu, default="arm64")
    args = parser.parse_args()
    lock = validate_inputs(args.arch)
    print(f'Inputs verified: Chromium {lock["chromium_version"]}, '
          f'{TARGET_ABIS[args.arch]} ({args.arch}), extensions enabled')
    print(f'Russian root DER SHA-256: {hashlib.sha256(load_root()).hexdigest()}')
    if not args.inputs_only:
        free = shutil.disk_usage(ROOT).free / (1024 ** 3)
        if free < 100:
            raise SystemExit(
                f"Full Chromium build blocked: {free:.1f} GiB free; at least 100 GiB required. "
                "Use a dedicated Linux runner with sufficient disk space."
            )


if __name__ == "__main__":
    main()
