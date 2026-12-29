#!/usr/bin/env python3
"""Dispatch a read-only Android regression after a completed successful build."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time
import zipfile

BUILD = ".github/workflows/build-test-branch.yml"
REGRESSION = ".github/workflows/visual-regression.yml"
MODES = {"none", "p0", "full", "changed", "targeted", "failed"}
ARTIFACT = "argon-regression-request"


def number(value):
    if not re.fullmatch(r"[1-9][0-9]*", str(value)):
        raise ValueError("Expected positive PR/build/attempt number")
    return int(value)


def tokens(value, pattern):
    if not isinstance(value, str) or len(value) > 4000:
        raise ValueError("Invalid input list")
    result = [v for v in re.split(r"[,;\s]+", value.strip()) if v]
    if any(not re.fullmatch(pattern, v) for v in result):
        raise ValueError("Invalid input identifier")
    return ",".join(dict.fromkeys(result))


def validate_request(data, repository, run_id):
    keys = {"schema", "repository", "build_run_id", "pr_number", "source_sha",
            "mode", "case_ids", "baseline_run_id", "previous_reports"}
    if (not isinstance(data, dict) or set(data) != keys or data["schema"] != 1
            or data["repository"] != repository or data["build_run_id"] != run_id
            or type(data["build_run_id"]) is not int or type(data["pr_number"]) is not int
            or not re.fullmatch(r"[0-9a-f]{40}", data["source_sha"])
            or data["mode"] not in MODES):
        raise ValueError("Invalid regression request identity")
    number(data["pr_number"])
    cases = tokens(data["case_ids"], r"[A-Z][A-Z0-9]*-[0-9]+")
    previous = tokens(data["previous_reports"], r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}")
    baseline = data["baseline_run_id"]
    if not isinstance(baseline, str):
        raise ValueError("Invalid baseline ID")
    if baseline and number(baseline) == run_id:
        raise ValueError("Baseline must differ from candidate")
    if bool(cases) != (data["mode"] == "targeted"):
        raise ValueError("Case IDs are required only for targeted")
    if previous and data["mode"] != "failed":
        raise ValueError("Previous reports are accepted only for failed")
    return {**data, "case_ids": cases, "previous_reports": previous}


def request():
    run_id = number(os.environ["GITHUB_RUN_ID"])
    data = validate_request({"schema": 1, "repository": os.environ["GITHUB_REPOSITORY"],
        "build_run_id": run_id, "pr_number": number(os.environ["PR"]),
        "source_sha": os.environ["SOURCE_SHA"], "mode": os.environ["MODE"],
        "case_ids": os.environ.get("CASE_IDS", ""),
        "baseline_run_id": os.environ.get("BASELINE", ""),
        "previous_reports": os.environ.get("PREVIOUS", "")},
        os.environ["GITHUB_REPOSITORY"], run_id)
    path = Path(os.environ["REQUEST_FILE"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def api(path, paginate=False):
    cmd = ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    return json.loads(subprocess.check_output(cmd, text=True))


def eligible(run, repository):
    return (run.get("path", "").split("@", 1)[0] == BUILD
            and run.get("head_branch") == "main" and run.get("event") == "workflow_dispatch"
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and (run.get("head_repository") or {}).get("full_name") == repository)


def read_request(run_id, repository):
    pages = api(f"actions/runs/{run_id}/artifacts?per_page=100", True)
    matches = [a for p in pages for a in p["artifacts"] if a["name"] == ARTIFACT]
    if not matches:
        # Builds launched before this feature have no request. Never infer one.
        return None
    if len(matches) != 1 or matches[0]["expired"] or matches[0]["size_in_bytes"] > 65536:
        raise ValueError("Ambiguous, expired or oversized regression request")
    aid = number(matches[0]["id"])
    payload = subprocess.check_output(["gh", "api",
        f"repos/{repository}/actions/artifacts/{aid}/zip"])
    if len(payload) > 65536:
        raise ValueError("Oversized request ZIP")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        if archive.namelist() != ["request.json"] or archive.getinfo("request.json").file_size > 32768:
            raise ValueError("Invalid request ZIP members")
        return validate_request(json.loads(archive.read("request.json")), repository, run_id)


def title(pr, run_id, attempt):
    return f"Регрессия · PR №{pr} · авто APK {run_id}/{attempt}"


def existing(pr, run_id, attempt, created_at=None, request_data=None):
    # The unique title is generated only by the explicit auto-build inputs.
    query = "actions/workflows/visual-regression.yml/runs?branch=main&event=workflow_dispatch&per_page=100"
    if created_at:
        from urllib.parse import quote
        query += "&created=" + quote(">=" + created_at, safe="")
    pages = api(query, True)
    if sum(len(p["workflow_runs"]) for p in pages) >= 1000:
        raise ValueError("Incomplete regression run inventory; verify manually before dispatch")
    auto = title(pr, run_id, attempt)
    manual = None
    if request_data and not request_data["baseline_run_id"] and not request_data["previous_reports"]:
        manual = f"Регрессия · PR №{pr} · APK {run_id} · {request_data['mode']}"
        if request_data["case_ids"]:
            manual += " · " + ",".join(sorted(request_data["case_ids"].split(",")))
    matches = []
    for page in pages:
        for run in page["workflow_runs"]:
            name = run.get("display_title") or ""
            if (name == auto or name.startswith(auto + " · ")
                    or (name == manual and run["status"] != "completed")):
                matches.append(run)
    return matches


def dispatch():
    repository = os.environ["GITHUB_REPOSITORY"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["workflow_run"]
    run_id, attempt = number(event["id"]), number(event["run_attempt"])
    if os.environ["GITHUB_REF"] != "refs/heads/main" or not eligible(event, repository):
        raise ValueError("Not a trusted successful main test build")
    current = api(f"actions/runs/{run_id}")
    if not eligible(current, repository) or current["run_attempt"] != attempt:
        print("Событие устарело: исходная попытка больше не является успешной текущей.")
        return
    data = read_request(run_id, repository)
    title_text = current.get("display_title", "")
    marker = re.search(r" · регрессия (p0|full|changed|targeted|failed|none)$", title_text)
    if data is None:
        if marker:
            raise ValueError("New test build is missing the pinned regression request")
        print("Историческая сборка: запрос автоматической регрессии отсутствует.")
        return
    if not marker or marker[1] != data["mode"]:
        raise ValueError("Build title and regression mode disagree")
    if data["mode"] == "none":
        print("Автоматическая регрессия отключена.")
        return
    if not re.search(r"PR[ №#]+" + str(data["pr_number"]) + r"\b", current.get("display_title", "")):
        raise ValueError("Build title and request PR disagree")
    matches = existing(data["pr_number"], run_id, attempt, current["created_at"], data)
    if matches:
        print("Регрессия уже зарегистрирована: " + ", ".join(str(x["id"]) for x in matches))
        return
    # A previous dispatcher attempt may have sent a POST whose response was
    # lost. Do not send a second POST just because the run is not yet visible.
    if number(os.environ["GITHUB_RUN_ATTEMPT"]) != 1:
        raise RuntimeError("Dispatcher retry requires manual verification; no duplicate POST")
    inputs = {"pr_number": str(data["pr_number"]), "build_run_id": str(run_id),
              "auto_build_attempt": str(attempt), "expected_source_sha": data["source_sha"],
              "mode": data["mode"], "scope": "android", "auto_baseline": "true",
              "case_ids": ",".join(sorted(data["case_ids"].split(","))), "baseline_run_id": data["baseline_run_id"],
              "previous_reports": data["previous_reports"]}
    # Only trusted main is executable here. Never checkout or dispatch PR code
    # with the write token. The regression worker re-verifies APK identity.
    subprocess.run(["gh", "api", "--method", "POST",
        f"repos/{repository}/actions/workflows/visual-regression.yml/dispatches", "--input", "-"],
        input=json.dumps({"ref": "main", "inputs": inputs}), text=True, check=True)
    # A successful POST is not a run ID. Do not retry the POST on lookup failure.
    for _ in range(12):
        matches = existing(data["pr_number"], run_id, attempt, current["created_at"])
        if matches:
            print("Зарегистрирована регрессия: " + ", ".join(str(x["id"]) for x in matches))
            return
        time.sleep(5)
    raise RuntimeError("Dispatch accepted but run ID not visible; verify before any retry")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("request", "dispatch"))
    args = parser.parse_args()
    {"request": request, "dispatch": dispatch}[args.action]()
