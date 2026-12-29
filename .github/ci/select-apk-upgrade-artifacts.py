#!/usr/bin/env python3
"""Select the signed ARM64 APKs from two completed Argon Test build runs."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/visual"))
try:
    import select_pr_apk
finally:
    sys.path.pop(0)


WORKFLOW = select_pr_apk.WORKFLOW
FINAL_APK = select_pr_apk.FINAL
SIGNED_APK = select_pr_apk.SIGNED


def api(path, *, paginate=False):
    repo = os.environ["GITHUB_REPOSITORY"]
    command = ["gh", "api", f"repos/{repo}/{path}"]
    if paginate:
        command.extend(["--paginate", "--slurp"])
    return json.loads(subprocess.check_output(command, text=True))


def select_artifact(run_id, *, source_sha=""):
    run_path = f"actions/runs/{run_id}"
    run = api(run_path)
    if (run["path"].split("@", 1)[0] != WORKFLOW
            or run["head_branch"] != "main"
            or run["event"] != "workflow_dispatch"
            or run["status"] != "completed" or run.get("conclusion") != "success"):
        raise ValueError(f"Run {run_id} must be a successfully completed Argon Test build from main")

    pages = api(f"{run_path}/artifacts?per_page=100", paginate=True)
    available = [
        item for page in pages for item in page["artifacts"] if not item["expired"]
    ]
    signed = [item for item in available if SIGNED_APK.fullmatch(item["name"])]
    if source_sha and not signed:
        # Legacy final artifacts have no SHA in their name. Verify the journal
        # and checksum, never substitute the workflow SHA or a different build.
        target = select_pr_apk.artifact_for_run(run, available)
        with tempfile.TemporaryDirectory() as tmp:
            info = select_pr_apk.extract(run, target, available, Path(tmp) / "candidate.apk", None)
        if info["source_sha"] != source_sha:
            raise ValueError(f"Run {run_id} has no verified APK for commit {source_sha}")
        return target
    if source_sha:
        matches = [item for item in signed if item["name"].startswith(f"Argon-arm64-{source_sha}-")]
    else:
        matches = [item for item in available if item["name"] == FINAL_APK] or signed
    if len(matches) != 1:
        commit = f" for commit {source_sha}" if source_sha else ""
        raise ValueError(f"Run {run_id} must have exactly one available ARM64 test APK{commit}")
    return matches[0]


def main():
    runs = {role: os.environ[f"{role.upper()}_RUN_ID"] for role in ("baseline", "candidate")}
    if any(not re.fullmatch(r"[1-9][0-9]*", run_id) for run_id in runs.values()):
        raise ValueError("Both inputs must be numeric GitHub Actions run IDs")
    if runs["baseline"] == runs["candidate"]:
        raise ValueError("Choose different runs for the baseline and the candidate")

    selected = {
        "baseline": select_artifact(runs["baseline"]),
        "candidate": select_artifact(
            runs["candidate"], source_sha=os.environ.get("CANDIDATE_SOURCE_SHA", "")),
    }
    repo = os.environ["GITHUB_REPOSITORY"]
    server = os.environ["GITHUB_SERVER_URL"]
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            summary.write("## APK для проверки обновления\n\n")
            for role, label in (("baseline", "Прежний"), ("candidate", "Новый")):
                artifact = selected[role]
                run_id = runs[role]
                output.write(f"{role}={artifact['id']}\n")
                summary.write(
                    f"- {label} APK из [запуска {run_id}]({server}/{repo}/actions/runs/{run_id}) "
                    f"· `{artifact['name']}`\n"
                )


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error)) from error
