"""Read the same pinned Vanadium patches used by prepare_chromium.sh."""

import io
import json
from pathlib import PurePosixPath
import subprocess
import tarfile


def pinned_vanadium_patches(root, pattern="*.patch"):
    revision = json.loads((root / "build-lock.json").read_text())["vanadium_commit"]
    data = subprocess.check_output([
        "git", "-C", str(root / "vanadium"), "archive", revision,
        "--", f":(glob)patches/{pattern}",
    ])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members = sorted(archive.getmembers(), key=lambda member: member.name)
        for member in members:
            if member.isfile():
                with archive.extractfile(member) as patch:
                    yield PurePosixPath(member.name).name, patch.read().decode("utf-8")
