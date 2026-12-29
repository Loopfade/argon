"""Regression checks for cross-workflow orchestration."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class WorkflowWiringTests(unittest.TestCase):
    def test_dashboard_snapshot_dispatches_pages(self):
        updater = (ROOT / ".github/workflows/update-dashboard.yml").read_text()
        deploy = (ROOT / ".github/workflows/deploy-dashboard.yml").read_text()
        self.assertIn("actions: write", updater)
        self.assertIn("python3 .github/ci/update-dashboard.py --publish", updater)
        publisher = (ROOT / ".github/ci/update-dashboard.py").read_text()
        self.assertIn("deploy-dashboard.yml/dispatches", publisher)
        self.assertIn('{"ref": "main"}', publisher)
        self.assertIn("unsafe_release_payload_drift", publisher)
        self.assertIn("workflow_dispatch:", deploy)
        self.assertIn("'.github/workflows/deploy-dashboard.yml'", deploy)
        self.assertIn("include-hidden-files: true", deploy)

    def test_dashboard_refreshes_month_history_during_builds_and_without_new_releases(self):
        workflows = ROOT / ".github/workflows"
        updater = (workflows / "update-dashboard.yml").read_text()
        subscriptions = re.search(r"(?m)^    workflows: \[(.+)\]$", updater)[1]
        for filename in ("build-all.yml", "build-test-branch.yml", "validate.yml"):
            name = (workflows / filename).read_text().splitlines()[0].removeprefix("name: ")
            self.assertIn("'" + name + "'", subscriptions)
        self.assertIn("types: [requested, in_progress, completed]", updater)
        self.assertIn("cron: '*/15 * * * *'", updater)
        self.assertNotIn("'Система · Обновление дашборда'", subscriptions)
        self.assertNotIn("'Система · Публикация дашборда'", subscriptions)

    def test_required_checks_are_manual_and_mandatory_on_topic_branches(self):
        validation = (ROOT / ".github/workflows/validate.yml").read_text()
        trigger = validation.split("\npermissions:", 1)[0].split("\non:\n", 1)[1]
        self.assertEqual(re.findall(r"(?m)^  ([\w-]+):", trigger), ["pull_request", "workflow_dispatch"])
        self.assertTrue(trigger.startswith("  pull_request:\n    branches: [main]\n    types: [ready_for_review]\n  workflow_dispatch:\n"))
        self.assertIn("default: true", trigger)
        full = "github.ref != 'refs/heads/main' || inputs.full_regression"
        for job, name in (("validate", "Проверить исходники, патчи и поведение Argon"),
                          ("domain-policy", "Проверить графы Android и доменную политику")):
            body = re.split(r"(?m)^  [\w-]+:", validation.split(f"\n  {job}:\n", 1)[1], maxsplit=1)[0]
            self.assertIn("    name: " + name, body)
            self.assertIn("ARGON_FULL_REGRESSION: ${{ " + full + " }}", body)
            if job == "validate":
                self.assertIn("    if: " + full + "\n", body)
            else:
                self.assertNotRegex(body, r"(?m)^    if:")
                self.assertIn("lookup-only: ${{ github.ref == 'refs/heads/main' && !inputs.full_regression }}", body)
                self.assertIn("steps.cache_plan.outputs.compile == 'true'", body)
                self.assertIn('prune-compiler-cache.py --validation "$CURRENT_CACHE_KEY"', body)

    def test_cleanup_runner_is_only_for_closed_pr(self):
        cleanup = (ROOT / ".github/workflows/cleanup-pr-cache.yml").read_text()
        self.assertIn("types: [closed]", cleanup)
        self.assertNotIn("synchronize", cleanup)
        self.assertIn(
            "if: github.event_name == 'pull_request' && "
            "github.event.action == 'closed' && "
            "github.event.pull_request.base.ref == 'main'",
            cleanup,
        )
        self.assertNotIn("github.event_name == 'push'", cleanup)

    def test_apk_regression_uses_actions_allowed_by_the_repository(self):
        workflow = (ROOT / ".github/workflows/test-apk-upgrade.yml").read_text()
        for action in re.findall(r"(?m)^\s+uses: (\S+)", workflow):
            self.assertRegex(action, r"^(?:Loopfade|actions|docker)/[^@]+@[0-9a-f]{40}$")
        self.assertIn("runs-on: ubuntu-24.04-arm", workflow)
        self.assertIn("bash tests/android/run-on-arm64.sh bash tests/android/run-pwa-upgrade.sh", workflow)

    def test_pages_reads_service_data_without_changing_protected_main(self):
        deploy = (ROOT / ".github/workflows/deploy-dashboard.yml").read_text()
        self.assertIn("branches: [dashboard, main]", deploy)
        self.assertIn("      - 'visual-reports/**'", deploy)
        self.assertIn("      - 'tests/visual/**'", deploy)
        self.assertIn("          ref: dashboard\n", deploy)
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/dashboard'", deploy)
        self.assertIn("if: github.ref == 'refs/heads/main' && (github.event_name == 'workflow_dispatch' || github.event_name == 'push' || github.event_name == 'schedule')", deploy)
        self.assertIn('deploy-dashboard.yml/dispatches" -f ref=main', deploy)
        self.assertIn("group: argon-pages-${{ github.ref == 'refs/heads/dashboard' && 'request' || 'deploy' }}", deploy)
        self.assertIn("python3 _visual_source/tests/visual/publish_dashboard.py", deploy)
        self.assertIn("python3 _visual_source/.github/ci/update-dashboard.py --read-published", deploy)
        self.assertNotIn("python3 .github/ci/update-dashboard.py --read-published", deploy)
        self.assertLess(deploy.index("path: _visual_source"), deploy.index("id: snapshot"))
        updater = (ROOT / ".github/workflows/update-dashboard.yml").read_text()
        self.assertIn("if: github.ref == 'refs/heads/main'", updater)
        self.assertIn("          ref: main\n", updater)

    def test_validation_caches_are_only_saved_and_pruned_by_main(self):
        validation = (ROOT / ".github/workflows/validate.yml").read_text()
        for step_id in ("snapshot", "save_cache"):
            block = next(block for block in validation.split("\n      - name: ")
                         if f"\n        id: {step_id}\n" in block)
            self.assertIn("if: steps.cache_plan.outputs.write == 'true'", block)
        prune = validation.split("\n      - name: Удалить старые версии и снимки", 1)[1]
        self.assertIn("if: steps.cache_plan.outputs.write == 'true'", prune)
        self.assertNotIn("legacy-cache-prefix", validation)
        self.assertIn("cancel-in-progress: false", validation)

    def test_domain_validator_tests_are_built_and_executed_in_ci(self):
        validation = (ROOT / ".github/workflows/validate.yml").read_text()
        runner = (ROOT / ".github/ci/test-domain-policy.sh").read_text()
        target = (ROOT / "tests/domain_policy/BUILD.gn").read_text()
        self.assertIn("bash /workspace/.github/ci/test-domain-policy.sh", validation)
        self.assertIn("--root-target=//argon_tests:argon_domain_policy_tests", runner)
        self.assertIn("--gtest_filter=TitaniumRuDomainPolicyTest.*", runner)
        self.assertIn("titanium_ru_domain_policy_unittest.cc", target)
        for dependency in ("//net/base:registry_controlled_domains", "//url", "//base:i18n"):
            self.assertIn(dependency, target)

if __name__ == "__main__":
    unittest.main()
