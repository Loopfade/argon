"""Plan first. Only the scheduled run on main may delete anything."""
from datetime import datetime, timezone
import json
import os
import re
import subprocess

REPO = "Loopfade/argon"
REG = "visual-regression"
APK = "build-test-branch"
KEEP = {"validate": 50, REG: 30, APK: 20, "continue-build": 10,
        "regression-after-build": 10, "build-all-no-publish": 10}
LIMIT = 100


def api(path, *args):
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}", *args], text=True)


def pages(path, key=None):
    data = json.loads(api(path + ("&" if "?" in path else "?") + "per_page=100",
                          "--paginate", "--slurp"))
    if not data:
        raise ValueError("Empty API response")
    return [item for page in data for item in (page[key] if key else page)]


def age(now, stamp):
    return (now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).days


def references(items):
    return {int(i) for item in items for i in re.findall(
        r"(?:actions/runs/|regression-)([0-9]+)", item.get("body") or "")}


def summary_days(run, pr, summary):
    attempt = run["run_attempt"]
    if (summary["run_id"], summary["run_attempt"], summary["pr_number"]) != (
            run["id"], attempt, pr) or summary["summary_id"] != f"regression-{run['id']}-{attempt}":
        return None
    rows = [c for t in summary["targets"] for c in t["cases"]]
    if not rows or sorted(c["case_id"] for c in rows) != sorted(summary["selected_ids"]):
        return None
    clean = (run["conclusion"] == "success"
             and summary.get("outcome") == "PASS"
             and all(t["availability"] == "REPORT_READY" for t in summary["targets"])
             and all(c["status"] == "PASS" for c in rows))
    return 3 if clean else 14


def artifact_days(name, attempt, days):
    if re.fullmatch(rf"Argon-regression-worker-{attempt}-worker-[0-9]+", name):
        return 3
    if re.fullmatch(rf"Argon-regression-diagnostics(?:-home-theme|-settings-bookmarks"
                    rf"|-navigation-ua|-cert-media-pwa|-exit)?-{attempt}", name):
        return days
    return None


def merged(rid, attempt):
    jobs = pages(f"actions/runs/{rid}/attempts/{attempt}/jobs", "jobs")
    return any(j["name"] == "Объединить результаты и сформировать единый отчёт"
               and any(step["name"] == "Проверить назначения и объединить Android-результаты"
                       and step["conclusion"] == "success" for step in j["steps"])
               for j in jobs)


def previous_apks(runs, live, pulls):
    """Reserve a usable ARM64 build for each open PR and the next PR."""
    pending = {n for n, p in pulls.items() if p["state"] == "open"}
    pending.add(max(pulls, default=0) + 1)
    builds = (r for r in runs if r["path"] == f".github/workflows/{APK}.yml"
              and r["status"] == "completed" and r["conclusion"] == "success"
              and r["head_branch"] == "main" and r["event"] == "workflow_dispatch")
    for run in sorted(builds, key=lambda r: r["run_number"], reverse=True):
        match = re.search(r"PR[ №#]+([1-9][0-9]*)\b", run["display_title"])
        if not match or int(match[1]) not in pulls:
            continue
        eligible = {n for n in pending if n > int(match[1])}
        if not eligible:
            continue
        names = [a["name"] for a in live.get(run["id"], ())]
        final = names.count("Argon-Test-arm64-v8a")
        signed = sum(bool(re.fullmatch(r"Argon-arm64-[0-9a-f]{40}-[0-9a-f]{64}", name))
                     for name in names)
        if (final or signed) == 1 and names.count("argon-test-source") <= 1:
            yield run["id"]
            pending -= eligible
            if not pending:
                break


