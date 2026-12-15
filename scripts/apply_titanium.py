"""Install Titanium M159 assets and download support, preserving Argon Test upgrades."""
import argparse
from pathlib import Path

BUILD = Path("chrome/android/BUILD.gn")
TRIALS = Path("chrome/browser/chrome_browser_field_trials.cc")
ASSETS = '      "//chrome/android/webapk/libs/runtime_library:runtime_library_assets",'
EXTENSION = '      "//titanium/dist:extension_assets",'
AUTOFILL = '#include "components/autofill/core/common/autofill_features.h"'
DOWNLOAD = '#include "components/download/public/common/download_features.h"'
APK = '  chrome_public_apk_or_module_tmpl("chrome_public_apk") {'
# M159 removed android_override_version_code. Set the template input only
# on the standalone APK. Normal builds retain Chromium's ABI-specific value.
TEST_APK = '''  declare_args() {
    argon_test_version_code = ""
  }

''' + APK + '''
    if (argon_test_version_code != "") {
      version_code = argon_test_version_code
    }'''


def replace_once(text, anchor, patched, marker):
    if text.count(anchor) != 1:
        raise ValueError(f"Expected one Chromium anchor: {anchor}")
    if marker in text:
        if text.count(marker) != patched.count(marker) or text.count(patched) != 1:
            raise ValueError(f"Conflicting Chromium patch: {marker}")
        return text
    return text.replace(anchor, patched)


def apply(root):
    build, trials = root / BUILD, root / TRIALS
    gn = replace_once(build.read_text(), ASSETS, ASSETS + "\n" + EXTENSION, EXTENSION.strip())
    gn = replace_once(gn, APK, TEST_APK, "argon_test_version_code")
    cc = replace_once(trials.read_text(), AUTOFILL, AUTOFILL + "\n" + DOWNLOAD, DOWNLOAD)
    build.write_text(gn)
    trials.write_text(cc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium-src", type=Path, required=True)
    apply(parser.parse_args().chromium_src)
