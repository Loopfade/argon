"""Set/read the position in an isolated upgrade test profile, never a personal profile."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from android_adapter import Android
from android_evidence import AndroidEvidence
from android_omnibox import select_position
from toolbar_matrix import POSITIONS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("position", choices=POSITIONS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    folder = args.output.parent / args.output.stem
    device = Android(SimpleNamespace(dir=folder, capture=AndroidEvidence(folder / "evidence")), "PWA-003")
    try:
        device.browser_toolbar()
        select_position(device, args.position, select=not args.verify_only)
        args.output.write_text(json.dumps({"position": args.position, "verified": True}) + "\n")
    finally:
        device.close()


if __name__ == "__main__":
    main()
