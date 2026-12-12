"""Regression selection must not infer the source of a historical APK from main."""
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("select_pr_apk", ROOT / "tests/visual/select_pr_apk.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

sys.path.insert(0, str(ROOT / "tests/visual"))
try:
    from analysis_summary import validate_summary
    from android_adapter import Unavailable
    from android_platform import youtube_player_state
    from regression_report import check_failures, generate
    from run_regression import Run
finally:
    sys.path.pop(0)


class RegressionSelectionTests(unittest.TestCase):
    def setUp(self):
        self.run = {"id": 12, "run_number": 3, "path": mod.WORKFLOW, "head_branch": "main",
                    "event": "workflow_dispatch", "status": "completed", "run_attempt": 2}
        self.source = {"schema": 1, "workflow": mod.WORKFLOW, "repository": "a/b",
                       "run_id": 12, "run_number": 3, "pr_number": 42, "sha": "a" * 40}

    def test_pinned_source(self):
        self.assertEqual(mod.valid_source(self.source, self.run, "a/b", 42), self.source)
        with self.assertRaises(ValueError):
            mod.valid_source(self.source, self.run, "a/b", 43)
        with self.assertRaises(ValueError):
            mod.valid_source({**self.source, "run_id": 99}, self.run, "a/b", 42)

    def test_select_final_only_or_signed(self):
        final = {"name": mod.FINAL, "id": 1}
        signed = {"name": "Argon-arm64-" + "a" * 40 + "-" + "b" * 64, "id": 2}
        self.assertEqual(mod.artifact_for_run(self.run, [final, signed]), final)
        self.assertEqual(mod.artifact_for_run(self.run, [signed]), signed)
        with self.assertRaises(ValueError):
            mod.artifact_for_run(self.run, [final, final])
        with self.assertRaises(ValueError):
            mod.artifact_for_run({**self.run, "status": "in_progress"}, [final])

    def test_workflow_manual_and_split_permissions(self):
        text = (ROOT / ".github/workflows/visual-regression.yml").read_text()
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("build_run_id:", text)
        self.assertIn("baseline_run_id:", text)
        read, write = text.split("  publish:\n", 1)
        self.assertIn("runs-on: ubuntu-24.04-arm", read)
        self.assertLess(read.index("run-on-arm64.sh"), read.index("run_regression.py browser"))
        self.assertNotIn("contents: write", read)
        self.assertIn("contents: write", write)
        self.assertNotIn("_regression_source", write)
        self.assertLess(read.index("name: Argon-regression-json-"),
                        read.index("steps.report.outputs.failures"))
        self.assertIn("if: always() && !cancelled() && needs.regression.outputs.ready == 'true'", write)

    def test_gate_requires_observations_and_preserves_conditional_android_cases(self):
        summary = {
            "selected_ids": ["PWA-003", "HOME-001", "CA-002", "WEB-001", "WEB-002"],
            "targets": [
                {"target": "android", "cases": [
                    {"case_id": "PWA-003", "status": "NOT_RUN", "not_run_reason": "PRECONDITION"},
                    {"case_id": "HOME-001", "status": "NOT_RUN"},
                    {"case_id": "CA-002", "status": "NOT_RUN", "not_run_reason": "MANUAL_REVIEW"},
                ]},
                {"target": "browser", "cases": [
                    {"case_id": "WEB-001", "status": "FAIL"},
                    {"case_id": "WEB-002", "status": "PASS"},
                ]},
            ],
        }
        self.assertEqual(check_failures(summary), ["HOME-001 (NOT_RUN)", "WEB-001 (FAIL)"])
        summary["targets"][0]["cases"][1]["status"] = "PASS"
        summary["targets"][1]["cases"][0]["status"] = "NOT_RUN"
        summary["targets"][1]["cases"][0]["not_run_reason"] = "DEPENDENCY"
        self.assertEqual(check_failures(summary), ["WEB-001 (NOT_RUN, DEPENDENCY)"])
        summary["targets"][1]["cases"][0] = {"case_id": "WEB-001", "status": "PASS"}
        self.assertEqual(check_failures(summary), [])
        summary["targets"].pop()
        self.assertEqual(check_failures(summary), ["WEB-001 (NOT_RUN)", "WEB-002 (NOT_RUN)"])
        summary["selected_ids"] = ["PWA-003"]
        self.assertEqual(check_failures(summary), [])
        summary["targets"][0]["cases"][0] = {"case_id": "PWA-003", "status": "FAIL"}
        self.assertEqual(check_failures(summary), ["PWA-003 (FAIL)"])

    def test_interrupted_case_does_not_hide_the_next_result(self):
        def interrupted():
            raise RuntimeError("Android command timed out")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.run_android_case("HOME-001", interrupted)
            run.run_android_case("HOME-005", lambda: run.record("HOME-005", "PASS", "Частичный результат", (1,)))
            run.run_android_case("PWA-001", lambda: run.record("PWA-001", "PASS", "Список пуст", (1, 2)))
            progress = json.loads((run.dir / "progress.json").read_text())["cases"]
            self.assertEqual(progress["HOME-001"]["status"], "NOT_RUN")
            self.assertIn("Android command timed out", (run.dir / "HOME-001/runner-error.log").read_text())
            self.assertEqual(progress["HOME-005"]["status"], "NOT_RUN")
            self.assertEqual(progress["HOME-005"]["steps"], [1])
            self.assertEqual(progress["PWA-001"]["status"], "PASS")

    def test_incomplete_case_reports_reason_and_actual_on_one_line(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            output = StringIO()
            with redirect_stdout(output):
                run.record("CA-005", "NOT_RUN", "Публичный HTTPS проверен.\nНужна тестовая PKI.",
                           not_run_reason="PRECONDITION", passed_expectations=(1,))
            self.assertEqual(output.getvalue(), "CA-005 завершён со статусом NOT_RUN (PRECONDITION). "
                             "Публичный HTTPS проверен. Нужна тестовая PKI.\n")
            self.assertEqual(run.progress["CA-005"]["passed_expectations"], [1])

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the DevTools expression")
    def test_youtube_gate_can_be_visible_outside_the_player(self):
        device = Mock()
        youtube_player_state(device)
        expression, = device.evaluate.call_args.args
        script = """
            const [expression, hostname, text, time] = process.argv.slice(1);
            const currentTime = Number(time);
            const video = {currentTime, readyState: currentTime ? 4 : 0};
            const player = {querySelector: () => video, innerText: ''};
            const document = {querySelector: () => player, body: {innerText: text}};
            const location = {hostname};
            process.stdout.write(JSON.stringify(eval(expression)));
        """
        message = "Sign in to confirm you’re not a bot"
        gate = message + "\nThis helps protect our community"
        for host, text, time, required in (("m.youtube.com", gate, "0", True),
                                           ("m.youtube.com", gate, "5", False),
                                           ("m.youtube.com", message, "0", False),
                                           ("example.test", gate, "0", False)):
            with self.subTest(host=host, text=text, time=time):
                result = subprocess.check_output(["node", "-e", script, expression, host, text, time], text=True)
                self.assertIs(json.loads(result)["signInRequired"], required)

    def test_pwa_shortcut_prompt_is_a_dependency_and_does_not_poll_for_a_package(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            flow_dir = run.dir / "PWA-002" / "airhorner" / "install-pwa"
            flow_dir.mkdir(parents=True)
            (flow_dir / "pwa-shortcut-fallback.png").touch()
            with patch.object(run, "webapks", return_value=set()) as packages, \
                    patch.object(run, "flow", return_value=0), patch("run_regression.execute", return_value=0):
                with self.assertRaises(Unavailable) as outcome:
                    run.install_pwa("PWA-002", "airhorner", "https://example.org/")
            self.assertEqual(outcome.exception.reason, "DEPENDENCY")
            packages.assert_called_once()

    def test_report_preserves_partial_observations_and_missing_results(self):
        catalog_sha = "c" * 40
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "publish"
            for target in ("android", "browser"):
                (root / target).mkdir()
            candidate = {**self.source, "source_sha": self.source["sha"], "build_run_id": 12,
                         "build_attempt": 2, "apk_arch": "arm64-v8a", "apk_sha256": "b" * 64,
                         "apk_artifact_id": 99, "artifact_created_at": "2026-12-06T00:00:00Z"}
            (root / "identity.json").write_text(json.dumps({"candidate": candidate}))
            (root / "selection.json").write_text(json.dumps({
                "mode": "targeted", "profile": "targeted", "case_ids": ["HOME-008", "EXIT-001", "WEB-001"],
                "unsupported": [],
            }))
            (root / "android/progress.json").write_text(json.dumps({
                "installed": True,
                "cases": {
                    "HOME-008": {"status": "NOT_RUN", "actual": "Первый кадр записан.",
                                 "steps": [1], "passed_expectations": [1], "not_run_reason": "MANUAL_REVIEW"},
                },
            }))
            (root / "browser/progress.json").write_text('{"installed": false, "cases": {}}')
            with (
                patch.dict(os.environ, {"GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1",
                                        "GITHUB_SERVER_URL": "https://github.com",
                                        "GITHUB_REPOSITORY": "x/y",
                                        "GITHUB_OUTPUT": str(root / "outputs"),
                                        "GITHUB_STEP_SUMMARY": str(root / "summary")}),
                patch("regression_report.subprocess.check_output", return_value=catalog_sha + "\n") as git_revision,
            ):
                generate(root, output)
            git_revision.assert_called_once_with(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True)
            report = json.loads((output / "regression-10-1-android.json").read_text())
            self.assertEqual(report["catalog_sha"], catalog_sha)
            results = {row["case_id"]: row for row in report["results"]}
            self.assertEqual(results["HOME-008"]["expectations"][0]["status"], "PASS")
            self.assertEqual(results["HOME-008"]["expectations"][1]["status"], "NOT_RUN")
            self.assertEqual(results["HOME-008"]["not_run_reason"], "MANUAL_REVIEW")
            self.assertEqual(results["EXIT-001"]["not_run_reason"], "MISSING_RESULT")
            self.assertFalse((output / "regression-10-1-browser.json").exists())
            summary = json.loads((output / "analysis-summary.json").read_text())
            browser = next(target for target in summary["targets"] if target["target"] == "browser")
            self.assertEqual(browser["availability"], "EXECUTOR_NOT_STARTED")
            self.assertEqual(browser["cases"][0]["not_run_reason"], "MISSING_RESULT")
            self.assertEqual(validate_summary(summary, [report], report["catalog"], run_id="10",
                                              attempt="1", pr=42, source_sha=self.source["sha"],
                                              build_run_id=12, catalog_sha=catalog_sha,
                                              repository="x/y", server="https://github.com"), summary)
            self.assertIn("failures=EXIT-001 (NOT_RUN, MISSING_RESULT), WEB-001 (NOT_RUN, MISSING_RESULT)\n",
                          (root / "outputs").read_text())
