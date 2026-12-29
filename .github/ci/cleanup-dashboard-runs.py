"""Bounded retention for dashboard service runs only."""
import json
import os
import subprocess

WORKFLOWS = ("update-dashboard.yml", "deploy-dashboard.yml")
KEEP_RUNS = 25
MAX_DELETE = 100


def candidates(runs, workflow, protected):
    path = ".github/workflows/" + workflow
    if any(r["path"].split("@", 1)[0] != path for r in runs):
        raise ValueError("Unexpected workflow path")
    unique = {r["id"]: r for r in runs}
    ordered = sorted(unique.values(), key=lambda r: (r["created_at"], r["id"]), reverse=True)
    return [r["id"] for r in ordered[KEEP_RUNS:]
            if r["status"] == "completed" 
            and r["id"] not in protected]


def api(*args):
    return subprocess.check_output(["gh", "api", *args], text=True)


def main():
    repo = os.environ["GH_REPO"]
    if repo != "Loopfade/argon" or os.environ["GITHUB_REF"] != "refs/heads/main":
        raise ValueError("Unexpected repository or ref")
    # Preserve run links in issues, PRs and review comments; fail closed on API errors.
    import re
    protected = set()
    for endpoint in ("issues?state=all&per_page=100", "issues/comments?per_page=100",
                     "pulls/comments?per_page=100"):
        pages = json.loads(api("--paginate", "--slurp", f"repos/{repo}/{endpoint}"))
        for page in pages:
            for item in page:
                protected.update(int(x) for x in re.findall(
                    r"actions/runs/(\d+)", item.get("body") or ""))
    plans = []
    for workflow in WORKFLOWS:
        pages = json.loads(api("--paginate", "--slurp",
            f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=100"))
        runs = [r for page in pages for r in page["workflow_runs"]]
        plans.extend(candidates(runs, workflow, protected))
    for run_id in plans[:MAX_DELETE]:
        print(f"DELETE: {run_id}", flush=True)
        api("--method", "DELETE", f"repos/{repo}/actions/runs/{run_id}")
    print(f"Candidates: {len(plans)}; batch limit: {MAX_DELETE}")


if __name__ == "__main__":
    main()
