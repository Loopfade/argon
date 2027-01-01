"""Compile and exercise the production phone adapter against the pinned NTP API."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/homepage'
DELEGATE_API = Path('chrome/browser/ui/android/omnibox/java/src/org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java')
TOOLBAR_PHONE = Path('chrome/browser/ui/android/toolbar/java/src/org/chromium/chrome/browser/toolbar/top/ToolbarPhone.java')
PHONE_TOKEN = TOOLBAR_PHONE.with_name('PhoneCaptureStateToken.java')
RESOURCE_COORDINATOR = Path('components/browser_ui/widget/android/java/src/org/chromium/components/browser_ui/widget/ViewResourceCoordinatorLayout.java')
VIEW_RESOURCE_ADAPTER = Path('ui/android/java/src/org/chromium/ui/resources/dynamics/ViewResourceAdapter.java')
URL_OVERRIDES = Path('chrome/browser/url_constants/android/java/src/org/chromium/chrome/browser/url_constants/UrlOverrideUtils.java')
TOOLBAR_SCROLL_SIGNATURES = (
    '    private void onNtpScrollChanged(float scrollFraction) {',
    '    private void updateLocationBarTranslationOnScroll() {',
    '    private float getLocationBarTranslationY() {',
    '    private void updateNtpTransitionAnimation() {',
)
NATIVE_FALLBACK_SIGNATURES = (
    '        public void getSearchBoxBounds(Rect bounds, Point translation) {',
    '        public void setSearchBoxAlpha(float alpha) {',
    '        public void setSearchProviderLogoAlpha(float alpha) {',
    '        public boolean dispatchTouchEvent(MotionEvent ev) {',
)
BRIDGE = ROOT / 'chromium_overlay/chrome/android/java/src/org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'


def verify_delegate_api(source):
    if source != (FIXTURES / 'NewTabPageDelegate.java.in').read_text():
        raise ValueError('Chromium NewTabPageDelegate changed; review the homepage adapter and fixture')


def verify_toolbar_scroll_source(source):
    from test_homepage import homepage

    fixture = (FIXTURES / 'toolbar_phone_scroll.java.in').read_text()
    for signature in TOOLBAR_SCROLL_SIGNATURES:
        if homepage.method_source(source, signature) != homepage.method_source(fixture, signature):
            raise ValueError('Chromium toolbar scrolling changed; review the keyboard regression')


def verify_native_toolbar_fallback_source(source):
    from test_homepage import homepage

    fixture = (FIXTURES / 'toolbar_native_fallback.java.in').read_text()
    for signature in (*NATIVE_FALLBACK_SIGNATURES,
                      '    private @Nullable NewTabPage getNewTabPageForCurrentTab() {',
                      '    private boolean isNewTabPage() {'):
        if homepage.method_source(source, signature) != homepage.method_source(fixture, signature):
            raise ValueError('Chromium native NTP view access changed; review pending-home callbacks')


def verify_url_override_api(source):
    from test_homepage import homepage

    signature = '    public static boolean isNtpOverrideEnabled() {'
    expected = (FIXTURES / 'url_override_check.java.in').read_text().rstrip('\n')
    if homepage.method_source(source, signature) != expected:
        raise ValueError('Chromium NTP override detection changed; review early-home routing')


def verify_toolbar_startup_source(source):
    # These two excerpts retain their actual order in the pinned constructor.
    blocks = (FIXTURES / 'toolbar_constructor_init.java.in').read_text().strip('\n').split('\n\n')
    if any(source.count(block) != 1 for block in blocks):
        raise ValueError('Chromium toolbar initialization changed; review the startup fixture')
    if source.index(blocks[0]) >= source.index(blocks[1]):
        raise ValueError('Chromium toolbar initialization order changed; review the startup fixture')


def verify_toolbar_capture_source(source):
    from test_homepage import homepage

    # Chromium 158 delegates the public isDirty() to a two-argument helper.
    # Verify BOTH methods and the readiness gate against the pinned upstream
    # source; otherwise a changed public entrypoint would go unnoticed.
    m158 = homepage.CAPTURE_M158_SIGNATURE in source
    fixture_name = 'toolbar_capture_m158.java.in' if m158 else 'toolbar_capture.java.in'
    fixture = (FIXTURES / fixture_name).read_text()
    reviewed = source.replace(homepage.CAPTURE_AFTER, homepage.CAPTURE_BEFORE, 1)
    signatures = [homepage.CAPTURE_SIGNATURE]
    if m158:
        signatures.append(homepage.CAPTURE_M158_SIGNATURE)
    signatures.append('        private boolean checkCaptureReadinessResult() {')
    for signature in signatures:
        if homepage.method_source(reviewed, signature) != homepage.method_source(fixture, signature):
            raise ValueError('Chromium toolbar capture changed; review the compositor regression')


def verify_phone_capture_source(source, token):
    from test_homepage import homepage

    reviewed = source
    for before, after in (
        (homepage.PHONE_RECT_BEFORE, homepage.PHONE_RECT_AFTER),
        (homepage.PHONE_READY_BEFORE, homepage.PHONE_READY_AFTER),
        (homepage.PHONE_TEXTURE_BEFORE, homepage.PHONE_TEXTURE_AFTER),
        (homepage.PHONE_VISIBILITY_BEFORE, homepage.PHONE_VISIBILITY_AFTER),
    ):
        reviewed = reviewed.replace(after, before, 1)
    fixture = (FIXTURES / 'toolbar_phone_capture.java.in').read_text()
    for signature in (homepage.PHONE_RECT_SIGNATURE, homepage.PHONE_READY_SIGNATURE,
                      homepage.PHONE_TEXTURE_SIGNATURE,
                      '    private boolean isLocationBarCurrentlyShown() {'):
        if homepage.method_source(reviewed, signature) != homepage.method_source(fixture, signature):
            raise ValueError('Chromium phone capture changed; review the compositor visibility regression')
    if token != (FIXTURES / 'PhoneCaptureStateToken.java.in').read_text():
        raise ValueError('Chromium snapshot token changed; review the compositor visibility regression')


def verify_activation_sources(manager, container, coordinator, adapter):
    from test_homepage import homepage

    manager = manager.replace(homepage.TOOLBAR_ACTIVATION_AFTER, homepage.TOOLBAR_ACTIVATION_BEFORE, 1)
    manager = manager.replace(homepage.TOOLBAR_ACTIVATION_REGISTERED_BEFORE,
                              homepage.TOOLBAR_ACTIVATION_BEFORE, 1)
    if homepage.method_source(manager, homepage.TOOLBAR_ACTIVATION_SIGNATURE) != (
            FIXTURES / 'toolbar_activation.java.in').read_text().rstrip('\n'):
        raise ValueError('Chromium toolbar activation changed; review the first-frame regression')
    fixture = (FIXTURES / 'toolbar_activation_capture.java.in').read_text()
    for source, signature in (
        (container, '        protected boolean isReadyForCapture() {'),
        (coordinator, '    public void onDescendantInvalidated(View child, View target) {'),
        (adapter, '    protected boolean isDirty() {'),
        (adapter, '    public void onResourceRequested() {'),
        (adapter, '    public void invalidate(@Nullable Rect dirtyRect) {'),
        (container, '    public void doSynchronousLayout(boolean forceCaptureAfterLayout) {'),
    ):
        if homepage.method_source(source, signature) != homepage.method_source(fixture, signature):
            raise ValueError('Chromium resource invalidation changed; review the first-frame regression')


# Android and browser boundaries only. The adapter itself and its interface are unmodified.
STUBS = {
    'org/chromium/chrome/browser/profiles/Profile.java': '''
package org.chromium.chrome.browser.profiles;
public class Profile {}
''',
    'org/chromium/components/bookmarks/BookmarkId.java': '''
package org.chromium.components.bookmarks;
public class BookmarkId {
    private final long id;
    private final int type;
    public BookmarkId(long id, int type) { this.id=id; this.type=type; }
    public long getId() { return id; }
    public int getType() { return type; }
}
''',
    'org/chromium/components/bookmarks/BookmarkType.java': '''
package org.chromium.components.bookmarks;
public interface BookmarkType { int NORMAL=0; }
''',
    'org/chromium/chrome/browser/bookmarks/BookmarkManagerOpener.java': '''
package org.chromium.chrome.browser.bookmarks;
import android.app.Activity;
import org.chromium.chrome.browser.tab.Tab;
import org.chromium.chrome.browser.profiles.Profile;
import org.chromium.components.bookmarks.BookmarkId;
public interface BookmarkManagerOpener {
    void showBookmarkManager(Activity activity, Tab tab, Profile profile, BookmarkId folderId);
}
''',
    'org/chromium/chrome/browser/bookmarks/BookmarkManagerOpenerImpl.java': '''
package org.chromium.chrome.browser.bookmarks;
import android.app.Activity;
import org.chromium.chrome.browser.tab.Tab;
import org.chromium.chrome.browser.profiles.Profile;
import org.chromium.components.bookmarks.BookmarkId;
public class BookmarkManagerOpenerImpl implements BookmarkManagerOpener {
    public static int opens;
    public static Activity activity;
    public static Tab tab;
    public static Profile profile;
    public static BookmarkId folder;
    public BookmarkManagerOpenerImpl() {}
    public void showBookmarkManager(Activity activity, Tab tab, Profile profile, BookmarkId folderId) {
        opens++; BookmarkManagerOpenerImpl.activity=activity; BookmarkManagerOpenerImpl.tab=tab;
        BookmarkManagerOpenerImpl.profile=profile; folder=folderId;
    }
}
''',
    'org/chromium/chrome/browser/ntp/ArgonHomeStartup.java': '''
package org.chromium.chrome.browser.ntp;
import org.chromium.content_public.browser.WebContents;
public class ArgonHomeStartup {
    static void reset(WebContents contents) {}
    static void onFirstFrameReady(WebContents contents) {}
}
''',
    'android/app/Activity.java': """
