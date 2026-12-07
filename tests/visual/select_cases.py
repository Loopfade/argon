#!/usr/bin/env python3
"""Select case IDs in plan order, without inheriting historical PASS."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess

from publish_dashboard import catalog_index, validate_report
from android_cases import CASES as ANDROID_ADAPTERS
from settings_search_index import resolve_search_upgrade

ROOT = Path(__file__).resolve().parents[2]
ADAPTERS = {"PWA-001": "maestro", "PWA-002": "partial", "PWA-003": "maestro",
            "WEB-001": "playwright", "WEB-002": "playwright",
            **dict.fromkeys(ANDROID_ADAPTERS, "android")}


def tokens(value):
    return [x for x in re.split(r"[\s,;]+", value.strip()) if x]


def select(catalog, plan, mode, explicit=(), previous=(), changed=()):
    by_id = catalog_index(catalog, plan)
    ordered = [key for s in plan["stages"] for key in s["case_ids"]]
    reasons = {}
    if mode == "full":
        chosen = set(ordered)
    elif mode == "p0":
        chosen = {key for key, c in by_id.items() if c["priority"] == "P0"}
    elif mode == "targeted":
        if not explicit or set(explicit) - by_id.keys():
            raise ValueError("Provide known active case IDs")
        chosen = set(explicit)
    elif mode == "failed":
        if not previous:
            raise ValueError("Provide previous report IDs")
        chosen = {row["case_id"] for report in previous for row in report["results"]
                  if row["status"] in {"FAIL", "NOT_RUN"} or
                  (row.get("diagnostics") or {}).get("status") in {"ERROR", "WARNING"}}
        retired = {r["id"]: r["replaced_by"] for r in catalog.get("retired_cases", [])}
        for old in list(chosen - by_id.keys()):
            if old not in retired or not set(retired[old]) <= by_id.keys():
                raise ValueError("Unknown historical case: " + old)
            chosen.remove(old)
            chosen.update(retired[old])
    elif mode == "changed":
        chosen = set()
        for path in changed:
            direct = {key for key,c in by_id.items() if path in c["sources"]}
            name = path.lower().replace('-', '_')
            groups = set()
            for terms, prefixes in [
                (("homepage", "argon_home", "bookmark"), ("HOME", "BM", "EXIT", "SITE", "THEME")),
                (("user_agent", "useragent", "desktop_site", "desktopsite", "viewport"), ("UA", "SITE", "PWA", "CA")),
                (("background_playback", "backgroundplayback", "media"), ("MEDIA", "EXIT")),
                (("external_navigation", "externalnavigation"), ("NAV", "SEARCH", "LIST", "SITE")),
                (("certificate", "scoped_ca", "argon_ca"), ("CA", "SITE", "LIST", "SEARCH")),
                (("exit", "browsing_data", "browsingdata"), ("EXIT", "CLEAR", "HOME")),
                (("webapp", "pwa", "webapk"), ("PWA", "SEARCH", "LIST")),
                (("settings", "search"), ("SEARCH", "LIST")),
                (("dashboard", "index.html"), ("WEB",)),
                (("extension",), ("EXT",)),
                (("theme", "dark"), ("THEME", "HOME", "PWA")),
            ]:
                if any(term in name for term in terms):
                    groups.update(prefixes)
            matches = direct | {key for key in by_id if key.split("-")[0] in groups}
            if not matches or path.startswith(("patches/", "vanadium/", "tests/visual/", ".github/")) or path in {"build-lock.json", "args.gn", ".gclient", ".gitmodules"}:
                matches = set(ordered)
            for key in matches:
                reasons.setdefault(key, []).append(path)
            chosen |= matches
        if not changed:
            raise ValueError("Changed mode requires a nonempty verified diff")
    else:
        raise ValueError("Unknown mode")
    if not chosen:
        raise ValueError("No cases selected")
    return {"mode": mode, "profile": mode if mode in {"full", "p0"} else "targeted",
            "case_ids": [key for key in ordered if key in chosen],
            "reasons": reasons, "previous_report_ids": [r["report_id"] for r in previous],
            "unsupported": [key for key in ordered if key in chosen and key not in ADAPTERS]}


def api(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", "repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path], text=True))


def load_previous(ids, pr):
    reports = []
    for rid in ids:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}", rid):
            raise ValueError("Invalid report ID")
        data = api("contents/visual-reports/" + rid + ".json?ref=dashboard")
        if data.get("size", 0) > 2_000_000:
            raise ValueError("Oversized previous report")
        if data.get("encoding") == "base64" and data.get("content"):
            raw = base64.b64decode(data["content"])
        else:
            raw = subprocess.check_output(["gh", "api", "-H", "Accept: application/vnd.github.raw+json",
                                           "repos/" + os.environ["GITHUB_REPOSITORY"] + "/contents/visual-reports/" + rid + ".json?ref=dashboard"])
        if len(raw) > 2_000_000:
            raise ValueError("Oversized previous report")
        r = validate_report(json.loads(raw), rid)
        if r["pr_number"] != pr:
            raise ValueError("Previous report belongs to another PR")
        reports.append(r)
    return reports


def compare_files(candidate, baseline):
    sha = candidate["source_sha"]
    base = baseline["source_sha"] if baseline else None
    if not base:
        raise ValueError("Changed mode requires baseline_run_id (exact old source)")
    data = api(f"compare/{base}...{sha}")
    files = data.get("files", [])
    if len(files) >= 300 or data.get("status") not in {"ahead", "identical"}:
        return None
    return files


def paths_from_compare(files):
    if files is None:
        return ["__full_diff_required__"]
    return sorted({name for f in files for name in (f["filename"], f.get("previous_filename")) if name})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--cases", default="")
    parser.add_argument("--previous", default="")
    a = parser.parse_args()
    identity = json.loads((a.root / "identity.json").read_text())
    candidate = identity["candidate"]
    catalog = json.loads((ROOT / "tests/visual/cases.json").read_text())
    plan = json.loads((ROOT / "tests/visual/plan.json").read_text())
    previous = load_previous(tokens(a.previous), candidate["pr_number"]) if a.mode == "failed" else []
    baseline = identity.get("baseline")
    files = compare_files(candidate, baseline) if a.mode == "changed" else None
    changed = paths_from_compare(files) if a.mode == "changed" else []
    selected = select(catalog, plan, a.mode, tokens(a.cases), previous, changed)
    if "SEARCH-003" in selected["case_ids"] and baseline:
        selected["search_upgrade_index"] = None
        try:
            if a.mode != "changed":
                files = compare_files(candidate, baseline)
            if files is not None:
                selected["search_upgrade_index"] = resolve_search_upgrade(
                    api, baseline["source_sha"], candidate["source_sha"], files)
        except (ValueError, subprocess.CalledProcessError):
            # APK selection and the other cases do not depend on the comparison.
            pass
    (a.root / "selection.json").write_text(json.dumps(selected, ensure_ascii=False, indent=2) + "\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        out.write(f"\n## Профиль {a.mode}\n\nВыбрано {len(selected['case_ids'])} кейсов; без адаптера: {len(selected['unsupported'])}.\n\n")
        out.write(", ".join(selected["case_ids"]) + "\n")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        executable = set(selected["case_ids"]) & ADAPTERS.keys()
        for target in ("android", "browser"):
            has_adapter = any(c["id"] in executable and c["target"] == target for c in catalog["cases"])
            out.write(f"{target}={'true' if has_adapter else 'false'}\n")


if __name__ == "__main__":
    main()
