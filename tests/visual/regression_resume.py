#!/usr/bin/env python3
"""Resume only interrupted Android cases, keeping per-run evidence immutable."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import quote
import zipfile

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ".github/workflows/visual-regression.yml"
MAX_PARTS = 4  # Original run plus at most three continuations.
MAX_BYTES = 128_000
MAX_CATALOG_BYTES = 1_000_000  # GitHub Contents API inline Base64 limit.
NAME = "continuation.json"
PIN_FIELDS = ("pr_number", "source_sha", "build_run_id", "build_attempt",
              "apk_arch", "apk_sha256", "apk_artifact_id")
STATES = {"PASS", "FAIL", "NOT_RUN"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def positive(value):
    return type(value) is int and value > 0


def sha(value, length=40):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{%d}" % length, value) is not None


def pin(data):
    if data is None:
        return None
    p = {key: data[key] for key in PIN_FIELDS}
    require(all(positive(p[key]) for key in ("pr_number", "build_run_id", "build_attempt", "apk_artifact_id"))
            and sha(p["source_sha"]) and sha(p["apk_sha256"], 64)
            and p["apk_arch"] == "arm64-v8a", "Invalid pinned APK")
    return p


def fixture_hash():
    return hashlib.sha256(os.environ.get("ARGON_PWA_PERMISSIONS_FIXTURE", "").encode()).hexdigest()


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_BYTES,
            "Missing or oversized continuation data: " + path.name)
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    require(len(raw.encode()) <= MAX_BYTES, "Oversized continuation data")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(raw, encoding="utf-8")
    tmp.replace(path)


def catalog_inputs(catalog_sha=None):
    """Read pinned catalog data; privileged jobs never execute historical code."""
    if catalog_sha is not None:
        require(sha(catalog_sha), "Invalid catalog SHA")
    def load(name):
        path = "tests/visual/" + name
        if catalog_sha is None or catalog_sha == os.environ.get("GITHUB_SHA"):
            with (ROOT / path).open("rb") as source:
                raw = source.read(MAX_CATALOG_BYTES + 1)
        else:
            obj = api(f"contents/{path}?ref={catalog_sha}")
            require(isinstance(obj, dict) and obj.get("type") == "file" and obj.get("path") == path
                    and obj.get("encoding") == "base64" and positive(obj.get("size"))
                    and obj["size"] <= MAX_CATALOG_BYTES and isinstance(obj.get("content"), str),
                    "Invalid historical catalog file")
            encoded = "".join(obj["content"].split())
            require(len(encoded) <= 4 * ((MAX_CATALOG_BYTES + 2) // 3),
                    "Oversized historical catalog encoding")
            raw = base64.b64decode(encoded, validate=True)
            require(len(raw) == obj["size"], "Incomplete historical catalog file")
        require(0 < len(raw) <= MAX_CATALOG_BYTES, "Invalid catalog file size: " + name)
        return json.loads(raw)
    return load("cases.json"), load("plan.json")


def inventory(scope, catalog_sha=None):
    catalog, plan = catalog_inputs(catalog_sha)
    by_id = {c["id"]: c["target"] for c in catalog["cases"]}
    require(scope in {"all", "android"}, "Invalid continuation scope")
    return [key for stage in plan["stages"] for key in stage["case_ids"]
            if scope == "all" or by_id[key] == scope], by_id


def outcome(records, pending, allowed):
    rows = list(records.values())
    if any(row["status"] == "FAIL" for row in rows):
        return "FAIL"
    if any(row["status"] == "NOT_RUN" and row["reason"] == "MISSING_RESULT" for row in rows):
        return "ERROR"
    if pending:
        return "CONTINUING" if allowed else "ERROR"
    return "INCOMPLETE" if any(row["status"] == "NOT_RUN" for row in rows) else "PASS"


def validate(data, ordered, targets):
    require(data["schema_version"] == 1 and sha(data["catalog_sha"])
            and sha(data["fixture_sha256"], 64) and data["scope"] in {"all", "android"},
            "Invalid continuation schema")
    require(data["candidate"] is not None and pin(data["candidate"]) == data["candidate"]
            and pin(data["baseline"]) == data["baseline"], "Invalid continuation identity")
    require(data["baseline"] is None or
            data["baseline"]["build_run_id"] != data["candidate"]["build_run_id"],
            "Baseline equals candidate")
    require(data["original_ids"] == ordered and len(ordered) == len(set(ordered)),
            "Continuation is not the original full profile")
    parts, records = data["parts"], data["records"]
    require(isinstance(parts, list) and 1 <= len(parts) <= MAX_PARTS
            and isinstance(records, dict), "Invalid continuation chain")
    remaining, seen_runs, assigned = ordered, set(), set()
    for index, part in enumerate(parts):
        run, attempt = part["run_id"], part["attempt"]
        workflow_sha = part.get("workflow_sha", data["catalog_sha"])
        require(positive(run) and positive(attempt) and run not in seen_runs and sha(workflow_sha),
                "Invalid or duplicate continuation run")
        if index == 0:
            require(data["catalog_sha"] in (workflow_sha, data["candidate"]["source_sha"]),
                    "Unrelated initial catalog")
        seen_runs.add(run)
        require(part["selected_ids"] == remaining, "Continuation repeated or skipped case IDs")
        pending = part["pending_ids"]
        require(isinstance(pending, list) and pending == [key for key in remaining if key in pending]
                and all(targets[key] == "android" for key in pending), "Invalid pending case IDs")
        finished = set(remaining) - set(pending)
        for key in finished:
            row = records[key]
            require(row["status"] in STATES and row["run_id"] == run and row["attempt"] == attempt
                    and row["reason"] in {None, "MISSING_RESULT", "NOT_RUN"}
                    and (row["status"] == "NOT_RUN" or row["reason"] is None)
                    and row["report_id"] in {None, f"regression-{run}-{attempt}-{targets[key]}"}
                    and (row["status"] == "NOT_RUN" or row["report_id"] is not None),
                    "Invalid case evidence pointer")
        assigned.update(finished)
        remaining = pending
    require(set(records) == assigned and data["pending_ids"] == remaining,
            "Incomplete continuation accounting")
    require(type(data["can_continue"]) is bool and
            (not data["can_continue"] or bool(remaining) and len(parts) < MAX_PARTS
             and bool(set(parts[-1]["selected_ids"]) - set(remaining))),
            "Invalid continuation decision")
    require(data["outcome"] == outcome(records, remaining, data["can_continue"]),
            "Invalid aggregate outcome")
    return data


def accumulate(*, parent, candidate, baseline, catalog_sha, fixture, scope, ordered, targets,
               selected, rows, raw_android, interrupted, run, attempt, workflow_sha=None):
    """Pure accounting. An explicit result is terminal, even FAIL/NOT_RUN."""
    if parent:
        validate(parent, ordered, targets)
        require(parent["can_continue"] and selected == parent["pending_ids"]
                and parent["candidate"] == candidate and parent["baseline"] == baseline
                and parent["catalog_sha"] == catalog_sha and parent["fixture_sha256"] == fixture
                and parent["scope"] == scope, "Continuation identity or selection changed")
    else:
        require(selected == ordered, "Expected full selection")
    require(set(rows) == set(selected) and set(raw_android) <= set(selected),
            "Checkpoint and report selection disagree")
    records = dict(parent["records"]) if parent else {}
    parts = list(parent["parts"]) if parent else []
    pending = []
    for key in selected:
        row = rows[key]
        if (interrupted and targets[key] == "android" and key not in raw_android
                and row["status"] == "NOT_RUN" and row["missing"]):
            pending.append(key)
            continue
        records[key] = {"status": row["status"],
                        "reason": ("MISSING_RESULT" if row["missing"] else "NOT_RUN")
                        if row["status"] == "NOT_RUN" else None,
                        "run_id": run, "attempt": attempt, "report_id": row["report_id"]}
    parts.append({"run_id": run, "attempt": attempt,
                  "workflow_sha": catalog_sha if workflow_sha is None else workflow_sha,
                  "selected_ids": selected, "pending_ids": pending})
    # Stop on no Android progress (including a single repeatedly interrupted case).
    allowed = bool(pending and raw_android and len(parts) < MAX_PARTS)
    data = {"schema_version": 1, "candidate": candidate, "baseline": baseline,
            "catalog_sha": catalog_sha, "fixture_sha256": fixture, "scope": scope,
            "original_ids": ordered, "parts": parts, "records": records,
            "pending_ids": pending, "can_continue": allowed,
            "outcome": outcome(records, pending, allowed)}
    return validate(data, ordered, targets)


def api(path, paginate=False):
    cmd = ["gh", "api", "repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    return json.loads(subprocess.check_output(cmd, text=True, timeout=60))


def check_run(meta, run, attempt, catalog_sha, branch, *, completed):
    require(meta["id"] == run and meta["run_attempt"] == attempt
            and meta["path"].split("@", 1)[0] == WORKFLOW
            and meta["event"] == "workflow_dispatch"
            and meta["head_branch"] == branch and meta["head_sha"] == catalog_sha
            and (meta.get("head_repository") or {}).get("full_name") == os.environ["GITHUB_REPOSITORY"]
            and (not completed or meta["status"] == "completed"),
            "Continuation source run/ref/attempt mismatch")


def check_chain(data, branch, last_meta, *, last_completed):
    """Bind the pinned catalog to the first run and each subsequent workflow SHA."""
    previous = None
    pr = data["candidate"]["pr_number"]
    prefix = f"Регрессия · PR №{pr} · "
    for index, part in enumerate(data["parts"]):
        run, attempt = part["run_id"], part["attempt"]
        last = index == len(data["parts"]) - 1
        meta = last_meta if last else api(f"actions/runs/{run}/attempts/{attempt}")
        check_run(meta, run, attempt, part.get("workflow_sha", data["catalog_sha"]),
                  branch, completed=not last or last_completed)
        title = meta["display_title"]
        require(title.startswith(prefix) if previous is None
                else title == prefix + f"продолжение {previous[0]}/{previous[1]}",
                "Continuation run title and chain disagree")
        previous = (run, attempt)


def checkpoint_catalog(data):
    require(isinstance(data, dict) and data.get("scope") in ("all", "android")
            and sha(data.get("catalog_sha")), "Invalid continuation catalog header")
    return data["scope"], data["catalog_sha"]


def require_catalog_ancestor(catalog_sha):
    current_sha = os.environ.get("GITHUB_SHA")
    require(sha(catalog_sha) and sha(current_sha), "Invalid catalog or workflow SHA")
    try:
        compare = api(f"compare/{catalog_sha}...{current_sha}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError("Cannot verify historical catalog ancestry") from error
    require(isinstance(compare, dict) and compare.get("status") in ("ahead", "identical"),
            "Historical catalog is not an ancestor of the current workflow; do not resume")


def parent_checkpoint(pointer, pr):
    match = re.fullmatch(r"([1-9][0-9]*)/([1-9][0-9]*)", pointer)
    require(match is not None, "resume requires previous_reports=run_id/attempt")
    run, attempt = map(int, match.groups())
    require(run != int(os.environ["GITHUB_RUN_ID"]), "Cannot resume the current run")
    meta = api(f"actions/runs/{run}/attempts/{attempt}")
    require(sha(meta.get("head_sha")), "Invalid continuation workflow SHA")
    check_run(meta, run, attempt, meta["head_sha"], os.environ["GITHUB_REF_NAME"], completed=True)
    pages = api(f"actions/runs/{run}/artifacts?per_page=100", True)
    artifacts = [a for page in pages for a in page["artifacts"]
                 if a["name"] == f"Argon-regression-continuation-{attempt}"]
    require(len(artifacts) == 1 and not artifacts[0]["expired"]
            and positive(artifacts[0]["id"]) and artifacts[0]["size_in_bytes"] <= MAX_BYTES,
            "Missing, expired, ambiguous or oversized continuation artifact")
    raw = subprocess.check_output(["gh", "api",
        f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts/{artifacts[0]['id']}/zip"], timeout=60)
    require(len(raw) <= MAX_BYTES, "Oversized continuation archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        require(archive.namelist() == [NAME] and archive.getinfo(NAME).file_size <= MAX_BYTES,
                "Invalid continuation archive")
        data = json.loads(archive.read(NAME))
    scope, catalog_sha = checkpoint_catalog(data)
    # A PR build may diverge from main. The trusted workflow (not PR code)
    # must still be an ancestor and match the original run via check_chain.
    parts = data.get("parts")
    require(isinstance(parts, list) and parts and isinstance(parts[0], dict), "Missing initial run")
    require_catalog_ancestor(parts[0].get("workflow_sha", catalog_sha))
    ordered, targets = inventory(scope, catalog_sha)
    validate(data, ordered, targets)
    require(data["parts"][-1]["run_id"] == run and data["parts"][-1]["attempt"] == attempt
            and data["fixture_sha256"] == fixture_hash()
            and data["candidate"]["pr_number"] == pr and data["can_continue"],
            "Continuation cannot be resumed with current inputs")
    check_chain(data, os.environ["GITHUB_REF_NAME"], meta, last_completed=True)
    return data


def emit(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for key, value in values.items():
            value = str(value)
            require("\n" not in value and "\r" not in value, "Invalid workflow output")
            out.write(f"{key}={value}\n")


def prepare(root, pointer, pr):
    data = parent_checkpoint(pointer, pr)
    write(root / "resume-parent.json", data)
    c, b = data["candidate"], data["baseline"]
    emit(run_id=c["build_run_id"], baseline_id=b["build_run_id"] if b else "",
         attempt=c["build_attempt"], source_sha=c["source_sha"],
         case_ids=",".join(data["pending_ids"]), scope=data["scope"],
         catalog_sha=data["catalog_sha"])


def verify_identity(root):
    data = read(root / "resume-parent.json")
    identity = read(root / "identity.json")
    require(pin(identity["candidate"]) == data["candidate"]
            and pin(identity.get("baseline")) == data["baseline"],
            "Resumed candidate or baseline bytes/attempt differ from checkpoint")


def create(root, summary_path, output, android_outcome):
    identity, selection = read(root / "identity.json"), read(root / "selection.json")
    # Analysis indices can exceed the checkpoint limit; validate their size separately.
    require(summary_path.is_file() and summary_path.stat().st_size <= 512_000, "Invalid analysis index")
    summary = json.loads(summary_path.read_text())
    parent_path = root / "resume-parent.json"
    parent = read(parent_path) if parent_path.exists() else None
    scope = parent["scope"] if parent else selection["scope"]
    workflow_sha = os.environ["GITHUB_SHA"]
    catalog_sha = parent["catalog_sha"] if parent else os.environ.get("ARGON_CATALOG_SHA", workflow_sha)
    if not parent:
        require(catalog_sha in (workflow_sha, identity["candidate"]["source_sha"]),
                "Unrelated initial catalog")
    ordered, targets = inventory(scope, catalog_sha)
    run, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    candidate, baseline = pin(identity["candidate"]), pin(identity.get("baseline"))
    require(summary["run_id"] == run and summary["run_attempt"] == attempt
            and summary["catalog_sha"] == catalog_sha
            and summary["pr_number"] == candidate["pr_number"]
            and summary["source_sha"] == candidate["source_sha"]
            and summary["build_run_id"] == candidate["build_run_id"]
            and summary["build_attempt"] == candidate["build_attempt"]
            and summary["apk_sha256"] == candidate["apk_sha256"]
            and summary["apk_arch"] == candidate["apk_arch"]
            and summary["apk_artifact_id"] == candidate["apk_artifact_id"]
            and summary["selected_ids"] == selection["case_ids"], "Analysis index identity mismatch")
    rows = {}
    for target in summary["targets"]:
        for row in target["cases"]:
            key = row["case_id"]
            require(key not in rows and targets[key] == target["target"], "Duplicate or wrong target result")
            rows[key] = {"status": row["status"], "report_id": target["report_id"],
                         "missing": row.get("not_run_reason") == "MISSING_RESULT"}
    progress_path = root / "android/progress.json"
    progress = json.loads(progress_path.read_text()) if progress_path.is_file() else {}
    raw = progress.get("cases", {})
    # A missing adapter result after a completed attempt is not silently retried.
    # Only unrecorded cases after a cooperative pause or interrupted Android step.
    pause_path = root / "android/time-budget.json"
    if pause_path.is_file():
        pause = read(pause_path)
        require(pause["reason"] == "TIME_BUDGET" and pause["next_case"] in selection["case_ids"]
                and targets[pause["next_case"]] == "android" and pause["next_case"] not in raw,
                "Invalid Android time-budget marker")
    interrupted = progress.get("installed") is True and (
        pause_path.is_file() or android_outcome in {"failure", "cancelled"})
    data = accumulate(parent=parent, candidate=candidate, baseline=baseline,
                      catalog_sha=catalog_sha, fixture=fixture_hash(), scope=scope,
                      ordered=ordered, targets=targets, selected=selection["case_ids"], rows=rows,
                      raw_android=raw, interrupted=interrupted, run=run, attempt=attempt,
                      workflow_sha=workflow_sha)
    write(output, data)
    counts = {s: sum(r["status"] == s for r in data["records"].values()) for s in sorted(STATES)}
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        out.write("\n## Связанный полный регресс\n\n")
        out.write(f"Итог цепочки: {data['outcome']}; части: {len(data['parts'])}/{MAX_PARTS}; "
                  f"PASS {counts['PASS']}, FAIL {counts['FAIL']}, NOT_RUN {counts['NOT_RUN']}; "
                  f"не завершено {len(data['pending_ids'])}.\n\n")
        for part in data["parts"]:
            out.write(f"- Run {part['run_id']}/{part['attempt']}: "
                      f"{len(part['selected_ids'])} выбрано, {len(part['pending_ids'])} осталось.\n")
        out.write("\nОсталось: " + (", ".join(data["pending_ids"]) or "нет") + "\n")
        if data["pending_ids"] and not data["can_continue"]:
            out.write("\nАвтопродолжение остановлено: лимит частей или отсутствие прогресса.\n")
    emit(continue_needed=str(data["can_continue"]).lower(),
         chain_error=str(data["outcome"] in {"FAIL", "ERROR"}).lower())


def dispatch(path):
    require(os.environ["GITHUB_REF"] == "refs/heads/main", "Only trusted main may dispatch")
    run, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    require(attempt == 1, "Dispatcher retry requires manual verification; no duplicate POST")
    data = read(path)
    scope, catalog_sha = checkpoint_catalog(data)
    ordered, targets = inventory(scope, catalog_sha)
    validate(data, ordered, targets)
    last = data["parts"][-1]
    require(data["can_continue"] and last.get("workflow_sha", data["catalog_sha"]) == os.environ["GITHUB_SHA"]
            and last["run_id"] == run and last["attempt"] == attempt,
            "Current continuation checkpoint mismatch")
    current = api(f"actions/runs/{run}/attempts/{attempt}")
    check_chain(data, "main", current, last_completed=False)
    pr = data["candidate"]["pr_number"]
    require(current["display_title"].startswith(f"Регрессия · PR №{pr} · "), "Run title and PR disagree")
    pointer = f"{run}/{attempt}"
    title = f"Регрессия · PR №{pr} · продолжение {pointer}"
    query = "actions/workflows/visual-regression.yml/runs?branch=main&event=workflow_dispatch&per_page=100"
    query += "&created=" + quote(">=" + current["created_at"], safe="")

    def existing():
        pages = api(query, True)
        runs = [r for page in pages for r in page["workflow_runs"]]
        require(len(runs) < 1000, "Incomplete continuation inventory; inspect manually")
        return [r for r in runs if r["display_title"] == title]

    matches = existing()
    if matches:
        print("Continuation already registered:", [r["id"] for r in matches])
        return
    payload = {"ref": "main", "inputs": {"pr_number": str(pr), "mode": "resume",
                                        "previous_reports": pointer, "auto_baseline": "false"}}
    subprocess.run(["gh", "api", "--method", "POST",
        f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/visual-regression.yml/dispatches",
        "--input", "-"], input=json.dumps(payload), text=True, check=True, timeout=60)
    # Never repeat a POST after an uncertain response.
    for _ in range(12):
        matches = existing()
        if matches:
            print("Continuation registered:", [r["id"] for r in matches])
            return
        time.sleep(5)
    raise RuntimeError("Dispatch response accepted; run not visible. Verify before retry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--parent", required=True)
    p.add_argument("--pr", type=int, required=True)
    v = sub.add_parser("verify")
    v.add_argument("--root", type=Path, required=True)
    c = sub.add_parser("create")
    c.add_argument("--root", type=Path, required=True)
    c.add_argument("--summary", type=Path, required=True)
    c.add_argument("--output", type=Path, required=True)
    c.add_argument("--android-outcome", required=True)
    d = sub.add_parser("dispatch")
    d.add_argument("--checkpoint", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.root, args.parent, args.pr)
    elif args.action == "verify":
        verify_identity(args.root)
    elif args.action == "create":
        create(args.root, args.summary, args.output, args.android_outcome)
    else:
        dispatch(args.checkpoint)


if __name__ == "__main__":
    main()