package android.app;
public class Activity {
    public boolean finishing, destroyed;
    public boolean isFinishing() { return finishing; }
    public boolean isDestroyed() { return destroyed; }
}
""",
    'android/graphics/Point.java': """
package android.graphics;
public class Point {
    public int x, y;
    public void set(int a, int b) { x = a; y = b; }
}
""",
    'android/graphics/Rect.java': """
package android.graphics;
public class Rect {
    public int left, top, right, bottom;
    public void set(int a, int b, int c, int d) { left=a; top=b; right=c; bottom=d; }
    public void set(Rect r) { set(r.left, r.top, r.right, r.bottom); }
    public void setEmpty() { set(0, 0, 0, 0); }
    public void inset(int x, int y) { left+=x; top+=y; right-=x; bottom-=y; }
    public int width() { return right - left; }
    public boolean isEmpty() { return left>=right || top>=bottom; }
    public void union(Rect r) {
        if(r.isEmpty()) return;
        if(isEmpty()) { set(r); return; }
        left=Math.min(left,r.left); top=Math.min(top,r.top);
        right=Math.max(right,r.right); bottom=Math.max(bottom,r.bottom);
    }
    public void offset(int x, int y) { left+=x; right+=x; top+=y; bottom+=y; }
}
""",
    'android/view/MotionEvent.java': 'package android.view; public class MotionEvent {}',
    'android/view/View.java': """
