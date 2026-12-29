"""Execute release/dashboard shell steps with a local GitHub API fixture."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
VERSION = "154.0.8037.57"

GH_FIXTURE = '''#!/usr/bin/env python3
import base64, hashlib, json, os
from pathlib import Path
import sys

root = Path(os.environ["WORKFLOW_FIXTURE"])
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps(args) + "\\n")
release_path = root / "release.json"
release = json.loads(release_path.read_text())
if args[:2] == ["release", "upload"]:
    for filename in args[3:]:
        path = Path(filename)
        release["assets"].append({"name": path.name, "digest": "sha256:" +
                                  hashlib.sha256(path.read_bytes()).hexdigest()})
    release_path.write_text(json.dumps(release))
elif args[:2] == ["release", "edit"]:
    pass
elif args[0] == "api":
    if "--method" in args:
        sys.stdin.read()
        if any(arg.endswith("/deploy-dashboard.yml/dispatches") for arg in args):
            assert "X-GitHub-Api-Version: 2026-03-10" in args
            print(os.environ.get("DEPLOY_RESPONSE", '{"workflow_run_id": 321}'))
        else:
            print("{}")
        sys.exit(0)
    url = next(arg for arg in args[1:] if arg.startswith("repos/"))
    corpus = root / "dashboard-api.json"
    if corpus.exists() and url in (values := json.loads(corpus.read_text())):
        value = values[url]
        print(json.dumps([value] if "--paginate" in args else value))
        sys.exit(0)
    if os.environ.get("FAIL_INVENTORY") and os.environ["FAIL_INVENTORY"] in url:
        raise SystemExit("Fixture GitHub inventory request failed")
    if "/git/ref/heads/main" in url:
        if "--jq" in args:
            print(os.environ["RELEASE_TARGET"])
        else:
            print(json.dumps({"object": {"sha": os.environ["RELEASE_TARGET"]}}))
    elif "/git/matching-refs/heads/dashboard" in url:
        print("[]" if os.environ.get("DASHBOARD_NO_BRANCH") else
              '[{"ref":"refs/heads/dashboard"}]')
    elif "/releases/tags/" in url:
        print(json.dumps(release))
    elif "/releases?" in url:
        history = root / "releases.json"
        items = json.loads(history.read_text()) if history.exists() else [release]
        pages = [items[i:i+100] for i in range(0, len(items), 100)] or [[]]
        print(json.dumps(pages if "--slurp" in args else items))
    elif "/tags?" in url:
        history = root / "tags.json"
        items = json.loads(history.read_text()) if history.exists() else []
        pages = [items[i:i+100] for i in range(0, len(items), 100)] or [[]]
        print(json.dumps(pages if "--slurp" in args else items))
    elif "/actions/runs/42/attempts/1/jobs" in url:
        print('[{"jobs":[]}]')
    elif "/commits?sha=dashboard&path=dashboard-data.json" in url:
        print('[{"commit":{"committer":{"date":"2026-10-05T13:02:00Z"}}}]')
    elif "/actions/workflows/deploy-dashboard.yml/runs?branch=main" in url:
        print('{"total_count":0,"workflow_runs":[]}')
    elif "/actions/runs/42/artifacts?name=github-pages" in url:
        print('{"total_count":1,"artifacts":[{"id":321,"name":"github-pages","expired":false,"size_in_bytes":100}]}')
    elif "/actions/runs/42/artifacts" in url:
        print('[{"artifacts":[]}]')
    elif "/actions/runs/42" in url:
        print(json.dumps({"id":42, "name":os.environ.get("FIXTURE_RUN_NAME", "Full Argon build (release)"),
                          "path":os.environ.get("FIXTURE_RUN_PATH", ".github/workflows/build-all.yml"),
                          "event":os.environ.get("FIXTURE_RUN_EVENT", "workflow_dispatch"),
                          "status":"completed", "conclusion":"success",
                          "head_sha":os.environ.get("FIXTURE_RUN_SHA", "a"*40),
                          "head_branch":os.environ.get("FIXTURE_RUN_BRANCH", "main"),
                          "repository":{"full_name":os.environ.get("FIXTURE_RUN_REPOSITORY", os.environ["GH_REPO"])}}))
    elif "/contents/dashboard-data.json" in url:
        saved = root / "published.json"
        payload = saved.read_bytes() if saved.exists() else b'{"generated_at":"published","builds":[]}'
        print(json.dumps({"sha":"existing-snapshot-sha", "content":base64.b64encode(payload).decode()}))
    else:
        raise SystemExit("Unexpected fixture URL: " + url)
else:
    raise SystemExit("Unexpected fixture command: " + repr(args))
'''


def workflow_step(filename, step_id):
    workflow = (ROOT / ".github/workflows" / filename).read_text()
    blocks = re.split(r"(?m)^      - ", workflow)[1:]
    block, = [block for block in blocks if f"\n        id: {step_id}\n" in block]
    block = re.split(r"(?m)^  [\w-]+:\n", block, maxsplit=1)[0]
    script = textwrap.dedent(block.split("        run: |\n", 1)[1])
    # Materialize read-only process substitutions for environments without
    # /dev/fd. The shell validation and all GitHub operations stay unchanged.
    script = script.replace(
        "mapfile -d '' assets < <(find public-assets -type f -print0 | sort -z)",
        "find public-assets -type f -print0 | sort -z > fixture-assets\n"
        "mapfile -d '' assets < fixture-assets")
    script = script.replace("builds='[]'", "builds='[]'\n"
                            "jq -c '.[]' <<<\"$releases\" > fixture-releases")
    script = script.replace("done < <(jq -c '.[]' <<<\"$releases\")",
                            "done < fixture-releases")
    return block, script


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "bash and jq required")
class WorkflowExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = root = Path(self.temp.name)
        (root / "bin").mkdir()
        gh = root / "bin/gh"
        gh.write_text(GH_FIXTURE)
        gh.chmod(0o755)
        (root / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
        (root / ".github").symlink_to(ROOT / ".github", target_is_directory=True)
        (root / "_visual_source").symlink_to(ROOT, target_is_directory=True)
        assets = root / "public-assets"
        assets.mkdir()
        names = [f"Argon-{VERSION}-release-{abi}.apk{suffix}"
                 for abi in ("arm64-v8a", "armeabi-v7a") for suffix in ("", ".sha256")]
        names += ["Chromium-LICENSE.txt", "Ruthenium-LICENSE.txt", "Titanium-LICENSE.txt", "Bare-LICENSE.txt"]
        published = []
        for name in names:
            data = (f"{hashlib.sha256((assets / name[:-7]).read_bytes()).hexdigest()}  "
                    f"{name[:-7]}\n").encode() if name.endswith(".sha256") else name.encode()
            (assets / name).write_bytes(data)
            published.append({"name": name, "digest": "sha256:" +
                              hashlib.sha256(data).hexdigest()})
        self.release = {"draft": False, "target_commitish": "a" * 40,
                        "html_url": "https://example.invalid/release",
                        "body": "Build Argon run #42", "tag_name": f"v{VERSION}-2",
                        "published_at": "2026-10-06T00:00:00Z", "assets": published}
        self.env = {**os.environ, "PATH": str(root / "bin") + os.pathsep + os.environ["PATH"],
                    "WORKFLOW_FIXTURE": str(root), "TMPDIR": str(root),
                    "GH_REPO": "fixture/argon", "GITHUB_REPOSITORY": "fixture/argon",
                    "RELEASE_TAG": f"v{VERSION}-2", "RELEASE_TARGET": "a" * 40,
                    "RELEASE_VERSION": VERSION, "RELEASE_REVISION": "2", "SOURCE_RUN": "42",
                    "RELEASE_TITLE": "Fixture", "GITHUB_STEP_SUMMARY": str(root / "summary"),
                    "GITHUB_OUTPUT": str(root / "output"), "EVENT_NAME": "workflow_run"}

    def execute(self, filename, name):
        if filename == "update-dashboard.yml" and name == "snapshot":
            from datetime import datetime, timezone
            from test_dashboard_snapshot import monthly_fixture
            (self.root / "dashboard-api.json").write_text(json.dumps(monthly_fixture(datetime.now(timezone.utc))))
        (self.root / "release.json").write_text(json.dumps(self.release))
        _, script = workflow_step(filename, name)
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script],
                              cwd=self.root, env=self.env, capture_output=True, text=True)

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def publish(self):
        return self.execute("publish-release.yml", "publish")

    def prepare_provenance(self):
        assets = self.root / "public-assets"
        for abi, cpu in (("arm64-v8a", "arm64"), ("armeabi-v7a", "arm")):
            target = self.root / "release-assets" / abi
            target.mkdir(parents=True)
            apk_name = f"Argon-{VERSION}-release-{abi}.apk"
            for name in (apk_name, apk_name + ".sha256", "Chromium-LICENSE.txt",
                         "Ruthenium-LICENSE.txt", "Titanium-LICENSE.txt", "Bare-LICENSE.txt"):
                shutil.copy(assets / name, target / name)
            # Old images carry a fixed revision; future metadata can omit it.
            # Neither form is allowed to override the automatic release number.
            inputs = {"chromium_version": VERSION}
            if cpu == "arm64":
                inputs["argon_revision"] = 99
            (target / "build-info.json").write_text(json.dumps({
                "source_commit": "a" * 40, "inputs": inputs, "abi": abi,
                "target_cpu": cpu, "signing_mode": "release",
                "apk_sha256": hashlib.sha256((target / apk_name).read_bytes()).hexdigest(),
            }))
        shutil.rmtree(assets)
        self.env.update(EVENT_NAME="workflow_dispatch", SOURCE_RUN_ID="42",
                        GITHUB_RUN_ID="42", AUTO_SOURCE_SHA="a" * 40)

    def select_revision(self):
        return self.execute("publish-release.yml", "release")

    def test_first_publication_ignores_legacy_revision_in_artifacts(self):
        self.prepare_provenance()
        (self.root / "releases.json").write_text("[]")
        (self.root / "tags.json").write_text("[]")
        result = self.select_revision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"tag=v{VERSION}-1\n", (self.root / "output").read_text())
        self.assertFalse(any(call[0] == "release" for call in self.calls()))

    def test_full_pipeline_can_publish_only_from_its_trusted_workflow_path(self):
        self.prepare_provenance()
        for title, path, trusted in (
            ("Полная сборка Argon (Релизная)", ".github/workflows/build-all.yml", True),
            ("Full Argon build (release)", ".github/workflows/build-all.yml", True),
            ("Renamed build run", ".github/workflows/build-all.yml", True),
            ("Argon Test", ".github/workflows/build-test-branch.yml", False),
            ("Build Argon", ".github/workflows/untrusted.yml", False),
            ("Build Argon (full pipeline)", ".github/workflows/untrusted.yml", False),
            ("Полная сборка Argon (Релизная)", ".github/workflows/untrusted.yml", False),
            ("Full Argon build (release)", ".github/workflows/build.yml", False),
            ("Full Argon build (release)", "", False),
        ):
            with self.subTest(title=title, path=path):
                self.env.update(FIXTURE_RUN_NAME=title, FIXTURE_RUN_PATH=path)
                shutil.rmtree(self.root / "public-assets", ignore_errors=True)
                result = self.select_revision()
                if trusted:
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("доверенный процесс сборки Argon", result.stdout)
        self.assertFalse(any(call[0] == "release" for call in self.calls()))

    def test_trusted_path_still_requires_the_matching_repository_main_sha_and_manual_event(self):
        self.prepare_provenance()
        original_env = dict(self.env)
        for name, value in (("FIXTURE_RUN_REPOSITORY", "foreign/argon"),
                            ("FIXTURE_RUN_BRANCH", "topic"),
                            ("FIXTURE_RUN_SHA", "b" * 40),
                            ("FIXTURE_RUN_EVENT", "pull_request")):
            with self.subTest(field=name):
                self.env = {**original_env, name: value}
                shutil.rmtree(self.root / "public-assets", ignore_errors=True)
                result = self.select_revision()
                self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(call[0] == "release" for call in self.calls()))

    def test_revision_selection_includes_later_inventory_pages(self):
        self.prepare_provenance()
        (self.root / "releases.json").write_text("[]")
        tags = [{"name": f"v100.0.0.0-{i}", "commit": {"sha": "b" * 40}}
                for i in range(1, 101)]
        tags += [{"name": f"v{VERSION}-10", "commit": {"sha": "b" * 40}}]
        (self.root / "tags.json").write_text(json.dumps(tags))
        result = self.select_revision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"tag=v{VERSION}-11\n", (self.root / "output").read_text())
        requests = [call for call in self.calls() if "/tags?" in " ".join(call)
                    or "/releases?" in " ".join(call)]
        self.assertEqual(len(requests), 2)
        self.assertTrue(all("--paginate" in call and "--slurp" in call for call in requests))

    def test_publication_retry_reuses_existing_revision(self):
        self.prepare_provenance()
        result = self.select_revision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"tag=v{VERSION}-2\n", (self.root / "output").read_text())

    def test_inventory_failure_does_not_allocate_or_publish(self):
        self.prepare_provenance()
        self.env["FAIL_INVENTORY"] = "/tags?"
        result = self.select_revision()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "output").exists())
        self.assertFalse(any(call[0] == "release" for call in self.calls()))

    def test_history_only_push_preserves_dashboard_without_api_calls(self):
        self.env.update(EVENT_NAME="push", HEAD_COMMIT_MESSAGE="Merge Titanium [history-only]")
        snapshot = self.root / "dashboard-data.json"
        snapshot.write_bytes(b"existing published snapshot")
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(snapshot.read_bytes(), b"existing published snapshot")
        self.assertEqual((self.root / "output").read_text(), "updated=false\n")
        self.assertFalse((self.root / "calls.jsonl").exists())

    def test_normal_push_still_refreshes_dashboard(self):
        self.env.update(EVENT_NAME="push", HEAD_COMMIT_MESSAGE="Update dashboard workflow")
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "output").read_text(), "updated=false\nupdated=true\n")
        self.assertEqual(json.loads((self.root / "dashboard-data.json").read_text())["latest"]["id"], 42)
        self.assertTrue(self.calls())

    def test_bad_base_asset_digest_blocks_all_release_mutations(self):
        for name in (self.release["assets"][0]["name"], "Chromium-LICENSE.txt"):
            with self.subTest(asset=name):
                original = next(item for item in self.release["assets"] if item["name"] == name)
                digest = original["digest"]
                original["digest"] = "sha256:" + "0" * 64
                result = self.publish()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("digest mismatch", result.stderr)
                self.assertFalse(any(call[0] == "release" for call in self.calls()))
                original["digest"] = digest

    def test_verified_legacy_release_uploads_pair_then_becomes_idempotent(self):
        self.release["assets"] = [item for item in self.release["assets"]
                                  if "armeabi-v7a" not in item["name"]]
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sum(call[:2] == ["release", "upload"] for call in self.calls()), 1)
        self.release = json.loads((self.root / "release.json").read_text())
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sum(call[:2] == ["release", "upload"] for call in self.calls()), 1)

    def test_partial_duplicate_and_extra_assets_block_release_mutations(self):
        original = self.release["assets"]
        for bad in (original[:3] + original[4:], original + [original[0]],
                    original + [{"name": "unexpected.txt", "digest": "sha256:" + "0" * 64}]):
            with self.subTest(assets=bad):
                self.release["assets"] = bad
                result = self.publish()
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(call[0] == "release" for call in self.calls()))

    def test_build_event_refreshes_month_view_without_waiting_for_a_new_release(self):
        self.env["TRIGGER_RUN_ID"] = "999"
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads((self.root / "dashboard-data.json").read_text())
        self.assertEqual(data["window"]["days"], 30)
        self.assertEqual(data["latest"]["id"], 42)
        self.assertEqual((self.root / "output").read_text().splitlines()[-1], "updated=true")
        self.assertFalse(any("--method" in call for call in self.calls()))

    def test_unchanged_month_snapshot_does_not_request_another_publication(self):
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.root / "published.json").write_bytes((self.root / "dashboard-data.json").read_bytes())
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "output").read_text().splitlines()[-1], "updated=false")
        self.assertFalse(any("--method" in call for call in self.calls()))

    def test_schedule_recovers_missing_deploy_without_writing_the_same_snapshot(self):
        self.env["EVENT_NAME"] = "schedule"
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.root / "published.json").write_bytes((self.root / "dashboard-data.json").read_bytes())
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "output").read_text().splitlines()[-1], "updated=false")
        writes = [call for call in self.calls() if "--method" in call]
        self.assertEqual([call[call.index("--method") + 1] for call in writes], ["POST"])
        self.assertIn("https://github.com/fixture/argon/actions/runs/321", result.stdout)

    def test_uploaded_pages_artifact_must_match_action_output(self):
        self.env["GITHUB_RUN_ID"] = "42"
        for identifier in ("321", "322", ""):
            with self.subTest(identifier=identifier):
                self.env["PAGES_ARTIFACT_ID"] = identifier
                result = self.execute("deploy-dashboard.yml", "verify_pages")
                self.assertEqual(result.returncode == 0, identifier == "321", result.stderr)
        self.assertEqual(len(self.calls()), 2)
        self.assertFalse(any("--method" in call for call in self.calls()))

    def test_updated_dashboard_publishes_and_dispatches_pages(self):
        self.env["TRIGGER_RUN_ID"] = "42"
        result = self.execute("update-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "output").read_text().splitlines()[-1], "updated=true")
        result = self.execute("update-dashboard.yml", "publish")
        self.assertEqual(result.returncode, 0, result.stderr)
        writes = [call for call in self.calls() if "--method" in call]
        self.assertEqual([call[call.index("--method") + 1] for call in writes], ["PUT", "POST"])
        self.assertIn("https://github.com/fixture/argon/actions/runs/321", result.stdout)

    def test_pages_reads_data_branch_snapshot_without_writes(self):
        # A data-only branch has no executable project scripts. Simulate an
        # obsolete or absent updater there; only the trusted main checkout runs.
        (self.root / ".github").unlink()
        old = self.root / ".github/ci"
        old.mkdir(parents=True)
        (old / "update-dashboard.py").write_text("raise SystemExit('untrusted dashboard script')\n")
        result = self.execute("deploy-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads((self.root / "dashboard-data.json").read_text())
        self.assertEqual(snapshot["generated_at"], "published")
        self.assertTrue(any("?ref=dashboard" in part for call in self.calls() for part in call))
        self.assertFalse(any("--method" in call for call in self.calls()))

    def test_pages_uses_checkout_snapshot_before_first_data_branch_update(self):
        self.env["DASHBOARD_NO_BRANCH"] = "1"
        (self.root / ".github").unlink()
        original = '{"generated_at":"checkout"}\n'
        (self.root / "dashboard-data.json").write_text(original)
        result = self.execute("deploy-dashboard.yml", "snapshot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "dashboard-data.json").read_text(), original)
        self.assertFalse(any("--method" in call for call in self.calls()))

    def test_cleanup_collects_every_page_before_first_delete(self):
        _, script = workflow_step("cleanup-pr-cache.yml", "cleanup_caches")
        fixture = """
        gh() {
          if [[ "$2" == "--paginate" ]]; then
            [[ "$3" == "repos/fixture/argon/actions/caches?ref=refs/pull/42/merge&per_page=100" ]] || return 2
            seq 1 100
            if [[ "$PARTIAL" == yes ]]; then return 1; fi
            seq 101 205
            touch listed
          else
            [[ -f listed && "$3" == DELETE ]] || return 3
            echo "${4##*/}" >> deleted
          fi
        }
        """
        for partial in ("yes", "no"):
            result = subprocess.run(["bash", "-c", fixture + script], cwd=self.root, capture_output=True,
                                    env=dict(self.env, PR_NUMBER="42", RUNNER_TEMP=str(self.root), PARTIAL=partial))
            deleted = self.root / "deleted"
            self.assertFalse(list(self.root.glob("pr-caches.*")))
            if partial == "yes":
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(deleted.exists())
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deleted.read_text().splitlines(), list(map(str, range(1, 206))))

    def test_dashboard_push_requests_main_deploy_without_writing_main(self):
        result = self.execute("deploy-dashboard.yml", "dispatch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https://github.com/fixture/argon/actions/runs/321", result.stdout)
        self.assertEqual(self.calls(), [["api", "--method", "POST", "-H", "X-GitHub-Api-Version: 2026-03-10",
                                        "repos/fixture/argon/actions/workflows/deploy-dashboard.yml/dispatches",
                                        "-f", "ref=main"]])

    def test_dashboard_push_rejects_unconfirmed_deploy_without_retry(self):
        for response in ("", "{}", '{"workflow_run_id":0}', '{"workflow_run_id":true}'):
            with self.subTest(response=response):
                self.env["DEPLOY_RESPONSE"] = response
                result = self.execute("deploy-dashboard.yml", "dispatch")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(self.calls()), 1)
                (self.root / "calls.jsonl").unlink()


if __name__ == "__main__":
    unittest.main()
