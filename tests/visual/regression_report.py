#!/usr/bin/env python3
"""Generate full-profile reports with explicit omissions; publish validated JSON only."""
import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess

from publish_dashboard import validate_report
from analyze_logs import scan_many, WORKER_BOUNDARY
from analysis_summary import build_summary, target_hint, validate_summary
from select_cases import ADAPTERS, auto_previous
from regression_resume import catalog_inputs
from toolbar_matrix import POSITIONS, aggregate, missing_variant, checked_observation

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
                if WORKER_BOUNDARY.fullmatch(line.rstrip()) and output is not None:
                    output.close()
                    output = None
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


# These groups mirror the thematic upload paths in visual-regression.yml.
EVIDENCE_GROUPS = {
    "home-theme": ("HOME", "THEME"),
    "settings-bookmarks": ("SEARCH", "DIALOG", "LIST", "BM", "CLEAR"),
    "navigation-ua": ("SITE", "UA", "NAV", "EXT"),
    "cert-media-pwa": ("CA", "MEDIA", "PWA"),
    "exit": ("EXIT",),
}


def evidence_artifact(target, case, attempt):
    name = "Argon-regression-diagnostics"
    if target == "android":
        prefix = case.split("-", 1)[0]
        group = next((group for group, prefixes in EVIDENCE_GROUPS.items()
                      if prefix in prefixes), None)
        if group is None:
            raise ValueError("No thematic evidence upload for " + case)
        name += "-" + group
    return name + "-" + attempt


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
    # Reserve room for evidence from both positions even for the stress case.
    head = [x for x in files if x["path"].endswith("/toolbar-matrix.json") or
            x["path"].endswith("/top/progress.json") or x["path"].endswith("/bottom/progress.json")]
    groups = [[x for x in files if x not in head and "/" + case + "/" + p + "/" in x["path"]]
              for p in POSITIONS]
    rest = [x for x in files if x not in head and all(x not in group for group in groups)]
    ordered = head + [group[i] for i in range(max(map(len, groups))) for group in groups if i < len(group)] + rest
    return {"artifact_name": evidence_artifact(folder.name, case, attempt),
            "run_url": url, "files": ordered[:250], "truncated": len(files) > 250}


def check_failures(summary):
    results = {case["case_id"]: case
               for target in summary["targets"]
               for case in target["cases"]}
    failures = []
    for case_id in summary["selected_ids"]:
        adapter = ADAPTERS.get(case_id)
        result = results.get(case_id, {})
        status = result.get("status", "NOT_RUN")
        omission = result.get("not_run_reason")
        if status == "FAIL":
            failures.append(f"{case_id} ({status})")
        elif status == "NOT_RUN" and adapter and (
                not result or omission == "MISSING_RESULT"
                or (summary.get("mode") == "targeted" and omission != "MANUAL_REVIEW")):
            detail = f", {omission}" if omission else ""
            failures.append(f"{case_id} ({status}{detail})")
    return failures


