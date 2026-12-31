// Copyright 2026 Argon contributors
// SPDX-License-Identifier: GPL-2.0-only
package org.chromium.chrome.browser.ntp;

import android.app.Activity;
import android.app.Application.ActivityLifecycleCallbacks;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Choreographer;

import org.chromium.base.Log;

import org.chromium.build.annotations.NullMarked;
import org.chromium.build.annotations.Nullable;
import org.chromium.chrome.browser.compositor.CompositorViewHolder;
import org.chromium.chrome.browser.exit.ArgonExitCoordinator;
import org.chromium.chrome.browser.tab.Tab;
import org.chromium.chrome.browser.tab.TabObserver;
import org.chromium.content_public.browser.WebContents;
import org.chromium.url.GURL;

import java.util.ArrayList;
import java.util.WeakHashMap;
import java.util.function.Supplier;

/** Holds the launch cover until the compositor draws the configured homepage. */
@NullMarked
public final class ArgonHomeStartup {
    private static final String TAG = "ArgonHomeStartup";
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    // A failed renderer/transport must still expose Chromium's recovery UI.
    private static final long MAX_WAIT_MS = 3_000;
    // A reload can reuse the WebContents, so each document needs its own readiness token.
    private static final WeakHashMap<WebContents, Object> RENDERER_FRAMES = new WeakHashMap<>();
    private static final ArrayList<Waiter> WAITERS = new ArrayList<>();
    // Coalesce concurrent startup waiters into one reload; reset when all detach.
    private static final WeakHashMap<Tab, Boolean> RETRIED = new WeakHashMap<>();

    private ArgonHomeStartup() {}

    // Log only internal NTP origins, never a site's full URL, query or path.
    private static String safeUrl(@Nullable Tab tab) {
        if (tab == null) return "<no-tab>";
        GURL url = tab.getUrl();
        if (url == null) return "<no-url>";
        String scheme = url.getScheme();
        String host = url.getHost();
        if (("chrome".equals(scheme) || "chrome-native".equals(scheme))
                && ("argon".equals(host) || "newtab".equals(host))) {
            return scheme + "://" + host + "/";
        }
        return "<external>";
    }

    private static void logState(String event, @Nullable Tab tab, String reason) {
        WebContents contents = tab == null ? null : tab.getWebContents();
        Log.i(TAG, "event=%s reason=%s url=%s loading=%b tabDestroyed=%b "
                        + "contents=%s contentsId=%d exitBlocked=%b",
                event, reason, safeUrl(tab),
                tab != null && !tab.isDestroyed() && tab.isLoading(),
                tab != null && tab.isDestroyed(),
                contents == null ? "none" : contents.isDestroyed() ? "destroyed" : "attached",
                contents == null ? 0 : System.identityHashCode(contents),
                ArgonExitCoordinator.isBlockingPages());
    }

