import unittest
from unittest.mock import patch

from test_ci_cache import ci_module


selector = ci_module("select-apk-upgrade-artifacts")
RUN = {
    "path": selector.WORKFLOW,
    "head_branch": "main",
    "event": "workflow_dispatch",
    "status": "completed",
    "conclusion": "success",
}
PRIMARY = f"Argon-arm64-{'a' * 40}-{'b' * 64}"


def artifact(artifact_id, name, *, expired=False):
    return {"id": artifact_id, "name": name, "expired": expired}


class ApkUpgradeArtifactTests(unittest.TestCase):
    def test_selects_current_arm64_on_next_page(self):
        target = artifact(22, PRIMARY)
        pages = [
            {"artifacts": [artifact(11, PRIMARY, expired=True), artifact(12, "argon-test-source")]},
            {"artifacts": [target, artifact(23, PRIMARY.replace("arm64", "arm"))]},
        ]
        with patch.object(selector, "api", side_effect=[RUN, pages]) as api:
            self.assertEqual(selector.select_artifact("123"), target)
        api.assert_any_call("actions/runs/123/artifacts?per_page=100", paginate=True)

    def test_accepts_previous_final_artifact_name(self):
        target = artifact(22, selector.FINAL_APK)
        with patch.object(selector, "api", side_effect=[RUN, [{"artifacts": [target]}]]):
            self.assertEqual(selector.select_artifact("123"), target)

    def test_selects_an_apk_with_the_commit_of_the_full_regression(self):
        target = artifact(22, PRIMARY)
        pages = [{"artifacts": [artifact(11, selector.FINAL_APK), target]}]
        with patch.object(selector, "api", side_effect=[RUN, pages]):
            self.assertEqual(selector.select_artifact("123", source_sha="a" * 40), target)

    def test_does_not_use_a_different_or_unverified_commit_in_full_regression(self):
        pages = [{"artifacts": [artifact(11, selector.FINAL_APK), artifact(22, PRIMARY)]}]
        with patch.object(selector, "api", side_effect=[RUN, pages]):
            with self.assertRaisesRegex(ValueError, "for commit " + "c" * 40):
                selector.select_artifact("123", source_sha="c" * 40)

    def test_legacy_candidate_requires_verified_source_and_checksum(self):
        target = artifact(22, selector.FINAL_APK)
        for sha in ("a" * 40, "c" * 40, None):
            with self.subTest(sha=sha), patch.object(selector, "api", side_effect=[
                    RUN, [{"artifacts": [target]}]]), patch.object(
                    selector.select_pr_apk, "extract", return_value={"source_sha": sha}) as extract:
                if sha is None:
                    extract.side_effect = ValueError("APK checksum mismatch")
                if sha == "a" * 40:
                    self.assertEqual(selector.select_artifact("123", source_sha=sha), target)
                else:
                    with self.assertRaises(ValueError):
                        selector.select_artifact("123", source_sha="a" * 40)
                extract.assert_called_once()

    def test_incomplete_or_identical_ids_stop_before_api(self):
        for old, new in (("4", ""), ("", "4"), ("4", "4"), ("4", "0")):
            with patch.dict(selector.os.environ, BASELINE_RUN_ID=old, CANDIDATE_RUN_ID=new), \
                    patch.object(selector, "api") as api, self.assertRaises(ValueError):
                selector.main()
            api.assert_not_called()

    def test_rejects_runs_that_did_not_build_a_pr_apk(self):
        for fields in ({"conclusion": "failure"}, {"conclusion": "cancelled"}, {"path": ".github/workflows/build-all.yml"}, {"status": "in_progress"},
                       {"head_branch": "other"}, {"event": "push"}):
            with self.subTest(fields=fields), patch.object(selector, "api", return_value={**RUN, **fields}) as api:
                with self.assertRaisesRegex(ValueError, "completed Argon Test build"):
                    selector.select_artifact("123")
            api.assert_called_once_with("actions/runs/123")

    def test_does_not_choose_an_arbitrary_artifact_when_the_selection_is_ambiguous(self):
        pages = [{"artifacts": [artifact(22, PRIMARY), artifact(23, PRIMARY[:-1] + "c")]}]
        with patch.object(selector, "api", side_effect=[RUN, pages]):
            with self.assertRaisesRegex(ValueError, "exactly one available ARM64"):
                selector.select_artifact("123")