def generate(root, output):
    catalog, plan = catalog_inputs()
    identity = read(root / "identity.json")
    candidate = identity["candidate"]
    selection = read(root / "selection.json") if (root / "selection.json").exists() else {"mode": "full", "profile": "full", "case_ids": [c["id"] for c in catalog["cases"]], "unsupported": []}
    catalog_sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}"
    output.mkdir(parents=True, exist_ok=True)
    counts = {"PASS": 0, "FAIL": 0, "NOT_RUN": 0}
    summary_targets = []
    lines = ["| Кейс | Статус | Причина пропуска | Наблюдение |", "|---|---|---|---|"]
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
        availability = "REPORT_READY"
        if target == "android" and not progress.get("installed"):
            availability = "APK_NOT_INSTALLED"
        elif target == "browser" and not raw:
            availability = "EXECUTOR_NOT_STARTED"
        result = []
        log_present = log.is_file() and log.stat().st_size > 0
        candidates = {"cases": {}}
        matrix = target == "android" and plan.get("android_toolbar_positions") == list(POSITIONS)
        scans = {}
        if log_present:
            report_ids = [report_id] + ([report_id + "-" + p for p in POSITIONS] if matrix else [])
            with log.open(encoding="utf-8", errors="replace") as stream:
                scans = scan_many(stream, report_ids, [c["id"] for c in selected])
            candidates = scans[report_id]
            (folder / "candidates.json").write_text(json.dumps(candidates, ensure_ascii=False, indent=2))
            save_case_log_windows(folder, log, candidates)
        if matrix and log_present:
            for position in POSITIONS:
                cells = scans[report_id + "-" + position]
                for key, cell in cells["cases"].items():
                    if cell.get("start") is not None:
                        path = folder / key / position / "candidates.json"
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(json.dumps(cell, ensure_ascii=False, indent=2))
        for case in selected:
            key = case["id"]
            info = (raw.get(key) or {}) if availability == "REPORT_READY" else {}
            if info:
                steps, expectations = len(case["steps"]), len(case["expected"])
                if matrix:
                    info = aggregate({p: checked_observation(row, steps, expectations)
                                      for p, row in info.get("toolbar_positions", {}).items()})
                else:
                    info = checked_observation(info, steps, expectations)
            unsupported = key not in ADAPTERS
            status = info.get("status", "NOT_RUN")
            omission = info.get("not_run_reason")
            if info:
                actual = info["actual"]
            elif unsupported:
                actual = "Для кейса нет автоматизированного адаптера."
            else:
                omission = "MISSING_RESULT"
                actual = {
                    "APK_NOT_INSTALLED": "Исполнитель не подтвердил установку выбранного APK.",
                    "EXECUTOR_NOT_STARTED": "Браузерный исполнитель не вернул результатов.",
                    "REPORT_READY": "Адаптер не вернул результат выбранного кейса.",
                }[availability]
            reason = None if status == "PASS" else {
                "category": "UNSUPPORTED" if unsupported else "UNKNOWN",
                "reviewed": False, "summary": actual,
            }
            log_case = candidates["cases"].get(key, {}).get("start") is not None
            diagnostic = diag(log_case, "Кандидаты выделены по меткам; агент ещё не анализировал." if log_case else "Нет журнала этого кейса.")
            if log_case:
                diagnostic["artifacts"] = [url]
            observation_url = url if info else None
            row = {
                "case_id": key, "status": status, "actual": actual,
                "steps": observations(case["steps"], status, actual, info.get("steps", []), observation_url),
                "expectations": observations(case["expected"], status, actual,
                                             info.get("passed_expectations", []), observation_url,
                                             info.get("failed_expectation")),
                "diagnostics": diagnostic, "failure_reason": reason,
                "evidence": evidence_index(folder, key, url, attempt),
            }
            if matrix:
                variants = info.get("toolbar_positions") if info else None
                if variants is None:
                    variants = {p: missing_variant(actual) for p in POSITIONS}
                row["toolbar_positions"] = {p: {
                    "status": variants[p]["status"], "actual": variants[p]["actual"],
                    "position_verified": variants[p].get("position_verified") is True
                } for p in POSITIONS}
            if status == "NOT_RUN" and omission is not None:
                row["not_run_reason"] = omission
            result.append(row)
            counts[status] += 1
            actual_text = actual.replace("|", "/").replace(chr(10), " ")
            lines.append(f"| {key} | {status} | {omission or ''} | {actual_text} |")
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
    failures = check_failures(summary)
    header = [
        "## Профиль регрессии: " + selection["mode"], "",
        f"PASS: {counts['PASS']} · FAIL: {counts['FAIL']} · NOT_RUN: {counts['NOT_RUN']} · MCP: не запускался", "",
        "Итог автоматизированного прогона: " + summary["outcome"], "",
        "Workflow завершается ошибкой при FAIL или отсутствии результата поддерживаемого исполнителя. "
        "В targeted для такого исполнителя ошибкой также считается NOT_RUN, кроме MANUAL_REVIEW. "
        "Ручная проверка сохраняет статус NOT_RUN.", "",
    ]
    if selection.get("fallback_reason"):
        header.extend(["Причина изменения профиля changed: " + selection["fallback_reason"], ""])
    if failures:
        header.extend(["Требуется разбор результатов " + ", ".join(failures) + ".", ""])
    coverage = "\n".join(header + lines) + "\n"
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write(coverage)
    (output / "coverage.md").write_text(coverage)
    (output / "analysis-summary.json").write_text(json.dumps(summary, ensure_ascii=False, separators=(",", ":")) + "\n")
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        stream.write("failures=" + ", ".join(failures) + "\n")
        stream.write("ready=true\n")


