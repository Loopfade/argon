#!/usr/bin/env python3
"""Generate full-profile reports with explicit omissions; publish validated JSON only."""
import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess

from publish_dashboard import validate_report
from analyze_logs import scan
from analysis_summary import build_summary, target_hint, validate_summary
from select_cases import ADAPTERS

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    return json.loads(path.read_text())


def diag(log_present, summary):
    return {"status": "NOT_ANALYZED" if log_present else "NO_DATA",
            "coverage": "PARTIAL" if log_present else "NONE", "summary": summary,
            "artifacts": [], "findings": []}


def observations(items, status, actual, passed, url, failed=None):
    return [{"number": i, "status": "FAIL" if i == failed else
             "PASS" if status == "PASS" or i in passed else "NOT_RUN",
             "actual": actual, "artifacts": [url] if url else []}
            for i, _ in enumerate(items, 1)]


def save_case_log_windows(folder, log, candidates):
    # Read once; retain original line numbers, including a partial interval.
    intervals = []
    for case, data in candidates["cases"].items():
        if data.get("start") is not None:
            intervals.append((data["start"], data.get("end"), case))
    if not intervals:
        return
    intervals.sort()
    with log.open(encoding="utf-8", errors="replace") as stream:
        active = None
        index = 0
        output = None
        try:
            for number, line in enumerate(stream, 1):
                if index < len(intervals) and number == intervals[index][0]:
                    if output is not None:
                        output.close()
                    start, end, case = intervals[index]
                    path = folder / case / "case-log.txt"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    output = path.open("w", encoding="utf-8")
                    active = end
                    index += 1
                if output is not None:
                    output.write(f"{number}: {line}")
                    if active is not None and number >= active:
                        output.close()
                        output = None
        finally:
            if output is not None:
                output.close()


def evidence_index(folder, case, url, attempt):
    # Only paths/size/kind are published; contents remain Actions artifacts.
    allowed = {".png": "SCREENSHOT", ".mp4": "VIDEO", ".webm": "VIDEO",
               ".xml": "XML", ".html": "DOM", ".zip": "TRACE",
               ".log": "LOG", ".txt": "LOG", ".json": "MANIFEST"}
    root = folder / case
    files = []
    candidates = list(root.rglob("*")) if root.is_dir() else []
    candidates += [folder / (case + ".log")]
    for path in sorted(candidates):
        if path.is_symlink() or not path.is_file() or path.suffix not in allowed:
            continue
        rel = path.relative_to(folder.parent).as_posix()
        if any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_/." for c in rel):
            continue
        size = path.stat().st_size
        if not size:
            continue
        files.append({"path": rel, "kind": allowed[path.suffix], "bytes": size})
    return {"artifact_name": "Argon-regression-diagnostics-" + attempt,
            "run_url": url, "files": files[:250], "truncated": len(files) > 250}


def browser_check_failures(summary):
    results = {case["case_id"]: case["status"]
               for target in summary["targets"] if target["target"] == "browser"
               for case in target["cases"]}
    failures = []
    for case_id in summary["selected_ids"]:
        if ADAPTERS.get(case_id) != "playwright":
            continue
        status = results.get(case_id, "NOT_RUN")
        if status != "PASS":
            failures.append(f"{case_id} ({status})")
    return failures


