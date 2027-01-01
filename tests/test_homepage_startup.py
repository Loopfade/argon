"""Exercise the production launch readiness helper with lifecycle adapters."""
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = ROOT / 'chromium_overlay/chrome/android/java/src/org/chromium/chrome/browser/ntp/ArgonHomeStartup.java'

STUBS = {
    'android/os/Build.java': '''package android.os;
public class Build {
 public static class VERSION { public static int SDK_INT; }
 public static class VERSION_CODES { public static final int S = 31; }
}''',
    'android/os/Bundle.java': 'package android.os; public class Bundle {}',
    'android/app/Application.java': '''package android.app;
import android.os.Bundle;
public class Application {
 public interface ActivityLifecycleCallbacks {
  void onActivityPreCreated(Activity a, Bundle b);
  void onActivityCreated(Activity a, Bundle b);
  void onActivityStarted(Activity a);
  void onActivityResumed(Activity a);
  void onActivityPaused(Activity a);
  void onActivityStopped(Activity a);
  void onActivitySaveInstanceState(Activity a, Bundle b);
  void onActivityDestroyed(Activity a);
 }
}''',
    'android/content/Intent.java': '''package android.content;
public class Intent {
 public static final String ACTION_VIEW = "android.intent.action.VIEW";
 public String action;
 public String getAction() { return action; }
}''',
    'android/app/Activity.java': '''package android.app;
public class Activity {
 public Application.ActivityLifecycleCallbacks callback;
 public void registerActivityLifecycleCallbacks(Application.ActivityLifecycleCallbacks cb) { callback = cb; }
 public void unregisterActivityLifecycleCallbacks(Application.ActivityLifecycleCallbacks cb) {
  if (callback != cb) throw new AssertionError("incorrect owner");
  callback = null;
 }
 public android.content.Intent intent = new android.content.Intent();
 public android.content.Intent getIntent() { return intent; }
 public boolean destroyed, removed;
 public Runnable exit;
 public boolean isDestroyed() { return destroyed; }
 public boolean isFinishing() { return false; }
 public Activity getSplashScreen() { return this; }
 public void setOnExitAnimationListener(java.util.function.Consumer<Activity> listener) {
  exit = () -> listener.accept(this);
 }
 public void remove() { if (removed) throw new AssertionError("double removal"); removed = true; }
}''',
    'android/graphics/Color.java': '''package android.graphics;
public class Color { public static int alpha(int color) { return color >>> 24; } }''',
    'android/graphics/drawable/ColorDrawable.java': '''package android.graphics.drawable;
public record ColorDrawable(int getColor) {}''',
    'org/chromium/components/browser_ui/styles/ChromeColors.java': '''package org.chromium.components.browser_ui.styles;
public class ChromeColors {
 public static int getPrimaryBackgroundColor(int context, boolean incognito) {
  if (incognito) throw new AssertionError("incorrect launch palette");
  return context;
 }
}''',
    'android/view/Choreographer.java': '''package android.view;
public class Choreographer {
 public interface FrameCallback { void doFrame(long frameTimeNanos); }
 public static Choreographer getInstance() { return new Choreographer(); }
 public void postFrameCallback(FrameCallback task) {
  android.os.Handler.posted.add(() -> task.doFrame(0));
 }
}''',
    'android/os/Looper.java': '''package android.os;
public class Looper { public static Looper getMainLooper() { return new Looper(); } }''',
    'android/os/Handler.java': '''package android.os;
import java.util.ArrayList;
public class Handler {
 public static final ArrayList<Runnable> tasks = new ArrayList<>();
 public Handler(Looper looper) {}
 public static final ArrayList<Runnable> posted = new ArrayList<>();
 public boolean post(Runnable task) { posted.add(task); return true; }
 public static void drain() {
  for (var task : new ArrayList<>(posted)) if (posted.remove(task)) task.run();
 }
 public boolean postDelayed(Runnable task, long delay) {
  if (delay == 1500) { redraws.add(task); return true; }
  if (delay != 3000) throw new AssertionError("failure deadline changed");
  tasks.add(task); return true;
 }
 public static final ArrayList<Runnable> redraws = new ArrayList<>();
 public void removeCallbacks(Runnable task) { tasks.remove(task); redraws.remove(task); }
 public static void halfway() {
  for (var task : new ArrayList<>(redraws)) if (redraws.remove(task)) task.run();
 }
 // A due Handler task leaves the queue before running; reposting schedules a new one.
 public static void expire() {
  for (var task : new ArrayList<>(tasks)) if (tasks.remove(task)) task.run();
 }
}''',
    'org/chromium/base/Log.java': '''package org.chromium.base;
import java.util.ArrayList;
import java.util.Locale;
public class Log {
 public static final ArrayList<String> events = new ArrayList<>();
 public static void i(String tag, String fmt, Object... args) {
  events.add(tag + " " + String.format(Locale.ROOT, fmt, args));
 }
 public static void w(String tag, String fmt, Object... args) {
  events.add(tag + " " + String.format(Locale.ROOT, fmt, args));
 }
}''',
    'org/chromium/url/GURL.java': '''package org.chromium.url;
public class GURL {
 private final String scheme, host;
 public GURL(String scheme, String host) { this.scheme=scheme; this.host=host; }
 public String getScheme() { return scheme; }
 public String getHost() { return host; }
}''',
    'org/chromium/build/annotations/NullMarked.java': '''package org.chromium.build.annotations;
public @interface NullMarked {}''',
    'org/chromium/build/annotations/Nullable.java': '''package org.chromium.build.annotations;
import java.lang.annotation.*;
@Target({ElementType.TYPE_USE,ElementType.PARAMETER}) public @interface Nullable {}''',
    'org/chromium/content_public/browser/WebContents.java': '''package org.chromium.content_public.browser;
public class WebContents { public boolean destroyed; public boolean isDestroyed() { return destroyed; } }''',
    'org/chromium/chrome/browser/exit/ArgonExitCoordinator.java': '''package org.chromium.chrome.browser.exit;
public class ArgonExitCoordinator {
 public static boolean blocking;
 public static boolean isBlockingPages() { return blocking; }
}''',
    'org/chromium/chrome/browser/compositor/CompositorViewHolder.java': '''package org.chromium.chrome.browser.compositor;
import java.util.ArrayDeque;
interface SwapHost { void didSwapBuffers(boolean currentSize, int remaining); }
public class CompositorViewHolder implements SwapHost {
 private boolean mHasDrawnOnce;
 private final CompositorViewHolder mCompositorView = this;
 private Object background;
 private int writes;
 private int surface;
 private int getContext() { return surface; }
 private Object getBackground() { return background; }
 private void setBackgroundColor(int color) {
  writes++;
  background = new android.graphics.drawable.ColorDrawable(color);
 }
 private final android.app.Activity mActivity = new android.app.Activity();
 private Runnable mSetBackgroundRunnable;
 private final ArrayDeque<Runnable> animations = new ArrayDeque<>();
 private void postOnAnimation(Runnable task) { animations.addLast(task); }
 private boolean isAttachedToWindow() { return true; }
 private void runSetBackgroundRunnable() { mSetBackgroundRunnable = null; }
 public static void verifyLaunchColors() {
  var normal = new CompositorViewHolder();
  normal.mSetBackgroundRunnable = () -> {};
  normal.schedule();
  normal.swap(false, 1);
  if (normal.mSetBackgroundRunnable != null) throw new AssertionError("delayed ordinary launch");
  var view = new CompositorViewHolder();
  view.mActivity.intent.action = android.content.Intent.ACTION_VIEW;
  view.mSetBackgroundRunnable = () -> {};
  view.schedule();
  for (int remaining : new int[]{1, 0}) {
   view.swap(remaining != 0, remaining);
   view.animations.removeFirst().run();
   if (view.mSetBackgroundRunnable == null || view.pendingSwaps() != 1)
    throw new AssertionError("exposed incomplete URL surface");
  }
  view.swap();
  if (view.mSetBackgroundRunnable == null) throw new AssertionError("removed before presentation");
  view.animations.removeFirst().run();
  if (view.mSetBackgroundRunnable != null) throw new AssertionError("URL background retained");
  view.mSetBackgroundRunnable = () -> {};
  view.schedule();
  view.swap();
  view.runSetBackgroundRunnable(); // original timeout
  view.mSetBackgroundRunnable = () -> {};
  view.animations.removeFirst().run();
  if (view.mSetBackgroundRunnable == null) throw new AssertionError("stale removal");
  view.mHasDrawnOnce = true;
  view.schedule();
  view.swap(false, 1);
  if (view.mSetBackgroundRunnable != null) throw new AssertionError("delayed reparenting");
  for (int api : new int[]{30,31}) {
   for (boolean destroyed : new boolean[]{true,false}) {
    var activity = new android.app.Activity();
    activity.destroyed = destroyed;
    android.os.Build.VERSION.SDK_INT = api;
    var holder = new CompositorViewHolder();
    var tab = new org.chromium.chrome.browser.tab.Tab();
    org.chromium.chrome.browser.ntp.ArgonHomeStartup.registerSplashExit(activity, () -> tab, () -> holder);
    if (activity.exit != null || (activity.callback != null) != (api >= 31))
     throw new AssertionError("accessed splash before activity attachment");
    if (activity.callback != null) activity.callback.onActivityPreCreated(activity, null);
    if (activity.callback != null) throw new AssertionError("retained listener");
    var restored = new android.app.Activity();
    org.chromium.chrome.browser.ntp.ArgonHomeStartup.registerSplashExit(restored, () -> tab, () -> holder);
    if (restored.callback != null) restored.callback.onActivityPreCreated(restored, new android.os.Bundle());
    if (restored.exit != null || restored.callback != null) throw new AssertionError("recreation");
    if ((activity.exit != null) != (api >= 31)) throw new AssertionError("incorrect splash API");
    if (activity.exit != null) activity.exit.run();
    if (activity.removed != (api >= 31 && destroyed)) throw new AssertionError("premature removal");
    if (holder.pendingSwaps() != (api >= 31 && !destroyed ? 1 : 0))
     throw new AssertionError("unexpected redraw");
    if (api >= 31 && !destroyed) {
     holder.swap();
     if (activity.removed) throw new AssertionError("removed inside swap");
     android.os.Handler.drain();
     if (!activity.removed || !android.os.Handler.redraws.isEmpty()) throw new AssertionError("missing release");
    }
   }
  }
  for (String mode : new String[]{"view", "site", "timeout", "wrong-size"}) {
   var activity = new android.app.Activity();
   var holder = new CompositorViewHolder();
   var tab = new org.chromium.chrome.browser.tab.Tab();
   tab.home = !mode.equals("site");
   if (mode.equals("view")) activity.intent.action = android.content.Intent.ACTION_VIEW;
   org.chromium.chrome.browser.ntp.ArgonHomeStartup.registerSplashExit(activity, () -> tab, () -> holder);
   activity.callback.onActivityPreCreated(activity, null);
   if (mode.equals("view")) {
    if (activity.exit != null) throw new AssertionError("replayed splash over URL");
    continue;
   }
   activity.exit.run();
   if (mode.equals("site")) {
    if (!activity.removed || holder.pendingSwaps() != 0) throw new AssertionError("blocked ordinary tab");
    continue;
   }
   if (mode.equals("wrong-size")) holder.swap(false, 0);
   android.os.Handler.drain();
   if (activity.removed) throw new AssertionError("invalid swap released cover");
   if (mode.equals("wrong-size")) {
    if (holder.pendingSwaps() != 1) throw new AssertionError("no second swap request");
    holder.swap();
    android.os.Handler.drain();
    if (!activity.removed) throw new AssertionError("valid swap did not release cover");
   }
   android.os.Handler.halfway();
   if (!activity.removed) throw new AssertionError("timeout left splash visible");
   if (holder.pendingSwaps() > 0) holder.swap();
   android.os.Handler.drain();
  }
  for (int color : new int[]{0xfff7f7f4, 0xff141715, 0xff000000}) {
   var holder = new CompositorViewHolder();
   holder.surface = color;
   holder.swap(false, 2);
   if (holder.background != null) throw new AssertionError("recreated removed cover");
   for (Object preserved : new Object[]{new Object(), new android.graphics.drawable.ColorDrawable(0)}) {
    holder.background = preserved;
    holder.swap(false, 1);
    if (holder.background != preserved) throw new AssertionError("replaced non-opaque cover");
   }
   holder.background = new android.graphics.drawable.ColorDrawable(color ^ 0x00ffffff);
   holder.swap(true, 1);
   holder.swap(true, 0);
   if (holder.writes != 1 || ((android.graphics.drawable.ColorDrawable) holder.background).getColor() != color)
    throw new AssertionError("incorrect initial surface");
   holder.mHasDrawnOnce = true;
   holder.surface = 0xffffffff;
   holder.swap();
   if (holder.writes != 1) throw new AssertionError("changed content after first draw");
  }
 }
 private final ArrayDeque<Runnable> swaps = new ArrayDeque<>();
 private final ArrayDeque<Runnable> mDidSwapBuffersCallbacks = new ArrayDeque<>();
 public void requestRender(Runnable afterSwap) { swaps.addLast(afterSwap); }
 public int pendingSwaps() { return swaps.size(); }
 public Runnable takeSwap() { return swaps.removeFirst(); }
 public void swap() { swap(true, 0); }
 public void swap(boolean currentSize, int remaining) {
  mDidSwapBuffersCallbacks.addAll(swaps);
  swaps.clear();
  didSwapBuffers(currentSize, remaining);
  if (isArgonHomeSwapReady()) throw new AssertionError("stale swap readiness");
 }
 SWAP_IMPLEMENTATION
 }
}''',
    'org/chromium/chrome/browser/tab/TabObserver.java': '''package org.chromium.chrome.browser.tab;
public interface TabObserver {
 default void onContentChanged(Tab tab) {}
 default void onUrlUpdated(Tab tab) {}
 default void onDestroyed(Tab tab) {}
 default void onCrash(Tab tab) {}
}''',
    'org/chromium/chrome/browser/tab/Tab.java': '''package org.chromium.chrome.browser.tab;
import java.util.ArrayList;
import org.chromium.content_public.browser.WebContents;
public class Tab {
 public static class LoadUrlResult {}
 public boolean home=true, destroyed, error, hidden, incognito, extensionOverride, loading;
 public int reloads;
 public boolean isHidden() { return hidden; }
 public void reload() { reloads++; loading = true; }
 public WebContents contents = new WebContents();
 public final ArrayList<TabObserver> observers = new ArrayList<>();
 public boolean isDestroyed() { return destroyed; }
 public boolean isShowingErrorPage() { return error; }
 public boolean isLoading() { return loading; }
 public org.chromium.url.GURL getUrl() {
  return home ? new org.chromium.url.GURL("chrome", "argon")
              : new org.chromium.url.GURL("https", "private.example");
 }
 public WebContents getWebContents() { return contents; }
 public void addObserver(TabObserver observer) { observers.add(observer); }
 public void removeObserver(TabObserver observer) { observers.remove(observer); }
 public void changed() { for (var observer : new ArrayList<>(observers)) observer.onContentChanged(this); }
 public void urlChanged() { for (var observer : new ArrayList<>(observers)) observer.onUrlUpdated(this); }
 public void crash() { for (var observer : new ArrayList<>(observers)) observer.onCrash(this); }
 public void destroy() {
  destroyed=true; for (var observer : new ArrayList<>(observers)) observer.onDestroyed(this);
 }
}''',
    'org/chromium/chrome/browser/ntp/ArgonHomeBridge.java': '''package org.chromium.chrome.browser.ntp;
import org.chromium.chrome.browser.tab.Tab;
public class ArgonHomeBridge {
 public static boolean isHomeStartup(Tab tab) {
  return tab != null && tab.home && !tab.destroyed && !tab.error
    && !tab.incognito && !tab.extensionOverride;
 }
}''',
}


