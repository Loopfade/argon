"""Submit one main dispatch and require its exact Actions run ID."""
import json
import subprocess


def send(repository, workflow, inputs=None):
    body = {"ref": "main"}
    if inputs is not None:
        body["inputs"] = inputs
    result = subprocess.run(
        ["gh", "api", "--method", "POST",
         f"repos/{repository}/actions/workflows/{workflow}/dispatches",
         "-H", "X-GitHub-Api-Version: 2026-03-10", "--input", "-"],
        input=json.dumps(body), text=True, check=True, stdout=subprocess.PIPE, timeout=60)
    # A missing response does not imply the request was rejected.
    response = json.loads(result.stdout or "{}")
    run_id = response.get("workflow_run_id")
    if type(run_id) is not int or run_id < 1:
        raise RuntimeError(f"{workflow}: нет ID, проверьте Actions до повторного запуска")
    print(f"{workflow}: https://github.com/{repository}/actions/runs/{run_id}")
    return run_id
