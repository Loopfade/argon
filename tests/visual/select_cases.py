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
from regression_resume import DISCONTINUED, catalog_inputs

ROOT = Path(__file__).resolve().parents[2]
ADAPTERS = {"PWA-001": "maestro", "PWA-002": "partial",
            "WEB-001": "playwright", "WEB-002": "playwright",
            **dict.fromkeys(ANDROID_ADAPTERS, "android")}


def tokens(value):
    return [x for x in re.split(r"[\s,;]+", value.strip()) if x]


def select(catalog, plan, mode, explicit=(), previous=(), changed=(), scope="all"):
    by_id = catalog_index(catalog, plan)
    historical = bool(DISCONTINUED & by_id.keys())
    by_id = {key: case for key, case in by_id.items() if key not in DISCONTINUED}
    ordered = [key for s in plan["stages"] for key in s["case_ids"] if key in by_id]
    reasons = {}
    fallback = None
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
        chosen -= DISCONTINUED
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
                (("homepage", "argon_home", "bookmark", "toolbar", "omnibox"), ("HOME", "BM", "EXIT", "SITE", "THEME")),
                (("user_agent", "useragent", "desktop_site", "desktopsite", "viewport"), ("UA", "SITE", "PWA", "CA")),
                (("background_playback", "backgroundplayback", "media"), ("MEDIA", "EXIT")),
                (("external_navigation", "externalnavigation"), ("NAV", "SEARCH", "LIST", "SITE")),
                (("certificate", "scoped_ca", "argon_ca"), ("CA", "SITE", "LIST", "SEARCH")),
                (("exit", "browsing_data", "browsingdata"), ("EXIT", "CLEAR", "HOME")),
                (("webapp", "pwa", "webapk"), ("PWA", "SEARCH", "LIST")),
                (("settings", "search", "dialog"), ("SEARCH", "LIST")),
                (("toolbar_pinning",), ("SEARCH",)),
                (("dashboard", "index.html"), ("WEB",)),
                (("extension",), ("EXT",)),
                (("startup", "argon_home", "argonhome", "homepage", "tab_restore", "session_restore",
                  "android_ui", "extension", "exit"), ("START",)),
                (("theme", "dark"), ("THEME", "HOME", "PWA")),
            ]:
                if any(term in name for term in terms):
                    groups.update(prefixes)
            # Keep expensive cross-component checks explicit instead of selecting all EXT cases.
            if any(term in name for term in ("homepage", "argon_home", "bookmark", "toolbar", "omnibox", "extension")):
                direct.update({"EXT-005"} & by_id.keys())
            if any(term in name for term in ("settings", "search", "dialog", "bookmark",
                                              "certificate", "scoped_ca", "argon_ca",
                                              "user_agent", "useragent", "background_playback",
                                              "backgroundplayback", "external_navigation", "externalnavigation")):
                direct.update({"DIALOG-001"} & by_id.keys())
            matches = direct | {key for key in by_id if key.split("-")[0] in groups}
            if not matches or path.startswith(("patches/", "vanadium/", "tests/visual/", ".github/")) or path in {"build-lock.json", "args.gn", ".gclient", ".gitmodules"}:
                matches = set(ordered)
                fallback = "Shared or unmapped change; full regression selected"
            for key in matches:
                reasons.setdefault(key, []).append(path)
            chosen |= matches
        if not changed:
            raise ValueError("Changed mode requires a nonempty verified diff")
        if fallback:
            mode = "full"
    else:
        raise ValueError("Unknown mode")
    if scope not in {"all", "android"}:
        raise ValueError("Unknown selection scope")
    if scope == "android":
        if mode == "targeted" and any(by_id[key]["target"] != "android" for key in chosen):
            raise ValueError("Browser cases must be run independently of APK regression")
        chosen = {key for key in chosen if by_id[key]["target"] == "android"}
        if not chosen and mode == "changed":
            # The identified impact is browser-only. Keep a small APK smoke
            # profile separate; never report browser checks as APK checks.
            mode = "p0"
            fallback = "Only browser areas matched; separate Android P0 smoke selected"
            chosen = {key for key, c in by_id.items()
                      if c["target"] == "android" and c["priority"] == "P0"}
    if not chosen:
        raise ValueError("No cases selected")
    # A subset of a pinned historical catalog cannot be reported as its full profile.
    profile = mode if not historical and mode in {"full", "p0"} else "targeted"
    return {"mode": mode, "scope": scope, "profile": profile,
            "case_ids": [key for key in ordered if key in chosen],
            **({"fallback_reason": fallback} if fallback else {}),
            "reasons": {key: paths for key, paths in reasons.items() if key in chosen}, "previous_report_ids": [r["report_id"] for r in previous],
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


def exact_git_diff(base, sha, *, root=ROOT):
    """Compare two pinned trees, not a merge-base diff of rewritten history."""
    if any(not re.fullmatch(r"[a-f0-9]{40}", value or "") for value in (base, sha)):
        raise ValueError("Invalid source revision")
    git = ["git", "-C", str(root), "--literal-pathspecs"]
    missing = [ref for ref in (base, sha) if subprocess.run(
        git + ["cat-file", "-e", ref + "^{commit}"], capture_output=True).returncode]
    if missing:
        subprocess.run(git + ["fetch", "--no-tags", "--no-recurse-submodules", "--depth=1",
                              "origin", *dict.fromkeys(missing)], check=True, timeout=180)
    args = ["diff", "--no-renames", "--no-ext-diff", "--no-textconv"]
    raw = subprocess.check_output(git + args + ["--name-status", "-z", base, sha, "--"],
                                  timeout=60).decode("utf-8").split("\0")
    # git -z emits status, path, status, path, with a final NUL.
    if raw[-1] != "" or len(raw[:-1]) % 2:
        raise ValueError("Invalid exact tree diff")
    rows = []
    for status, path in zip(raw[:-1:2], raw[1:-1:2]):
        kinds = {"A": "added", "D": "removed", "M": "modified", "T": "modified"}
        if status not in kinds or not path:
            raise ValueError("Unsupported exact tree diff entry")
        row = {"filename": path, "status": kinds[status]}
        if path.startswith(("scripts/apply_", "patches/", "chromium_overlay/")) and path.endswith(
                (".py", ".patch", ".java", ".xml")):
            row["patch"] = subprocess.check_output(
                git + args + [base, sha, "--", path], text=True, timeout=60)
        rows.append(row)
    return rows


def compare_files(candidate, baseline):
    sha = candidate["source_sha"]
    base = baseline["source_sha"] if baseline else None
    if not base:
        raise ValueError("Changed mode requires baseline_run_id (exact old source)")
    data = api(f"compare/{base}...{sha}")
    files = data.get("files", [])
    if data.get("status") in {"diverged", "behind"}:
        return exact_git_diff(base, sha)
    if len(files) >= 300 or data.get("status") not in {"ahead", "identical"}:
        return None
    return files


def paths_from_compare(files):
    if files is None:
        return ["__full_diff_required__"]
    return sorted({name for f in files for name in (f["filename"], f.get("previous_filename")) if name})


def auto_previous(pr, catalog, scope, *, before=None, required_ids=None):
    # Published report IDs are untrusted names, not executable paths.
    rows = api("contents/visual-reports?ref=dashboard")
    if not isinstance(rows, list) or len(rows) >= 1000:
        raise ValueError("Cannot determine complete report inventory; specify previous_reports")
    groups = {}
    for row in rows:
        match = re.fullmatch(r"regression-([1-9][0-9]*)-([1-9][0-9]*)-(android|browser)\.json", row.get("name", ""))
        if match and row.get("type") == "file":
            run, attempt, target = match.groups()
            if scope == "all" or target == scope:
                groups.setdefault((int(run), int(attempt)), []).append(row["name"][:-5])
    known = {c["id"]: c for c in catalog["cases"]}
    inspected = 0
    for (run, attempt), ids in sorted(groups.items(), reverse=True):
        if before and (run, attempt) >= before:
            continue
        # Bound optional PR comparisons without limiting failed-mode selection.
        if before and inspected >= 20:
            break
        inspected += 1
        try:
            reports = load_previous(sorted(ids), pr)
            if required_ids and not required_ids <= {row["case_id"] for report in reports for row in report["results"]}:
                continue
            meta = api(f"actions/runs/{run}/attempts/{attempt}")
            if (meta["status"] != "completed"
                    or meta["path"].split("@", 1)[0] != ".github/workflows/visual-regression.yml"):
                continue
            compatible = True
            for report in reports:
                old = {c["id"]: c for c in report["catalog"]["cases"]}
                for row in report["results"]:
                    key = row["case_id"]
                    if key in DISCONTINUED:
                        continue
                    if key not in known or any(old[key][field] != known[key][field]
                            for field in ("target", "steps", "expected", "preconditions")):
                        compatible = False
            if compatible:
                return reports
        except (ValueError, KeyError, OSError, subprocess.CalledProcessError):
            continue
    raise ValueError("No compatible completed published regression report for this PR")


def changed_selection(candidate, baseline):
    if not baseline:
        return None, "No verified baseline; full regression selected"
    try:
        files = compare_files(candidate, baseline)
    except (ValueError, OSError, subprocess.SubprocessError, KeyError):
        return None, "Comparison unavailable; full regression selected"
    if not files:
        return None, "Empty or incomplete comparison; full regression selected"
    return files, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--cases", default="")
    parser.add_argument("--previous", default="")
    parser.add_argument("--scope", choices=("all", "android"), default="all")
    a = parser.parse_args()
    identity = json.loads((a.root / "identity.json").read_text())
    candidate = identity["candidate"]
    revision = os.environ.get("ARGON_CATALOG_SHA")
    catalog, plan = catalog_inputs(revision)
    remote = revision is not None and revision != os.environ.get("GITHUB_SHA")
    previous = []
    if a.mode == "failed":
        previous = (load_previous(tokens(a.previous), candidate["pr_number"]) if tokens(a.previous)
                    else auto_previous(candidate["pr_number"], catalog, a.scope))
    baseline = identity.get("baseline")
    files, fallback = changed_selection(candidate, baseline) if a.mode == "changed" else (None, None)
    changed = paths_from_compare(files) if a.mode == "changed" else []
    mode = "full" if fallback else a.mode
    selected = select(catalog, plan, mode, tokens(a.cases), previous, changed, a.scope)
    if remote:
        # The controller cannot infer adapter support from its own imports.
        # Let the checked-out runner and its report classify unsupported IDs.
        selected.pop("unsupported")
    if fallback:
        selected["fallback_reason"] = fallback
    fallback = selected.get("fallback_reason")
    (a.root / "selection.json").write_text(json.dumps(selected, ensure_ascii=False, indent=2) + "\n")
    coverage = "Адаптеры проверит закреплённый раннер." if remote else f"Без адаптера — {len(selected['unsupported'])}."
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        out.write(f"\n## Профиль {selected['mode']} / {a.scope}\n\nВыбрано {len(selected['case_ids'])} кейсов. {coverage}\n\n")
        if fallback:
            out.write(f"Причина изменения профиля changed: {fallback}.\n\n")
        if previous:
            out.write("Предыдущие отчёты: " + ", ".join(r["report_id"] for r in previous) + "\n\n")
        out.write(", ".join(selected["case_ids"]) + "\n")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        executable = set(selected["case_ids"])
        if not remote:
            executable.intersection_update(ADAPTERS)
        for target in ("android", "browser"):
            has_adapter = any(c["id"] in executable and c["target"] == target for c in catalog["cases"])
            out.write(f"{target}={'true' if has_adapter else 'false'}\n")


if __name__ == "__main__":
    main()
