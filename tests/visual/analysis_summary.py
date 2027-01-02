"""Small, safe triage index. No raw log excerpts, screenshots or video payloads."""
from collections import Counter
import json
from pathlib import Path
import re

from publish_dashboard import NOT_RUN_REASONS
from regression_resume import DISCONTINUED

CATEGORIES = {"CRASH", "ANR", "RENDERER", "TLS", "MEDIA", "WEB", "EXCEPTION", "GAP", "LEVEL"}
HIGH = {"CRASH", "ANR", "RENDERER", "GAP"}
STATES = {"PASS", "FAIL", "NOT_RUN"}
DIAGNOSTICS = {"CLEAN", "WARNING", "ERROR", "NOT_ANALYZED", "NO_DATA"}
REASONS = {"PRODUCT_BUG", "TEST_BUG", "ENVIRONMENT", "EXTERNAL", "FLAKY", "UNSUPPORTED", "UNKNOWN"}
KINDS = {"SCREENSHOT", "VIDEO", "XML", "DOM", "TRACE", "LOG", "MANIFEST"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value, n=40):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{" + str(n) + "}", value) is not None


def positive(value):
    return type(value) is int and value > 0


def log_hint(entries, start=None, end=None, coverage="NONE"):
    counts = Counter(c for e in entries for c in e["categories"] if c in CATEGORIES)
    # First show crash/ANR/renderer/gaps, then other events, in source order.
    ranked = sorted(entries, key=lambda e: (not bool(HIGH.intersection(e["categories"])), e["line"]))
    examples = [{"line": e["line"], "step": e.get("step"),
                 "categories": sorted(set(e["categories"]) & CATEGORIES)}
                for e in ranked[:8]]
    return {"start_line": start, "end_line": end, "coverage": coverage,
            "candidate_count": len(entries), "categories": dict(sorted(counts.items())),
            "examples": examples, "truncated": len(entries) > len(examples)}


def material_hint(evidence):
    files = evidence.get("files", [])
    counts = Counter(f["kind"] for f in files)
    def priority(f):
        p = f["path"].lower()
        return (0 if "failure" in p or "case-log" in p or "capture.json" in p
                else 1 if f["kind"] in {"VIDEO", "TRACE", "XML", "DOM"} else 2, p)
    return {"file_counts": dict(sorted(counts.items())),
            "paths": [{"kind": f["kind"], "path": f["path"], "bytes": f["bytes"]}
                      for f in sorted(files, key=priority)[:8]],
            "truncated": evidence.get("truncated", False) or len(files) > 8}


def case_hint(case, result, scope):
    reason = result.get("failure_reason") or {}
    hint = {"case_id": case["id"], "priority": case["priority"], "target": case["target"],
            "status": result["status"], "diagnostic_status": result["diagnostics"]["status"],
            "reason": reason.get("category"), "reviewed": reason.get("reviewed", False),
            "failed_expectations": [r["number"] for r in result["expectations"] if r["status"] == "FAIL"],
            "unverified_expectations": [r["number"] for r in result["expectations"] if r["status"] == "NOT_RUN"],
            "log": log_hint(scope.get("candidates", []), scope.get("start"), scope.get("end"),
                            scope.get("coverage", "NONE")),
            "materials": material_hint(result.get("evidence", {}))}
    if "not_run_reason" in result:
        hint["not_run_reason"] = result["not_run_reason"]
    return hint


def target_hint(target, report_id, selected, results, candidates, availability):
    rows = [case_hint(case, result, candidates["cases"].get(case["id"], {}))
            for case, result in zip(selected, results, strict=True)]
    return {"target": target, "report_id": report_id, "availability": availability,
            "counts": dict(Counter(r["status"] for r in rows)),
            "cases": rows,
            "outside_cases": log_hint(candidates.get("unassigned", [])),
            "marker_error_count": len(candidates.get("marker_errors", []))}


def regression_outcome(targets):
    rows = [row for target in targets for row in target["cases"]]
    if any(row["status"] == "FAIL" for row in rows):
        return "FAIL"
    if not rows or any(row["status"] == "NOT_RUN"
                       and row.get("not_run_reason") == "MISSING_RESULT"
                       and row.get("reason") != "UNSUPPORTED" for row in rows):
        return "ERROR"
    if any(row["status"] == "NOT_RUN" for row in rows):
        return "INCOMPLETE"
    return "PASS"


