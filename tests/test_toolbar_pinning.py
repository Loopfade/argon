"""Exact-anchor and token lifecycle regression for the optional phone toolbar pin."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_toolbar_pinning as patch


def verify_pinned_sources(read):
    delegate = read("chrome/browser/browser_controls/android/java/src/org/chromium/chrome/browser/browser_controls/BrowserStateBrowserControlsVisibilityDelegate.java")
    assert delegate.index("if (mPersistentFullscreenMode.get())") < delegate.index("mTokenHolder.hasTokens()")
    assert "return BrowserControlsState.HIDDEN;" in delegate
    for path, transform in zip(patch.INPUT_PATHS, patch.TRANSFORMS):
        original = read(path)
        result = transform(original)
        assert result != original and transform(result) == result, path
    print("PASS: optional toolbar pin applies to pinned Chromium and preserves fullscreen priority")


class ToolbarPinTests(unittest.TestCase):
    def test_patch_anchors_and_conflicts(self):
        manager = "\n".join((patch.MANAGER_IMPORT, patch.MANAGER_FIELD, patch.MANAGER_INIT,
                             patch.MANAGER_DESTROY, patch.MANAGER_METHOD))
        result = patch.patch_manager(manager)
        self.assertEqual(patch.patch_manager(result), result)
        self.assertIn("destroyArgonToolbarPin();", result)
        with self.assertRaises(ValueError):
            patch.patch_manager(manager.replace(patch.MANAGER_DESTROY, "changed upstream"))
        self.assertIn('android:persistent="false"', patch.patch_xml(patch.XML_ANCHOR))
        self.assertIn('android:order="9"', patch.patch_xml(patch.XML_ANCHOR))
        ui_patch = (patch.ROOT / "patches/argon-android-ui.patch").read_text(encoding="utf-8")
        self.assertIn('android:key="argon_tab_switcher_on_toolbar_swipe"\n+        android:order="8"', ui_patch)
        self.assertIn("ARGON_TOOLBAR_ALWAYS_VISIBLE,", patch.patch_keys(patch.KEY_DECL + "\n" + patch.KEY_REG))

    def test_preference_and_search_share_visibility_and_localized_resources(self):
        source = "\n".join((patch.APPEARANCE_IMPORT, patch.APPEARANCE_POSITION,
                            patch.APPEARANCE_FIELD, patch.APPEARANCE_INIT,
                            "        updateBookmarkBarPref();", patch.APPEARANCE_START,
                            patch.INDEX_ANCHOR, patch.APPEARANCE_METHOD))
        result = patch.patch_appearance(source)
        self.assertEqual(patch.patch_appearance(result), result)
        self.assertEqual(result.splitlines().count(patch.MANAGER_IMPORT), 1)
        preimported = source + "\n" + patch.MANAGER_IMPORT
        patched = patch.patch_appearance(preimported)
        self.assertEqual(patched.splitlines().count(patch.MANAGER_IMPORT), 1)
        self.assertEqual(patch.patch_appearance(patched), patched)
        with self.assertRaisesRegex(ValueError, "Duplicate ChromeSharedPreferences"):
            patch.patch_appearance(preimported + "\n" + patch.MANAGER_IMPORT)
        self.assertIn("if (!shouldShowArgonToolbarPin(getContext()))", result)
        self.assertIn("if (!shouldShowArgonToolbarPin(context))", result)
        self.assertIn("indexData.removeEntryForKey(prefFragment, PREF_ARGON_TOOLBAR_PIN)", result)
        self.assertIn("removePreference(PREF_ARGON_TOOLBAR_PIN)", result)
        xml = patch.patch_xml('<PreferenceScreen xmlns:android="http://schemas.android.com/apk/res/android">'
                              + patch.XML_ANCHOR)
        row, = ElementTree.fromstring(xml)
        attr = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual(row.get(attr + "defaultValue"), "false")
        self.assertIn('PREF_ARGON_TOOLBAR_PIN = "' + row.attrib[attr + "key"] + '"', result)
        resources = patch.patch_resources(patch.RESOURCE_ANCHOR)
        titles = set()
        for path in patch.RESOURCE_PATHS:
            self.assertIn(str(path.relative_to("chrome/android")), resources)
            strings = ElementTree.parse(patch.ROOT / "chromium_overlay" / path)
            values = {item.attrib["name"]: item.text for item in strings.findall("string")}
            for key in ("title", "summary"):
                self.assertTrue(values[row.attrib[attr + key].removeprefix("@string/")].strip())
            titles.add(values[row.attrib[attr + "title"].removeprefix("@string/")])
        self.assertEqual(len(titles), 2)

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "requires JDK")
    def test_exact_token_lifecycle(self):
        harness = r"""