def generate(root, output):
    catalog, plan = read(ROOT / "tests/visual/cases.json"), read(ROOT / "tests/visual/plan.json")
    identity = read(root / "identity.json")
    candidate = identity["candidate"]
    selection = read(root / "selection.json") if (root / "selection.json").exists() else {"mode": "full", "profile": "full", "case_ids": [c["id"] for c in catalog["cases"]], "unsupported": []}
    catalog_sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}"
    output.mkdir(parents=True, exist_ok=True)
    counts = {"PASS": 0, "FAIL": 0, "NOT_RUN": 0}
    summary_targets = []
    lines = ["| Кейс | Статус | Причина / наблюдение |", "|---|---|---|"]
    by_id = {c["id"]: c for c in catalog["cases"]}
    ordered = [by_id[key] for s in plan["stages"] for key in s["case_ids"]]
    for target, tool in (("android", "maestro"), ("browser", "playwright")):
        folder = root / target
        progress = read(folder / "progress.json") if (folder / "progress.json").exists() else {}
        log = folder / ("logcat.txt" if target == "android" else "browser.log")
        report_id = f"regression-{run_id}-{attempt}-{target}"
        selected = [c for c in ordered if c["target"] == target and c["id"] in selection["case_ids"]]
        if not selected:
            continue
        raw = progress.get("cases", {})
        result = []
        log_present = log.is_file() and log.stat().st_size > 0
        candidates = {"cases": {}}
        if log_present:
            with log.open(encoding="utf-8", errors="replace") as stream:
                candidates = scan(stream, report_id, [c["id"] for c in selected])
            (folder / "candidates.json").write_text(json.dumps(candidates, ensure_ascii=False, indent=2))
            save_case_log_windows(folder, log, candidates)
        for case in selected:
            key = case["id"]
            info = raw.get(key, {})
            status = info.get("status", "NOT_RUN")
            actual = info.get("actual", "Нет исполняемого адаптера MCP либо не выполнены предусловия.")
            reason = None if status == "PASS" else {"category": "UNSUPPORTED" if key in selection["unsupported"] else "UNKNOWN", "reviewed": False, "summary": actual}
            # Coverage totals are finalized after target availability is known.
            log_case = candidates["cases"].get(key, {}).get("start") is not None
            diagnostic = diag(log_case, "Кандидаты выделены по меткам; агент ещё не анализировал." if log_case else "Нет журнала этого кейса.")
            if log_case:
                diagnostic["artifacts"] = [url]
            result.append({"case_id": key, "status": status, "actual": actual,
                           "steps": observations(case["steps"], status, actual, info.get("steps", []), url if info else None),
                           "expectations": observations(case["expected"], status, actual, [], url if info else None,
                                                        info.get("failed_expectation")),
                           "diagnostics": diagnostic,
                           "failure_reason": reason,
                           "evidence": evidence_index(folder, key, url, attempt)})
        availability = ("APK_NOT_INSTALLED" if target == "android" and not progress.get("installed")
                        else "EXECUTOR_NOT_STARTED" if target == "browser" and not progress else "REPORT_READY")
        if availability != "REPORT_READY":
            for row in result:
                row["status"] = "NOT_RUN"
                row["actual"] = "Нет подтверждённого отчёта: " + availability
                row["failure_reason"] = {"category": "UNKNOWN", "reviewed": False, "summary": row["actual"]}
                for observation in row["steps"] + row["expectations"]:
                    observation["status"] = "NOT_RUN"
        for row in result:
            counts[row["status"]] += 1
            actual_text = row["actual"].replace("|", "/").replace(chr(10), " ")
            lines.append(f"| {row['case_id']} | {row['status']} | {actual_text} |")
        if availability != "REPORT_READY":
            lines.append("\n" + target + ": отчёт не публикуется (" + availability + ").")
            summary_targets.append(target_hint(target, None, selected, result, candidates, availability))
            continue
        summary_targets.append(target_hint(target, report_id, selected, result, candidates, availability))
        diagnostics = diag(log_present, "Сканирование выполнено; анализ агентом ещё не проведён." if log_present else "Логи недоступны.")
        if log_present:
            diagnostics["artifacts"] = [url]
        report = {"schema_version": 2, "report_id": report_id, "source_sha": candidate["source_sha"],
                  "catalog_sha": catalog_sha, "pr_number": candidate["pr_number"],
                  "build_run_id": candidate["build_run_id"], "build_attempt": candidate["build_attempt"],
                  "apk_arch": candidate["apk_arch"] if target == "android" else None,
                  "apk_sha256": candidate["apk_sha256"] if target == "android" else None,
                  "apk_artifact_id": candidate["apk_artifact_id"] if target == "android" else None,
                  "artifact_created_at": candidate["artifact_created_at"] if target == "android" else None,
                  "baseline_source_sha": identity["baseline"]["source_sha"] if identity.get("baseline") and target == "android" else None,
                  "created_at": datetime.now(timezone.utc).isoformat(), "target": target, "tool": tool,
                  "environment": ("GitHub Actions ubuntu-24.04-arm / reDroid Android 15 arm64-v8a / Maestro, ADB, Android DevTools" if target == "android" else
                                  "GitHub Actions ubuntu-24.04-arm / Playwright Chromium, resources from pinned source SHA"),
                  "profile": selection["profile"], "selection_mode": selection["mode"],
                  "previous_report_ids": selection.get("previous_report_ids", []), "catalog": catalog, "plan": plan, "results": result, "diagnostics": diagnostics}
        validate_report(report, report_id)
        (output / (report_id + ".json")).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    summary = build_summary(identity, catalog_sha, selection, summary_targets, run_id, attempt, url)
    failures = browser_check_failures(summary)
    header = [
        "## Профиль регрессии: " + selection["mode"], "",
        f"PASS: {counts['PASS']} · FAIL: {counts['FAIL']} · NOT_RUN: {counts['NOT_RUN']} · MCP: не запускался", "",
        "Для успешного workflow все выбранные автоматизированные браузерные кейсы должны получить PASS.", "",
    ]
    if failures:
        header.extend(["Без PASS остались " + ", ".join(failures) + ".", ""])
    coverage = "\n".join(header + lines) + "\n"
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write(coverage)
    (output / "coverage.md").write_text(coverage)
    (output / "analysis-summary.json").write_text(json.dumps(summary, ensure_ascii=False, separators=(",", ":")) + "\n")
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        stream.write("browser_failures=" + ", ".join(failures) + "\n")
        stream.write("ready=true\n")