package android.view;
public class View {
    public static class MeasureSpec {
        public static final int EXACTLY = 1, UNSPECIFIED = 0;
        public static int makeMeasureSpec(int size, int mode) { return size; }
    }
    public int x, y, touches;
    public final java.util.List<Runnable> preDraw = new java.util.ArrayList<>();
    public float getX() { return x; }
    public float getY() { return y; }
    public int getWidth() { return 600; }
    public int getHeight() { return 56; }
    public View getRootView() { return this; }
    public void postInvalidateOnAnimation() {}
    public void dispatchPreDraw() {
        var tasks = new java.util.ArrayList<>(preDraw); preDraw.clear();
        for(var task : tasks) task.run();
    }
    public void getLocationInWindow(int[] position) { position[0]=x; position[1]=y; }
    public boolean dispatchTouchEvent(MotionEvent event) { touches++; return true; }
}
""",
    'org/chromium/build/annotations/NullMarked.java':
        'package org.chromium.build.annotations; public @interface NullMarked {}',
    'org/chromium/build/annotations/Nullable.java': """
package org.chromium.build.annotations;
import java.lang.annotation.*;
@Target({ElementType.TYPE_USE, ElementType.PARAMETER})
public @interface Nullable {}
""",
    'org/jni_zero/CalledByNative.java': 'package org.jni_zero; public @interface CalledByNative {}',
    'org/jni_zero/NativeMethods.java': 'package org.jni_zero; public @interface NativeMethods {}',
    'org/chromium/base/Callback.java': """
package org.chromium.base;
public interface Callback<T> { void onResult(T value); }
""",
    'org/chromium/ui/base/DeviceFormFactor.java': """
package org.chromium.ui.base;
public class DeviceFormFactor {
    public static boolean isWindowOnTablet(WindowAndroid window) { return window.isTablet; }
}
""",
    'org/chromium/ui/base/WindowAndroid.java': """
package org.chromium.ui.base;
import android.app.Activity;
import java.lang.ref.WeakReference;
public class WindowAndroid {
    public Activity activity;
    public boolean isTablet;
    public WeakReference<Activity> getActivity() { return new WeakReference<>(activity); }
}
""",
    'org/chromium/content_public/browser/WebContents.java': """
package org.chromium.content_public.browser;
import org.chromium.ui.base.WindowAndroid;
public class WebContents {
    public int color;
    public int getThemeColor() { return color; }
    public int background;
    public int getBackgroundColor() { return background; }
    public WindowAndroid window;
    public boolean destroyed;
    public WindowAndroid getTopLevelNativeWindow() { return window; }
    public boolean isDestroyed() { return destroyed; }
}
""",
    'org/chromium/content_public/browser/RenderCoordinates.java': """
package org.chromium.content_public.browser;
public class RenderCoordinates {
    private static final RenderCoordinates INSTANCE = new RenderCoordinates();
    public static RenderCoordinates fromWebContents(WebContents contents) { return INSTANCE; }
    public int getContentOffsetYPixInt() { return 112; }
    public float fromLocalCssToPix(float value) { return value * 2; }
}
""",
    'org/chromium/url/GURL.java': """