def plan(now, runs, artifacts, pulls, protected, summaries):
    active = {p["head"]["ref"] for p in pulls.values() if p["state"] == "open"}
    live = {}
    for item in artifacts:
        if not item["expired"] and item.get("workflow_run"):
            live.setdefault(item["workflow_run"]["id"], []).append(item)
    protected = set(protected)
    protected.update(previous_apks(runs, live, pulls))
    full = []
    for run in runs:
        if run["path"] != f".github/workflows/{REG}.yml":
            continue
        rid = run["id"]
        checkpoint = any(a["name"].startswith("Argon-regression-continuation-")
                         for a in live.get(rid, []))
        if checkpoint or rid in protected:
            protected.update(int(n) for n in re.findall(r"APK ([0-9]+)", run["display_title"]))
            if checkpoint and (rid, run["run_attempt"]) not in summaries:
                raise ValueError("Missing summary for continuation")
    for (rid, attempt), summary in summaries.items():
        if not summary:
            continue
        if summary.get("mode") == "full":
            full.append((rid, summary["build_run_id"]))
        if rid in protected or any(a["name"].startswith("Argon-regression-continuation-")
                                   for a in live.get(rid, [])):
            protected.add(summary["build_run_id"])
    # Keep the latest full baseline and its build even after PR closure.
    if full:
        protected.update(max(full))
    for workflow, keep in KEEP.items():
        path = f".github/workflows/{workflow}.yml"
        ordered = sorted((r for r in runs if r["path"] == path),
                         key=lambda r: (r["created_at"], r["id"]), reverse=True)
        for rank, run in enumerate(ordered):
            rid = run["id"]
            if (rid in protected or run["status"] != "completed" or run["head_branch"] in active
                    or any(p["number"] not in pulls or pulls[p["number"]]["state"] != "closed"
                           for p in run["pull_requests"])):
                continue
            elapsed = age(now, run["updated_at"])
            if workflow in (REG, APK):
                match = re.search(r"PR №([0-9]+)\b", run["display_title"])
                if not match:
                    continue
                pr = int(match[1])
                pull = pulls.get(pr)
                if not pull or pull["state"] != "closed" or not pull["closed_at"]:
                    continue
                elapsed = min(elapsed, age(now, pull["closed_at"]))
            if not live.get(rid):
                # Deleting a run also removes all its artifacts.
                if rank >= keep and elapsed >= (90 if workflow == REG else 7):
                    yield rid, "runs", rid
                continue
            if workflow == APK and elapsed >= 7:
                for item in live[rid]:
                    if re.fullmatch(r"Argon-arm(?:64)?-[0-9a-f]{40}-[0-9a-f]{64}", item["name"]):
                        yield rid, "artifacts", item["id"]
            if workflow == REG and elapsed >= 3:
                attempt = run["run_attempt"]
                summary = summaries.get((rid, attempt))
                if not summary:
                    continue
                days = summary_days(run, pr, summary)
                if days is None:
                    continue
                if not merged(rid, attempt):
                    continue
                for item in live[rid]:
                    ttl = artifact_days(item["name"], attempt, days)
                    if ttl and elapsed >= ttl:
                        yield rid, "artifacts", item["id"]


def main():
    if os.environ["GITHUB_REPOSITORY"] != REPO or os.environ["GITHUB_REF"] != "refs/heads/main":
        raise ValueError("Unexpected repository or branch")
    apply = os.environ["GITHUB_EVENT_NAME"] == "schedule"
    now = datetime.now(timezone.utc)
    pulls = {p["number"]: p for p in pages("pulls?state=all")}
    protected = set()
    for path in ("issues?state=all", "issues/comments", "pulls/comments"):
        protected.update(references(pages(path)))
    runs = []
    for workflow in KEEP:
        batch = pages(f"actions/workflows/{workflow}.yml/runs", "workflow_runs")
        if any(r["path"] != f".github/workflows/{workflow}.yml" for r in batch):
            raise ValueError("Unexpected workflow")
        runs.extend(batch)
    if any(r["status"] != "completed" for r in runs):
        print("Build or check in progress, skipping cleanup")
        return
    artifacts = pages("actions/artifacts", "artifacts")
    tree = json.loads(api("git/trees/dashboard?recursive=1"))
    if tree["truncated"]:
        raise ValueError("Incomplete dashboard tree")
    paths = {e["path"] for e in tree["tree"] if e["type"] == "blob"}
    summaries = {}
    for r in runs:
        if r["path"] != f".github/workflows/{REG}.yml":
            continue
        key = r["id"], r["run_attempt"]
        path = f"visual-analysis/regression-{key[0]}-{key[1]}.json"
        if path in paths:
            summaries[key] = json.loads(api(f"contents/{path}?ref=dashboard", "-H",
                                            "Accept: application/vnd.github.raw+json"))
    actions = list(dict.fromkeys(plan(now, runs, artifacts, pulls, protected, summaries)))
    print(f"Candidates={len(actions)} limit={LIMIT} apply={apply}")
    for rid, kind, ident in actions[:LIMIT]:
        print(f"{kind}/{ident} run={rid}", flush=True)
        if not apply:
            continue
        current = json.loads(api(f"actions/runs/{rid}"))
        if current["status"] != "completed" or current["updated_at"] != next(
                r["updated_at"] for r in runs if r["id"] == rid):
            continue
        match = re.search(r"PR №([0-9]+)\b", current["display_title"])
        numbers = {p["number"] for p in current["pull_requests"]}
        if match:
            numbers.add(int(match[1]))
        if any(json.loads(api(f"pulls/{number}"))["state"] != "closed" for number in numbers):
            continue
        if kind == "runs" and any(not a["expired"] for a in pages(
                f"actions/runs/{rid}/artifacts", "artifacts")):
            continue
        api(f"actions/{kind}/{ident}", "--method", "DELETE")


if __name__ == "__main__":
    main()
