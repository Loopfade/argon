"""Check release provenance in ordinary and shallow Vanadium checkouts."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import preflight


class PreflightVanadiumTests(unittest.TestCase):
    LEGACY_VERSION = "158.0.8127.92"
    VERSION = "158.0.8127.107"
    TAG = VERSION + ".0"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.upstream = self.root / "upstream"
        self.upstream.mkdir()
        self.git(self.upstream, "init", "-q")
        self.git(self.upstream, "config", "user.name", "Vanadium fixture")
        self.git(self.upstream, "config", "user.email", "vanadium@example.test")
        self.git(self.upstream, "config", "commit.gpgsign", "false")
        self.git(self.upstream, "config", "tag.gpgsign", "false")
        self.legacy = self.commit_args(f'android_default_version_name = "{self.LEGACY_VERSION}"\n')
        self.revision = self.commit_args('target_cpu = "arm64"\n')
        self.git(self.upstream, "tag", "-a", self.TAG, "-m", self.TAG)
        self.release = {"tag": self.TAG, "commit": self.revision}

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    def commit_args(self, args):
        (self.upstream / "args.gn").write_text(args)
        self.git(self.upstream, "add", "args.gn")
        self.git(self.upstream, "commit", "-qm", "Pin Vanadium build inputs")
        return self.git(self.upstream, "rev-parse", "HEAD")

    def checkout_by_sha(self, revision):
        checkout = self.root / "vanadium"
        checkout.mkdir()
        self.git(checkout, "init", "-q")
        self.git(checkout, "fetch", "-q", "--depth=1", self.upstream.as_uri(), revision)
        self.git(checkout, "checkout", "-q", "--detach", revision)
        self.assertEqual(self.git(checkout, "rev-parse", "--is-shallow-repository"), "true")
        self.assertEqual(self.git(checkout, "tag", "--list"), "")
        return checkout

    def validate(self, revision, version, **metadata):
        with patch.object(preflight, "ROOT", self.root):
            preflight.validate_vanadium({"vanadium_commit": revision,
                                         "chromium_version": version, **metadata})

    def test_legacy_revision_uses_committed_gn_assignment(self):
        checkout = self.checkout_by_sha(self.legacy)
        (checkout / "args.gn").write_text(f'android_default_version_name = "{self.VERSION}"\n')
        self.validate(self.legacy, self.LEGACY_VERSION)
        with self.assertRaisesRegex(ValueError, "Vanadium/Chromium versions differ"):
            self.validate(self.legacy, self.VERSION)

    def test_shallow_fetch_validates_release_metadata_without_tag(self):
        self.checkout_by_sha(self.revision)
        self.validate(self.revision, self.VERSION, vanadium_release=self.release)
        with self.assertRaisesRegex(ValueError, "Vanadium/Chromium versions differ"):
            self.validate(self.revision, self.LEGACY_VERSION, vanadium_release=self.release)
        with self.assertRaisesRegex(ValueError, "must identify the pinned commit"):
            self.validate(self.revision, self.VERSION,
                          vanadium_release={**self.release, "commit": self.legacy})
        with self.assertRaisesRegex(ValueError, "Invalid Vanadium release tag"):
            self.validate(self.revision, self.VERSION,
                          vanadium_release={**self.release, "tag": self.VERSION})

    def test_modern_pin_requires_release_proof(self):
        self.checkout_by_sha(self.revision)
        with self.assertRaisesRegex(ValueError, "Add the upstream vanadium_release tag and commit"):
            self.validate(self.revision, self.VERSION)

    def test_local_annotated_tag_is_peeled_and_checked(self):
        checkout = self.checkout_by_sha(self.revision)
        self.git(checkout, "fetch", "-q", "--depth=1", self.upstream.as_uri(), "tag", self.TAG)
        self.validate(self.revision, self.VERSION, vanadium_release=self.release)
        self.validate(self.revision, self.VERSION)

        self.git(checkout, "fetch", "-q", "--depth=1", self.upstream.as_uri(), self.legacy)
        self.git(checkout, "tag", "-f", self.TAG, "FETCH_HEAD")
        with self.assertRaisesRegex(ValueError, "points to a different commit"):
            self.validate(self.revision, self.VERSION, vanadium_release=self.release)


if __name__ == "__main__":
    unittest.main()