package org.chromium.url;
public class GURL {
    private final java.net.URI uri;
    public GURL(String value) { uri=java.net.URI.create(value); }
    public String getScheme() { return uri.getScheme(); }
    public String getHost() { return uri.getHost(); }
    public boolean isEmpty() { return uri.toString().isEmpty(); }
}
""",
    'org/chromium/chrome/browser/url_constants/UrlOverrideUtils.java': """
package org.chromium.chrome.browser.url_constants;
public class UrlOverrideUtils {
    public static boolean ntpOverrideEnabled;
    public static boolean isNtpOverrideEnabled() { return ntpOverrideEnabled; }
}
""",
    'org/chromium/chrome/browser/tab/Tab.java': """
package org.chromium.chrome.browser.tab;
import android.view.View;
import org.chromium.content_public.browser.WebContents;
import org.chromium.url.GURL;
import org.chromium.chrome.browser.profiles.Profile;
public class Tab {
    public boolean incognito, error, destroyed, nativePage;
    public GURL url;
    public WebContents contents;
    public View view = new View();
    public final Profile profile = new Profile();
    public Profile getProfile() { return profile; }
    public boolean isIncognito() { return incognito; }
    public boolean isShowingErrorPage() { return error; }
    public boolean isDestroyed() { return destroyed; }
    public boolean isNativePage() { return nativePage; }
    public GURL getUrl() { return url; }
    public WebContents getWebContents() { return contents; }
    public View getContentView() { return view; }
}
""",
    'org/chromium/components/omnibox/OmniboxFocusReason.java': """
package org.chromium.components.omnibox;
public class OmniboxFocusReason {
    public static final int FAKE_BOX_TAP=7, FAKE_BOX_LONG_PRESS=8;
}
""",
    'org/chromium/components/omnibox/AutocompleteInput.java': """
package org.chromium.components.omnibox;
public class AutocompleteInput {
    public final int reason;
    public String text;
    public int state;
    public static class AutocompleteState { public static final int ENABLED=1; }
    public AutocompleteInput(int value) { reason=value; }
    public AutocompleteInput setUserText(String value) { text=value; return this; }
    public AutocompleteInput setAutocompleteState(int value) { state=value; return this; }
}
""",
    'org/chromium/chrome/browser/toolbar/ToolbarManager.java': """
package org.chromium.chrome.browser.toolbar;
import java.util.ArrayList;
import java.util.List;
import org.chromium.components.omnibox.AutocompleteInput;
public class ToolbarManager {
    public int refreshes;
    public boolean focused;
    public final Omnibox omnibox = new Omnibox();
    public void onArgonHomeSearchBoxChanged() { refreshes++; }
    public boolean isUrlBarFocused() { return focused; }
    public Omnibox getOmniboxStub() { return omnibox; }
    public class Omnibox {
        public final List<AutocompleteInput> inputs = new ArrayList<>();
        public void beginInput(AutocompleteInput input) { inputs.add(input); focused=true; }
    }
}
""",
    'org/chromium/chrome/browser/ChromeTabbedActivity.java': """
package org.chromium.chrome.browser;
import android.app.Activity;
import org.chromium.chrome.browser.tab.Tab;
import org.chromium.chrome.browser.toolbar.ToolbarManager;
public class ChromeTabbedActivity extends Activity {
    public Tab tab;
    public final ToolbarManager toolbar = new ToolbarManager();
    public Tab getActivityTab() { return tab; }
    public ToolbarManager getToolbarManager() { return toolbar; }
}
""",
    'org/chromium/chrome/browser/ntp/ArgonHomeBridgeJni.java': """
