"""Regression selection must not infer the source of a historical APK from main."""
from base64 import b64encode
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
    from regression_report import check_failures, generate, publish, evidence_index, EVIDENCE_GROUPS
    from run_regression import Run, pwa_list_capture, pwa_cards
    from android_theme import frame_png
    from settings_search_index import resolve_search_upgrade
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

    def test_search_upgrade_maps_new_inline_toolbar_preference_in_both_locales(self):
        root = "chromium_overlay/chrome/android/java/res"
        localized = {"values": "Toolbar always on screen",
                     "values-ru": "Панель инструментов всегда на экране"}
        files = [{"filename": f"{root}/{folder}/argon_toolbar_pinning.xml", "status": "added"}
                 for folder in localized]
        files.append({"filename": "scripts/apply_toolbar_pinning.py",
                      "patch": '+        android:title="@string/argon_toolbar_always_visible"'})

        def contents(endpoint):
            folder = endpoint.split("/")[-2]
            self.assertTrue(endpoint.endswith("?ref=candidate"))
            xml = ('<resources><string name="argon_toolbar_always_visible">'
                   + localized[folder] + "</string></resources>").encode()
            return {"encoding": "base64", "size": len(xml), "content": b64encode(xml).decode()}

        self.assertEqual(resolve_search_upgrade(contents, "baseline", "candidate", files), {
            "changes": [{"key": "toolbar_pinning", "before": {"en-US": None, "ru-RU": None},
                         "after": {"en-US": localized["values"], "ru-RU": localized["values-ru"]}}],
            "unmapped": [],
        })

    def test_select_final_only_or_signed(self):
        final = {"name": mod.FINAL, "id": 1}
        signed = {"name": "Argon-arm64-" + "a" * 40 + "-" + "b" * 64, "id": 2}
        self.assertEqual(mod.artifact_for_run(self.run, [final, signed]), final)
        self.assertEqual(mod.artifact_for_run(self.run, [signed]), signed)
        with self.assertRaises(ValueError):
            mod.artifact_for_run(self.run, [final, final])
        with self.assertRaises(ValueError):
            mod.artifact_for_run({**self.run, "status": "in_progress"}, [final])

    def test_auto_baseline_prefers_previous_pr_then_checks_older_artifacts(self):
        def build(number, pr, conclusion="success"):
            return dict(self.run, id=number, run_number=number, conclusion=conclusion,
                        display_title=f"Тестовая сборка Argon — PR №{pr} · запуск №{number}")

        runs = [build(1, 38), build(2, 40), build(3, 42), build(4, 41, "failure"),
                build(5, 43), build(6, 42), build(7, 40)]
        def api(path, *args):
            return runs[5] if path == "actions/runs/6" else [{"workflow_runs": runs}]

        for chosen, expected in ((2, [(40, 2)]), (1, [(40, 2), (38, 1)]),
                                 (3, [(40, 2), (38, 1), (42, 3)])):
            def select(pr, run_id, output):
                if run_id != chosen:
                    raise ValueError("Expired or unverified")
                return dict(build_conclusion="success", build_run_id=run_id)
            with tempfile.TemporaryDirectory() as tmp, patch.object(mod, "api", side_effect=api), \
                    patch.object(mod, "select", side_effect=select) as pick:
                result = mod.auto_baseline(42, {"build_run_id": 6}, Path(tmp) / "old.apk")
                self.assertEqual(result["build_run_id"], chosen)
                self.assertEqual([call.args[:2] for call in pick.call_args_list], expected)

    def test_auto_baseline_uses_only_earlier_successful_same_pr(self):
        runs = [{"id": 16, "run_number": 5, "conclusion": "success"},
                {"id": 12, "run_number": 3, "conclusion": "success"},
                {"id": 11, "run_number": 2, "conclusion": "failure"},
                {"id": 10, "run_number": 1, "conclusion": "success"}]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(mod, "api", return_value={"run_number": 3}), \
                patch.object(mod, "matching_runs", return_value=runs), \
                patch.object(mod, "select", return_value={"build_run_id": 10, "build_conclusion": "success"}) as choose:
            output = Path(tmp) / "baseline.apk"
            self.assertEqual(mod.auto_baseline(42, {"build_run_id": 12}, output, same_pr_only=True)["build_run_id"], 10)
            choose.assert_called_once_with(42, 10, output)

    def test_web_regression_dashboard_requires_browser_setup_not_webui_success(self):
        workflow = (ROOT / ".github/workflows/web-regression.yml").read_text()
        self.assertIn("id: browser_setup", workflow)
        self.assertIn("!cancelled() && steps.browser_setup.outcome == 'success' && "
                      "(inputs.scope == 'all' || inputs.scope == 'dashboard')", workflow)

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

    def test_evidence_index_matches_uploaded_archives(self):
        workflow = (ROOT / ".github/workflows/visual-regression.yml").read_text()
        catalog = json.loads((ROOT / "tests/visual/cases.json").read_text())
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for case in catalog["cases"]:
                key, target = case["id"], case["target"]
                dest = root / target / key
                dest.mkdir(parents=True)
                (dest / "screen.png").write_bytes(b"fixture")
                (dest.parent / (key + ".log")).write_text("fixture")
                index = evidence_index(dest.parent, key, "https://example.invalid/run", "1")
                self.assertEqual(len(index["files"]), 2)
                if target == "android":
                    prefix = key.split("-", 1)[0]
                    group = next(group for group, prefixes in EVIDENCE_GROUPS.items() if prefix in prefixes)
                    self.assertEqual(index["artifact_name"], "Argon-regression-diagnostics-" + group + "-1")
                    block = workflow.split("name: Argon-regression-diagnostics-" + group + "-", 1)[1].split("retention-days:", 1)[0]
                    self.assertIn("/android/" + prefix + "-*/", block)
                    self.assertIn("/android/" + prefix + "-*.log", block)
                else:
                    self.assertEqual(index["artifact_name"], "Argon-regression-diagnostics-1")

    def test_gate_requires_observations_and_preserves_conditional_android_cases(self):
        summary = {
            "selected_ids": ["PWA-003", "HOME-001", "CA-002", "WEB-001", "WEB-002"],
            "targets": [
                {"target": "android", "cases": [
                    {"case_id": "PWA-003", "status": "NOT_RUN", "not_run_reason": "PRECONDITION"},
                    {"case_id": "HOME-001", "status": "NOT_RUN", "not_run_reason": "MISSING_RESULT"},
                    {"case_id": "CA-002", "status": "NOT_RUN", "not_run_reason": "MANUAL_REVIEW"},
                ]},
                {"target": "browser", "cases": [
                    {"case_id": "WEB-001", "status": "FAIL"},
                    {"case_id": "WEB-002", "status": "PASS"},
                ]},
            ],
        }
        self.assertEqual(check_failures(summary), ["HOME-001 (NOT_RUN, MISSING_RESULT)", "WEB-001 (FAIL)"])
        summary["targets"][0]["cases"][1]["status"] = "PASS"
        summary["targets"][1]["cases"][0]["status"] = "NOT_RUN"
        summary["targets"][1]["cases"][0]["not_run_reason"] = "DEPENDENCY"
        self.assertEqual(check_failures(summary), [])
        summary["targets"][1]["cases"][0] = {"case_id": "WEB-001", "status": "NOT_RUN", "not_run_reason": "MISSING_RESULT"}
        self.assertEqual(check_failures(summary), ["WEB-001 (NOT_RUN, MISSING_RESULT)"])
        summary["targets"][1]["cases"][0] = {"case_id": "WEB-001", "status": "PASS"}
        self.assertEqual(check_failures(summary), [])
        summary["targets"].pop()
        self.assertEqual(check_failures(summary), ["WEB-001 (NOT_RUN)", "WEB-002 (NOT_RUN)"])
        summary["selected_ids"] = ["PWA-003"]
        self.assertEqual(check_failures(summary), [])
        summary["targets"][0]["cases"][0] = {"case_id": "PWA-003", "status": "FAIL"}
        self.assertEqual(check_failures(summary), ["PWA-003 (FAIL)"])

    def test_android_time_budget_stops_between_cases_and_preserves_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(folder)
            visual = root / "tests/visual"
            visual.mkdir(parents=True)
            (visual / "plan.json").write_text(json.dumps({"stages": [
                {"target": "android", "case_ids": ["HOME-001", "EXIT-001"]}
            ]}))
            (root / "tests/android/maestro").mkdir(parents=True)
            (root / "identity.json").write_text('{"candidate": {}}')
            (root / "selection.json").write_text('{"case_ids": ["HOME-001", "EXIT-001"]}')
            run = Run(root, "android")
            def install(*args):
                run.installed = run.candidate_ready = True
                run.save()
            def complete(case, handler):
                run.progress[case] = {"status": "PASS"}
                run.save()
            run.verify_install = Mock(side_effect=install)
            run.android_case_matrix = Mock(side_effect=complete)
            with patch.dict(os.environ, {"ARGON_REGRESSION_BUDGET_SECONDS": "10"}), \
                    patch("run_regression.ROOT", root), \
                    patch("run_regression.ANDROID_ADAPTERS", dict.fromkeys(run.selected)), \
                    patch("run_regression.time.monotonic", side_effect=[0, 5, 11]), \
                    patch("run_regression.time.sleep"), patch("run_regression.subprocess.Popen"):
                run.android()
            run.android_case_matrix.assert_called_once()
            self.assertEqual(run.android_case_matrix.call_args.args[0], "HOME-001")
            self.assertEqual(json.loads((run.dir / "time-budget.json").read_text()),
                             {"next_case": "EXIT-001", "reason": "TIME_BUDGET"})
            self.assertEqual(json.loads((run.dir / "progress.json").read_text()),
                             {"installed": True, "cases": {"HOME-001": {"status": "PASS"}}})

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
            self.assertEqual(progress["HOME-001"]["not_run_reason"], "MISSING_RESULT")
            self.assertIn("Android command timed out", (run.dir / "HOME-001/runner-error.log").read_text())
            self.assertEqual(progress["HOME-005"]["status"], "NOT_RUN")
            self.assertEqual(progress["HOME-005"]["steps"], [1])
            self.assertEqual(progress["PWA-001"]["status"], "PASS")

    def test_invalid_expectation_is_an_explicit_executor_error_not_invalid_report(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.record("HOME-015", "FAIL", "Visible native field", (1,), 2)
            result = run.progress["HOME-015"]
            self.assertEqual(result["status"], "NOT_RUN")
            self.assertEqual(result["not_run_reason"], "MISSING_RESULT")
            self.assertIn("failed=2", result["actual"])
            self.assertIn("Visible native field", result["actual"])
            run.record("HOME-015", "FAIL", "Visible native field", (1,), 1)
            self.assertEqual(run.progress["HOME-015"]["status"], "FAIL")

    def test_webapk_cleanup_checks_actual_remaining_packages(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            existing = {"org.chromium.webapk.existing"}
            created = "org.chromium.webapk.created"
            with patch.object(run, "webapks", side_effect=[existing | {created}, existing | {created}]), \
                    patch("run_regression.execute", return_value=1) as uninstall:
                error = run.remove_new_webapks("PWA-002", existing)
                self.assertIn(created, error)
                self.assertEqual(run.isolation_error, error)
                self.assertEqual(uninstall.call_args.args[0], ["adb", "uninstall", created])
            with patch.object(run, "webapks", side_effect=[existing | {created}, existing]), \
                    patch("run_regression.execute", return_value=0):
                self.assertIsNone(run.remove_new_webapks("PWA-002", existing))

    def test_cleanup_log_failure_still_marks_worker_unsafe(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            # A directory at the log path makes open("a") fail deterministically.
            (run.dir / "PWA-002" / "cleanup.log").mkdir(parents=True)
            created = "org.chromium.webapk.created"
            other = "org.chromium.webapk.other"
            with patch.object(run, "webapks", side_effect=[{created, other}, {created}]) as packages, \
                    patch("run_regression.subprocess.run", side_effect=[
                        OSError("adb failed"), Mock(returncode=0, stdout="Success")]) as uninstall:
                error = run.remove_new_webapks("PWA-002", set())
            self.assertEqual([call.args[0] for call in uninstall.call_args_list],
                             [["adb", "uninstall", created], ["adb", "uninstall", other]])
            self.assertEqual(packages.call_count, 2)
            self.assertIn(created, error)
            self.assertIn("cleanup.log", error)
            self.assertEqual(run.isolation_error, error)

    def test_end_case_failure_does_not_repeat_or_lose_primary_result(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.active_case = "PWA-002"
            capture = run.capture = Mock()
            capture.snapshot.side_effect = OSError("snapshot failed")
            capture.finish.side_effect = OSError("finish failed")
            with patch.object(run, "marker") as marker:
                run.run_android_case("PWA-002", Mock(side_effect=Unavailable(
                    "primary dependency", reason="DEPENDENCY")))
            self.assertIsNone(run.active_case)
            self.assertIsNone(run.capture)
            capture.snapshot.assert_called_once()
            capture.finish.assert_called_once()
            marker.assert_called_once_with("PWA-002", "END")
            row = run.progress["PWA-002"]
            self.assertEqual(row["not_run_reason"], "DEPENDENCY")
            self.assertIn("primary dependency", row["actual"])
            self.assertIn("snapshot", row["actual"])
            self.assertIn("finish", row["actual"])

    def test_runner_log_failure_preserves_matrix_and_stops_other_position(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.installed = run.candidate_ready = True
            (run.dir / "PWA-002/top/PWA-002/runner-error.log").mkdir(parents=True)
            called = []

            def fail(child):
                called.append(child.toolbar_position)
                child.note_isolation_error(child.dir / "cleanup.log", "WebAPK left")
                raise RuntimeError("primary crash")

            with patch.object(Run, "pwa_002", fail), patch.object(Run, "marker"):
                run.android_case_matrix("PWA-002", {"PWA-002": "pwa_002"})
            self.assertEqual(called, ["top"])
            self.assertIn("WebAPK left", run.isolation_error)
            pair = json.loads((run.dir / "progress.json").read_text())["cases"]["PWA-002"]
            self.assertEqual(pair["not_run_reason"], "MISSING_RESULT")
            self.assertIn("runner-error.log", pair["toolbar_positions"]["top"]["actual"])
            self.assertIn("WebAPK left", pair["toolbar_positions"]["bottom"]["actual"])

    def test_failed_child_checkpoint_keeps_observed_failure_in_parent(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.installed = run.candidate_ready = True
            calls = []

            def fail(child):
                calls.append(child.toolbar_position)
                with patch.object(child, "save", side_effect=OSError("checkpoint failed")):
                    child.record("PWA-002", "FAIL", "observed failure", (1, 2), 1)

            with patch.object(Run, "pwa_002", fail), patch.object(Run, "marker"):
                run.android_case_matrix("PWA-002", {"PWA-002": "pwa_002"})
            self.assertEqual(calls, ["top"])
            pair = json.loads((run.dir / "progress.json").read_text())["cases"]["PWA-002"]
            self.assertEqual(pair["status"], "FAIL")
            top = pair["toolbar_positions"]["top"]
            self.assertEqual(top["failed_expectation"], 1)
            self.assertEqual(top["steps"], [1, 2])
            self.assertIn("observed failure", top["actual"])
            self.assertEqual(pair["toolbar_positions"]["bottom"]["not_run_reason"], "MISSING_RESULT")

    def test_failed_child_checkpoint_demotes_pass_and_manual_review(self):
        for status, reason in (("PASS", None), ("NOT_RUN", "MANUAL_REVIEW")):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                    "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
                root = Path(tmp)
                (root / "identity.json").write_text("{}")
                run = Run(root, "android")
                run.installed = run.candidate_ready = True

                def fail(child):
                    child.position_verified = True
                    passed = (1,) if status == "PASS" else ()
                    with patch.object(child, "save", side_effect=OSError("checkpoint failed")):
                        child.record("PWA-002", status, "observed result", (1, 2, 3),
                                     not_run_reason=reason, passed_expectations=passed)

                with patch.object(Run, "pwa_002", fail), patch.object(Run, "marker"):
                    run.android_case_matrix("PWA-002", {"PWA-002": "pwa_002"})
                top = run.progress["PWA-002"]["toolbar_positions"]["top"]
                self.assertEqual(top["status"], "NOT_RUN")
                self.assertEqual(top["not_run_reason"], "MISSING_RESULT")
                self.assertEqual(top["steps"], [1, 2, 3])
                self.assertIn("observed result", top["actual"])
                if status == "PASS":
                    self.assertIn("Наблюдавшиеся ожидания до сбоя: [1]", top["actual"])

    def test_unwritable_parent_marker_log_stops_matrix_without_losing_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.installed = run.candidate_ready = True
            (run.dir / "markers.log").mkdir()
            with patch.object(Run, "pwa_002") as handler, \
                    patch("run_regression.subprocess.run", return_value=Mock(returncode=0, stdout="")) as adb:
                run.android_case_matrix("PWA-002", {"PWA-002": "pwa_002"})
            handler.assert_not_called()
            self.assertEqual(adb.call_count, 2)
            pair = json.loads((run.dir / "progress.json").read_text())["cases"]["PWA-002"]
            self.assertEqual(pair["not_run_reason"], "MISSING_RESULT")
            self.assertIn("markers.log", pair["actual"])
            self.assertEqual(run.isolation_error.count("markers.log"), 1)

    def test_parent_end_marker_failure_demotes_completed_pair(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.installed = run.candidate_ready = True
            calls = []

            def complete(child):
                calls.append(child.toolbar_position)
                child.position_verified = True
                child.record("PWA-002", "PASS", "observed result", (1, 2, 3),
                             passed_expectations=(1,))

            with patch.object(Run, "pwa_002", complete), \
                    patch("run_regression.subprocess.run", side_effect=[
                        Mock(returncode=0, stdout=""), OSError("marker failed")]):
                run.android_case_matrix("PWA-002", {"PWA-002": "pwa_002"})
            self.assertEqual(calls, ["top", "bottom"])
            pair = json.loads((run.dir / "progress.json").read_text())["cases"]["PWA-002"]
            self.assertEqual(pair["not_run_reason"], "MISSING_RESULT")
            for row in pair["toolbar_positions"].values():
                self.assertEqual(row["status"], "NOT_RUN")
                self.assertIn("observed result", row["actual"])
                self.assertIn("PWA-002/END", row["actual"])
                self.assertEqual(row["steps"], [1, 2, 3])

    def test_pwa_002_cleanup_keeps_setup_reason_and_primary_observation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            run.flows = root
            created = "org.chromium.webapk.created"
            with patch.object(run, "webapks", side_effect=[set(), {created}, {created}]), \
                    patch.object(run, "begin_case"), patch.object(run, "end_case"), \
                    patch.object(run, "reset_test_profile"), patch.object(run, "prepare_browser"), \
                    patch.object(run, "prepare_toolbar"), patch.object(run, "install_pwa",
                        side_effect=Unavailable("Primary setup error", reason="DEPENDENCY")), \
                    patch("run_regression.execute", return_value=1):
                run.run_android_case("PWA-002", run.pwa_002)
            result = run.progress["PWA-002"]
            self.assertEqual(result["not_run_reason"], "DEPENDENCY")
            self.assertEqual(result["steps"], [])
            self.assertIn("Primary setup error", result["actual"])
            self.assertIn(created, result["actual"])
            self.assertIsNotNone(run.isolation_error)

    def test_pwa_002_cleanup_preserves_completed_steps(self):
        for second in (0, 1):
            with self.subTest(second=second), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                    "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
                root = Path(tmp)
                (root / "identity.json").write_text("{}")
                run = Run(root, "android")
                run.flows = root
                image = run.dir / "PWA-002" / "first" / "pwa-list.png"
                image.parent.mkdir(parents=True)
                image.write_bytes(b"first")
                created = "org.chromium.webapk.created"
                with patch.object(run, "webapks", side_effect=[set(), {created}, {created}]), \
                        patch.object(run, "begin_case"), patch.object(run, "end_case"), \
                        patch.object(run, "reset_test_profile"), patch.object(run, "prepare_toolbar"), \
                        patch.object(run, "prepare_browser"), patch.object(run, "install_pwa"), \
                        patch.object(run, "marker"), patch.object(run, "flow", side_effect=[0, second]), \
                        patch("run_regression.execute", return_value=1):
                    run.run_android_case("PWA-002", run.pwa_002)
                result = run.progress["PWA-002"]
                self.assertEqual(result["status"], "NOT_RUN")
                self.assertEqual(result["steps"], [1, 2, 3] if second == 0 else [1, 2])
                self.assertEqual(result["not_run_reason"], "MISSING_RESULT" if second == 0 else None)
                self.assertIn(created, result["actual"])
                self.assertIsNotNone(run.isolation_error)

    def test_pwa_003_first_build_requires_baseline(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            with patch.object(mod, "api", return_value=self.run), \
                    patch.object(mod, "matching_runs", return_value=[self.run]), \
                    patch.object(mod, "select") as select:
                with self.assertRaises(mod.NoPreviousBuild):
                    mod.auto_baseline(42, {"build_run_id": 12}, root / "test.apk")
                select.assert_not_called()
            (root / "identity.json").write_text(json.dumps({
                "baseline": None, "candidate": {"id": 12}, "baseline_missing_previous": True,
                "baseline_error": "No earlier successful build for this PR"}))
            run = Run(root, "android")
            run.pwa_003()
            result = run.progress["PWA-003"]
            self.assertEqual(result["status"], "NOT_RUN")
            self.assertEqual(result["not_run_reason"], "PRECONDITION")
            self.assertIn("baseline_run_id", result["actual"])

    def test_pwa_003_cleanup_keeps_upgrade_dependency(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text('{"baseline": {"id": 1}, "candidate": {"id": 2}}')
            for role in ("baseline", "candidate"):
                (root / role).mkdir()
                (root / role / "test.apk").touch()
            run = Run(root, "android")
            reports = run.dir / "upgrade" / "reports"
            reports.mkdir(parents=True)
            (reports / "shortcut-fallback.txt").write_text("https://example.org/")
            created = "org.chromium.webapk.created"
            with patch.object(run, "webapks", side_effect=[set(), {created}, {created}]), \
                    patch.object(run, "begin_case"), patch.object(run, "end_case"), \
                    patch.object(run, "restore_candidate") as restore, \
                    patch("run_regression.execute", side_effect=[0, 1, 1]):
                run.run_android_case("PWA-003", run.pwa_003)
            result = run.progress["PWA-003"]
            self.assertEqual(result["not_run_reason"], "DEPENDENCY")
            self.assertIn("https://example.org/", result["actual"])
            self.assertIn(created, result["actual"])
            self.assertIsNotNone(run.isolation_error)
            restore.assert_called_once_with("PWA-003")

    def test_pwa_003_restore_failure_keeps_dependency_and_cleanup_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text('{"baseline": {"id": 1}, "candidate": {"id": 2}}')
            for role in ("baseline", "candidate"):
                (root / role).mkdir()
                (root / role / "test.apk").touch()
            run = Run(root, "android")
            reports = run.dir / "upgrade" / "reports"
            reports.mkdir(parents=True)
            (reports / "shortcut-fallback.txt").write_text("https://example.org/")
            created = "org.chromium.webapk.created"
            with patch.object(run, "webapks", side_effect=[set(), {created}, {created}]), \
                    patch.object(run, "begin_case"), patch.object(run, "end_case"), \
                    patch.object(run, "restore_candidate", side_effect=RuntimeError("restore failed")), \
                    patch("run_regression.execute", side_effect=[0, 1, 1]):
                run.run_android_case("PWA-003", run.pwa_003)
            result = run.progress["PWA-003"]
            self.assertEqual(result["not_run_reason"], "DEPENDENCY")
            self.assertIn("https://example.org/", result["actual"])
            self.assertIn(created, result["actual"])
            self.assertIn("RuntimeError", result["actual"])
            self.assertIn(created, run.isolation_error)
            self.assertIn("RuntimeError", run.isolation_error)
            self.assertFalse(run.candidate_ready)
            self.assertIn("restore failed", (run.dir / "PWA-003/restore-error.log").read_text())

    def test_pwa_003_success_with_cleanup_failure_is_not_pass(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text('{"baseline": {"id": 1}, "candidate": {"id": 2}}')
            for role in ("baseline", "candidate"):
                (root / role).mkdir()
                (root / role / "test.apk").touch()
            run = Run(root, "android")
            created = "org.chromium.webapk.created"
            with patch.object(run, "webapks", side_effect=[set(), {created}, {created}]), \
                    patch.object(run, "begin_case"), patch.object(run, "end_case"), \
                    patch.object(run, "verify_installed_bytes"), patch.object(run, "restore_candidate") as restore, \
                    patch("run_regression.execute", side_effect=[0, 0, 1]):
                run.run_android_case("PWA-003", run.pwa_003)
            result = run.progress["PWA-003"]
            self.assertEqual(result["status"], "NOT_RUN")
            self.assertEqual(result["not_run_reason"], "MISSING_RESULT")
            self.assertEqual(result["steps"], [1, 2, 3, 4, 5])
            self.assertIn(created, result["actual"])
            restore.assert_not_called()

    def test_android_isolation_failure_saves_pair_and_stops_before_next_case(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1",
                "ARGON_REGRESSION_BUDGET_SECONDS": "10"}):
            root = Path(tmp)
            (root / "identity.json").write_text('{"candidate": {}}')
            (root / "selection.json").write_text('{"case_ids": ["PWA-002", "EXIT-001"]}')
            run = Run(root, "android")
            visual = root / "tests/visual"
            visual.mkdir(parents=True)
            (visual / "plan.json").write_text(json.dumps({"stages": [
                {"target": "android", "case_ids": ["PWA-002", "EXIT-001"]}
            ]}))
            (root / "tests/android/maestro").mkdir(parents=True)
            executed = []

            def install(*args):
                run.installed = run.candidate_ready = True

            def pwa(child):
                executed.append(child.toolbar_position)
                message = child.note_isolation_error(child.dir / "PWA-002/cleanup.log", "WebAPK left")
                child.record("PWA-002", "NOT_RUN", "Primary error\n" + message,
                             (1, 2), not_run_reason="DEPENDENCY")

            with patch.object(run, "verify_install", side_effect=install), \
                    patch.object(Run, "pwa_002", pwa), patch.object(Run, "marker"), \
                    patch("run_regression.ROOT", root), patch("run_regression.time.monotonic", side_effect=[0, 5]), \
                    patch("run_regression.time.sleep"), patch("run_regression.subprocess.Popen"), \
                    patch("run_regression.run_adapter") as next_case:
                with self.assertRaisesRegex(RuntimeError, "WebAPK left"):
                    run.android()
            self.assertEqual(executed, ["top"])
            next_case.assert_not_called()
            self.assertNotIn("EXIT-001", run.progress)
            self.assertFalse((run.dir / "time-budget.json").exists())
            pair = json.loads((run.dir / "progress.json").read_text())["cases"]["PWA-002"]
            self.assertEqual(pair["status"], "NOT_RUN")
            self.assertEqual(pair["not_run_reason"], "MISSING_RESULT")
            top, bottom = (pair["toolbar_positions"][p] for p in ("top", "bottom"))
            self.assertEqual(top["not_run_reason"], "DEPENDENCY")
            self.assertEqual(top["steps"], [1, 2])
            self.assertIn("Primary error", top["actual"])
            self.assertEqual(bottom["not_run_reason"], "MISSING_RESULT")
            self.assertIn("WebAPK left", bottom["actual"])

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

    def test_missing_transition_video_blocks_review_only_cases(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            for case in ("EXIT-004", "EXIT-005", "THEME-001", "HOME-008"):
                run.record(case, "NOT_RUN", "review", not_run_reason="MANUAL_REVIEW")
                self.assertEqual(run.progress[case]["not_run_reason"], "MISSING_RESULT")

    def test_pwa_shortcut_prompt_is_a_dependency_and_does_not_poll_for_a_package(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1"}):
            root = Path(tmp)
            (root / "identity.json").write_text("{}")
            run = Run(root, "android")
            flow_dir = run.dir / "PWA-002" / "airhorner" / "install-pwa"
            flow_dir.mkdir(parents=True)
            (flow_dir / "pwa-shortcut-fallback.png").touch()
            with patch("run_regression.prepare_install"), patch.object(run, "webapks", return_value=set()) as packages, \
                    patch.object(run, "flow", return_value=0), patch("run_regression.execute", return_value=0):
                with self.assertRaises(Unavailable) as outcome:
                    run.install_pwa("PWA-002", "airhorner", "https://example.org/")
            self.assertEqual(outcome.exception.reason, "DEPENDENCY")
            packages.assert_called_once()

    def test_targeted_manual_review_does_not_hide_execution_failures(self):
        manual = {"case_id": "HOME-008", "status": "NOT_RUN", "not_run_reason": "MANUAL_REVIEW"}
        summary = {"mode": "targeted", "selected_ids": ["HOME-008"],
                   "targets": [{"cases": [manual]}]}
        self.assertEqual(check_failures(summary), [])
        self.assertEqual(manual["status"], "NOT_RUN")
        summary["selected_ids"].extend(["HOME-009", "EXT-005", "HOME-015"])
        summary["targets"][0]["cases"].extend([
            {"case_id": "HOME-009", "status": "NOT_RUN", "not_run_reason": "PRECONDITION"},
            {"case_id": "EXT-005", "status": "NOT_RUN"},
        ])
        self.assertEqual(check_failures(summary), [
            "HOME-009 (NOT_RUN, PRECONDITION)", "EXT-005 (NOT_RUN)", "HOME-015 (NOT_RUN)"])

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
                "mode": "targeted", "profile": "targeted", "case_ids": ["HOME-008", "HOME-015", "EXIT-001", "WEB-001"],
                "unsupported": [],
            }))
            (root / "android/progress.json").write_text(json.dumps({
                "installed": True,
                "cases": {
                    "HOME-008": {"status": "NOT_RUN", "toolbar_positions": {
                        p: {"status": "NOT_RUN", "actual": "Первый кадр записан.",
                            "steps": [1], "passed_expectations": [1], "not_run_reason": "MANUAL_REVIEW",
                            "position_verified": True} for p in ("top", "bottom")}},
                    "HOME-015": {"status": "FAIL", "toolbar_positions": {
                        p: {"status": "FAIL", "actual": "Observed visible native field",
                            "steps": [1], "passed_expectations": [], "failed_expectation": 2,
                            "position_verified": True} for p in ("top", "bottom")}},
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
            self.assertEqual(results["HOME-015"]["status"], "NOT_RUN")
            self.assertEqual(results["HOME-015"]["not_run_reason"], "MISSING_RESULT")
            self.assertIn("Observed visible native field", results["HOME-015"]["actual"])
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
            self.assertIn("failures=HOME-015 (NOT_RUN, MISSING_RESULT), EXIT-001 (NOT_RUN, MISSING_RESULT), WEB-001 (NOT_RUN, MISSING_RESULT)\n",
                          (root / "outputs").read_text())

            # The trusted publisher reads historical catalog data, not historical code.
            env = {"GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1",
                   "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "x/y",
                   "GITHUB_SHA": "e"*40}
            with patch.dict(os.environ, env), \
                    patch("regression_report.catalog_inputs", return_value=(report["catalog"], report["plan"])) as inputs, \
                    patch("regression_report.dispatch_workflow.send") as deploy, \
                    patch("regression_report.subprocess.run") as send:
                publish(output, candidate["source_sha"], 12, 42, catalog_sha)
                inputs.assert_called_once_with(catalog_sha)
                self.assertEqual(send.call_count, 2)  # Report and index.
                deploy.assert_called_once_with("x/y", "deploy-dashboard.yml")
                deploy.reset_mock()
                send.reset_mock()
                with self.assertRaises(ValueError):
                    publish(output, candidate["source_sha"], 12, 42, "e"*40)
                send.assert_not_called()
                deploy.assert_not_called()


class PwaEvidenceTests(unittest.TestCase):
    def test_only_one_nonempty_capture_is_usable(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        image = folder / "pwa-list.png"
        self.assertIsNone(pwa_list_capture(folder))
        image.touch()
        self.assertIsNone(pwa_list_capture(folder))
        image.write_bytes(b"capture")
        self.assertEqual(pwa_list_capture(folder), image)
        (folder / "extra").mkdir()
        (folder / "extra" / image.name).write_bytes(b"other")
        self.assertIsNone(pwa_list_capture(folder))

    def test_failed_install_keeps_only_current_shortcut_evidence(self):
        script = (ROOT / "tests/android/run-pwa-upgrade.sh").read_text()
        install = script[script.index("install_pwa() {"):script.index("stage baseline-install ")]
        for captured in (False, True):
            with self.subTest(captured=captured), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp) / "install-demo"
                folder.mkdir()
                (folder / "pwa-shortcut-fallback.png").write_bytes(b"old")
                result = subprocess.run(["bash", "-ec", install + """
                    reports=$PWD
                    pending_webapk=$PWD/pending
                    shortcut_fallback=$PWD/shortcut
                    ARGON_VISUAL_REPORT_ID=
                    stage() { :; }
                    adb() { :; }
                    webapk_packages() { :; }
                    run_flow() {
                        if [[ $CAPTURE == yes ]]; then echo new > "$reports/$1/pwa-shortcut-fallback.png"; fi
                        return 17
                    }
                    install_pwa demo https://example.org/
                """], cwd=tmp, env={**os.environ, "CAPTURE": "yes" if captured else "no"}, capture_output=True)
                self.assertEqual(result.returncode, 1 if captured else 17, result.stderr)
                self.assertEqual((Path(tmp) / "shortcut").exists(), captured)

    def test_upgrade_requires_both_original_packages(self):
        script = (ROOT / "tests/android/run-pwa-upgrade.sh").read_text()
        verify = script[script.index("verify_webapks() {"):script.index("stage baseline-install ")]
        for installed, success in (("app.a\napp.b", True), ("app.a\napp.b2", False), ("app.a", False)):
            result = subprocess.run(["bash", "-ec", verify + """
                demo_packages=(app.a app.b)
                webapk_packages() { echo "$PACKAGES"; }
                verify_webapks
            """], env={**os.environ, "PACKAGES": installed}, capture_output=True)
            self.assertEqual(result.returncode == 0, success, result.stderr)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
    def test_measure_both_pwa_cards_in_the_actual_crop(self):
        image = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pwa-list.png"
        device = Mock()
        device.shell.return_value = "Physical density: 160"
        from xml.etree import ElementTree
        device.tree.return_value = ElementTree.fromstring("""
            <node resource-id="app:id/recycler_view" bounds="[0,50][180,210]">
              <node bounds="[16,60][164,124]"><node text="A" bounds="[32,80][95,99]"/></node>
              <node bounds="[16,126][164,190]"><node text="B" bounds="[32,143][95,163]"/></node>
            </node>""")
        pixels = bytearray([255]) * (180*160*4)
        for top in (10, 76):
            for y in range(top, top+64):
                inset = 12 if y in (10, 139) else 1 if y in (73, 76) else 0
                for x in range(16+inset, 164-inset):
                    if x in (16, 163) and (y < 22 or y > 127):
                        continue
                    offset = (y*180+x)*4
                    pixels[offset:offset+3] = bytes([210])*3
        for broken in ("missing-text", "", "corner"):
            if broken != "missing-text":
                for y in (35, 100):
                    pixels[(y*180+35)*4:(y*180+55)*4] = bytes([20, 20, 20, 255])*20
            if broken == "corner":
                pixels[(139*180+16)*4:(139*180+16)*4+3] = bytes([210])*3
            image.write_bytes(frame_png((180, 160, pixels)))
            metrics = pwa_cards(device, image, [("", "", "A"), ("", "", "B")])
            self.assertEqual(bool(metrics["failures"]), bool(broken), metrics)