def pr_summary(summary, previous):
    current = {row["case_id"]: row["status"] for target in summary["targets"] for row in target["cases"]}
    lines = [f"### [Регрессия {summary['mode']}]({summary['run_url']}) · APK {summary['build_run_id']}",
             " · ".join(f"{state} **{list(current.values()).count(state)}**"
                        for state in ("PASS", "FAIL", "NOT_RUN"))]

    def show(title, keys):
        # Never interpolate free text from a PR catalog into a comment.
        safe = [f"`{key}`" for key in sorted(keys) if re.fullmatch(r"[A-Za-z0-9_-]{1,60}", key)]
        names = ", ".join(safe[:40]) + (" …" if len(keys) > len(safe[:40]) else "")
        lines.append(f"- {title} ({len(keys)}) {names}".rstrip())

    if previous:
        old = {row["case_id"]: row["status"] for report in previous for row in report["results"]}
        delta = sum(current[k] == "PASS" for k in current) - sum(old[k] == "PASS" for k in current)
        lines.append(f"Изменение PASS на тех же сценариях **{delta:+d}** относительно "
                     f"`{previous[0]['report_id'].rsplit('-', 1)[0]}`")
        show("Исправлены", [k for k in current if old[k] == "FAIL" and current[k] == "PASS"])
        show("Новые падения", [k for k in current if old[k] == "PASS" and current[k] == "FAIL"])
        show("По-прежнему падают", [k for k in current if old[k] == current[k] == "FAIL"])
        show("Падения после пропуска", [k for k in current if old[k] == "NOT_RUN" and current[k] == "FAIL"])
    else:
        lines.append("Сопоставимый предыдущий отчёт недоступен.")
        show("Падают", [k for k in current if current[k] == "FAIL"])
    show("Без результата", [k for k in current if current[k] == "NOT_RUN"])
    return "\n\n".join(lines)


def comment_result(summary, catalog):
    try:
        previous = auto_previous(summary["pr_number"], catalog, summary.get("scope", "all"),
                                 before=(summary["run_id"], summary["run_attempt"]),
                                 required_ids=set(summary["selected_ids"]))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        previous = []
    try:
        subprocess.run(["gh", "api", "--method", "POST",
                        f"repos/{os.environ['GITHUB_REPOSITORY']}/issues/{summary['pr_number']}/comments",
                        "--input", "-"], input=json.dumps({"body": pr_summary(summary, previous)}),
                       text=True, check=True, stdout=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        print("::warning::Не удалось опубликовать итог регрессии в PR")


def publish(folder, source_sha, build_run_id, pr_number, catalog_sha=None, *, comment_pr=False):
    repository = os.environ["GITHUB_REPOSITORY"]
    prefix = f"regression-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}-"
    catalog, plan = catalog_inputs(catalog_sha)
    if catalog_sha is None:
        catalog_sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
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
    if comment_pr:
        comment_result(summary, catalog)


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
    send.add_argument("--catalog-sha")
    send.add_argument("--comment-pr", action="store_true")
    a = parser.parse_args()
    if a.action == "generate":
        generate(a.root, a.output)
    else:
        publish(a.folder, a.source_sha, a.build_run_id, a.pr, a.catalog_sha, comment_pr=a.comment_pr)
