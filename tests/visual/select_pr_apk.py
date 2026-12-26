#!/usr/bin/env python3
"""Select a retained Argon Test APK; never infer its source from the current PR head."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

WORKFLOW = ".github/workflows/build-test-branch.yml"
FINAL = "Argon-Test-arm64-v8a"
SIGNED = re.compile(r"Argon-arm64-([0-9a-f]{40})-[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
TITLE = re.compile(r"PR[ №#]+([1-9][0-9]*)\b")


def api(path, paginate=False):
    cmd = ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    if paginate:
        cmd.extend(["--paginate", "--slurp"])
    return json.loads(subprocess.check_output(cmd, text=True))


def inventory(run_id):
    return [a for p in api(f"actions/runs/{run_id}/artifacts?per_page=100", True)
            for a in p["artifacts"] if not a["expired"]]


def artifact_for_run(run, artifacts):
    if (run["path"].split("@", 1)[0] != WORKFLOW or run["head_branch"] != "main"
            or run["event"] != "workflow_dispatch" or run["status"] != "completed"):
        raise ValueError("Not a completed Argon Test build from main")
    matches = [a for a in artifacts if a["name"] == FINAL]
    if not matches:
        matches = [a for a in artifacts if SIGNED.fullmatch(a["name"])]
    if len(matches) != 1:
        raise ValueError("Expected one available ARM64 test APK artifact")
    return matches[0]


def valid_source(data, run, repository, requested_pr=None):
    if (data.get("schema") != 1 or data.get("workflow") != WORKFLOW
            or data.get("repository") != repository or data.get("run_id") != run["id"]
            or data.get("run_number") != run["run_number"]
            or type(data.get("pr_number")) is not int or data["pr_number"] < 1
            or not isinstance(data.get("sha"), str) or not SHA.fullmatch(data["sha"])
            or (requested_pr is not None and data["pr_number"] != requested_pr)):
        raise ValueError("Pinned source metadata does not match requested PR/build")
    return data


def download(artifact_id, path):
    with path.open("wb") as stream:
        subprocess.run(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts/{artifact_id}/zip"],
                       stdout=stream, check=True)


def one_member(archive, name, optional=False):
    matches = [i for i in archive.infolist() if not i.is_dir()
               and Path(i.filename).name == name]
    if not matches and optional:
        return None
    if len(matches) != 1:
        raise ValueError(f"Expected one {name} in artifact")
    return matches[0]


def read_metadata(archive, member):
    if member.file_size > 32768:
        raise ValueError("Oversized source journal")
    return json.loads(archive.read(member))


def extract(run, artifact, artifacts, output, requested_pr):
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        temp = Path(temporary)
        bundle = temp / "apk.zip"
        download(artifact["id"], bundle)
        with zipfile.ZipFile(bundle) as archive:
            embedded = one_member(archive, "test-source.json", optional=True)
            data = read_metadata(archive, embedded) if embedded else None
            journals = [a for a in artifacts if a["name"] == "argon-test-source"]
            if len(journals) > 1:
                raise ValueError("Ambiguous source journal")
            if journals:
                source_zip = temp / "source.zip"
                download(journals[0]["id"], source_zip)
                with zipfile.ZipFile(source_zip) as journal:
                    source = read_metadata(journal, one_member(journal, "source.json"))
                if data is not None and data != source:
                    raise ValueError("Conflicting pinned source journals")
                data = source
            if data is None:
                raise ValueError("No verifiable source journal; refusing to infer PR head")
            source = valid_source(data, run, os.environ["GITHUB_REPOSITORY"], requested_pr)
            named = SIGNED.fullmatch(artifact["name"])
            if named and named[1] != source["sha"]:
                raise ValueError("Artifact name and journal disagree")
            apks = [i for i in archive.infolist() if not i.is_dir() and i.filename.endswith(".apk")]
            if len(apks) != 1:
                raise ValueError("Expected exactly one APK")
            member = apks[0]
            checksum = one_member(archive, Path(member.filename).name + ".sha256", optional=True)
            if checksum is None or checksum.file_size > 4096:
                raise ValueError("APK checksum sidecar is missing or invalid")
            expected = archive.read(checksum).decode("ascii").split()[0]
            sha = hashlib.sha256()
            local = temp / "test.apk"
            with archive.open(member) as stream, local.open("wb") as dest:
                while chunk := stream.read(1024 * 1024):
                    sha.update(chunk)
                    dest.write(chunk)
            digest = sha.hexdigest()
            if digest != expected:
                raise ValueError("APK checksum mismatch")
            shutil.copyfile(local, output)
    return {"pr_number": source["pr_number"], "source_sha": source["sha"],
            "build_run_id": run["id"], "build_attempt": run["run_attempt"],
            "apk_arch": "arm64-v8a", "apk_sha256": digest,
            "apk_artifact_id": artifact["id"], "artifact_created_at": artifact["created_at"],
            "build_conclusion": run.get("conclusion")}


def matching_runs(pr):
    pages = api("actions/workflows/build-test-branch.yml/runs?event=workflow_dispatch&status=completed&per_page=100", True)
    candidates = []
    for page in pages:
        for run in page["workflow_runs"]:
            title = TITLE.search(run.get("display_title") or "")
            if title and int(title[1]) == pr:
                candidates.append(run)
    return sorted(candidates, key=lambda r: (r["created_at"], r["id"]), reverse=True)


def select(pr, run_id, output):
    candidates = [api(f"actions/runs/{run_id}")] if run_id else matching_runs(pr)
    failures = []
    for run in candidates:
        try:
            artifacts = inventory(run["id"])
            artifact = artifact_for_run(run, artifacts)
            return extract(run, artifact, artifacts, output, pr)
        except (ValueError, KeyError, OSError, IndexError, zipfile.BadZipFile,
                subprocess.CalledProcessError) as exc:
            failures.append(f"run {run['id']}: {exc}")
    raise ValueError("No available verifiable APK for requested PR/run. " + "; ".join(failures))


def search_source_hint(pr, run):
    artifacts = inventory(run["id"])
    artifact = artifact_for_run(run, artifacts)
    journals = [a for a in artifacts if a["name"] == "argon-test-source"]
    if len(journals) != 1:
        return None
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "source.zip"
        download(journals[0]["id"], path)
        with zipfile.ZipFile(path) as journal:
            source = valid_source(read_metadata(journal, one_member(journal, "source.json")),
                                  run, os.environ["GITHUB_REPOSITORY"], pr)
    named = SIGNED.fullmatch(artifact["name"])
    if named and named[1] != source["sha"]:
        raise ValueError("Artifact name and journal disagree")
    return source["sha"]


def auto_baseline(pr, candidate, output, *, prefer_search=False):
    from settings_search_index import resolve_search_upgrade
    current = api(f"actions/runs/{candidate['build_run_id']}")
    runs = [run for run in matching_runs(pr) if run["run_number"] < current["run_number"]
            and run.get("conclusion") == "success"]
    errors = (ValueError, KeyError, OSError, IndexError, zipfile.BadZipFile, subprocess.CalledProcessError)
    if prefer_search:
        for run in runs:
            try:
                source = search_source_hint(pr, run)
                if not source:
                    continue
                diff = api(f"compare/{source}...{candidate['source_sha']}")
                files = diff.get("files", [])
                if diff.get("status") not in {"ahead", "identical"} or len(files) >= 300:
                    continue
                index = resolve_search_upgrade(api, source, candidate["source_sha"], files)
                if index["unmapped"] or not any(all(change["after"].values()) for change in index["changes"]):
                    continue
                baseline = select(pr, run["id"], output)
                if baseline["source_sha"] == source and baseline["build_conclusion"] == "success":
                    return baseline
                output.unlink(missing_ok=True)
            except errors:
                continue
    for run in runs:
        try:
            baseline = select(pr, run["id"], output)
            if baseline["build_conclusion"] == "success":
                return baseline
            output.unlink(missing_ok=True)
        except errors:
            continue
    raise ValueError("No previous successful verifiable APK for this PR")


def check_android_catalog(source_sha):
    """Compare Git objects without checking out or executing APK source code."""
    if not SHA.fullmatch(source_sha):
        raise ValueError("Invalid APK source SHA")
    trees = {}
    for path in ("tests/visual", "tests/android", ".github/workflows/visual-regression.yml"):
        sha = source_sha
        for part in path.split("/"):
            if sha not in trees:
                tree = api(f"git/trees/{sha}")
                if tree.get("truncated"):
                    raise ValueError("Incomplete source tree")
                trees[sha] = {entry["path"]: entry["sha"] for entry in tree["tree"]}
            sha = trees[sha].get(part)
            if not sha:
                break
        local = subprocess.check_output(["git", "rev-parse", f"HEAD:{path}"], text=True).strip()
        if sha != local:
            raise ValueError(
                f"Версии {path} в main и исходниках APK {source_sha} различаются. "
                "Запустите visual-regression.yml вручную из ветки PR с тем же ID сборки.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--baseline-run-id", type=int)
    parser.add_argument("--auto-baseline", action="store_true")
    parser.add_argument("--prefer-search-baseline", action="store_true")
    parser.add_argument("--expected-attempt", type=int)
    parser.add_argument("--expected-sha")
    parser.add_argument("--check-android-catalog", action="store_true")
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    if args.pr < 1 or any(x is not None and x < 1 for x in (args.run_id, args.baseline_run_id)):
        raise ValueError("Expected positive PR/run IDs")
    pr = api(f"pulls/{args.pr}")
    if (pr["number"] != args.pr or pr["base"]["ref"] != "main"
            or pr["base"]["repo"]["full_name"] != os.environ["GITHUB_REPOSITORY"]):
        raise ValueError("Expected a PR into this repository's main")
    args.root.mkdir(parents=True, exist_ok=True)
    candidate = select(args.pr, args.run_id, args.root / "candidate/test.apk")
    if args.expected_attempt is not None and (candidate["build_attempt"] != args.expected_attempt
            or candidate["build_conclusion"] != "success"):
        raise ValueError("Candidate attempt is not the expected successful build")
    if args.expected_sha is not None and candidate["source_sha"] != args.expected_sha:
        raise ValueError("Candidate source does not match the pinned build request")
    if args.check_android_catalog:
        check_android_catalog(candidate["source_sha"])
    identity = {"candidate": candidate, "pr_state": pr["state"], "baseline": None}
    if args.baseline_run_id:
        try:
            if args.baseline_run_id == candidate["build_run_id"]:
                raise ValueError("Baseline and candidate must be different runs")
            identity["baseline"] = select(None, args.baseline_run_id, args.root / "baseline/test.apk")
        except (ValueError, KeyError, OSError, IndexError, zipfile.BadZipFile, subprocess.CalledProcessError) as exc:
            identity["baseline_error"] = str(exc)
    elif args.auto_baseline:
        try:
            identity["baseline"] = auto_baseline(args.pr, candidate, args.root / "baseline/test.apk",
                                                 prefer_search=args.prefer_search_baseline)
        except (ValueError, KeyError, OSError, IndexError, zipfile.BadZipFile, subprocess.CalledProcessError) as exc:
            identity["baseline_error"] = str(exc)
    (args.root / "identity.json").write_text(json.dumps(identity, indent=2) + "\n")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"sha={candidate['source_sha']}\nrun_id={candidate['build_run_id']}\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        out.write("## Выбранная сборка\n\n"
                  f"- PR #{args.pr}, состояние: {pr['state']}\n"
                  f"- Actions run {candidate['build_run_id']}, attempt {candidate['build_attempt']}\n"
                  f"- Исходный SHA: {candidate['source_sha']}\n"
                  f"- APK artifact {candidate['apk_artifact_id']}, SHA-256: {candidate['apk_sha256']}\n"
                  f"- Состояние исходной сборки: {candidate['build_conclusion']}\n")
        if identity["baseline"]:
            old = identity["baseline"]
            out.write(f"- Baseline: Actions run {old['build_run_id']}, attempt {old['build_attempt']}, SHA {old['source_sha']}.\n")
        if identity.get("baseline_error"):
            out.write("- Baseline недоступен; кейс обновления будет отмечен NOT_RUN.\n")


if __name__ == "__main__":
    main()
