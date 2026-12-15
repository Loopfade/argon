#!/usr/bin/env python3
"""Publish a static, read-only visual test dashboard from explicit reports."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit

from toolbar_matrix import POSITIONS

HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}")
STATUSES = {"PASS", "FAIL", "NOT_RUN"}
CONDITIONAL_NOT_RUN_REASONS = {"PRECONDITION", "MANUAL_REVIEW", "DEPENDENCY"}
NOT_RUN_REASONS = CONDITIONAL_NOT_RUN_REASONS | {"MISSING_RESULT"}
TOOLS = {"android-mcp", "browser-mcp", "maestro", "playwright", "host"}
ARCHES = {"arm64-v8a", "armeabi-v7a", "x86_64", "x86"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def string(value):
    return isinstance(value, str) and bool(value.strip())


def positive(value):
    return type(value) is int and value > 0


def hex_value(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def catalog_index(catalog, plan):
    require(catalog["schema_version"] == 1 and plan["schema_version"] == 1,
            "Unsupported catalog/plan version")
    if "android_toolbar_positions" in plan:
        require(plan["android_toolbar_positions"] == list(POSITIONS), "Invalid Android toolbar matrix")
    cases = catalog["cases"]
    by_id = {}
    for case in cases:
        key = case["id"]
        require(string(key) and key not in by_id, "Invalid/duplicate case ID")
        require(case["target"] in {"android", "browser"} and
                case["priority"] in {"P0", "P1", "P2"}, "Invalid case classification")
        require(string(case["title"]) and string(case["preconditions"]) and
                all(string(s) for s in case["steps"]) and case["steps"] and
                all(string(s) for s in case["expected"]) and case["expected"],
                "Incomplete case definition")
        by_id[key] = case
    ordered = []
    stage_ids = set()
    for stage in plan["stages"]:
        require(string(stage["id"]) and stage["id"] not in stage_ids and
                string(stage["title"]), "Invalid/duplicate stage")
        stage_ids.add(stage["id"])
        for key in stage["case_ids"]:
            require(key in by_id and by_id[key]["target"] == stage["target"],
                    "Unknown case or target mismatch in plan")
            ordered.append(key)
    require(len(ordered) == len(by_id) and set(ordered) == set(by_id),
            "Plan must include every case exactly once")
    return by_id


def validate_observations(rows, size, label):
    require(isinstance(rows, list) and len(rows) == size, f"Incomplete {label}")
    require(sorted(r["number"] for r in rows) == list(range(1, size + 1)),
            f"Invalid {label} numbering")
    for row in rows:
        require(row["status"] in STATUSES and string(row["actual"]),
                f"Invalid {label} observation")
        links = row.get("artifacts", [])
        require(isinstance(links, list), "Invalid artifacts")
        for link in links:
            require(string(link), "Invalid artifact URL")
            url = urlsplit(link)
            require(url.scheme == "https" and url.netloc and not url.username
                    and not url.password, "Only HTTPS artifact URLs are allowed")


DIAG_STATES = {"CLEAN", "WARNING", "ERROR", "NOT_ANALYZED", "NO_DATA"}


def validate_diag(diag, step_count=None):
    status, coverage = diag["status"], diag["coverage"]
    require(status in DIAG_STATES and coverage in {"COMPLETE", "PARTIAL", "NONE"}
            and string(diag["summary"]), "Invalid diagnostics")
    links = diag["artifacts"]
    require(isinstance(links, list), "Invalid diagnostic artifacts")
    for link in links:
        require(string(link), "Missing artifact link")
        url = urlsplit(link)
        require(url.scheme == "https" and url.netloc and not url.username
                and not url.password, "Invalid diagnostic artifact link")
    findings = diag["findings"]
    require(isinstance(findings, list), "Invalid findings")
    reviewed = status in {"CLEAN", "WARNING", "ERROR"}
    if reviewed:
        require(string(diag.get("reviewer")) and bool(links) and coverage != "NONE",
                "Reviewed diagnostics require analyst and evidence")
        require(datetime.fromisoformat(diag["reviewed_at"].replace("Z", "+00:00")).tzinfo is not None,
                "Missing review timezone")
    else:
        require(not findings, "Unreviewed findings cannot be classified")
        require((status == "NO_DATA") == (coverage == "NONE"),
                "No data must be distinguished from no review")
    window = diag.get("window")
    if step_count is not None and coverage == "COMPLETE":
        require(window is not None, "Complete case coverage requires marked interval")
    if window is not None:
        require(coverage != "NONE" and string(window["source"]) and
                positive(window["start_line"]) and positive(window["end_line"]) and
                window["start_line"] < window["end_line"], "Invalid diagnostic interval")
        start = datetime.fromisoformat(window["started_at"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(window["ended_at"].replace("Z", "+00:00"))
        require(start.tzinfo is not None and end.tzinfo is not None and start <= end,
                "Invalid diagnostic timestamps")
    for finding in findings:
        require(finding["classification"] in {"EXPECTED", "DEFECT", "UNRELATED", "UNRESOLVED"}
                and finding["severity"] in {"INFO", "WARNING", "ERROR"}
                and all(string(finding[k]) for k in ("category", "summary", "rationale", "source"))
                and positive(finding["line_start"]) and positive(finding["line_end"])
                and finding["line_start"] <= finding["line_end"], "Invalid finding")
        require(finding.get("step") is None or
                (step_count is not None and positive(finding["step"]) and finding["step"] <= step_count),
                "Invalid finding step")
        require(finding["artifact"] in links, "Finding must reference evidence")
        if window and window["source"] == finding["source"]:
            require(window["start_line"] <= finding["line_start"] <= finding["line_end"] <= window["end_line"],
                    "Finding outside case interval")
    if reviewed:
        error = any(f["classification"] == "DEFECT" and f["severity"] == "ERROR" for f in findings)
        warning = coverage != "COMPLETE" or any(f["classification"] in {"DEFECT", "UNRESOLVED"} for f in findings)
        require(status == ("ERROR" if error else "WARNING" if warning else "CLEAN"),
                "Diagnostic verdict contradicts findings")


def validate_report(report, report_id):
    require(report["schema_version"] in {1, 2} and report["report_id"] == report_id
            and IDENT.fullmatch(report_id), "Invalid report identity/version")
    require(hex_value(report["source_sha"], HEX40), "Missing exact source SHA")
    date = datetime.fromisoformat(report["created_at"].replace("Z", "+00:00"))
    require(date.tzinfo is not None, "Timestamp must include timezone")
    target, tool = report["target"], report["tool"]
    require(target in {"android", "browser"} and tool in TOOLS,
            "Invalid target or tool")
    require(not (tool in {"android-mcp", "maestro"} and target != "android")
            and not (tool in {"browser-mcp", "playwright"} and target != "browser"),
            "Tool does not match target")
    require(string(report["environment"]), "Missing environment")
    require(report.get("pr_number") is None or positive(report["pr_number"]), "Invalid PR")
    run, attempt = report.get("build_run_id"), report.get("build_attempt")
    require((run is None and attempt is None) or (positive(run) and positive(attempt)),
            "Run and attempt must be specified together")
    if target == "android" and tool != "host":
        require(positive(run) and positive(attempt) and report.get("apk_arch") in ARCHES
                and hex_value(report.get("apk_sha256"), HEX64), "Missing exact APK identity")
    else:
        require(report.get("apk_arch") is None and report.get("apk_sha256") is None,
                "Non-APK checks cannot claim APK identity")
    require(report.get("baseline_source_sha") is None or
            hex_value(report["baseline_source_sha"], HEX40), "Invalid baseline SHA")
    catalog = catalog_index(report["catalog"], report["plan"])
    profile = report["profile"]
    require(profile in {"full", "p0", "targeted"}, "Invalid profile")
    results = report["results"]
    require(isinstance(results, list) and results, "No selected cases")
    seen = set()
    if report["schema_version"] == 2:
        validate_diag(report["diagnostics"])
        require(hex_value(report["catalog_sha"], HEX40), "Missing catalog revision")
    for result in results:
        key = result["case_id"]
        require(key in catalog and key not in seen and catalog[key]["target"] == target,
                "Unknown/duplicate case or target mismatch")
        seen.add(key)
        case = catalog[key]
        if report["schema_version"] == 2:
            validate_diag(result["diagnostics"], len(case["steps"]))
        reason = result.get("failure_reason")
        if reason is not None:
            require(reason["category"] in {"PRODUCT_BUG", "TEST_BUG", "ENVIRONMENT", "EXTERNAL", "FLAKY", "UNSUPPORTED", "UNKNOWN"}
                    and type(reason["reviewed"]) is bool and string(reason["summary"]), "Invalid failure reason")
            require(reason["reviewed"] or reason["category"] in {"UNKNOWN", "UNSUPPORTED"}, "Unreviewed causal claim")
            if reason["reviewed"]:
                require(string(reason.get("reviewer")), "Missing failure reviewer")
        evidence = result.get("evidence")
        if evidence is not None:
            require(string(evidence["artifact_name"]) and string(evidence["run_url"])
                    and urlsplit(evidence["run_url"]).scheme == "https"
                    and bool(urlsplit(evidence["run_url"]).netloc)
                    and isinstance(evidence["files"], list) and len(evidence["files"]) <= 250
                    and type(evidence["truncated"]) is bool, "Invalid evidence index")
            for item in evidence["files"]:
                path = item["path"]
                require(isinstance(path, str) and re.fullmatch(r"[A-Za-z0-9_./-]+", path)
                        and not path.startswith("/") and ".." not in path.split("/")
                        and item["kind"] in {"SCREENSHOT", "VIDEO", "XML", "DOM", "TRACE", "LOG", "MANIFEST"}
                        and positive(item["bytes"]), "Invalid evidence file")
        require(result["status"] in STATUSES and string(result["actual"]), "Invalid case status")
        if target == "android" and "android_toolbar_positions" in report["plan"]:
            variants = result.get("toolbar_positions")
            require(isinstance(variants, dict) and set(variants) == set(POSITIONS),
                    "Missing Android toolbar position result")
            for variant in variants.values():
                require(isinstance(variant, dict) and variant.get("status") in STATUSES
                        and string(variant.get("actual"))
                        and type(variant.get("position_verified")) is bool
                        and (variant["status"] != "PASS" or variant["position_verified"]),
                        "Invalid Android toolbar position result")
            states = [variant["status"] for variant in variants.values()]
            expected = "FAIL" if "FAIL" in states else "PASS" if all(s == "PASS" for s in states) else "NOT_RUN"
            require(result["status"] == expected, "Case status contradicts toolbar positions")
        if "not_run_reason" in result:
            omission = result["not_run_reason"]
            require(result["status"] == "NOT_RUN" and isinstance(omission, str)
                    and omission in NOT_RUN_REASONS, "Invalid NOT_RUN reason")
        validate_observations(result["steps"], len(case["steps"]), "steps")
        validate_observations(result["expectations"], len(case["expected"]), "expectations")
        states = [r["status"] for r in result["expectations"]]
        step_states = [r["status"] for r in result["steps"]]
        derived = ("FAIL" if "FAIL" in states else
                   "PASS" if all(s == "PASS" for s in states + step_states) else "NOT_RUN")
        require(result["status"] == derived, "Case status contradicts observations")
    if profile != "targeted":
        selected = {k for k, v in catalog.items() if v["target"] == target
                    and (profile == "full" or v["priority"] == "P0")}
        require(seen == selected, "Profile coverage is incomplete")
    return report


def build_index(snapshot):
    builds = []
    for item in snapshot.get("builds", []):
        run = item.get("run") or {}
        if not positive(run.get("id")):
            continue
        sha = item.get("source_sha")
        verified = item.get("source_verified") is True and hex_value(sha, HEX40)
        builds.append({
            "run_id": run["id"], "attempt": run.get("run_attempt") or 1,
            "run_number": run.get("run_number"), "source_sha": sha if verified else None,
            "source_verified": verified, "kind": item.get("kind"),
            "pr_number": item.get("pr_number"), "status": run.get("status"),
            "conclusion": run.get("conclusion"), "created_at": run.get("created_at"),
        })
    return builds


def collect_reports(directory):
    reports, errors = [], []
    if not directory.is_dir():
        return reports, errors
    for path in sorted(directory.glob("*.json")):
        try:
            require(path.is_file() and not path.is_symlink() and
                    path.stat().st_size <= 2_000_000, "Invalid report file")
            reports.append(validate_report(read_json(path), path.stem))
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            # Never silently turn a rejected report into passing coverage.
            errors.append({"file": path.name, "reason": str(exc)[:300]})
    reports.sort(key=lambda r: r["created_at"], reverse=True)
    return reports, errors


def collect_analysis_index(directory):
    """Expose only safe lookup keys, never the contents of diagnostic archives."""
    items = []
    if not directory.is_dir():
        return items
    for path in directory.glob("regression-*.json"):
        try:
            if path.is_symlink() or path.stat().st_size > 512_000 or not re.fullmatch(r"regression-[1-9]\d*-[1-9]\d*", path.stem):
                continue
            data = read_json(path)
            run, attempt = data["run_id"], data["run_attempt"]
            if (data["schema_version"] != 1 or not positive(run) or not positive(attempt)
                    or path.stem != f"regression-{run}-{attempt}" or data["summary_id"] != path.stem
                    or not positive(data["pr_number"]) or not positive(data["build_run_id"])
                    or not positive(data["build_attempt"])
                    or not isinstance(data["source_sha"], str)
                    or not re.fullmatch(r"[a-f0-9]{40}", data["source_sha"])):
                continue
            items.append({"id": path.stem, "run_id": run, "run_attempt": attempt,
                          "pr_number": data["pr_number"], "build_run_id": data["build_run_id"],
                          "build_attempt": data["build_attempt"], "source_sha": data["source_sha"],
                          **({"outcome": data["outcome"]} if data.get("outcome") in {"PASS", "FAIL", "ERROR", "INCOMPLETE"} else {})})
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            continue
    return sorted(items, key=lambda x: (x["run_id"], x["run_attempt"]), reverse=True)


def publish(source, site, reports, dashboard):
    catalog = read_json(source / "tests/visual/cases.json")
    plan = read_json(source / "tests/visual/plan.json")
    catalog_index(catalog, plan)
    accepted, errors = collect_reports(reports)
    snapshot = read_json(dashboard)
    data = {"schema_version": 1, "catalog": catalog, "plan": plan,
            "builds": build_index(snapshot), "reports": accepted, "errors": errors,
            "analysis_index": collect_analysis_index(reports.parent / "visual-analysis"),
            "snapshot_generated_at": snapshot.get("generated_at")}
    site.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / "tests/visual/dashboard.html", site / "visual-tests.html")
    (site / "visual-tests-data.json").write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    index = site / "index.html"
    html = index.read_text(encoding="utf-8")
    if 'href="visual-tests.html"' not in html:
        marker = '<div class="actions">'
        require(marker in html, "Dashboard header anchor not found")
        html = html.replace(marker, marker +
                            '<a class="button" href="visual-tests.html">Проверки</a>', 1)
        index.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "site", "reports", "dashboard"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    publish(args.source, args.site, args.reports, args.dashboard)
