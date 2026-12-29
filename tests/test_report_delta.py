import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
try:
    from regression_report import pr_summary, comment_result
    from select_cases import auto_previous
finally:
    sys.path.pop(0)


def rows(**cases):
    return [{"case_id": key, "status": state} for key, state in cases.items()]


class DeltaTests(unittest.TestCase):
    def setUp(self):
        self.summary = dict(mode="targeted", run_url="https://example.org", build_run_id=5,
                            run_id=12, run_attempt=1, selected_ids=list("ABCDE"), pr_number=111,
                            targets=[dict(cases=rows(A="PASS", B="FAIL", C="FAIL", D="NOT_RUN", E="FAIL"))])
        self.previous = [dict(report_id="regression-11-1-android",
                              results=rows(A="FAIL", B="PASS", C="FAIL", D="FAIL", E="NOT_RUN", F="PASS"))]

    def test_compare_only_selected_and_separate_omissions(self):
        body = pr_summary(self.summary, self.previous)
        for expected in ("**+0**", "Исправлены (1) `A`", "Новые падения (1) `B`",
                         "По-прежнему падают (1) `C`", "Без результата (1) `D`",
                         "Падения после пропуска (1) `E`"):
            self.assertIn(expected, body)

    def test_exclude_self_and_partial_history(self):
        inventory = [dict(name=f"regression-{run}-1-android.json", type="file") for run in (12, 11, 10)]
        catalog = dict(cases=[dict(id=k, target="android", steps=[], expected=[], preconditions="")
                              for k in "AB"])
        reports = [[dict(catalog=catalog, results=rows(A="PASS"))],
                   [dict(catalog=catalog, results=rows(A="PASS", B="FAIL"))]]
        with patch("select_cases.api", side_effect=[inventory, dict(status="completed",
                   path=".github/workflows/visual-regression.yml")]), \
                patch("select_cases.load_previous", side_effect=reports) as load:
            self.assertEqual(auto_previous(111, catalog, "android", before=(12, 1),
                                           required_ids={"A", "B"}), reports[1])
            self.assertEqual(load.call_count, 2)

    def test_comment_failure_does_not_break_publication(self):
        with patch.dict(os.environ, GITHUB_REPOSITORY="x/y"), \
                patch("regression_report.auto_previous", side_effect=ValueError), \
                patch("regression_report.subprocess.run", side_effect=subprocess.TimeoutExpired("gh", 30)) as post:
            comment_result(self.summary, {})
            self.assertIn("repos/x/y/issues/111/comments", post.call_args.args[0])
