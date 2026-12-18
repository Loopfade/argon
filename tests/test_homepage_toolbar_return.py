"""Exercise the injected phone logic with a controllable frame queue."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_homepage import homepage, input_tree


class ToolbarReturnTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('java'), 'Java source launcher required')
    def test_return_and_narrow_button(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_tree(root)
            phone = homepage.patch_phone_toolbar((root / homepage.TOOLBAR_PHONE).read_text())
        # Exercise the actual NEW_TAB_NORMAL arm, including the native fallback.
        color = homepage.method_source(phone, homepage.PHONE_COLOR_SIGNATURE)
        arm = color[color.index('case VisualState.NEW_TAB_NORMAL:'):
                    color.index('case VisualState.NEW_TAB_SEARCH_ENGINE_NO_LOGO:')]
        source = (HARNESS.replace('NTP_COLOR_CASE', arm)
                  .replace('SCROLL_START', homepage.PHONE_SCROLL_AFTER)
                  .replace('REFRESH_METHOD', homepage.PHONE_REFRESH)
                  .replace('BUTTON_HELPER', homepage.ADAPTIVE_HELPER)
                  .replace('BUTTON_RULE', homepage.ADAPTIVE_AFTER)
                  .replace('android.view.ViewParent', 'ViewParent')
                  .replace('org.chromium.ui.base.DeviceFormFactor', 'DeviceFormFactor')
                  .replace('@Nullable ', ''))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'Flow.java'
            path.write_text(source)
            result = subprocess.run(['java', str(path)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


HARNESS = """
class Flow {
    record Tab(String address, boolean isNativePage, boolean isIncognito) {
        boolean isDestroyed() { return false; }
        java.net.URI getUrl() { return java.net.URI.create(address); }
    }
    record ButtonData(boolean canShow, int getButtonVariant) {
        ButtonData getButtonSpec() { return this; }
    }
    static class AdaptiveToolbarButtonVariant { static final int NEW_TAB = 1; }
    static class DeviceFormFactor {
        static boolean isNonMultiDisplayContextOnTablet(Flow context) { return context.tablet; }
    }
    Flow mContext = this, mDestroyChecker = this;
    boolean tablet, wide, focused, mUrlFocusChangeInProgress, mLocationBarVisibleInLastCapture;
    float mNtpSearchBoxScrollFraction;
    Tab home = new Tab("chrome://newtab/", false, false), tab = home;
    Tab site = new Tab("https://argon/", false, false);
    java.util.ArrayDeque<Runnable> frames = new java.util.ArrayDeque<>();
    // A Java capture can be newer than the frame on screen. Simulate an
    // expanded compositor layer under a toolbar that has already collapsed.
    Object mPhoneCaptureStateToken = new Object();
    boolean staleLayer, blocked, mInLayoutTransition;
    float mUrlExpansionFraction;
    int primaryColor = 0xfffaf8ff;
    final int mToolbarBackgroundColorForNtp = 0xffe8e7ef;
    static class VisualState { static final int NEW_TAB_NORMAL = 1; }
    static class ColorUtils {
        static int setAlphaComponent(int color, int alpha) {
            return (color & 0x00ffffff) | (alpha << 24);
        }
    }
    Flow getNewTabPageDelegate() { return this; }
    boolean hasCompletedFirstLayout() { return true; }
    int getPrimaryColor() { return primaryColor; }
    int toolbarColor() {
        switch (VisualState.NEW_TAB_NORMAL) {
            NTP_COLOR_CASE
            default: throw new AssertionError();
        }
    }
    int requests, invalidations, renders;
    Runnable mLayoutUpdater = () -> {
        renders++;
        staleLayer = mLocationBarVisibleInLastCapture;
    };
    class ViewParent { ViewParent getParent() { return null; } }
    class ToolbarControlContainer extends ViewParent {
        ToolbarControlContainer getToolbarResourceAdapter() { return this; }
        void invalidate(Object rect) { invalidations++; }
        void onResourceRequested() {
            requests++;
            if (blocked) return;
            // Same snapshot token and visibility would suppress a new capture.
            if (mPhoneCaptureStateToken != null && !mLocationBarVisibleInLastCapture) return;
            mLocationBarVisibleInLastCapture = false;
            mPhoneCaptureStateToken = new Object();
        }
    }
    ViewParent getParent() { return new ToolbarControlContainer(); }
    void postOnAnimation(Runnable task) { frames.add(task); }
    boolean isNativeLibraryReady() { return true; }
    boolean isLocationBarShownInNtp() { return true; }
    boolean isAttachedToWindow() { return true; }
    boolean urlHasFocus() { return focused; }
    boolean isDestroyed() { return false; }
    boolean isInTabSwitcherMode() { return false; }
    boolean isInLayout() { return false; }
    boolean isLayoutRequested() { return false; }
    boolean isLocationBarVisibleForCapture() { return false; }
    Flow getToolbarDataProvider() { return this; }
    Tab getTab() { return tab; }
    SCROLL_START
        mNtpSearchBoxScrollFraction = mUrlExpansionFraction = scrollFraction;
    }
    REFRESH_METHOD
    BUTTON_HELPER
    boolean shouldButtonShowBasedOnScreenWidth() { return wide; }
    boolean show(Tab tab, ButtonData receivedButtonData) {
        return Boolean.valueOf(
            BUTTON_RULE
    }
    static void check(boolean ok) { if (!ok) throw new AssertionError(); }
    void run() {
        var plus = new ButtonData(true, 1);
        check(show(home, plus) && show(new Tab("chrome-native://argon/", false, false), plus));
        check(!show(site, plus) && !show(home, new ButtonData(false, 1)));
        check(!show(home, new ButtonData(true, 2)) && !show(null, plus));
        check(!show(new Tab(home.address(), true, false), plus));
        check(!show(new Tab(home.address(), false, true), plus));
        tablet = true;
        check(!show(home, plus));
        wide = true;
        check(show(site, plus));
        onNtpScrollChanged(0);
        check(frames.isEmpty());
        for (boolean lastCaptureVisible : new boolean[]{true, false}) {
            int before = requests, rendered = renders;
            onNtpScrollChanged(1);
            check(toolbarColor() == mToolbarBackgroundColorForNtp);
            onNtpScrollChanged(0);
            mUrlFocusChangeInProgress = true;
            frames.remove().run();
            check(requests == before);
            mUrlFocusChangeInProgress = false;
            mLocationBarVisibleInLastCapture = lastCaptureVisible;
            staleLayer = true;
            blocked = true;
            frames.remove().run();
            check(requests == before + 1 && renders == rendered);
            check(staleLayer && toolbarColor() == primaryColor);
            blocked = false;
            frames.remove().run();
            check(frames.isEmpty() && requests == before + 2 && invalidations == requests);
            check(!staleLayer && renders == rendered + 1 && mPhoneCaptureStateToken != null);
            primaryColor = 0xff000000;
        }
        // The resource may complete on motion end between two animation callbacks.
        tab = new Tab("chrome://argon/", false, false);
        primaryColor = 0xff19191c;
        int beforeMotion = requests, beforeRender = renders;
        onNtpScrollChanged(1);
        onNtpScrollChanged(0);
        blocked = true;
        frames.remove().run();
        check(requests == beforeMotion + 1 && mPhoneCaptureStateToken == null);
        check(toolbarColor() == primaryColor);
        blocked = false;
        Object completed = new Object();
        mPhoneCaptureStateToken = completed;
        frames.remove().run();
        check(frames.isEmpty() && requests == beforeMotion + 1 && renders == beforeRender + 1);
        check(mPhoneCaptureStateToken == completed);
        mUrlExpansionFraction = 0.5f;
        check((toolbarColor() >>> 24) == 128);
        mUrlExpansionFraction = 0;
        for (Tab other : new Tab[]{site, new Tab(home.address(), true, false),
                new Tab(home.address(), false, true)}) {
            tab = other;
            check((toolbarColor() >>> 24) == 0);
        }
        int beforeCancellation = requests;
        for (int i = 1; i < 5; i++) {
            tab = home;
            focused = false;
            mLocationBarVisibleInLastCapture = true;
            onNtpScrollChanged(1);
            onNtpScrollChanged(0);
            if (i == 1) focused = true;
            if (i == 2) tab = site;
            if (i == 3) onNtpScrollChanged(1);
            if (i == 4) mUrlFocusChangeInProgress = true;
            for (int frame = 0; frame < 61 && !frames.isEmpty(); frame++) frames.remove().run();
            check(frames.isEmpty() && requests == beforeCancellation);
        }
    }
    public static void main(String[] args) { new Flow().run(); }
}
"""