    /** Subscribe on this instance only, before the first window can be drawn. */
    public static void registerSplashExit(
            Activity activity, Supplier<@Nullable Tab> currentTab,
            Supplier<@Nullable CompositorViewHolder> compositor) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return;
        activity.registerActivityLifecycleCallbacks(new ActivityLifecycleCallbacks() {
            @Override
            public void onActivityPreCreated(Activity owner, @Nullable Bundle state) {
                owner.unregisterActivityLifecycleCallbacks(this);
                // Android transfers a copy of the splash into the Activity for a
                // custom exit. Do not put that copy over an already visible URL.
                var intent = owner.getIntent();
                if (state == null && intent != null && !Intent.ACTION_VIEW.equals(intent.getAction())) {
                    prepareSplashExit(owner, currentTab, compositor);
                }
            }

            @Override public void onActivityCreated(Activity owner, @Nullable Bundle state) {}
            @Override public void onActivityStarted(Activity owner) {}
            @Override public void onActivityResumed(Activity owner) {}
            @Override public void onActivityPaused(Activity owner) {}
            @Override public void onActivityStopped(Activity owner) {}
            @Override public void onActivitySaveInstanceState(Activity owner, Bundle state) {}
            @Override public void onActivityDestroyed(Activity owner) {}
        });
    }

    private static void prepareSplashExit(
            Activity activity, Supplier<@Nullable Tab> currentTab,
            Supplier<@Nullable CompositorViewHolder> compositor) {
        Log.i(TAG, "event=launchSurface reason=listener-installed");
        activity.getSplashScreen().setOnExitAnimationListener(view -> {
            if (activity.isFinishing() || activity.isDestroyed()) {
                view.remove();
                return;
            }
            var tab = currentTab.get();
            var holder = compositor.get();
            if (tab == null || holder == null || !ArgonHomeBridge.isHomeStartup(tab)
                    || ArgonExitCoordinator.isBlockingPages()) {
                view.remove();
                return;
            }
            // Pre-draw swaps can precede the first presented window surface.
            // Keep the existing cover until a fresh swap, with a bounded exit
            // for static surfaces that don't produce another buffer.
            var release = new SplashRelease(view::remove);
            MAIN.postDelayed(release, 1500);
            release.awaitSwap(holder);
        });
    }

    private static final class SplashRelease implements Runnable {
        private @Nullable Runnable mRemove;

        SplashRelease(Runnable remove) {
            mRemove = remove;
        }

        void awaitSwap(CompositorViewHolder holder) {
            if (mRemove == null) return;
            holder.requestRender(() -> {
                if (mRemove == null) return;
                // Never modify the callback list or hierarchy during didSwapBuffers.
                if (holder.isArgonHomeSwapReady()) {
                    MAIN.post(() -> release("current-size-swap"));
                } else {
                    Choreographer.getInstance().postFrameCallback(time -> awaitSwap(holder));
                }
            });
        }

        @Override
        public void run() {
            release("splash-timeout");
        }

        private void release(String reason) {
            var remove = mRemove;
            if (remove == null) return;
            mRemove = null;
            MAIN.removeCallbacks(this);
            remove.run();
            Log.i(TAG, "event=launchSurface reason=%s", reason);
        }
    }

    public static void waitForFirstFrame(
            @Nullable Tab tab, Supplier<@Nullable CompositorViewHolder> compositor, Runnable ready) {
        if (tab == null || !ArgonHomeBridge.isHomeStartup(tab)
                || ArgonExitCoordinator.isBlockingPages()) {
            logState("bypass", tab, ArgonExitCoordinator.isBlockingPages()
                    ? "exit-blocked" : "not-home");
            ready.run();
            return;
        }
        new Waiter(tab, compositor, ready).start();
    }

    static void reset(WebContents contents) { RENDERER_FRAMES.remove(contents); }

    static void onFirstFrameReady(WebContents contents) {
        if (contents.isDestroyed()) {
            Log.w(TAG, "event=firstFrameReady reason=destroyed-contents contentsId=%d",
                    System.identityHashCode(contents));
            return;
        }
        Log.i(TAG, "event=firstFrameReady reason=visual-state-success contentsId=%d",
                System.identityHashCode(contents));
        RENDERER_FRAMES.putIfAbsent(contents, new Object());
        for (var waiter : new ArrayList<>(WAITERS)) waiter.check();
    }

    private static void clearRetryWhenIdle(Tab tab) {
        // A Tab may survive Home -> site -> Home and a later explicit Exit.
        // Keep the guard while any concurrent waiter is active, but do not
        // permanently suppress recovery on the next startup attempt.
        for (var waiter : WAITERS) {
            if (waiter.mTab == tab) return;
        }
        RETRIED.remove(tab);
    }

    private static final class Waiter implements TabObserver, Runnable {
        private final Tab mTab;
        private final Supplier<@Nullable CompositorViewHolder> mCompositor;
        private final Runnable mTimeout = this::onTimeout;
        private @Nullable Runnable mReady;
        private @Nullable Object mRequestedFrame;
        private int mRenderGeneration;
        private boolean mRecoveryStarted;
        private final Runnable mRedraw = this::retryRender;
        private @Nullable Object mRetriedFrame;

        private void retryRender() {
            if (mReady == null || mTab.isDestroyed() || mTab.isHidden()) return;
            var previous = mRequestedFrame;
            mRequestedFrame = null;
            check();
            if (previous != null && previous == mRequestedFrame && mReady != null) {
                mRetriedFrame = previous;
                logState("redraw", mTab, "missing-swap");
            }
        }

        Waiter(Tab tab, Supplier<@Nullable CompositorViewHolder> compositor, Runnable ready) {
            mTab = tab;
            mCompositor = compositor;
            mReady = ready;
        }

        void start() {
            logState("wait", mTab, "first-frame");
            WAITERS.add(this);
            mTab.addObserver(this);
            MAIN.postDelayed(mRedraw, MAX_WAIT_MS / 2);
            MAIN.postDelayed(mTimeout, MAX_WAIT_MS);
            check();
        }

        void check() { check(null, false); }

        private void check(@Nullable Object swappedFrame, boolean confirmation) {
            if (mReady == null) return;
            if (mTab.isDestroyed()) {
                finish("tab-destroyed");
                return;
            }
            if (mTab.isShowingErrorPage()) {
                finish("error-page");
                return;
            }
            if (!ArgonHomeBridge.isHomeStartup(mTab)) {
                finish("not-home");
                return;
            }
            if (ArgonExitCoordinator.isBlockingPages()) {
                finish("exit-blocked");
                return;
            }
            var contents = mTab.getWebContents();
            if (contents == null || contents.isDestroyed()) return;
            var frame = RENDERER_FRAMES.get(contents);
            if (frame == null) return;
            if (confirmation && frame == swappedFrame) {
                finish("frame-ready");
                return;
            }
            if (frame == mRequestedFrame && frame != swappedFrame) return;
            var compositor = mCompositor.get();
            if (compositor == null) return;
            mRequestedFrame = frame;
            // A retry can request the very same document again.
            int generation = ++mRenderGeneration;
            // A swap with a pending background or the old surface size cannot
            // prime the confirmation. Sample readiness inside each swap only.
            compositor.requestRender(() -> {
                if (mReady == null || generation != mRenderGeneration) return;
                boolean valid = compositor == mCompositor.get() && compositor.isArgonHomeSwapReady();
                if (valid && frame == swappedFrame) {
                    check(frame, true);
                    return;
                }
                // Never enqueue a render while didSwapBuffers iterates callbacks.
                // Recheck the holder at the next vsync, after background removal.
                Choreographer.getInstance().postFrameCallback(frameTimeNanos -> {
                    if (mReady == null || generation != mRenderGeneration) return;
                    if (valid && compositor == mCompositor.get()) {
                        check(frame, false);
                    } else {
                        mRequestedFrame = null;
                        check();
                    }
                });
            });
        }

        private @Nullable String retryBlockReason(@Nullable WebContents contents) {
            if (mTab.isDestroyed()) return "tab-destroyed";
            if (mTab.isShowingErrorPage()) return "error-page";
            if (!ArgonHomeBridge.isHomeStartup(mTab)) return "not-home";
            if (ArgonExitCoordinator.isBlockingPages()) return "exit-blocked";
            if (contents == null) return "no-webcontents";
            if (contents.isDestroyed()) return "webcontents-destroyed";
            var frame = RENDERER_FRAMES.get(contents);
            // Only recover a stalled swap after two requests for this same document.
            if (frame != null && (frame != mRetriedFrame || mTab.isHidden()
                    || mCompositor.get() == null)) return "compositor-frame";
            if (mRecoveryStarted) return "retry-limit";
            // Another waiter may have started our shared recovery reload. Keep
            // its cover until a frame or the second timeout, even while loading.
            if (mTab.isLoading() && !RETRIED.containsKey(mTab)) return "active-load";
            return null;
        }

        private void onTimeout() {
            if (mReady == null) return;
            logState("timeout", mTab, mRecoveryStarted ? "after-retry" : "first-wait");
            // The launch cover alone cannot repair a restored WebUI whose renderer
            // never produced a frame (notably after an explicit browser exit).
            // Retry only once per active group of waiters, then release the recovery UI.
            String blocked = retryBlockReason(mTab.getWebContents());
            if (blocked == null) {
                mRecoveryStarted = true;
                if (!RETRIED.containsKey(mTab)) {
                    RETRIED.put(mTab, true);
                    var contents = mTab.getWebContents();
                    boolean missingSwap = contents != null && RENDERER_FRAMES.containsKey(contents);
                    // Invalidate queued swaps before reload can synchronously notify observers.
                    if (contents != null) reset(contents);
                    logState("reload", mTab, missingSwap ? "missing-swap" : "missing-first-frame");
                    mTab.reload();
                } else {
                    logState("retry-skipped", mTab, "coalesced-with-other-waiter");
                }
                MAIN.postDelayed(mTimeout, MAX_WAIT_MS);
                return;
            }
            logState("retry-skipped", mTab, blocked);
            finish("timeout-" + blocked);
        }

        @Override
        public void onContentChanged(Tab tab) { check(); }

        @Override
        public void onUrlUpdated(Tab tab) { check(); }

        @Override
        public void onCrash(Tab tab) { finish("renderer-crashed"); }

        @Override
        public void onDestroyed(Tab tab) { finish("tab-destroyed"); }

        @Override
        public void run() { finish("observer"); }

        private void finish(String reason) {
            var ready = mReady;
            if (ready == null) return;
            mReady = null;
            logState("release", mTab, reason);
            MAIN.removeCallbacks(mRedraw);
            MAIN.removeCallbacks(mTimeout);
            mTab.removeObserver(this);
            WAITERS.remove(this);
            clearRetryWhenIdle(mTab);
            ready.run();
        }
    }
}