package org.chromium.chrome.browser.ntp;
import java.util.ArrayList;
import java.util.List;
public class ArgonHomeBridgeJni {
    public static final List<Float> alphas = new ArrayList<>();
    public static final List<Boolean> focuses = new ArrayList<>();
    public static ArgonHomeBridge.Natives get() {
        return (observer, alpha, focused) -> { alphas.add(alpha); focuses.add(focused); };
    }
}
""",
}


CAPTURE_STUBS = {
    'android/content/res/ColorStateList.java': '''
package android.content.res;
public class ColorStateList {
    private final int color;
    public ColorStateList(int color) { this.color = color; }
    public int getDefaultColor() { return color; }
}
''',
    'androidx/annotation/ColorInt.java': 'package androidx.annotation; public @interface ColorInt {}',
    'androidx/annotation/DrawableRes.java': 'package androidx.annotation; public @interface DrawableRes {}',
    'org/chromium/chrome/browser/browser_controls/BrowserControlsStateProvider.java': '''
package org.chromium.chrome.browser.browser_controls;
public class BrowserControlsStateProvider { public @interface ControlsPosition {} }
''',
    'org/chromium/chrome/browser/toolbar/optional_button/ButtonData.java': '''
package org.chromium.chrome.browser.toolbar.optional_button;
public interface ButtonData {}
''',
    'org/chromium/chrome/browser/toolbar/top/ToolbarPhone.java': '''
package org.chromium.chrome.browser.toolbar.top;
public class ToolbarPhone { public @interface VisualState { int NORMAL=0, NEW_TAB_NORMAL=1; } }
''',
    'org/chromium/chrome/browser/toolbar/top/ToolbarSnapshotDifference.java': '''
package org.chromium.chrome.browser.toolbar.top;
public @interface ToolbarSnapshotDifference {
    int NONE=0, NULL=1, TINT=2, THEME_COLOR=3, TAB_COUNT=4, OPTIONAL_BUTTON=5, VISUAL_STATE=6,
        SECURITY_ICON=7, SHOWING_UPDATE_BADGE=8, PAINT_PREVIEW=9, LOCATION_BAR_WIDTH=10,
        URL_TEXT=11, HOME_BUTTON=12, CONTROLS_POSITION=13, UNKNOWN=14;
}
''',
    'org/chromium/chrome/browser/toolbar/top/VisibleUrlText.java': '''
package org.chromium.chrome.browser.toolbar.top;
public class VisibleUrlText {
    private final String text, hint;
    public VisibleUrlText(String text, String hint) { this.text=text; this.hint=hint; }
    public static boolean isVisuallyEquivalent(VisibleUrlText a, VisibleUrlText b) {
        return a.text.equals(b.text) && a.hint.equals(b.hint);
    }
}
''',
}


@unittest.skipUnless(shutil.which('javac') and shutil.which('java'), 'JDK required')
class HomepageNativeTests(unittest.TestCase):
    def test_home_button_reload_keeps_the_omnibox_hidden_between_documents(self):
        from test_homepage import homepage, input_tree

        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory)
            input_tree(src)
            manager = homepage.patch_toolbar((src / homepage.TOOLBAR_MANAGER).read_text())
        lifecycle = '\n\n'.join(homepage.method_source(manager, signature)
                                for signature in (homepage.TOOLBAR_LOAD_STOP, homepage.TOOLBAR_CRASH))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = dict(STUBS)
            sources['org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java'] = (
                FIXTURES / 'NewTabPageDelegate.java.in').read_text()
            sources['org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'] = BRIDGE.read_text()
            sources['ArgonHomeReloadFlow.java'] = (
                FIXTURES / 'ArgonHomeReloadFlow.java.in').read_text().replace(
                    'ARGON_TOOLBAR_LIFECYCLE_METHODS', lifecycle)
            sources['ToolbarPhoneScrollFlow.java'] = (
                FIXTURES / 'ToolbarPhoneScrollFlow.java.in').read_text().replace(
                    'ARGON_SCROLL_METHODS', (FIXTURES / 'toolbar_phone_scroll.java.in').read_text())
            for name, text in sources.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            compiled = subprocess.run(
                ['javac', '--release', '17', '-d', str(root), *map(str, root.rglob('*.java'))],
                capture_output=True, text=True)
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(['java', '-cp', str(root), 'ArgonHomeReloadFlow'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('PASS: Home reload', result.stdout)

    def test_pending_home_never_dereferences_absent_native_ntp(self):
        from test_homepage import homepage

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = dict(STUBS)
            sources['org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java'] = (
                FIXTURES / 'NewTabPageDelegate.java.in').read_text()
            sources['org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'] = BRIDGE.read_text()
            sources['ArgonHomePendingFlow.java'] = (
                FIXTURES / 'ArgonHomePendingFlow.java.in').read_text().replace(
                    'ARGON_NATIVE_FALLBACK_METHODS',
                    '\n\n'.join(homepage.method_source(
                        (FIXTURES / 'toolbar_native_fallback.java.in').read_text(), signature)
                        for signature in NATIVE_FALLBACK_SIGNATURES))
            sources['ToolbarPhoneScrollFlow.java'] = (
                FIXTURES / 'ToolbarPhoneScrollFlow.java.in').read_text().replace(
                    'ARGON_SCROLL_METHODS', (FIXTURES / 'toolbar_phone_scroll.java.in').read_text())
            for name, text in sources.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            compiled = subprocess.run(
                ['javac', '--release', '17', '-d', str(root), *map(str, root.rglob('*.java'))],
                capture_output=True, text=True)
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(['java', '-cp', str(root), 'ArgonHomePendingFlow'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('PASS: pending WebUI', result.stdout)

    def test_activation_recovers_invalidations_dropped_before_the_first_frame(self):
        from test_homepage import homepage

        fixture = (FIXTURES / 'toolbar_activation_capture.java.in').read_text()
        ready = homepage.method_source(fixture, '        protected boolean isReadyForCapture() {')
        descendant = homepage.method_source(fixture,
            '    public void onDescendantInvalidated(View child, View target) {')
        resource = '\n\n'.join(homepage.method_source(fixture, signature) for signature in (
            '    protected boolean isDirty() {', '    public void onResourceRequested() {',
            '    public void invalidate(@Nullable Rect dirtyRect) {'))
        variants = {
            'original': (homepage.TOOLBAR_REFRESH_BEFORE, homepage.TOOLBAR_ACTIVATION_BEFORE, homepage.TOOLBAR_NATIVE_READY_BEFORE),
            'redraw_only': (homepage.TOOLBAR_REFRESH_AFTER, homepage.TOOLBAR_ACTIVATION_BEFORE, homepage.TOOLBAR_NATIVE_READY_BEFORE),
            'activation_only': (homepage.TOOLBAR_REFRESH_AFTER, homepage.TOOLBAR_ACTIVATION_AFTER, homepage.TOOLBAR_NATIVE_READY_BEFORE),
            'request_only': (homepage.TOOLBAR_REFRESH_LAYOUT_BEFORE, homepage.TOOLBAR_ACTIVATION_AFTER, homepage.TOOLBAR_NATIVE_READY_AFTER),
            'fixed': (homepage.TOOLBAR_REFRESH_AFTER, homepage.TOOLBAR_ACTIVATION_AFTER, homepage.TOOLBAR_NATIVE_READY_AFTER),
        }
        for variant, (refresh, activation, native_ready) in variants.items():
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                sources = dict(STUBS)
                sources['androidx/core/view/OneShotPreDrawListener.java'] = '''
package androidx.core.view;
public class OneShotPreDrawListener {
    public static OneShotPreDrawListener add(android.view.View view, Runnable action) {
        view.preDraw.add(action); return new OneShotPreDrawListener();
    }
}
'''
                sources['org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java'] = (
                    FIXTURES / 'NewTabPageDelegate.java.in').read_text()
                sources['org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'] = BRIDGE.read_text()
                manager = (FIXTURES / 'ToolbarActivationManager.java.in').read_text()
                for marker, source in (('ARGON_READY_METHOD', ready),
                        ('ARGON_INVALIDATION_METHOD', descendant), ('ARGON_RESOURCE_METHODS', resource),
                        ('ARGON_SYNCHRONOUS_LAYOUT_METHOD', homepage.method_source(fixture,
                            '    public void doSynchronousLayout(boolean forceCaptureAfterLayout) {')),
                        ('ARGON_NATIVE_READY_BLOCK', native_ready),
                        ('ARGON_ACTIVATION_METHOD', activation), ('ARGON_REFRESH_METHOD', refresh)):
                    manager = manager.replace(marker, source)
                sources['org/chromium/chrome/browser/toolbar/ToolbarManager.java'] = manager
                sources['ToolbarActivationFlow.java'] = (FIXTURES / 'ToolbarActivationFlow.java.in').read_text()
                for path, source in sources.items():
                    target = root / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(source)
                compiled = subprocess.run(['javac', '--release', '17', '-d', str(root),
                    *map(str, root.rglob('*.java'))], capture_output=True, text=True)
                self.assertEqual(compiled.returncode, 0, compiled.stderr)
                result = subprocess.run(['java', '-ea', '-cp', str(root), 'ToolbarActivationFlow'],
                                        capture_output=True, text=True)
                if variant == 'fixed':
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('PASS: first layout', result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    expected = {'original': 'First layout must refresh',
                                'redraw_only': 'Selecting a measured background homepage must refresh',
                                'activation_only': 'Native initialization must allow a fresh activation request',
                                'request_only': 'Layout pending at pre-draw must not lose'}
                    self.assertIn(expected[variant], result.stderr)

    def test_compositor_background_and_visibility_only_snapshot_changes(self):
        from test_homepage import homepage

        fixture = homepage.PHONE_CAPTURE_FIELD_BEFORE + '\n' + (
            FIXTURES / 'toolbar_phone_capture.java.in').read_text()
        variants = {
            'original': fixture,
            'background_only': homepage.replace_once(homepage.reviewed_method(
                fixture, homepage.PHONE_RECT_SIGNATURE, homepage.PHONE_RECT_DIGEST,
                homepage.PHONE_RECT_BEFORE, homepage.PHONE_RECT_AFTER),
                homepage.PHONE_VISIBILITY_BEFORE, homepage.PHONE_VISIBILITY_AFTER),
            'fixed': homepage.patch_phone_capture(fixture),
        }
        for variant, capture in variants.items():
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                sources = {**STUBS, **CAPTURE_STUBS}
                sources['org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java'] = (
                    FIXTURES / 'NewTabPageDelegate.java.in').read_text()
                sources['org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'] = BRIDGE.read_text()
                sources['org/chromium/chrome/browser/toolbar/top/PhoneCaptureStateToken.java'] = (
                    FIXTURES / 'PhoneCaptureStateToken.java.in').read_text()
                start = capture.index(homepage.PHONE_RECT_SIGNATURE)
                field, methods = capture[:start], capture[start:]
                sources['org/chromium/chrome/browser/toolbar/top/ToolbarPhoneCaptureFlow.java'] = (
                    FIXTURES / 'ToolbarPhoneCaptureFlow.java.in').read_text().replace(
                        'ARGON_PHONE_CAPTURE_FIELD', field).replace('ARGON_PHONE_CAPTURE_METHODS', methods)
                for path, text in sources.items():
                    target = root / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text)
                compiled = subprocess.run(
                    ['javac', '--release', '17', '-d', str(root), *map(str, root.rglob('*.java'))],
                    capture_output=True, text=True)
                self.assertEqual(compiled.returncode, 0, compiled.stderr)
                result = subprocess.run(
                    ['java', '-ea', '-cp', str(root),
                     'org.chromium.chrome.browser.toolbar.top.ToolbarPhoneCaptureFlow'],
                    capture_output=True, text=True)
                if variant == 'fixed':
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('PASS: compositor background bounds', result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('Compositor background must be absent' if variant == 'original'
                                  else 'Visibility-only change must refresh', result.stderr)

    def test_toolbar_startup_binds_the_tab_provider_after_initialization(self):
        from test_homepage import homepage, input_tree

        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory)
            input_tree(src)
            original = (src / homepage.TOOLBAR_MANAGER).read_text()
            patched = homepage.patch_toolbar(original)
        # Compile the production phone wrapper expression, stubbing only the
        # stock NTP delegate. Preserve the bound method reference that crashed.
        start = patched.index('return org.chromium.chrome.browser.ntp.ArgonHomeBridge.wrap(')
        end_marker = '() -> getNewTabPageForCurrentTab() != null);'
        end = patched.index(end_marker, start) + len(end_marker)
        phone_call = patched[start:end]
        fallback = homepage.method_source(phone_call, 'new ToolbarNtpDelegate() {')
        phone_call = phone_call.replace(fallback, 'NewTabPageDelegate.EMPTY', 1)

        for fixed, source in ((False, original), (True, patched)):
            with self.subTest(fixed=fixed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                statements = re.findall(
                    r'(?m)^[ \t]*(?:mActivityTabProvider = tabProvider;|'
                    r'NewTabPageDelegate ntpDelegate = createNewTabPageDelegate\(\);)[ \t]*$',
                    source)
                self.assertEqual(len(statements), 2)
                initialization = '\n'.join(statements)
                toolbar = STUBS['org/chromium/chrome/browser/toolbar/ToolbarManager.java']
                toolbar = toolbar.replace('public class ToolbarManager {', '''
import android.view.View;
import org.chromium.chrome.browser.ActivityTabProvider;
import org.chromium.chrome.browser.omnibox.NewTabPageDelegate;

public class ToolbarManager {
    private final ActivityTabProvider mActivityTabProvider;
    private final View mToolbarLayout = new View();
    private final Transition mNtpSearchBoxTransitionPercentageSupplier = new Transition();
    public final NewTabPageDelegate delegate;
    private static class Transition { void set(Float fraction) {} }
    public ToolbarManager() { this(new ActivityTabProvider()); }
    public ToolbarManager(ActivityTabProvider tabProvider) {
ARGON_TOOLBAR_INITIALIZATION
        delegate = ntpDelegate;
    }
    private NewTabPageDelegate createNewTabPageDelegate() {
ARGON_PHONE_CALL
    }
    private Object getNewTabPageForCurrentTab() { return null; }
'''.replace('ARGON_TOOLBAR_INITIALIZATION', initialization)
   .replace('ARGON_PHONE_CALL', phone_call), 1)
                sources = dict(STUBS)
                sources['org/chromium/chrome/browser/toolbar/ToolbarManager.java'] = toolbar
                sources['org/chromium/chrome/browser/ActivityTabProvider.java'] = '''
package org.chromium.chrome.browser;
import org.chromium.chrome.browser.tab.Tab;
public class ActivityTabProvider {
    public int reads;
    public Tab get() { reads++; return null; }
}
'''
                sources['org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java'] = (
                    FIXTURES / 'NewTabPageDelegate.java.in').read_text()
                sources['org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'] = BRIDGE.read_text()
                sources['ToolbarStartupFlow.java'] = (FIXTURES / 'ToolbarStartupFlow.java.in').read_text()
                for name, text in sources.items():
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text)
                compiled = subprocess.run(
                    ['javac', '--release', '17', '-d', str(root),
                     *map(str, root.rglob('*.java'))], capture_output=True, text=True)
                self.assertEqual(compiled.returncode, 0, compiled.stderr)
                result = subprocess.run(['java', '-cp', str(root), 'ToolbarStartupFlow'],
                                        capture_output=True, text=True)
                if fixed:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('PASS: toolbar startup', result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('java.lang.NullPointerException', result.stderr)
                    self.assertIn('java.util.Objects.requireNonNull', result.stderr)

    def test_m158_capture_verifier_catches_public_private_and_readiness_drift(self):
        from test_homepage import homepage

        original = (FIXTURES / 'toolbar_capture_m158.java.in').read_text()
        verify_toolbar_capture_source(original)
        verify_toolbar_capture_source(homepage.patch_toolbar_capture(original))
        verify_toolbar_capture_source((FIXTURES / 'toolbar_capture.java.in').read_text())
        for before, after in (
            ('return isDirty(super.isDirty(), /* allowInMotion= */ false);',
             'return isDirty(super.isDirty(), /* allowInMotion= */ true);'),
            ('if (!allowInMotion && mCompositorInMotionSupplier != null)',
             'if (mCompositorInMotionSupplier != null)'),
            ('if (!viewIsDirty)', 'if (viewIsDirty)'),
            ('setDirtyRectEmpty();', '// dropped dirty-rect reset'),
        ):
            with self.subTest(before=before):
                self.assertIn(before, original)
                with self.assertRaisesRegex(ValueError, 'Chromium toolbar capture changed'):
                    verify_toolbar_capture_source(original.replace(before, after, 1))

    def test_m158_capture_preserves_webui_motion_and_native_boundaries(self):
        from test_homepage import homepage

        original = (FIXTURES / 'toolbar_capture_m158.java.in').read_text()
        flow = (FIXTURES / 'ToolbarCaptureFlow.java.in').read_text()
        # Only the M158 test host exposes the new allowInMotion entrypoint.
        anchor = '    private boolean isCapturingDisabled() {'
        self.assertEqual(flow.count(anchor), 1)
        flow = flow.replace(anchor, '''    public boolean renderAllowInMotion(String livePixels) {
        dirty = true;
        if (!isDirty(super.isDirty(), /* allowInMotion= */ true)) return false;
        bitmap = livePixels;
        dirty = false;
        return true;
    }
''' + anchor, 1)

        for patched in (False, True):
            with self.subTest(patched=patched), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                sources = dict(STUBS)
                # The shared JNI stub references ArgonHomeBridge.Natives.
                sources['org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'] = BRIDGE.read_text()
                sources['org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java'] = (
                    FIXTURES / 'NewTabPageDelegate.java.in').read_text()
                capture = homepage.patch_toolbar_capture(original) if patched else original
                sources['ToolbarCaptureFlow.java'] = flow.replace('ARGON_CAPTURE_METHODS', capture)
                sources['ToolbarCaptureM158Flow.java'] = (
                    FIXTURES / 'ToolbarCaptureM158Flow.java.in').read_text()
                for name, content in sources.items():
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content)
                compiled = subprocess.run(
                    ['javac', '--release', '17', '-d', str(root),
                     *map(str, root.rglob('*.java'))],
                    capture_output=True, text=True)
                self.assertEqual(compiled.returncode, 0, compiled.stderr)
                result = subprocess.run(
                    ['java', '-ea', '-cp', str(root), 'ToolbarCaptureM158Flow'],
                    capture_output=True, text=True)
                if patched:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('PASS: Chromium 158 capture entrypoints', result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('WebUI homepage must refresh its toolbar bitmap', result.stderr)

    def test_native_homepage_flow(self):
        from test_homepage import homepage

        for fixed in (False, True):
            with self.subTest(fixed=fixed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                sources = dict(STUBS)
                sources['org/chromium/chrome/browser/omnibox/NewTabPageDelegate.java'] = (
                    FIXTURES / 'NewTabPageDelegate.java.in').read_text()
                sources['org/chromium/chrome/browser/ntp/ArgonHomeBridge.java'] = BRIDGE.read_text()
                sources['ArgonHomeBridgeFlow.java'] = (FIXTURES / 'ArgonHomeBridgeFlow.java.in').read_text()
                sources['ToolbarPhoneScrollFlow.java'] = (
                    FIXTURES / 'ToolbarPhoneScrollFlow.java.in').read_text().replace(
                        'ARGON_SCROLL_METHODS', (FIXTURES / 'toolbar_phone_scroll.java.in').read_text())
                capture = (FIXTURES / 'toolbar_capture.java.in').read_text()
                if fixed:
                    capture = homepage.patch_toolbar_capture(capture)
                sources['ToolbarCaptureFlow.java'] = (
                    FIXTURES / 'ToolbarCaptureFlow.java.in').read_text().replace(
                        'ARGON_CAPTURE_METHODS', capture)
                for name, text in sources.items():
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text)
                compile_result = subprocess.run(
                    ['javac', '--release', '17', '-d', str(root),
                     *map(str, root.rglob('*.java'))], capture_output=True, text=True)
                self.assertEqual(compile_result.returncode, 0, compile_result.stderr)
                result = subprocess.run(
                    ['java', '-cp', str(root), 'ArgonHomeBridgeFlow'], capture_output=True, text=True)
                if fixed:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('PASS: native homepage', result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('Measured WebUI fakebox must replace the stale visible omnibox bitmap',
                                  result.stderr)


if __name__ == '__main__':
    unittest.main()
