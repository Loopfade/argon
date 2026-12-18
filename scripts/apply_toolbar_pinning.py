#!/usr/bin/env python3
"""Pin phone browser controls via Chromium's existing visibility tokens."""
import argparse
from pathlib import Path

from apply_homepage import replace_once

ROOT = Path(__file__).resolve().parents[1]
KEYS = Path("chrome/browser/preferences/android/java/src/org/chromium/chrome/browser/preferences/ChromePreferenceKeys.java")
MANAGER = Path("chrome/android/java/src/org/chromium/chrome/browser/toolbar/ToolbarManager.java")
APPEARANCE = Path("chrome/android/java/src/org/chromium/chrome/browser/appearance/settings/AppearanceSettingsFragment.java")
XML = Path("chrome/android/java/res/xml/appearance_preferences.xml")
RESOURCE_LIST = Path("chrome/android/chrome_java_resources.gni")
RESOURCE_PATHS = tuple(Path("chrome/android/java/res") / locale / "argon_toolbar_pinning.xml"
                       for locale in ("values", "values-ru"))
INPUT_PATHS = (KEYS, MANAGER, APPEARANCE, XML, RESOURCE_LIST)
KEY_DECL = '    public static final String TOOLBAR_TOP_ANCHORED = "Chrome.Toolbar.TopAnchored";'
KEY_REG = "                TOOLBAR_TOP_ANCHORED,"
MANAGER_IMPORT = "import org.chromium.chrome.browser.preferences.ChromeSharedPreferences;"
MANAGER_FIELD = "    private final BrowserStateBrowserControlsVisibilityDelegate mControlsVisibilityDelegate;"
MANAGER_INIT = '        TraceEvent.end("ToolbarManager.initializeWithNative");'
MANAGER_DESTROY = "        mIsDestroyed = true;"
MANAGER_METHOD = "    private void onDownloadButtonClicked() {"
MANAGER_FIELDS = """    private int mArgonToolbarPinToken = TokenHolder.INVALID_TOKEN;
    private SharedPreferences.@Nullable OnSharedPreferenceChangeListener mArgonToolbarPinListener;"""
MANAGER_HELPER = """    @SuppressWarnings("UseSharedPreferencesManagerFromChromeCheck")
    private void initArgonToolbarPin() {
        // Scope to regular phone browser controls, not Custom Tabs or tablets.
        if (mArgonToolbarPinListener != null
                || !(mToolbarLayout instanceof ToolbarPhone)
                || !ToolbarPositionController.isToolbarPositionCustomizationEnabled(
                        mActivity, mIsCustomTab)) {
            return;
        }
        mArgonToolbarPinListener = (preferences, key) -> {
            if (ChromePreferenceKeys.ARGON_TOOLBAR_ALWAYS_VISIBLE.equals(key)) {
                updateArgonToolbarPin();
            }
        };
        ContextUtils.getAppSharedPreferences()
                .registerOnSharedPreferenceChangeListener(mArgonToolbarPinListener);
        updateArgonToolbarPin();
    }

    private void updateArgonToolbarPin() {
        if (mIsDestroyed) return;
        boolean pinned = ChromeSharedPreferences.getInstance().readBoolean(
                ChromePreferenceKeys.ARGON_TOOLBAR_ALWAYS_VISIBLE, false);
        if (pinned && mArgonToolbarPinToken == TokenHolder.INVALID_TOKEN) {
            // Persistent fullscreen still has priority in the existing delegate.
            mArgonToolbarPinToken = mControlsVisibilityDelegate.showControlsPersistent();
        } else if (!pinned) {
            releaseArgonToolbarPin();
        }
    }

    private void releaseArgonToolbarPin() {
        if (mArgonToolbarPinToken == TokenHolder.INVALID_TOKEN) return;
        int token = mArgonToolbarPinToken;
        mArgonToolbarPinToken = TokenHolder.INVALID_TOKEN;
        mControlsVisibilityDelegate.releasePersistentShowingToken(token);
    }

    @SuppressWarnings("UseSharedPreferencesManagerFromChromeCheck")
    private void destroyArgonToolbarPin() {
        if (mArgonToolbarPinListener != null) {
            ContextUtils.getAppSharedPreferences()
                    .unregisterOnSharedPreferenceChangeListener(mArgonToolbarPinListener);
            mArgonToolbarPinListener = null;
        }
        releaseArgonToolbarPin();
    }

"""
APPEARANCE_IMPORT = "import org.chromium.chrome.browser.preferences.ChromePreferenceKeys;"
APPEARANCE_POSITION = "import org.chromium.chrome.browser.toolbar.settings.AddressBarPreference;"
APPEARANCE_FIELD = '    public static final String PREF_ADDRESS_BAR = "address_bar";'
APPEARANCE_INIT = "        initAddressBarPref();"
APPEARANCE_START = "        updateAddressBarPref();"
APPEARANCE_METHOD = "    private void initToolbarShortcutPref() {"
INDEX_ANCHOR = "                    String prefFragment = AppearanceSettingsFragment.class.getName();"
APPEARANCE_HELPER = """    private static boolean shouldShowArgonToolbarPin(Context context) {
        return !DeviceInfo.isDesktop()
                && ToolbarPositionController.isToolbarPositionCustomizationEnabled(context, false);
    }

    private void initArgonToolbarPinPref() {
        if (!shouldShowArgonToolbarPin(getContext())) {
            removePreference(PREF_ARGON_TOOLBAR_PIN);
            return;
        }
        ChromeSwitchPreference preference = findPreference(PREF_ARGON_TOOLBAR_PIN);
        assert preference != null;
        preference.setOnPreferenceChangeListener((pref, value) -> {
            ChromeSharedPreferences.getInstance().writeBoolean(
                    ChromePreferenceKeys.ARGON_TOOLBAR_ALWAYS_VISIBLE, (boolean) value);
            return true;
        });
        updateArgonToolbarPinPref();
    }

    private void updateArgonToolbarPinPref() {
        ChromeSwitchPreference preference = findPreference(PREF_ARGON_TOOLBAR_PIN);
        if (preference == null) return;
        preference.setChecked(ChromeSharedPreferences.getInstance().readBoolean(
                ChromePreferenceKeys.ARGON_TOOLBAR_ALWAYS_VISIBLE, false));
    }

"""
XML_ANCHOR = "</PreferenceScreen>"
XML_ROW = """    <org.chromium.components.browser_ui.settings.ChromeSwitchPreference
        android:key="argon_toolbar_pin"
        android:order="9"
        android:persistent="false"
        android:defaultValue="false"
        android:title="@string/argon_toolbar_always_visible"
        android:summary="@string/argon_toolbar_always_visible_summary" />

"""
RESOURCE_ANCHOR = '  "java/res/values/ids.xml",'


