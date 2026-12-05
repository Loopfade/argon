"""Exercise both Java fallback paths for Chromium's saved New Tab Page URLs."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from apply_homepage import method_source

PATCH = ROOT / 'patches/titanium-android-extensions.patch'
FIXTURE = ROOT / 'tests/fixtures/homepage/HomeFallbackFlow.java.in'
HELPER = 'public static @Nullable String getRegularNtpFallbackUrl('


def patched_source(patch, filename):
    for diff in patch.split('diff --git ')[1:]:
        header, *lines = diff.splitlines()
        if header.endswith('/' + filename):
            return '\n'.join(line[1:] for line in lines
                             if line.startswith((' ', '+')) and not line.startswith('+++ '))
    raise ValueError(f'Missing patch for {filename}')


def run_fallback_flow(store, tab, resolver):
    after_recording = 'recordingTabCreator.recordFallbackTab(tabToRestore.id, tabToRestore.url);'
    metadata_block = store.split(after_recording, 1)[1].split('\n            }\n', 1)[1]
    metadata = metadata_block.split('\n            tab =', 1)[0]
    contents = tab.split('            if (!restored) {', 1)[1].split('\n        } finally {', 1)[0]
    helper = method_source(resolver, HELPER) if HELPER in resolver else ''
    program = (FIXTURE.read_text().replace('@NTP_FALLBACK_HELPER@', helper)
               .replace('@METADATA_FALLBACK@', metadata)
               .replace('@CONTENTS_FALLBACK@', 'if (!restored) {' + contents))
    with tempfile.TemporaryDirectory() as directory:
        java = Path(directory) / 'HomeFallbackFlow.java'
        java.write_text(program)
        subprocess.run(['java', '--source', '17', str(java)], check=True)


class HomepageFallbackTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('java'), 'JDK is required')
    def test_java_fallbacks_route_regular_ntp_through_the_browser(self):
        patch = PATCH.read_text()
        run_fallback_flow(patched_source(patch, 'TabPersistentStoreImpl.java'),
                          patched_source(patch, 'TabImpl.java'),
                          patched_source(patch, 'UrlConstantResolver.java'))
