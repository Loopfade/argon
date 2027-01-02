from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("retention", ROOT / ".github/ci/actions_retention.py")
ret = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ret)
NOW = datetime(2027, 1, 21, tzinfo=timezone.utc)
OLD = "2027-01-01T00:00:00Z"


class Retention(unittest.TestCase):
    def setUp(self):
        self.merged = patch.object(ret, "merged", return_value=True).start()
        self.addCleanup(patch.stopall)
        self.pull = dict(state="closed", closed_at=OLD, head=dict(ref="topic"))
        self.run = dict(id=1, run_attempt=1, run_number=1, event="workflow_dispatch", created_at=OLD, updated_at=OLD, status="completed",
                        conclusion="success", head_branch="main", pull_requests=[],
                        display_title="Регрессия · PR №8 · targeted",
                        path=".github/workflows/visual-regression.yml")
        self.row = dict(case_id="HOME-008", status="PASS")
        self.summary = dict(summary_id="regression-1-1", pr_number=8, run_attempt=1, run_id=1,
                            selected_ids=["HOME-008"], outcome="PASS", build_run_id=99,
                            targets=[dict(availability="REPORT_READY", cases=[self.row])])
        self.names = ["Argon-regression-" + part for part in (
            "diagnostics-home-theme-1", "worker-1-worker-2", "json-1", "continuation-1",
            "analysis-1", "worker-2-worker-2", "diagnostics-1-unknown")]

    def actions(self, protected=()):
        items = [dict(id=i, name=n, expired=False, workflow_run={"id": 1})
                 for i, n in enumerate(self.names, 10)]
        return list(ret.plan(NOW, [self.run], items, {8: self.pull}, protected,
                             {(1, 1): self.summary}))

    def test_only_current_attempt_after_three_days(self):
        self.run["updated_at"] = "2027-01-18T00:00:00Z"
        self.assertEqual(self.actions(), [(1, "artifacts", 10), (1, "artifacts", 11)])
        for status in ("NOT_RUN", "FAIL"):
            self.row["status"] = status
            self.assertEqual(self.actions(), [(1, "artifacts", 11)])
        self.run["updated_at"] = OLD
        self.assertEqual(len(self.actions()), 2)
        self.run["updated_at"] = "2027-01-18T00:00:01Z"
        self.assertFalse(self.actions())

    def test_incomplete_or_wrong_publication(self):
        self.summary["selected_ids"].append("missing")
        self.assertFalse(self.actions())
        self.summary["selected_ids"].pop()
        self.summary["run_attempt"] = 2
        self.assertFalse(self.actions())
        self.summary = None
        self.assertFalse(self.actions())

    def test_references_open_active_and_release(self):
        for body in ("actions/runs/1/job/2", "regression-1-1"):
            self.assertFalse(self.actions(ret.references([{"body": body}])))
        self.pull["state"] = "open"
        self.assertFalse(self.actions())
        self.pull["state"] = "closed"
        self.run["status"] = "queued"
        self.assertFalse(self.actions())
        self.run.update(status="completed", path=".github/workflows/build-all.yml")
        self.assertFalse(self.actions())

    def test_closed_pr_apk(self):
        self.run["path"] = ".github/workflows/build-test-branch.yml"
        self.names = ["Argon-arm-" + "a"*40 + "-" + "b"*64, "argon-test-source"]
        self.pull["closed_at"] = "2027-01-14T00:00:01Z"
        self.assertFalse(self.actions())
        self.pull["closed_at"] = "2027-01-14T00:00:00Z"
        self.assertEqual(self.actions(), [(1, "artifacts", 10)])

    def test_reserve_previous_arm64_before_and_after_pr_closure(self):
        pulls = {8: self.pull, 9: dict(self.pull, state="open", closed_at=None)}
        runs = [dict(self.run, id=i, run_number=i, path=".github/workflows/build-test-branch.yml",
                     display_title=f"Тестовая сборка Argon — PR №{9 if i == 6 else 8}")
                for i in range(1, 7)]
        runs[3]["conclusion"] = "failure"
        items = [dict(id=i+10, expired=i == 5, workflow_run={"id": i},
                      name=("Argon-arm-" if i == 3 else "Argon-arm64-") + "a"*40 + "-" + "b"*64)
                 for i in range(1, 7)]
        def deleted():
            return {rid for rid, _, _ in ret.plan(NOW, runs, items, pulls, set(), {})}
        self.assertEqual(deleted(), {1, 3, 4})
        pulls[9] = self.pull
        self.assertEqual(deleted(), {1, 2, 3, 4})
        items[-1]["expired"] = True
        self.assertEqual(deleted(), {1, 3, 4})

    def test_history_limits_and_cascade(self):
        self.pull["closed_at"] = "2026-09-01T00:00:00Z"
        for workflow, count in ret.KEEP.items():
            runs = [dict(self.run, id=i+1, path=f".github/workflows/{workflow}.yml",
                         updated_at="2026-09-01T00:00:00Z") for i in range(count+1)]
            def check(items):
                return list(ret.plan(NOW, runs, items, {8: self.pull}, set(), {}))
            self.assertEqual(check([]), [(1, "runs", 1)])
            self.assertFalse(check([dict(expired=False, workflow_run={"id": 1}, name="other")]))

    def test_wrong_ref(self):
        with patch.dict(ret.os.environ, GITHUB_REPOSITORY=ret.REPO, GITHUB_REF="refs/heads/topic"):
            with self.assertRaises(ValueError):
                ret.main()

    def test_merge_failure_and_apk_dependency(self):
        self.merged.return_value = False
        self.assertFalse(self.actions())
        self.run.update(id=99, path=".github/workflows/build-test-branch.yml")
        items = [dict(id=4, workflow_run={"id": 99}, expired=False,
                      name="Argon-arm-" + "a"*40 + "-" + "b"*64)]
        def actions(protected):
            return list(ret.plan(NOW, [self.run], items, {8: self.pull}, protected,
                                 {(1, 1): self.summary}))
        self.assertEqual(actions(set()), [(99, "artifacts", 4)])
        self.assertFalse(actions({1}))
        items.append(dict(id=5, workflow_run={"id": 1}, expired=False,
                          name="Argon-regression-continuation-1"))
        self.assertFalse(actions(set()))
        items.pop()
        self.summary["mode"] = "full"
        self.assertFalse(actions(set()))

    def test_manual_preview_and_scheduled_limit(self):
        def read(path, *args):
            if path.startswith("git/trees"):
                return '{"truncated": false, "tree": []}'
            return '{"status":"completed","updated_at":"same","display_title":"","pull_requests":[]}'
        batch = [dict(id=1, updated_at="same", path=".github/workflows/validate.yml",
                      status="completed")]
        def listing(path, *args):
            return batch if path.startswith("actions/workflows/validate.yml/") else []
        with patch.dict(ret.os.environ, GITHUB_REPOSITORY=ret.REPO, GITHUB_REF="refs/heads/main",
                        GITHUB_EVENT_NAME="workflow_dispatch"), patch.object(ret, "api", side_effect=read) as api, \
                patch.object(ret, "pages", side_effect=listing), patch("builtins.print"), \
                patch.object(ret, "plan", return_value=[(1, "artifacts", i) for i in range(120)]):
            ret.main()
            self.assertFalse(any("DELETE" in call.args for call in api.call_args_list))
            ret.os.environ["GITHUB_EVENT_NAME"] = "schedule"
            ret.main()
            self.assertEqual(sum("DELETE" in c.args for c in api.call_args_list), ret.LIMIT)