public class ToolbarPinFlow {
    @java.lang.annotation.Target(java.lang.annotation.ElementType.TYPE_USE)
    @interface Nullable {}
    static class TokenHolder { static final int INVALID_TOKEN = -1; }
    static class ChromePreferenceKeys {
        static final String ARGON_TOOLBAR_ALWAYS_VISIBLE = "pin";
    }
    static class SharedPreferences {
        interface OnSharedPreferenceChangeListener {
            void onSharedPreferenceChanged(SharedPreferences preferences, String key);
        }
        OnSharedPreferenceChangeListener listener;
        void registerOnSharedPreferenceChangeListener(OnSharedPreferenceChangeListener l) {
            require(listener == null); listener = l;
        }
        void unregisterOnSharedPreferenceChangeListener(OnSharedPreferenceChangeListener l) {
            require(listener == l); listener = null;
        }
    }
    static class ContextUtils {
        static final SharedPreferences prefs = new SharedPreferences();
        static SharedPreferences getAppSharedPreferences() { return prefs; }
    }
    static class ChromeSharedPreferences {
        static boolean pinned;
        static ChromeSharedPreferences getInstance() { return new ChromeSharedPreferences(); }
        boolean readBoolean(String key, boolean fallback) { require(!fallback); return pinned; }
    }
    static class ToolbarPhone {}
    static class ToolbarPositionController {
        static boolean isToolbarPositionCustomizationEnabled(Object activity, boolean custom) {
            return !custom;
        }
    }
    static class BrowserStateBrowserControlsVisibilityDelegate {
        int next, acquired, released;
        java.util.Set<Integer> tokens = new java.util.HashSet<>();
        int showControlsPersistent() { acquired++; tokens.add(++next); return next; }
        void releasePersistentShowingToken(int token) { require(tokens.remove(token)); released++; }
    }
    Object mToolbarLayout = new ToolbarPhone(), mActivity;
    boolean mIsCustomTab, mIsDestroyed;
    BrowserStateBrowserControlsVisibilityDelegate mControlsVisibilityDelegate =
        new BrowserStateBrowserControlsVisibilityDelegate();
""" + patch.MANAGER_FIELDS + patch.MANAGER_HELPER + r"""
    static void require(boolean value) { if (!value) throw new AssertionError(); }
    static void change(boolean value) {
        ChromeSharedPreferences.pinned = value;
        ContextUtils.prefs.listener.onSharedPreferenceChanged(ContextUtils.prefs, "pin");
    }
    public static void main(String[] args) {
        var flow = new ToolbarPinFlow();
        var delegate = flow.mControlsVisibilityDelegate;
        flow.initArgonToolbarPin();
        flow.initArgonToolbarPin();
        require(delegate.acquired == 0);
        ChromeSharedPreferences.pinned = true;
        ContextUtils.prefs.listener.onSharedPreferenceChanged(ContextUtils.prefs, "unrelated");
        ContextUtils.prefs.listener.onSharedPreferenceChanged(ContextUtils.prefs, null);
        require(delegate.acquired == 0);
        change(true);
        change(true);
        require(delegate.acquired == 1 && delegate.tokens.size() == 1);
        int unrelated = delegate.showControlsPersistent();
        change(false);
        change(false);
        require(delegate.released == 1 && delegate.tokens.contains(unrelated));
        change(true);
        flow.mIsDestroyed = true;
        flow.destroyArgonToolbarPin();
        flow.destroyArgonToolbarPin();
        require(delegate.released == 2 && delegate.tokens.size() == 1);
        require(ContextUtils.prefs.listener == null);
        flow.updateArgonToolbarPin();
        require(delegate.acquired == 3);
        var recreated = new ToolbarPinFlow();
        recreated.initArgonToolbarPin();
        require(recreated.mControlsVisibilityDelegate.acquired == 1);
        recreated.destroyArgonToolbarPin();
        var custom = new ToolbarPinFlow();
        custom.mIsCustomTab = true;
        custom.initArgonToolbarPin();
        require(ContextUtils.prefs.listener == null);
        custom.mIsCustomTab = false;
        custom.mToolbarLayout = new Object();
        custom.initArgonToolbarPin();
        require(ContextUtils.prefs.listener == null);
    }
}
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ToolbarPinFlow.java"
            path.write_text(harness, encoding="utf-8")
            subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
            subprocess.run(["java", "-cp", temp, "ToolbarPinFlow"], check=True,
                           capture_output=True, text=True)
