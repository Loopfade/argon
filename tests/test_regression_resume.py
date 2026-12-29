"""Continuation chains preserve actual results and never inherit PASS into a report."""
import base64
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("regression_resume", ROOT / "tests/visual/regression_resume.py")
resume = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resume)


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.ids = ["HOME-001", "EXIT-001", "EXIT-002", "WEB-001", "SEARCH-003"]
        self.targets = {key: "browser" if key.startswith("WEB") else "android" for key in self.ids}
        self.candidate = {"pr_number": 107, "source_sha": "a"*40, "build_run_id": 20,
                          "build_attempt": 1, "apk_arch": "arm64-v8a", "apk_sha256": "b"*64,
                          "apk_artifact_id": 21}
        self.baseline = {**self.candidate, "build_run_id": 10, "apk_artifact_id": 11}
        self.base = dict(candidate=self.candidate, baseline=self.baseline, catalog_sha="c"*40,
                         fixture="d"*64, scope="all", ordered=self.ids, targets=self.targets, attempt=1)

    def rows(self, run, statuses):
        return {key: {"status": status, "missing": missing,
                      "report_id": f"regression-{run}-1-{self.targets[key]}"}
                for key, (status, missing) in statuses.items()}

    def first(self, status="FAIL"):
        rows = self.rows(100, {"HOME-001": (status, False), "EXIT-001": ("NOT_RUN", True),
                              "EXIT-002": ("NOT_RUN", True), "WEB-001": ("PASS", False),
                              "SEARCH-003": ("NOT_RUN", False)})
        return resume.accumulate(**self.base, parent=None, selected=self.ids, rows=rows,
                                  raw_android={"HOME-001": {}, "SEARCH-003": {}},
                                  interrupted=True, run=100)

    def test_only_missing_cases_continue_and_prior_fail_survives(self):
        first = self.first()
        self.assertEqual(first["pending_ids"], ["EXIT-001", "EXIT-002"])
        self.assertTrue(first["can_continue"])
        self.assertEqual(first["outcome"], "FAIL")
        rows = self.rows(101, {key: ("PASS", False) for key in first["pending_ids"]})
        last = resume.accumulate(**self.base, parent=first, selected=first["pending_ids"],
                                 rows=rows, raw_android=rows, interrupted=False, run=101)
        self.assertEqual(last["pending_ids"], [])
        self.assertFalse(last["can_continue"])
        self.assertEqual(last["outcome"], "FAIL")
        self.assertEqual(last["records"]["HOME-001"]["run_id"], 100)
        self.assertEqual(last["records"]["WEB-001"]["run_id"], 100)
        self.assertEqual(last["records"]["EXIT-002"]["run_id"], 101)
        self.assertEqual(last["records"]["SEARCH-003"]["status"], "NOT_RUN")

    def test_no_progress_stops_and_does_not_convert_missing_to_pass(self):
        first = self.first("PASS")
        self.assertEqual(first["outcome"], "CONTINUING")
        rows = self.rows(101, {key: ("NOT_RUN", True) for key in first["pending_ids"]})
        last = resume.accumulate(**self.base, parent=first, selected=first["pending_ids"],
                                 rows=rows, raw_android={}, interrupted=True, run=101)
        self.assertFalse(last["can_continue"])
        self.assertEqual(last["outcome"], "ERROR")
        self.assertEqual(last["pending_ids"], first["pending_ids"])

    def test_explicit_error_and_dependency_are_terminal(self):
        rows = self.rows(100, {key: ("NOT_RUN", key == "EXIT-001") for key in self.ids})
        data = resume.accumulate(**self.base, parent=None, selected=self.ids, rows=rows,
                                 raw_android={"EXIT-001": {}}, interrupted=True, run=100)
        self.assertEqual(data["pending_ids"], [])
        self.assertEqual(data["records"]["EXIT-001"]["reason"], "MISSING_RESULT")
        self.assertEqual(data["outcome"], "ERROR")

    def test_infrastructure_failure_without_interrupt_is_not_resumed(self):
        rows = self.rows(100, {key: ("NOT_RUN", True) for key in self.ids})
        data = resume.accumulate(**self.base, parent=None, selected=self.ids, rows=rows,
                                 raw_android={}, interrupted=False, run=100)
        self.assertEqual(data["pending_ids"], [])
        self.assertFalse(data["can_continue"])
        self.assertEqual(data["outcome"], "ERROR")

    def test_changed_apk_baseline_catalog_fixture_or_selection_rejected(self):
        first = self.first()
        rows = self.rows(101, {key: ("PASS", False) for key in first["pending_ids"]})
        for overrides in ({"candidate": {**self.candidate, "build_attempt": 2}},
                          {"baseline": None}, {"catalog_sha": "e"*40}, {"fixture": "e"*64},
                          {"selected": ["HOME-001", "EXIT-002"]}):
            args = {**self.base, "parent": first, "selected": first["pending_ids"], "rows": rows,
                    "raw_android": rows, "interrupted": False, "run": 101, **overrides}
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                resume.accumulate(**args)

    def test_limit_is_bounded_even_when_making_progress(self):
        ids = ["HOME-%03d" % n for n in range(1, 7)]
        self.targets = dict.fromkeys(ids, "android")
        base = {**self.base, "ordered": ids, "targets": self.targets, "scope": "android"}
        parent = None
        for n in range(resume.MAX_PARTS):
            selected = ids[n:]
            rows = self.rows(100+n, {key: ("PASS", False) if i == 0 else ("NOT_RUN", True)
                                    for i, key in enumerate(selected)})
            parent = resume.accumulate(**base, parent=parent, selected=selected, rows=rows,
                                       raw_android={selected[0]: {}}, interrupted=True, run=100+n)
        self.assertFalse(parent["can_continue"])
        self.assertEqual(parent["pending_ids"], ids[resume.MAX_PARTS:])
        self.assertEqual(parent["outcome"], "ERROR")

    def test_run_validation_rejects_other_workflow_branch_and_attempt(self):
        meta = {"id": 100, "run_attempt": 1, "path": resume.WORKFLOW,
                "event": "workflow_dispatch", "head_branch": "main", "head_sha": "c"*40,
                "head_repository": {"full_name": "a/b"}, "status": "completed"}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "a/b"}):
            resume.check_run(meta, 100, 1, "c"*40, "main", completed=True)
            for change in ({"head_branch": "other"}, {"run_attempt": 2}, {"path": "other.yml"},
                           {"head_sha": "f"*40}, {"status": "in_progress"}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    resume.check_run({**meta, **change}, 100, 1, "c"*40, "main", completed=True)

    def test_prepare_reads_only_verified_archive_and_checks_both_apks(self):
        parent = self.first()
        # Existing checkpoints did not record the separate workflow SHA.
        del parent["parts"][0]["workflow_sha"]
        self.check_prepare(parent)

    def test_prepare_checks_controller_ancestry_and_preserves_apk_catalog(self):
        parent = self.first()
        parent["catalog_sha"] = self.candidate["source_sha"]
        self.check_prepare(parent)

    def check_prepare(self, parent):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(resume.NAME, json.dumps(parent))
        meta = {"id": 100, "run_attempt": 1, "path": resume.WORKFLOW,
                "event": "workflow_dispatch", "head_branch": "main", "head_sha": "c"*40,
                "head_repository": {"full_name": "a/b"}, "status": "completed",
                "display_title": "Регрессия · PR №107 · запуск №1"}
        pages = [{"artifacts": [{"id": 99, "name": "Argon-regression-continuation-1",
                                  "expired": False, "size_in_bytes": len(buffer.getvalue())}]}]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {"GITHUB_REPOSITORY": "a/b", "GITHUB_RUN_ID": "101", "GITHUB_REF_NAME": "main",
                   "GITHUB_SHA": "e"*40, "GITHUB_OUTPUT": str(root / "outputs")}
            with patch.dict(os.environ, env), \
                    patch.object(resume, "inventory", return_value=(self.ids, self.targets)), \
                    patch.object(resume, "fixture_hash", return_value="d"*64), \
                    patch.object(resume, "api", side_effect=[meta, pages, {"status": "ahead"}]) as api, \
                    patch.object(resume.subprocess, "check_output", return_value=buffer.getvalue()):
                resume.prepare(root, "100/1", 107)
                api.assert_any_call("compare/" + "c"*40 + "..." + "e"*40)
            self.assertEqual(resume.read(root / "resume-parent.json"), parent)
            self.assertIn("case_ids=EXIT-001,EXIT-002\n", (root / "outputs").read_text())
            self.assertIn("baseline_id=10\n", (root / "outputs").read_text())
            self.assertIn("catalog_sha=" + parent["catalog_sha"] + "\n", (root / "outputs").read_text())
            resume.write(root / "identity.json", {"candidate": self.candidate, "baseline": self.baseline})
            resume.verify_identity(root)
            resume.write(root / "identity.json", {"candidate": self.candidate,
                                                  "baseline": {**self.baseline, "apk_sha256": "e"*64}})
            with self.assertRaises(ValueError):
                resume.verify_identity(root)

    def test_prepare_rejects_bad_catalog_header_or_unrelated_commit_before_inventory(self):
        meta = {"id": 100, "run_attempt": 1, "path": resume.WORKFLOW,
                "event": "workflow_dispatch", "head_branch": "main", "head_sha": "c"*40,
                "head_repository": {"full_name": "a/b"}, "status": "completed"}
        env = {"GITHUB_REPOSITORY": "a/b", "GITHUB_RUN_ID": "101",
               "GITHUB_REF_NAME": "main", "GITHUB_SHA": "e"*40}
        for data in (None, {}, {"scope": []}, {"scope": "all", "catalog_sha": "bad"},
                     {"scope": "other", "catalog_sha": "c"*40}, self.first()):
            with self.subTest(data=data), patch.dict(os.environ, env):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    archive.writestr(resume.NAME, json.dumps(data))
                raw = buffer.getvalue()
                pages = [{"artifacts": [{"id": 99, "name": "Argon-regression-continuation-1",
                                          "expired": False, "size_in_bytes": len(raw)}]}]
                with patch.object(resume, "api", side_effect=[meta, pages, {"status": "diverged"}]) as api, \
                        patch.object(resume.subprocess, "check_output", return_value=raw), \
                        patch.object(resume, "inventory") as inventory, self.assertRaises(ValueError):
                    resume.parent_checkpoint("100/1", 107)
                inventory.assert_not_called()
                self.assertEqual(api.call_count, 3 if data == self.first() else 2)

    def test_catalog_ancestry_fails_closed(self):
        old, current = "c"*40, "e"*40
        with patch.dict(os.environ, {"GITHUB_SHA": current}):
            for status in ("ahead", "identical", "behind", "diverged", None):
                with self.subTest(status=status), patch.object(resume, "api", return_value={"status": status}) as api:
                    if status in ("ahead", "identical"):
                        resume.require_catalog_ancestor(old)
                    else:
                        with self.assertRaisesRegex(ValueError, "not an ancestor"):
                            resume.require_catalog_ancestor(old)
                    api.assert_called_once_with(f"compare/{old}...{current}")
            with patch.object(resume, "api", side_effect=subprocess.CalledProcessError(1, "gh")), \
                    self.assertRaisesRegex(ValueError, "Cannot verify historical catalog ancestry"):
                resume.require_catalog_ancestor(old)

    def test_split_catalog_only_accepts_exact_apk_source(self):
        first = self.first()
        first["catalog_sha"] = self.candidate["source_sha"]
        resume.validate(first, self.ids, self.targets)
        first["catalog_sha"] = "f"*40
        with self.assertRaises(ValueError):
            resume.validate(first, self.ids, self.targets)

    def test_chain_checks_original_catalog_and_each_workflow_sha(self):
        first = self.first("PASS")
        rows = self.rows(101, {key: ("PASS", False) for key in first["pending_ids"]})
        last = resume.accumulate(**self.base, parent=first, selected=first["pending_ids"],
                                 rows=rows, raw_android=rows, interrupted=False,
                                 run=101, workflow_sha="e"*40)
        self.assertEqual(last["catalog_sha"], "c"*40)
        self.assertEqual(last["parts"][1]["workflow_sha"], "e"*40)
        root = {"id": 100, "run_attempt": 1, "path": resume.WORKFLOW,
                "event": "workflow_dispatch", "head_branch": "main", "head_sha": "c"*40,
                "head_repository": {"full_name": "a/b"}, "status": "completed",
                "display_title": "Регрессия · PR №107 · запуск №1"}
        child = {**root, "id": 101, "head_sha": "e"*40,
                 "display_title": "Регрессия · PR №107 · продолжение 100/1"}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "a/b"}):
            with patch.object(resume, "api", return_value=root):
                resume.check_chain(last, "main", child, last_completed=True)
                for change in ({"head_sha": "f"*40}, {"head_branch": "other"},
                               {"display_title": "Регрессия · PR №107 · продолжение 99/1"}):
                    with self.subTest(change=change), self.assertRaises(ValueError):
                        resume.check_chain(last, "main", {**child, **change}, last_completed=True)
            with patch.object(resume, "api", return_value={**root, "head_sha": "f"*40}):
                with self.assertRaises(ValueError):
                    resume.check_chain(last, "main", child, last_completed=True)

    def test_historical_catalog_is_data_only_and_rejects_bad_metadata(self):
        def obj(name, data):
            raw = json.dumps(data).encode()
            return {"type": "file", "path": "tests/visual/" + name, "encoding": "base64",
                    "size": len(raw), "content": base64.b64encode(raw).decode()}
        catalog = obj("cases.json", {"cases": []})
        plan = obj("plan.json", {"stages": []})
        with patch.dict(os.environ, {"GITHUB_SHA": "e"*40}):
            with patch.object(resume, "api", side_effect=[catalog, plan]) as api:
                self.assertEqual(resume.catalog_inputs("c"*40), ({"cases": []}, {"stages": []}))
                self.assertIn("?ref=" + "c"*40, api.call_args_list[0].args[0])
            for bad in ({**catalog, "size": 1}, {**catalog, "type": "symlink"},
                        {**catalog, "path": "other.json"},
                        {**catalog, "encoding": "none", "content": ""},
                        {**catalog, "content": "%%%"},
                        {**catalog, "content": None},
                        {**catalog, "size": resume.MAX_CATALOG_BYTES + 1}):
                with patch.object(resume, "api", return_value=bad), self.assertRaises(ValueError):
                    resume.catalog_inputs("c"*40)

    def test_catalog_size_limit_applies_to_local_and_historical_files(self):
        limit = resume.MAX_CATALOG_BYTES
        self.assertEqual(limit, 1_000_000)
        raw = b"{}" + b" " * (limit - 2)
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"GITHUB_SHA": "e"*40}):
            root = Path(folder)
            visual = root / "tests/visual"
            visual.mkdir(parents=True)
            (visual / "plan.json").write_bytes(b"{}")
            cases = visual / "cases.json"
            cases.write_bytes(raw)
            with patch.object(resume, "ROOT", root):
                self.assertEqual(resume.catalog_inputs(), ({}, {}))
                cases.write_bytes(raw + b" ")
                with self.assertRaisesRegex(ValueError, "Invalid catalog file size"):
                    resume.catalog_inputs("e"*40)
            def obj(name, content):
                return {"type": "file", "path": "tests/visual/" + name, "encoding": "base64",
                        "size": len(content), "content": base64.b64encode(content).decode()}
            with patch.object(resume, "api", side_effect=[obj("cases.json", raw), obj("plan.json", b"{}")]):
                self.assertEqual(resume.catalog_inputs("c"*40), ({}, {}))
            with patch.object(resume, "api", return_value=obj("cases.json", raw + b" ")), \
                    self.assertRaisesRegex(ValueError, "Invalid historical catalog file"):
                resume.catalog_inputs("c"*40)

    def test_create_keeps_historical_catalog_and_rejects_relabelled_report(self):
        parent = self.first("PASS")
        pending = parent["pending_ids"]
        summary = {**self.candidate, "run_id": 101, "run_attempt": 1,
                   "catalog_sha": "c"*40, "selected_ids": pending,
                   "targets": [{"target": "android", "report_id": "regression-101-1-android",
                                "cases": [{"case_id": key, "status": "PASS"} for key in pending]}]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            resume.write(root / "resume-parent.json", parent)
            resume.write(root / "identity.json", {"candidate": self.candidate, "baseline": self.baseline})
            resume.write(root / "selection.json", {"scope": "all", "case_ids": pending})
            summary_path, output = root / "analysis.json", root / "continuation.json"
            resume.write(summary_path, summary)
            env = {"GITHUB_SHA": "e"*40, "GITHUB_RUN_ID": "101", "GITHUB_RUN_ATTEMPT": "1",
                   "GITHUB_OUTPUT": str(root / "outputs"), "GITHUB_STEP_SUMMARY": str(root / "summary")}
            with patch.dict(os.environ, env), \
                    patch.object(resume, "inventory", return_value=(self.ids, self.targets)) as inventory, \
                    patch.object(resume, "fixture_hash", return_value="d"*64):
                resume.create(root, summary_path, output, "success")
                inventory.assert_called_once_with("all", "c"*40)
                data = resume.read(output)
                self.assertEqual(data["catalog_sha"], "c"*40)
                self.assertEqual(data["parts"][-1]["workflow_sha"], "e"*40)
                self.assertEqual(data["pending_ids"], [])
                resume.write(summary_path, {**summary, "catalog_sha": "e"*40})
                with self.assertRaises(ValueError):
                    resume.create(root, summary_path, output, "success")

    def test_dispatch_from_changed_workflow_preserves_original_chain(self):
        parent = self.first("PASS")
        rows = self.rows(101, {"EXIT-001": ("PASS", False), "EXIT-002": ("NOT_RUN", True)})
        data = resume.accumulate(**self.base, parent=parent, selected=parent["pending_ids"],
                                 rows=rows, raw_android={"EXIT-001": {}}, interrupted=True,
                                 run=101, workflow_sha="e"*40)
        root = {"id": 100, "run_attempt": 1, "path": resume.WORKFLOW,
                "event": "workflow_dispatch", "head_branch": "main", "head_sha": "c"*40,
                "head_repository": {"full_name": "a/b"}, "status": "completed",
                "display_title": "Регрессия · PR №107 · запуск №1"}
        current = {**root, "id": 101, "head_sha": "e"*40, "status": "in_progress",
                   "display_title": "Регрессия · PR №107 · продолжение 100/1",
                   "created_at": "2026-01-01T00:00:00Z"}
        found = [{"workflow_runs": [{"id": 102, "display_title": "Регрессия · PR №107 · продолжение 101/1"}]}]
        env = {"GITHUB_REPOSITORY": "a/b", "GITHUB_RUN_ID": "101", "GITHUB_RUN_ATTEMPT": "1",
               "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": "e"*40}
        with patch.dict(os.environ, env), patch.object(resume, "read", return_value=data), \
                patch.object(resume, "inventory", return_value=(self.ids, self.targets)), \
                patch.object(resume, "api", side_effect=[current, root, [{"workflow_runs": []}], found]) as api, \
                patch.object(resume.subprocess, "run") as send:
            send.return_value.stdout = '{"workflow_run_id": 102}'
            resume.dispatch(Path("unused"))
            self.assertEqual(api.call_args_list[0].args, ("actions/runs/101/attempts/1",))
            self.assertEqual(api.call_args_list[1].args, ("actions/runs/100/attempts/1",))
            send.assert_called_once()
            self.assertEqual(json.loads(send.call_args.kwargs["input"])["inputs"]["previous_reports"], "101/1")

    def test_dispatch_is_main_only_pins_parent_and_does_not_repeat_post(self):
        data = self.first()
        title = "Регрессия · PR №107 · продолжение 100/1"
        meta = {"id": 100, "run_attempt": 1, "path": resume.WORKFLOW,
                "event": "workflow_dispatch", "head_branch": "main", "head_sha": "c"*40,
                "head_repository": {"full_name": "a/b"}, "status": "in_progress",
                "display_title": "Регрессия · PR №107 · запуск №1", "created_at": "2026-01-01T00:00:00Z"}
        empty = [{"workflow_runs": []}]
        found = [{"workflow_runs": [{"id": 101, "display_title": title}]}]
        env = {"GITHUB_REPOSITORY": "a/b", "GITHUB_RUN_ID": "100", "GITHUB_RUN_ATTEMPT": "1",
               "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": "c"*40}
        with patch.dict(os.environ, env), patch.object(resume, "read", return_value=data), \
                patch.object(resume, "inventory", return_value=(self.ids, self.targets)), \
                patch.object(resume, "api", side_effect=[meta, empty, found]) as api, \
                patch.object(resume.subprocess, "run") as send:
            send.return_value.stdout = '{"workflow_run_id": 102}'
            resume.dispatch(Path("unused"))
            self.assertEqual(api.call_args_list[0].args, ("actions/runs/100/attempts/1",))
            send.assert_called_once()
            payload = json.loads(send.call_args.kwargs["input"])
            self.assertEqual(payload, {"ref": "main", "inputs": {
                "pr_number": "107", "mode": "resume", "previous_reports": "100/1", "auto_baseline": "false"}})
        with patch.dict(os.environ, env), patch.object(resume, "read", return_value=data), \
                patch.object(resume, "inventory", return_value=(self.ids, self.targets)), \
                patch.object(resume, "api", side_effect=[meta, found]), \
                patch.object(resume.subprocess, "run") as send:
            resume.dispatch(Path("unused"))
            send.assert_not_called()
        with patch.dict(os.environ, env), patch.object(resume, "read", return_value=data), \
                patch.object(resume, "inventory", return_value=(self.ids, self.targets)), \
                patch.object(resume, "api", side_effect=[meta, empty]), \
                patch.object(resume.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "gh")) as send, \
                self.assertRaises(subprocess.CalledProcessError):
            resume.dispatch(Path("unused"))
            send.assert_called_once()
        with patch.dict(os.environ, {**env, "GITHUB_REF": "refs/heads/feature"}), \
                patch.object(resume.subprocess, "run") as send, self.assertRaises(ValueError):
            resume.dispatch(Path("unused"))
            send.assert_not_called()

    def test_dispatch_retry_stops_before_reading_checkpoint_or_api(self):
        env = {"GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ID": "100", "GITHUB_RUN_ATTEMPT": "2"}
        with patch.dict(os.environ, env), patch.object(resume, "read") as read, \
                patch.object(resume, "api") as api, patch.object(resume.subprocess, "run") as send:
            with self.assertRaisesRegex(ValueError, "no duplicate POST"):
                resume.dispatch(Path("unused"))
            read.assert_not_called()
            api.assert_not_called()
            send.assert_not_called()

    def test_android_worker_uses_apk_source_checkout_with_historical_catalog(self):
        wf = (ROOT / resume.WORKFLOW).read_text()
        worker = wf.split("  android_workers:\n", 1)[1].split("\n  regression:\n", 1)[0]
        self.assertIn("path: _regression_source", worker)
        step = worker.split("        id: android\n", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("working-directory: ${{ needs.prepare.outputs.catalog_sha != github.sha && '_regression_catalog' || '.' }}", step)
        env = step.split("        env:\n", 1)[1].split("        run:", 1)[0]
        self.assertIn("          ARGON_VISUAL_SOURCE: ${{ github.workspace }}/_regression_source\n", env)

    def test_workflow_uses_read_only_test_job_and_main_only_dispatch(self):
        wf = (ROOT / resume.WORKFLOW).read_text()
        worker, dispatch = wf.split("  continue_regression:\n")
        read = worker.split("  publish:\n")[0]
        self.assertNotIn("actions: write", read)
        self.assertIn("github.ref == 'refs/heads/main'", dispatch)
        self.assertIn("actions: write", dispatch)
        self.assertIn("steps.checkpoint_upload.outcome == 'success'", read)
        self.assertIn("source_sha: ${{ steps.resume.outputs.source_sha || steps.select.outputs.sha }}", read)
        self.assertIn("build_run_id: ${{ steps.resume.outputs.run_id || steps.select.outputs.run_id }}", read)
        self.assertIn("MODE=targeted", read)
        self.assertIn("regression_resume.py verify", read)
        self.assertIn("ARGON_REGRESSION_BUDGET_SECONDS", read)
        self.assertIn("ref: ${{ steps.catalog.outputs.sha }}", read)
        self.assertIn("path: _regression_catalog", read)
        self.assertIn("git -C _regression_catalog rev-parse HEAD", read)
        self.assertNotIn("_regression_catalog", worker.split("  publish:\n")[1])
        self.assertIn('--catalog-sha "$CATALOG_SHA"', worker.split("  publish:\n")[1])
        self.assertNotIn("_regression_catalog", dispatch)


if __name__ == "__main__":
    unittest.main()
