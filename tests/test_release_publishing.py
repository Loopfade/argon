"""Regression checks for immutable, provenance-bound release publishing."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from preflight import validate_release_revision

POLICY_SPEC = importlib.util.spec_from_file_location(
    "release_policy", ROOT / "scripts/release_policy.py"
)
release_policy = importlib.util.module_from_spec(POLICY_SPEC)
POLICY_SPEC.loader.exec_module(release_policy)


class ReleasePublishingTests(unittest.TestCase):
    def test_legacy_image_revision_remains_valid_without_rebuilding_sources(self):
        lock = json.loads((ROOT / "build-lock.json").read_text())
        self.assertEqual(validate_release_revision(lock), lock["argon_revision"])
        self.assertIs(type(lock["argon_revision"]), int)
        self.assertGreater(lock["argon_revision"], 0)

    def test_invalid_legacy_image_revisions_are_rejected(self):
        for value in (None, 0, -1, 1.5, "2", True):
            with self.subTest(value=value), self.assertRaisesRegex(
                ValueError, "argon_revision"
            ):
                validate_release_revision({"argon_revision": value})

    def test_documentation_only_main_drift_keeps_verified_build_publishable(self):
        required = {"README.md", "README.upstream.md", "VALIDATION.md", "AGENTS.md", ".nojekyll",
                    "tests/visual/README.md", "tests/visual/DIAGNOSTICS.md", "tests/visual/REPORTS.md"}
        self.assertTrue(required <= release_policy.DOCUMENTATION_FILES)
        paths = sorted(release_policy.DOCUMENTATION_FILES | {"docs/release-notes.md"})
        for path in paths:
            with self.subTest(path=path):
                compare = {"status": "ahead", "files": [{"filename": path}]}
                self.assertEqual(release_policy.unsafe_main_drift(compare), [])
        compare = {"status": "ahead", "files": [{"filename": path} for path in paths]}
        self.assertEqual(release_policy.unsafe_main_drift(compare), [])

    def test_documentation_allowlist_excludes_product_and_build_inputs(self):
        prefixes = ("scripts/", "patches/", "chromium_overlay/", "certificates/",
                    "extensions/", "res/", "vanadium/", "docker/")
        exact = {"build-lock.json", "args.gn", ".gclient", "build.sh", "patch.sh", "vanadium"}
        for path in release_policy.DOCUMENTATION_FILES:
            with self.subTest(path=path):
                self.assertFalse(path in exact or path.startswith(prefixes))
        for path in (*exact, *(prefix + "future-input" for prefix in prefixes)):
            with self.subTest(path=path):
                self.assertFalse(release_policy.is_documentation_path(path))

    def test_runtime_or_workflow_main_drift_makes_old_build_stale(self):
        for path in (
            "scripts/sign_and_verify.py",
            "scripts/release_policy.py",
            ".github/workflows/publish-release.yml",
            "build-lock.json",
            "tests/visual/cases.json",
            "tests/visual/plan.json",
            "tests/visual/run_regression.py",
            "tests/visual/unknown.md",
            "unknown.md",
        ):
            with self.subTest(path=path):
                compare = {"status": "ahead", "files": [
                    {"filename": "AGENTS.md"},
                    {"filename": "tests/visual/REPORTS.md"},
                    {"filename": path},
                ]}
                self.assertEqual(release_policy.unsafe_main_drift(compare), [path])

    def test_payload_drift_fails_closed_for_build_inputs_and_unknown_paths(self):
        for path in (
            "scripts/apply_modulemap.py", "scripts/apply_homepage.py",
            "scripts/apply_site_search_dialog.py", "scripts/apply_titanium.py",
            "scripts/apply_phone_extension_toolbar.py",
            "scripts/apply_background_playback.py", "scripts/apply_exit.py",
            "scripts/apply_future_patch.py", "scripts/new_build_helper.py",
            ".github/workflows/build-unified-arch.yml", ".github/ci/full-build.py",
            "build-lock.json", "patches/new.patch", "unknown-input", "unknown.md",
            "tests/visual/cases.json",
        ):
            with self.subTest(path=path):
                compare = {"status": "ahead", "files": [
                    {"filename": "AGENTS.md"}, {"filename": path},
                ]}
                self.assertEqual(release_policy.unsafe_release_payload_drift(compare), [path])

    def test_payload_drift_allows_known_non_payload_release_repair(self):
        paths = ["AGENTS.md", "docs/release-notes.md", "scripts/release_policy.py",
                 ".github/workflows/publish-release.yml", "tests/test_release_publishing.py"]
        compare = {"status": "ahead", "files": [{"filename": path} for path in paths]}
        self.assertEqual(release_policy.unsafe_release_payload_drift(compare), [])
        self.assertEqual(release_policy.unsafe_main_drift(compare), paths[2:])

    def test_diverged_or_truncated_compare_is_never_treated_as_safe(self):
        self.assertTrue(release_policy.unsafe_main_drift({"status": "diverged", "files": []}))
        self.assertTrue(release_policy.unsafe_release_payload_drift({"status": "diverged", "files": []}))
        self.assertTrue(release_policy.unsafe_release_payload_drift(
            {"status": "ahead", "files": [{"filename": "docs/x.md"}] * 300}))
        self.assertTrue(
            release_policy.unsafe_main_drift(
                {
                    "status": "ahead",
                    "files": [{"filename": "docs/x.md"}] * 300,
                }
            )
        )

    def test_rename_checks_both_paths_for_main_and_release_payload_drift(self):
        production = "chromium_overlay/net/cert/titanium_ru_constraints.h"
        documentation = "docs/titanium_ru_constraints.h"
        for doc in (documentation, "AGENTS.md", "tests/visual/REPORTS.md"):
            for old, new in ((production, doc), (doc, production)):
                compare = {"status": "ahead", "files": [{"status": "renamed",
                           "previous_filename": old, "filename": new}]}
                with self.subTest(old=old, new=new):
                    self.assertEqual(release_policy.unsafe_main_drift(compare), [production])
                    self.assertEqual(release_policy.unsafe_release_payload_drift(compare),
                                     [production])
        compare["files"] = [{"status": "renamed", "filename": "docs/new.md",
                             "previous_filename": "docs/old.md"}]
        self.assertEqual(release_policy.unsafe_main_drift(compare), [])
        self.assertEqual(release_policy.unsafe_release_payload_drift(compare), [])

    def test_missing_or_invalid_rename_metadata_fails_closed(self):
        for previous in (None, "", 42):
            item = {"status": "renamed", "filename": "docs/new.md"}
            if previous is not None:
                item["previous_filename"] = previous
            compare = {"status": "ahead", "files": [item]}
            with self.subTest(previous=previous):
                self.assertTrue(release_policy.unsafe_main_drift(compare))
                self.assertTrue(release_policy.unsafe_release_payload_drift(compare))

    def test_nested_release_artifact_layout_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = root / "arm64-v8a"
            payload.mkdir()
            apk = payload / "Argon-154.0.8037.57-release-arm64-v8a.apk"
            apk.write_bytes(b"apk")
            Path(f"{apk}.sha256").write_text("checksum\n")
            (payload / "build-info.json").write_text("{}\n")
            for name in release_policy.RELEASE_LICENSES:
                (payload / name).write_text("license\n")

            selected = release_policy.locate_release_artifact(root)
            self.assertEqual(selected["asset_dir"], payload)
            self.assertEqual(selected["apk"], apk)
            self.assertEqual(selected["metadata"], payload / "build-info.json")

    def test_release_signed_standalone_test_cannot_be_published_as_production(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apk = root / "Argon-Test-157.0.8103.38-release-arm64-v8a.apk"
            apk.write_bytes(b"test apk")
            Path(f"{apk}.sha256").write_text("checksum\n")
            for name in release_policy.RELEASE_LICENSES:
                (root / name).write_text("license\n")
            (root / "build-info.json").write_text(json.dumps({
                "signing_mode": "release", "inputs": {"application_id": "app.titaniumru.browser"},
                "application_identity": {"variant": "standalone-test", "application_id": "app.titaniumru.browser.test"}}))
            with self.assertRaisesRegex(ValueError, "standalone test APK"):
                release_policy.locate_release_artifact(root)

    def test_duplicate_release_apks_are_rejected_across_nested_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in ("a", "b"):
                payload = root / directory
                payload.mkdir()
                (payload / "Argon-154.0.8037.57-release-arm64-v8a.apk").write_bytes(b"apk")

            with self.assertRaisesRegex(ValueError, "exactly one release arm64 APK"):
                release_policy.locate_release_artifact(root)

    def test_release_workflow_uses_recursive_artifact_locator(self):
        workflow = (ROOT / ".github/workflows/publish-release.yml").read_text()
        self.assertIn("--abi arm64-v8a", workflow)
        self.assertIn("--abi armeabi-v7a", workflow)
        self.assertNotIn("find release-assets -maxdepth 1", workflow)
        self.assertIn('cd "$arm64_dir"', workflow)
        self.assertIn('cd "$arm_dir"', workflow)

    def test_exact_existing_release_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            apk = assets / "Argon.apk"
            checksum = assets / "Argon.apk.sha256"
            apk.write_bytes(b"apk")
            checksum.write_text("checksum\n")
            expected = {}
            for path in (apk, checksum):
                expected[path.name] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()

            release = {
                "draft": False,
                "target_commitish": "a" * 40,
                "assets": [
                    {"name": name, "digest": digest}
                    for name, digest in expected.items()
                ],
            }
            release_policy.verify_existing_release(release, "a" * 40, assets)

            bad = dict(release)
            bad["target_commitish"] = "b" * 40
            with self.assertRaisesRegex(ValueError, "different target"):
                release_policy.verify_existing_release(bad, "a" * 40, assets)

            bad_assets = dict(release)
            bad_assets["assets"] = [
                {"name": "Argon.apk", "digest": "sha256:" + "0" * 64},
                release["assets"][1],
            ]
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                release_policy.verify_existing_release(bad_assets, "a" * 40, assets)

    def test_existing_tag_is_reusable_only_for_same_verified_commit(self):
        tag = {"object": {"type": "commit", "sha": "a" * 40}}
        release_policy.verify_tag_ref(tag, "a" * 40)
        with self.assertRaisesRegex(ValueError, "does not point"):
            release_policy.verify_tag_ref(tag, "b" * 40)

    def test_release_workflow_is_immutable_and_idempotent(self):
        workflow = (ROOT / ".github/workflows/publish-release.yml").read_text()
        self.assertIn("group: publish-release", workflow)
        self.assertNotIn("gh release delete", workflow)
        self.assertNotIn("gh release view", workflow)
        self.assertIn("check-release-payload-drift", workflow)
        self.assertIn("verify-tag", workflow)
        self.assertIn("Совпадающие файлы ARMv7 уже прикреплены", workflow)
        self.assertIn('release_url=$(gh release create', workflow)

    def test_release_identity_is_derived_from_verified_metadata(self):
        workflow = (ROOT / ".github/workflows/publish-release.yml").read_text()
        self.assertNotIn("      tag:\n", workflow)
        self.assertNotIn("      target_sha:\n", workflow)
        self.assertNotIn("      title:\n", workflow)
        self.assertIn("--abi arm64-v8a", workflow)
        self.assertIn("--abi armeabi-v7a", workflow)
        self.assertIn("arm64_metadata=$(jq -er '.metadata'", workflow)
        self.assertIn("arm_metadata=$(jq -er '.metadata'", workflow)
        self.assertNotIn("jq -er '.inputs.argon_revision", workflow)
        self.assertIn("scripts/release_policy.py select-revision", workflow)
        self.assertIn('--version "$version" --target-sha "$source_sha"', workflow)
        self.assertIn('echo "tag=v${version}-${release_revision}"', workflow)
        self.assertNotIn("-argon.", workflow)
        self.assertIn('echo "target_sha=$source_sha"', workflow)
        self.assertIn('[[ "$source_sha" == "$arm_source_sha" ]] || {', workflow)

    def test_manual_build_publish_is_bound_to_current_main_run(self):
        workflow = (ROOT / ".github/workflows/publish-release.yml").read_text()
        self.assertNotIn("MANUAL_RUN_ID", workflow)
        self.assertIn('[[ "$SOURCE_RUN_ID" == "$GITHUB_RUN_ID" ]]', workflow)
        self.assertIn('[[ "$source_sha" == "$AUTO_SOURCE_SHA" ]]', workflow)
        self.assertIn("""run_path=$(jq -r '.path // empty' <<<"$run_json")""", workflow)
        self.assertIn('[[ "$run_event" == workflow_dispatch ]]', workflow)
        self.assertIn('[[ "$run_path" == .github/workflows/build-all.yml ]]', workflow)
        self.assertNotIn('run_name=', workflow)
        self.assertIn('"$run_head_branch" == main', workflow)
        self.assertIn('"$run_head_sha" == "$source_sha"', workflow)
        self.assertNotIn('[[ "$run_conclusion" == success ]]', workflow)
        self.assertIn("Пропуск устаревшего ручного запуска сборки Argon", workflow)

    def test_release_rechecks_main_drift_before_creation(self):
        workflow = (ROOT / ".github/workflows/publish-release.yml").read_text()
        self.assertGreaterEqual(workflow.count("git/ref/heads/main"), 2)
        self.assertGreaterEqual(workflow.count("scripts/release_policy.py check-drift"), 2)
        self.assertIn("Публикация разрешена: в main изменена только документация", workflow)
        self.assertIn("Пропуск устаревшего релиза", workflow)

    def test_main_build_is_manual_only_and_prepared_image_does_not_start_apk(self):
        image_workflow = (ROOT / ".github/workflows/build-chromium-image.yml").read_text()
        image_trigger = image_workflow.split("\npermissions:", 1)[0]
        self.assertNotIn("workflow_run:", image_trigger)
        self.assertNotIn("workflow_dispatch:", image_trigger)
        self.assertIn("workflow_call:", image_trigger)

        build_workflow = (ROOT / ".github/workflows/build-all.yml").read_text()
        trigger = build_workflow.split("\npermissions:", 1)[0]
        self.assertIn("workflow_dispatch:", trigger)
        self.assertNotIn("pull_request:", trigger)
        self.assertNotIn("push:", trigger)
        self.assertNotIn("workflow_run:", trigger)
        self.assertNotIn("workflows: [Build prepared Chromium image]", trigger)

    def test_publish_is_reusable_and_only_runs_for_manual_release_build(self):
        publisher = (ROOT / ".github/workflows/publish-release.yml").read_text()
        trigger = publisher.split("\npermissions:", 1)[0]
        self.assertIn("workflow_call:", trigger)
        self.assertNotIn("workflow_dispatch:", trigger)
        self.assertNotIn("workflow_run:", trigger)

        build = (ROOT / ".github/workflows/build-all.yml").read_text()
        self.assertIn("needs.build.result == 'success'", build)
        self.assertIn("workflow_dispatch:", build)
        self.assertNotIn("inputs.signing", build)
        self.assertIn("SIGNING_MODE: release", build)
        self.assertIn("      signing: release", build)
        self.assertIn("github.ref == 'refs/heads/main'", build)
        self.assertIn("uses: ./.github/workflows/publish-release.yml", build)
        self.assertIn("run_id: ${{ github.run_id }}", build)
        self.assertIn("source_sha: ${{ github.sha }}", build)
        self.assertIn("contents: write", build)

        self.assertIn('[[ "$SOURCE_RUN_ID" == "$GITHUB_RUN_ID" ]]', publisher)
        self.assertIn('[[ "$EVENT_NAME" == workflow_dispatch ]]', publisher)
        self.assertIn('[[ "$run_event" == workflow_dispatch ]]', publisher)
        self.assertNotIn("push|workflow_run) ;;", publisher)

    def test_build_and_validation_workflows_are_manual_only(self):
        for name in ("build-all.yml", "build-test-branch.yml", "validate.yml"):
            with self.subTest(workflow=name):
                workflow = (ROOT / ".github/workflows" / name).read_text()
                trigger = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
                self.assertEqual(re.findall(r"(?m)^  ([\w-]+):", trigger), ["pull_request", "workflow_dispatch"] if name == "validate.yml" else ["workflow_dispatch"])

    def test_release_contains_both_arm_apks_and_checksums(self):
        workflow = (ROOT / ".github/workflows/publish-release.yml").read_text()
        self.assertIn("pattern: Argon-*", workflow)
        self.assertIn('if (( ${#assets[@]} != 8 )); then', workflow)
        self.assertIn("release-arm64-v8a.apk", workflow)
        self.assertIn("release-armeabi-v7a.apk", workflow)
        self.assertNotIn("## English", workflow)
        self.assertNotIn("### Download", workflow)
        self.assertNotIn("Choose the APK for your device:", workflow)
        self.assertIn("## Скачать", workflow)
        self.assertIn("## Информация о сборке", workflow)
        self.assertIn("Выберите APK для своего устройства:", workflow)
        self.assertIn("Архитектуры:", workflow)

    def test_dialog_validation_runs_after_vanadium_patch_application(self):
        checker = (ROOT / "tests/check_upstream_patches.py").read_text()
        self.assertIn("upstream_paths = (*BASE_PATHS, DIALOG_PATH)", checker)
        self.assertIn(
            "paths = (*BASE_PATHS, *EXTENSION_PATHS, DIALOG_PATH)", checker
        )
        validation = (
            "verify_extension_install_dialog((src / DIALOG_PATH).read_text())"
        )
        self.assertIn(validation, checker)
        self.assertLess(
            checker.index('subprocess.run(["git", "apply"'),
            checker.index(validation),
        )
        self.assertLess(checker.index(validation), checker.index("patch.apply(src"))


if __name__ == "__main__":
    unittest.main()
