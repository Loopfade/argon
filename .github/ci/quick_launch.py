"""Small main-only entry points for the existing Android workflows."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/visual"))
from select_pr_apk import api, latest_run


def current_pr(repo):
    pages = api("pulls?state=open&base=main&per_page=100", True)
    ids = [p["number"] for page in pages for p in page
           if (p["head"]["repo"] or {}).get("full_name") == repo]
    if len(ids) != 1:
        raise ValueError(f"Нужен один открытый PR этого репозитория в main. Найдено {len(ids)}")
    return ids[0]


def request(action, pr, mode, cases):
    inputs = {"pr_number": str(pr)}
    if action == "build" and mode in ("none", "p0", "full", "failed") and not cases:
        inputs.update(regression_mode=mode, runner="ubuntu-24.04", auto_continue="true")
        return "build-test-branch.yml", inputs, None
    if action != "test" or mode not in ("p0", "full", "failed", "targeted", "changed"):
        raise ValueError("Неизвестный профиль")
    ids = sorted(set(s.strip() for s in cases.split(","))) if cases.strip() else []
    if bool(ids) != (mode == "targeted") or any(
            not re.fullmatch(r"[A-Z][A-Z0-9]*-[0-9]+", s) for s in ids):
        raise ValueError("Укажите ID через запятую только для targeted")
    run = latest_run(pr)
    inputs.update(mode=mode, case_ids=",".join(ids), scope="android",
                  build_run_id=str(run["id"]), auto_baseline="true")
    return "visual-regression.yml", inputs, run


def find_run(workflow, inputs, build):
    query = f"actions/workflows/{workflow}/runs?branch=main&event=workflow_dispatch&per_page=100"
    pr = inputs["pr_number"]
    mode = inputs["mode"]
    suffix = f" · {mode}" + (" · " + inputs["case_ids"] if inputs["case_ids"] else "")
    prefix = f"Регрессия · PR №{pr} · "
    titles = {prefix + f"APK {build['id']}" + suffix,
              prefix + f"авто APK {build['id']}/{build['run_attempt']}" + suffix}
    from urllib.parse import quote
    query += "&created=" + quote(">=" + build["created_at"], safe="")
    for page in api(query, True):
        for run in page["workflow_runs"]:
            if run["display_title"] in titles and run["status"] != "completed":
                return run["html_url"]


def main():
    if os.environ["GITHUB_REF"] != "refs/heads/main" or os.environ["GITHUB_RUN_ATTEMPT"] != "1":
        raise ValueError("Используйте Run workflow из main для нового запуска")
    repo = os.environ["GITHUB_REPOSITORY"]
    workflow, inputs, build = request(sys.argv[1], current_pr(repo), os.environ["MODE"],
                                      os.environ.get("CASES", ""))
    if build:
        url = find_run(workflow, inputs, build)
        if url:
            print(f"Уже запущено: {url}")
            return
    endpoint = f"repos/{repo}/actions/workflows/{workflow}/dispatches"
    subprocess.run(["gh", "api", "--method", "POST", endpoint, "--input", "-"],
                   input=json.dumps({"ref": "main", "inputs": inputs}), text=True, check=True)
    print(f"PR №{inputs['pr_number']} · {workflow} · {os.environ['MODE']}")
    if build:
        for _ in range(5):
            time.sleep(3)
            url = find_run(workflow, inputs, build)
            if url:
                print(url)
                return
        print("::warning::GitHub принял запрос, проверьте статус в Actions. Повтор не отправлен.")


if __name__ == "__main__":
    main()