def build_summary(identity, catalog_sha, selection, targets, run_id, attempt, run_url):
    c = identity["candidate"]
    return {"schema_version": 1, "summary_id": f"regression-{run_id}-{attempt}",
            "run_id": int(run_id), "run_attempt": int(attempt), "run_url": run_url,
            "pr_number": c["pr_number"], "source_sha": c["source_sha"], "catalog_sha": catalog_sha,
            "build_run_id": c["build_run_id"], "build_attempt": c["build_attempt"],
            "apk_sha256": c["apk_sha256"], "apk_arch": c["apk_arch"],
            "apk_artifact_id": c["apk_artifact_id"], "mode": selection["mode"],
            "selected_ids": selection["case_ids"],
            **({"scope": selection["scope"]} if selection.get("scope") == "android" else {}),
            "diagnostics_artifact": f"Argon-regression-diagnostics-{attempt}",
            "summary_artifact": f"Argon-regression-analysis-{attempt}",
            "targets": targets, "outcome": regression_outcome(targets),
            "analysis_state": "NOT_REVIEWED"}


def validate_summary(summary, reports, catalog, *, run_id, attempt, pr, source_sha, build_run_id, catalog_sha, repository, server):
    """Check all published pointers and verdicts against trusted definitions and reports."""
    require(summary["schema_version"] == 1 and summary["summary_id"] == f"regression-{run_id}-{attempt}"
            and summary["run_id"] == int(run_id) and summary["run_attempt"] == int(attempt)
            and summary["pr_number"] == pr and summary["source_sha"] == source_sha
            and summary["build_run_id"] == build_run_id and summary["catalog_sha"] == catalog_sha,
            "Summary identity mismatch")
    require(digest(summary["source_sha"]) and digest(summary["catalog_sha"])
            and digest(summary["apk_sha256"], 64) and summary["apk_arch"] == "arm64-v8a"
            and positive(summary["build_attempt"]) and positive(summary["apk_artifact_id"]),
            "Invalid APK identity")
    require(summary["run_url"] == f"{server}/{repository}/actions/runs/{run_id}"
            and summary["diagnostics_artifact"] == f"Argon-regression-diagnostics-{attempt}"
            and summary["summary_artifact"] == f"Argon-regression-analysis-{attempt}"
            and summary["analysis_state"] == "NOT_REVIEWED", "Invalid summary reference")
    require(summary["mode"] in {"full", "p0", "targeted", "failed", "changed"}, "Invalid mode")
    known = {c["id"]: c for c in catalog["cases"]}
    ids = summary["selected_ids"]
    require(isinstance(ids, list) and bool(ids) and len(ids) == len(set(ids)) and set(ids) <= known.keys(), "Invalid selection")
    scope = summary.get("scope", "all")
    require(scope in {"all", "android"}, "Invalid scope")
    require(scope == "all" or all(known[key]["target"] == scope for key in ids), "Selection outside scope")
    if summary["mode"] in {"full", "p0"}:
        expected = {c["id"] for c in catalog["cases"]
                            if (scope == "all" or c["target"] == scope)
                            and (summary["mode"] == "full" or c["priority"] == "P0")}
        require(set(ids) in (expected, expected - DISCONTINUED), "Incomplete profile")
    report_map = {r["report_id"]: r for r in reports}
    found, seen, targets = set(), set(), set()

    def check_hint(h):
        require(set(h) == {"start_line", "end_line", "coverage", "candidate_count", "categories", "examples", "truncated"},
                "Invalid hint fields")
        require(h["coverage"] in {"NONE", "PARTIAL", "COMPLETE"} and type(h["candidate_count"]) is int and h["candidate_count"] >= 0
                and all(k in CATEGORIES and positive(v) and v <= h["candidate_count"] for k,v in h["categories"].items())
                and len(h["examples"]) <= min(8, h["candidate_count"]) and type(h["truncated"]) is bool,
                "Invalid log hint")
        require(all(v is None or positive(v) for v in (h["start_line"], h["end_line"])), "Invalid line range")
        for e in h["examples"]:
            require(set(e) == {"line", "step", "categories"} and positive(e["line"])
                    and (e["step"] is None or positive(e["step"])) and set(e["categories"]) <= CATEGORIES, "Invalid log pointer")

    for t in summary["targets"]:
        target = t["target"]
        require(target in {"android", "browser"} and target not in targets, "Duplicate or unknown target")
        targets.add(target)
        rid = t["report_id"]
        r = report_map.get(rid)
        require(t["availability"] in {"REPORT_READY", "APK_NOT_INSTALLED", "EXECUTOR_NOT_STARTED"}, "Invalid target availability")
        require((r is not None) == (t["availability"] == "REPORT_READY"), "Missing target report")
        if r:
            require(r["target"] == target and r["build_attempt"] == summary["build_attempt"], "Target mismatch")
            if target == "android":
                require(r["apk_sha256"] == summary["apk_sha256"] and r.get("apk_artifact_id") == summary["apk_artifact_id"], "APK mismatch")
            found.add(rid)
        else:
            require(rid is None, "Unpublished report pointer")
        actual = {v["case_id"]: v for v in r["results"]} if r else {}
        check_hint(t["outside_cases"])
        require(type(t["marker_error_count"]) is int and t["marker_error_count"] >= 0, "Invalid marker error count")
        for row in t["cases"]:
            key = row["case_id"]
            require(key in ids and key not in seen and row["target"] == target == known[key]["target"]
                    and row["priority"] == known[key]["priority"] and row["status"] in STATES
                    and row["diagnostic_status"] in DIAGNOSTICS and (row["reason"] is None or row["reason"] in REASONS)
                    and type(row["reviewed"]) is bool, "Invalid case hint")
            if "not_run_reason" in row:
                omission = row["not_run_reason"]
                require(row["status"] == "NOT_RUN" and isinstance(omission, str)
                        and omission in NOT_RUN_REASONS, "Invalid NOT_RUN reason")
            seen.add(key)
            check_hint(row["log"])
            for name in ("failed_expectations", "unverified_expectations"):
                require(all(positive(n) and n <= len(known[key]["expected"]) for n in row[name]), "Invalid expectation pointer")
            m = row["materials"]
            require(set(m) == {"file_counts", "paths", "truncated"} and type(m["truncated"]) is bool
                    and len(m["paths"]) <= 8 and all(k in KINDS and positive(v) for k,v in m["file_counts"].items()),
                    "Invalid material hint")
            for f in m["paths"]:
                require(set(f) == {"kind", "path", "bytes"} and f["kind"] in KINDS and positive(f["bytes"])
                        and isinstance(f["path"], str) and re.fullmatch(r"[A-Za-z0-9_./-]+", f["path"])
                        and f["path"].startswith(target + "/") and ".." not in f["path"].split("/"), "Invalid material path")
            if r:
                v = actual[key]
                expected = case_hint(known[key], v, {})
                for field in ("status", "diagnostic_status", "reason", "reviewed", "failed_expectations", "unverified_expectations", "materials"):
                    require(row[field] == expected[field], "Summary contradicts report")
                require(row.get("not_run_reason") == expected.get("not_run_reason"), "Summary contradicts report")
            else:
                require(row["status"] == "NOT_RUN", "No report cannot imply a test verdict")
                require(row.get("not_run_reason") in {None, "MISSING_RESULT"}, "No report cannot establish a prerequisite")
        require(set(c["case_id"] for c in t["cases"]) == {key for key in ids if known[key]["target"] == target}, "Incomplete target")
        require(t["counts"] == dict(Counter(c["status"] for c in t["cases"])), "Invalid totals")
    require(seen == set(ids) and found == set(report_map), "Incomplete summary")
    # Reject unexpected fields, including raw excerpts, recursively where data is variable.
    if "outcome" in summary:
        require(summary["outcome"] == regression_outcome(summary["targets"]), "Incorrect regression outcome")
    require(set(summary) - {"scope", "outcome"} == {"schema_version","summary_id","run_id","run_attempt","run_url","pr_number","source_sha","catalog_sha",
            "build_run_id","build_attempt","apk_sha256","apk_arch","apk_artifact_id","mode","selected_ids","diagnostics_artifact",
            "summary_artifact","targets","analysis_state"}, "Unexpected summary fields")
    for t in summary["targets"]:
        require(set(t) == {"target","report_id","availability","counts","cases","outside_cases","marker_error_count"}, "Unexpected target fields")
        for row in t["cases"]:
            require(set(row) - {"not_run_reason"} == {"case_id","priority","target","status","diagnostic_status","reason","reviewed","failed_expectations",
                                 "unverified_expectations","log","materials"}, "Unexpected case fields")
    return summary