def run_startup_flow(tab_observer_source=None):
    sources = dict(STUBS)
    patch = runpy.run_path(str(ROOT / 'scripts/apply_homepage.py'))
    holder = 'org/chromium/chrome/browser/compositor/CompositorViewHolder.java'
    sources[holder] = sources[holder].replace('SWAP_IMPLEMENTATION',
                                              patch['patch_swap_state'](
                                                  'void schedule() {\n' + patch['TEMP_BEFORE']
                                                  + '\n}\n' + patch['SWAP_BEFORE']))
    sources[holder] += '\nclass LaunchColors { public static void main(String[] args) { CompositorViewHolder.verifyLaunchColors(); } }'
    if tab_observer_source is not None:
        # Compile the complete pinned interface, not a replacement that can
        # accidentally invent an obsolete superclass such as EmptyTabObserver.
        sources['org/chromium/chrome/browser/tab/TabObserver.java'] = tab_observer_source
        # Environment types used by callbacks which this helper does not call.
        for name in (
                'android.graphics.Bitmap', 'org.chromium.base.Token',
                'org.chromium.chrome.browser.browser_controls.BrowserControlsOffsetTagsInfo',
                'org.chromium.components.find_in_page.FindMatchRectsDetails',
                'org.chromium.components.find_in_page.FindNotificationDetails',
                'org.chromium.content_public.browser.LoadUrlParams',
                'org.chromium.content_public.browser.NavigationHandle',
                'org.chromium.ui.base.WindowAndroid', 'org.chromium.url.GURL'):
            package, simple = name.rsplit('.', 1)
            path = name.replace('.', '/') + '.java'
            if path not in sources:
                sources[path] = f'package {package}; public class {simple} {{}}'
        for name in (
                'org.chromium.cc.input.BrowserControlsState',
                'org.chromium.components.tabs.TabAlert',
                'org.chromium.chrome.browser.tab.TabSelectionType',
                'org.chromium.chrome.browser.tab.TabHidingType'):
            package, simple = name.rsplit('.', 1)
            sources[name.replace('.', '/') + '.java'] = (
                f'package {package}; public @interface {simple} {{}}')
        sources['org/chromium/ui/mojom/VirtualKeyboardMode.java'] = '''package org.chromium.ui.mojom;
public class VirtualKeyboardMode { public @interface EnumType {} }'''
    sources['org/chromium/chrome/browser/ntp/ArgonHomeStartup.java'] = PRODUCTION.read_text()
    sources['org/chromium/chrome/browser/ntp/HomeStartupFlow.java'] = (
        ROOT / 'tests/fixtures/homepage/HomeStartupFlow.java.in').read_text()
    compiler = ['javac'] if shutil.which('javac') else ['java', '-m', 'jdk.compiler/com.sun.tools.javac.Main']
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for path, text in sources.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        compiled = subprocess.run([*compiler, '--release', '17', '-d', directory,
                                   *map(str, root.rglob('*.java'))], capture_output=True, text=True)
        if compiled.returncode:
            raise ValueError('Homepage startup compilation failed:\n' + compiled.stderr)
        subprocess.run(['java', '-ea', '-cp', directory,
                        'org.chromium.chrome.browser.compositor.LaunchColors'], check=True)
        result = subprocess.run(['java', '-ea', '-cp', directory,
                                 'org.chromium.chrome.browser.ntp.HomeStartupFlow'],
                                capture_output=True, text=True)
        if result.returncode:
            raise ValueError(result.stdout + result.stderr)
        return result.stdout


class HomepageStartupTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('java'), 'JDK required')
    def test_production_readiness_lifecycle(self):
        self.assertIn('PASS: first frame', run_startup_flow())