def publish(folder, source_sha, build_run_id, pr_number):
    repository = os.environ["GITHUB_REPOSITORY"]
    prefix = f"regression-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}-"
    catalog_sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    catalog = read(ROOT / "tests/visual/cases.json")
    plan = read(ROOT / "tests/visual/plan.json")
    paths = sorted(folder.glob("regression-*.json"))
    if len(paths) > 2:
        raise ValueError("Unexpected report count")
    validated = []
    for path in paths:
        if path.is_symlink() or path.stat().st_size > 2_000_000 or path.stem not in {prefix+"android", prefix+"browser"}:
            raise ValueError("Unexpected report file")
        report = validate_report(read(path), path.stem)
        if (report["source_sha"] != source_sha or report["build_run_id"] != build_run_id
                or report["pr_number"] != pr_number or report["schema_version"] != 2
                or report["catalog_sha"] != catalog_sha or report["catalog"] != catalog or report["plan"] != plan
                or report["tool"] != {"android": "maestro", "browser": "playwright"}[report["target"]]
                or path.stem != prefix + report["target"]):
            raise ValueError("Report identity mismatch")
        validated.append(report)
    summary_path = folder / "analysis-summary.json"
    if summary_path.is_symlink() or summary_path.stat().st_size > 512_000:
        raise ValueError("Invalid analysis summary file")
    summary = validate_summary(read(summary_path), validated, catalog,
                               run_id=os.environ["GITHUB_RUN_ID"], attempt=os.environ["GITHUB_RUN_ATTEMPT"],
                               pr=pr_number, source_sha=source_sha, build_run_id=build_run_id,
                               catalog_sha=catalog_sha, repository=repository, server=os.environ["GITHUB_SERVER_URL"])
    # Validate everything before the first write.
    for path in paths:
        payload = {"message": "Publish visual regression report " + path.stem,
                   "branch": "dashboard", "content": base64.b64encode(path.read_bytes()).decode()}
        subprocess.run(["gh", "api", "--method", "PUT",
                        f"repos/{repository}/contents/visual-reports/{path.name}", "--input", "-"],
                       input=json.dumps(payload), text=True, check=True, stdout=subprocess.DEVNULL)
    payload = {"message": "Publish regression analysis index " + summary["summary_id"],
               "branch": "dashboard", "content": base64.b64encode(summary_path.read_bytes()).decode()}
    subprocess.run(["gh", "api", "--method", "PUT",
                    f"repos/{repository}/contents/visual-analysis/{summary['summary_id']}.json", "--input", "-"],
                   input=json.dumps(payload), text=True, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["gh", "api", "--method", "POST",
                    f"repos/{repository}/actions/workflows/deploy-dashboard.yml/dispatches",
                    "-f", "ref=main"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    make = sub.add_parser("generate")
    make.add_argument("--root", type=Path, required=True)
    make.add_argument("--output", type=Path, required=True)
    send = sub.add_parser("publish")
    send.add_argument("--folder", type=Path, required=True)
    send.add_argument("--source-sha", required=True)
    send.add_argument("--build-run-id", type=int, required=True)
    send.add_argument("--pr", type=int, required=True)
    a = parser.parse_args()
    if a.action == "generate":
        generate(a.root, a.output)
    else:
        publish(a.folder, a.source_sha, a.build_run_id, a.pr)