def patch_keys(source):
    source = replace_once(source, KEY_DECL, KEY_DECL
                          + '\n    public static final String ARGON_TOOLBAR_ALWAYS_VISIBLE = "Chrome.Toolbar.ArgonAlwaysVisible";')
    return replace_once(source, KEY_REG, KEY_REG + "\n                ARGON_TOOLBAR_ALWAYS_VISIBLE,")


def patch_manager(source):
    source = replace_once(source, MANAGER_IMPORT,
                          "import org.chromium.chrome.browser.preferences.ChromePreferenceKeys;\n"
                          + MANAGER_IMPORT)
    source = replace_once(source, MANAGER_FIELD, MANAGER_FIELD + "\n" + MANAGER_FIELDS)
    source = replace_once(source, MANAGER_INIT, "        initArgonToolbarPin();\n" + MANAGER_INIT)
    source = replace_once(source, MANAGER_DESTROY, MANAGER_DESTROY + "\n        destroyArgonToolbarPin();")
    return replace_once(source, MANAGER_METHOD, MANAGER_HELPER + MANAGER_METHOD)


def patch_appearance(source):
    # The Argon Android UI patch may already provide this import.
    shared_imports = source.splitlines().count(MANAGER_IMPORT)
    if shared_imports > 1:
        raise ValueError("Duplicate ChromeSharedPreferences import in AppearanceSettingsFragment")
    if not shared_imports:
        source = replace_once(source, APPEARANCE_IMPORT, APPEARANCE_IMPORT + "\n" + MANAGER_IMPORT)
    source = replace_once(source, APPEARANCE_POSITION,
                          "import org.chromium.chrome.browser.toolbar.ToolbarPositionController;\n"
                          + APPEARANCE_POSITION)
    source = replace_once(source, APPEARANCE_FIELD, APPEARANCE_FIELD
                          + '\n    public static final String PREF_ARGON_TOOLBAR_PIN = "argon_toolbar_pin";')
    source = replace_once(source, APPEARANCE_INIT, APPEARANCE_INIT + "\n        initArgonToolbarPinPref();")
    source = replace_once(source, "        updateBookmarkBarPref();\n" + APPEARANCE_START,
                          "        updateBookmarkBarPref();\n" + APPEARANCE_START
                          + "\n        updateArgonToolbarPinPref();")
    source = replace_once(source, INDEX_ANCHOR, INDEX_ANCHOR + """
                    if (!shouldShowArgonToolbarPin(context)) {
                        indexData.removeEntryForKey(prefFragment, PREF_ARGON_TOOLBAR_PIN);
                    }""")
    return replace_once(source, APPEARANCE_METHOD, APPEARANCE_HELPER + APPEARANCE_METHOD)


def patch_xml(source):
    return replace_once(source, XML_ANCHOR, XML_ROW + XML_ANCHOR)


def patch_resources(source):
    addition = "".join('\n  "' + str(path.relative_to("chrome/android")) + '",'
                       for path in RESOURCE_PATHS)
    return replace_once(source, RESOURCE_ANCHOR, RESOURCE_ANCHOR + addition)


TRANSFORMS = (patch_keys, patch_manager, patch_appearance, patch_xml, patch_resources)


def apply(src):
    writes = {src / path: transform((src / path).read_text(encoding="utf-8"))
              for path, transform in zip(INPUT_PATHS, TRANSFORMS)}
    for path in RESOURCE_PATHS:
        target = src / path
        content = (ROOT / "chromium_overlay" / path).read_text(encoding="utf-8")
        if target.exists() and target.read_text(encoding="utf-8") != content:
            raise ValueError(f"Conflicting Argon toolbar resource: {path}")
        writes[target] = content
    for target, content in writes.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium-src", type=Path, required=True)
    apply(parser.parse_args().chromium_src)
