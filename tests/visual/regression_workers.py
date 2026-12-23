#!/usr/bin/env python3
"""Read-only coordinator/worker protocol for independent Android profiles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from toolbar_matrix import POSITIONS, aggregate

ARTIFACT = "Argon-regression-worker"
BOUNDARY = "<<< ARGON WORKER "
MANIFEST = "worker-shards.json"
RECEIPT = "worker-result.json"
MAX_JSON = 1_000_000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_JSON,
            "Missing or oversized worker metadata: " + path.name)
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    require(len(raw.encode()) <= MAX_JSON, "Oversized worker metadata")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(raw, encoding="utf-8")
    tmp.replace(path)


def sha256(path):
    require(path.is_file() and not path.is_symlink(), "Missing or unsafe file: " + path.name)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fixture_digest():
    return hashlib.sha256(os.environ.get("ARGON_PWA_PERMISSIONS_FIXTURE", "").encode()).hexdigest()


def ordered_android(catalog, plan, selection):
    by_id = {c["id"]: c["target"] for c in catalog["cases"]}
    ordered = [key for stage in plan["stages"] for key in stage["case_ids"]]
    require(len(ordered) == len(set(ordered)) and set(ordered) == set(by_id),
            "Catalog and plan disagree")
    chosen = selection["case_ids"]
    require(isinstance(chosen, list) and chosen == [key for key in ordered if key in chosen],
            "Invalid selected case order")
    return [key for key in chosen if by_id[key] == "android"]


def assignments(catalog, plan, selection):
    """LPT-style deterministic estimate; preserve original order within every worker."""
    ordered = ordered_android(catalog, plan, selection)
    if not ordered:
        return []
    policy = plan.get("android_worker_policy")
    if policy is None:
        # Legacy pinned runner/catalog: one original Android execution.
        return [{"id": "worker-1", "case_ids": ordered}]
    require(plan.get("android_toolbar_positions") == list(POSITIONS)
            and type(policy.get("full")) is int and type(policy.get("p0")) is int
            and (policy["full"], policy["p0"]) in {(8, 4), (4, 2)}
            and type(policy.get("large_selection")) is int and policy["large_selection"] > 2,
            "Invalid Android worker policy")
    weights = policy.get("weights", {})
    require(isinstance(weights, dict)
            and set(weights) <= {c["id"] for c in catalog["cases"] if c["target"] == "android"}
            and all(type(v) is int and 1 <= v <= 64 for v in weights.values()),
            "Invalid estimated case weights")
    profile = selection["profile"]
    limit = policy["full"] if profile == "full" else policy["p0"] if profile == "p0" else (
        policy["full"] if len(ordered) >= policy["large_selection"] else policy["p0"])
    affinity = policy.get("affinity", [])
    require(isinstance(affinity, list) and all(isinstance(group, list) and len(group) >= 2
            and all(isinstance(key, str) for key in group) for group in affinity), "Invalid worker affinity")
    members = [key for group in affinity for key in group]
    require(len(members) == len(set(members))
            and set(members) <= {c["id"] for c in catalog["cases"] if c["target"] == "android"},
            "Invalid or overlapping worker affinity")
    units = [[key for key in ordered if key in group] for group in affinity]
    units = [group for group in units if group] + [[key] for key in ordered if key not in members]
    weight = lambda unit: sum(weights.get(key, 1) for key in unit)
    order_index = {key: i for i, key in enumerate(ordered)}
    buckets = [[] for _ in range(min(limit, len(units)))]
    loads = [0] * len(buckets)
    for unit in sorted(units, key=lambda group: (-weight(group), order_index[group[0]])):
        i = min(range(len(buckets)), key=lambda j: (loads[j], j))
        buckets[i].extend(unit)
        loads[i] += weight(unit)
    return [{"id": f"worker-{i+1}", "case_ids": [key for key in ordered if key in bucket]}
            for i, bucket in enumerate(buckets)]


def catalog_data(catalog_root, expected_sha):
    require(re.fullmatch(r"[a-f0-9]{40}", expected_sha or ""), "Invalid pinned catalog SHA")
    actual = subprocess.check_output(
        ["git", "-C", str(catalog_root), "rev-parse", "HEAD"], text=True).strip()
    require(actual == expected_sha, "Worker catalog checkout mismatch")
    return read(catalog_root / "tests/visual/cases.json"), read(catalog_root / "tests/visual/plan.json")


def make_manifest(root, catalog_root, catalog_sha):
    return build_manifest(root, catalog_sha, *catalog_data(catalog_root, catalog_sha))


def build_manifest(root, catalog_sha, catalog, plan):
    selection = read(root / "selection.json")
    data = {"schema": 1, "run_id": os.environ["GITHUB_RUN_ID"],
            "attempt": os.environ["GITHUB_RUN_ATTEMPT"], "catalog_sha": catalog_sha,
            "identity_sha256": sha256(root / "identity.json"),
            "selection_sha256": sha256(root / "selection.json"),
            "fixture_sha256": fixture_digest(),
            "workers": assignments(catalog, plan, selection)}
    write(root / MANIFEST, data)
    return data


def verify_manifest(root, catalog_root, expected_sha, manifest_sha):
    require(sha256(root / MANIFEST) == manifest_sha, "Worker manifest digest mismatch")
    data = read(root / MANIFEST)
    catalog, plan = catalog_data(catalog_root, expected_sha)
    require(data == {"schema": 1, "run_id": os.environ["GITHUB_RUN_ID"],
                     "attempt": os.environ["GITHUB_RUN_ATTEMPT"], "catalog_sha": expected_sha,
                     "identity_sha256": sha256(root / "identity.json"),
                     "selection_sha256": sha256(root / "selection.json"),
                     "fixture_sha256": fixture_digest(),
                     "workers": assignments(catalog, plan, read(root / "selection.json"))},
            "Worker manifest identity or assignment mismatch")
    return data, plan


def shard_selection(selection, worker):
    chosen = worker["case_ids"]
    return {**selection, "case_ids": chosen,
            "unsupported": [key for key in selection.get("unsupported", []) if key in chosen],
            "reasons": {key: value for key, value in selection.get("reasons", {}).items() if key in chosen}}


def prepare_worker(root, catalog_root, expected_sha, manifest_sha, worker_id):
    data, _ = verify_manifest(root, catalog_root, expected_sha, manifest_sha)
    worker = next((w for w in data["workers"] if w["id"] == worker_id), None)
    require(worker is not None, "Unknown worker")
    identity = read(root / "identity.json")
    for role in ("candidate", "baseline"):
        pin = identity.get(role)
        path = root / role / "test.apk"
        if pin is None:
            require(role == "baseline" and not path.exists(), "Unexpected or missing APK")
        else:
            require(sha256(path) == pin["apk_sha256"], "Pinned APK digest mismatch: " + role)
    selection = shard_selection(read(root / "selection.json"), worker)
    write(root / "selection.json", selection)
    receipt = {"schema": 1, "manifest_sha256": manifest_sha, "worker": worker,
               "identity_sha256": data["identity_sha256"],
               "selection_sha256": sha256(root / "selection.json")}
    write(root / RECEIPT, receipt)
    return receipt


def finish_worker(root, outcome):
    require(outcome in {"success", "failure", "cancelled", "skipped"}, "Invalid worker outcome")
    receipt = read(root / RECEIPT)
    require(receipt["identity_sha256"] == sha256(root / "identity.json")
            and receipt["selection_sha256"] == sha256(root / "selection.json"),
            "Worker changed pinned identity or selection")
    write(root / RECEIPT, {**receipt, "outcome": outcome})


def safe_copy(src, dst):
    if not src.exists():
        return
    require(not src.is_symlink(), "Symlink in worker evidence")
    if src.is_dir():
        dst.mkdir(parents=True, exist_ok=True)
        for child in src.iterdir():
            safe_copy(child, dst / child.name)
    elif src.is_file() and src.suffix.lower() != ".apk":
        require(not dst.exists(), "Worker evidence path collision")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    else:
        require(src.is_file() and src.suffix.lower() == ".apk", "Invalid worker evidence")


def worker_artifacts(downloads, names):
    """The pinned download action flattens even a single pattern match."""
    if not downloads.exists():
        return {}
    require(downloads.is_dir() and not downloads.is_symlink(), "Unsafe worker downloads")
    entries = {p.name for p in downloads.iterdir()}
    if RECEIPT not in entries:
        require(entries <= names, "Unexpected worker artifact")
        return {name: downloads / name for name in entries}
    # One returned archive can be flattened even if several workers were
    # assigned. All normal receipt and identity checks still apply in merge().
    require(entries <= {RECEIPT, "android", "reports", "upgrade"},
            "Unexpected flattened worker artifact")
    receipt = read(downloads / RECEIPT)
    worker = receipt.get("worker")
    require(isinstance(worker, dict) and isinstance(worker.get("id"), str),
            "Wrong worker receipt")
    matches = [name for name in names if name.endswith("-" + worker["id"])]
    require(len(matches) == 1, "Unexpected flattened worker identity")
    return {matches[0]: downloads}


def merge(root, downloads, catalog_root, expected_sha, manifest_sha):
    data, plan = verify_manifest(root, catalog_root, expected_sha, manifest_sha)
    selection = read(root / "selection.json")
    workers = data["workers"]
    if not workers:
        return "skipped"
    names = {f"{ARTIFACT}-{data['attempt']}-{w['id']}" for w in workers}
    artifacts = worker_artifacts(downloads, names)
    android = root / "android"
    require(not android.exists(), "Android aggregate already exists")
    android.mkdir(parents=True)
    installed, incomplete = False, False
    results, ledger = {}, []
    matrix = plan.get("android_toolbar_positions") == list(POSITIONS)
    log = android / "logcat.txt"
    with log.open("wb") as stream:
        for worker in workers:
            wid, assigned = worker["id"], worker["case_ids"]
            artifact = artifacts.get(f"{ARTIFACT}-{data['attempt']}-{wid}")
            if artifact is None or not artifact.is_dir():
                incomplete = True
                ledger.append({"worker": worker, "outcome": "MISSING_ARTIFACT"})
                continue
            require(not artifact.is_symlink(), "Unsafe worker artifact")
            receipt = read(artifact / RECEIPT)
            subset = shard_selection(selection, worker)
            subset_bytes = (json.dumps(subset, ensure_ascii=False, indent=2) + "\n").encode()
            expected = {"schema": 1, "manifest_sha256": manifest_sha, "worker": worker,
                        "identity_sha256": data["identity_sha256"],
                        "selection_sha256": hashlib.sha256(subset_bytes).hexdigest(),
                        "outcome": receipt.get("outcome")}
            require(receipt == expected and receipt["outcome"] in
                    {"success", "failure", "cancelled", "skipped"}, "Wrong worker receipt")
            source = artifact / "android"
            require(not source.is_symlink(), "Unsafe Android evidence")
            progress = read(source / "progress.json") if (source / "progress.json").exists() else {
                "installed": False, "cases": {}}
            raw = progress["cases"]
            require(type(progress["installed"]) is bool and isinstance(raw, dict)
                    and (progress["installed"] or not raw) and set(raw) <= set(assigned)
                    and not set(raw) & set(results), "Unexpected or duplicate Android result")
            for key, row in raw.items():
                require(isinstance(row, dict) and row.get("status") in {"PASS", "FAIL", "NOT_RUN"},
                        "Invalid Android result")
                if matrix:
                    require(row == aggregate(row.get("toolbar_positions", {})),
                            "Android result contradicts position evidence")
                results[key] = row
            installed |= progress["installed"]
            incomplete |= receipt["outcome"] != "success" or set(raw) != set(assigned)
            pause = source / "time-budget.json"
            if pause.exists():
                marker = read(pause)
                require(marker.get("reason") == "TIME_BUDGET"
                        and marker.get("next_case") in set(assigned) - set(raw),
                        "Invalid worker budget marker")
            ledger.append({**receipt, "installed": progress["installed"],
                           "finished_ids": [key for key in assigned if key in raw]})
            meta = root / "reports" / "workers" / wid
            safe_copy(artifact / RECEIPT, meta / RECEIPT)
            safe_copy(artifact / "reports", meta / "runtime")
            safe_copy(artifact / "upgrade" / "reports", meta / "upgrade")
            if source.is_dir():
                require(not source.is_symlink(), "Unsafe Android evidence")
                for path in source.iterdir():
                    if path.name in assigned or path.name in {key + ".log" for key in assigned}:
                        safe_copy(path, android / path.name)
                    else:
                        require(not re.fullmatch(r"[A-Z]+-\d+(?:\.log)?", path.name),
                                "Unassigned case evidence")
                        safe_copy(path, meta / "android" / path.name)
                worker_log = source / "logcat.txt"
                if worker_log.is_file() and worker_log.stat().st_size:
                    require(not worker_log.is_symlink(), "Unsafe worker log")
                    if len(workers) > 1:
                        stream.write((BOUNDARY + wid + " >>>\n").encode())
                    with worker_log.open("rb") as part:
                        shutil.copyfileobj(part, stream)
                    stream.write(b"\n")
    write(android / "progress.json", {"installed": installed,
          "cases": {key: results[key] for key in selection["case_ids"] if key in results}})
    write(root / "reports" / "worker-ledger.json", {"manifest": data, "workers": ledger})
    return "failure" if incomplete else "success"


def emit(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for key, value in values.items():
            out.write(f"{key}={value}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "worker", "finish", "merge"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--catalog-root", type=Path, default=Path("."))
    parser.add_argument("--catalog-sha", default="")
    parser.add_argument("--manifest-sha", default="")
    parser.add_argument("--worker", default="")
    parser.add_argument("--outcome", default="")
    parser.add_argument("--downloads", type=Path)
    args = parser.parse_args()
    if args.command == "plan":
        catalog, plan = catalog_data(args.catalog_root, args.catalog_sha)
        data = build_manifest(args.root, args.catalog_sha, catalog, plan)
        matrix = {"include": [{"id": w["id"]} for w in data["workers"]] or [{"id": "none"}]}
        emit(matrix=json.dumps(matrix, separators=(",", ":")),
             has_workers=str(bool(data["workers"])).lower(),
             manifest_sha=sha256(args.root / MANIFEST))
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write("\n## Android workers (estimated load)\n\n")
            weights = plan.get("android_worker_policy", {}).get("weights", {})
            for worker in data["workers"]:
                load = sum(weights.get(key, 1) for key in worker["case_ids"])
                out.write(f"- {worker['id']} (weight {load}): {', '.join(worker['case_ids'])}\n")
    elif args.command == "worker":
        prepare_worker(args.root, args.catalog_root, args.catalog_sha, args.manifest_sha, args.worker)
    elif args.command == "finish":
        finish_worker(args.root, args.outcome)
    else:
        require(args.downloads is not None, "Missing worker artifact directory")
        emit(android_outcome=merge(args.root, args.downloads, args.catalog_root,
                                   args.catalog_sha, args.manifest_sha))


if __name__ == "__main__":
    main()
