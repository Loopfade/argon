// Tests the production deferred-navigation branch inserted into TabImpl.
import java.util.ArrayList;
import java.util.List;

public final class ArgonExitTabTest {
    static final class Gate {
        static boolean blocked = true;
        static boolean isBlockingPages() { return blocked; }
    }
    record LoadUrlParams(String url) { String getUrl() { return url; } }
    record GURL(String url) {}
    record LoadUrlResult(int status, Object handle) {}
    static final class TabLoadStatus { static final int DEFAULT_PAGE_LOAD = 0; }
    @interface Nullable {}
    static final class Profile {}
    static final class WebContentsState {
        final List<String> history;
        boolean canAppend = true;
        WebContentsState(List<String> history) { this.history = List.copyOf(history); }
        public @Nullable WebContentsState appendPendingNavigation(
                Profile profile, @Nullable String title, LoadUrlParams loadUrlParams,
                boolean trackLastEntryWasPending) {
            check(profile != null && !trackLastEntryWasPending, "invalid state append");
            if (!canAppend) return null;
            var updated = new ArrayList<>(history);
            updated.add(loadUrlParams.url());
            return new WebContentsState(updated);
        }
    }
    static final class Tab {
        WebContentsState mWebContentsState;
        LoadUrlParams mPendingLoadParams;
        GURL mUrl;
        int liveNavigations;
        Profile getProfile() { return new Profile(); }
        String getTitle() { return "Tab"; }
        LoadUrlResult loadUrl(LoadUrlParams params) {
            // PRODUCTION_DEFERRED_LOAD
            ++liveNavigations;
            return new LoadUrlResult(1, null);
        }
        String recover() {
            check(mWebContentsState == null || mPendingLoadParams == null,
                    "serialized state conflicts with pending navigation");
            if (mPendingLoadParams != null) return mPendingLoadParams.url();
            var history = mWebContentsState.history;
            return history.get(history.size() - 1);
        }
    }
    static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
    public static void main(String[] args) {
        var first = new LoadUrlParams("https://first.example/");
        var latest = new LoadUrlParams("https://latest.example/");
        var fresh = new Tab();
        fresh.loadUrl(first);
        fresh.loadUrl(latest);
        check(fresh.liveNavigations == 0, "navigation started before cleanup");
        check(fresh.recover().equals(latest.url()), "fresh launch link lost");
        check(fresh.mUrl.url().equals(latest.url()), "pending visible URL lost");

        var frozen = new Tab();
        var history = List.of("https://old.example/");
        var original = new WebContentsState(history);
        frozen.mWebContentsState = original;
        frozen.loadUrl(first);
        var intermediate = frozen.mWebContentsState;
        check(intermediate != original && original.history.equals(history), "snapshot mutated");
        check(frozen.recover().equals(first.url()), "first VIEW link lost");
        frozen.loadUrl(latest);
        check(frozen.mPendingLoadParams == null, "pending params overlap frozen state");
        check(frozen.recover().equals(latest.url()), "VIEW link lost on frozen tab");
        check(frozen.mWebContentsState.history.equals(List.of(history.get(0), first.url(), latest.url())),
                "existing navigation history lost");
        check(frozen.mUrl.url().equals(latest.url()), "frozen visible URL lost");
        check(frozen.liveNavigations == 0, "frozen tab launched a renderer");

        var fallback = new Tab();
        var oldState = new WebContentsState(history);
        oldState.canAppend = false;
        fallback.mWebContentsState = oldState;
        fallback.loadUrl(latest);
        check(fallback.mWebContentsState == null && fallback.mPendingLoadParams == latest,
                "failed append must keep only the pending link");
        check(fallback.mUrl.url().equals(latest.url()), "fallback visible URL lost");
        check(fallback.recover().equals(latest.url()), "fallback link lost");

        Gate.blocked = false;
        var regular = new Tab();
        regular.loadUrl(latest);
        check(regular.liveNavigations == 1 && regular.mPendingLoadParams == null,
                "ordinary navigation changed");
        System.out.println("PASS: deferred VIEW navigation, frozen state and append failure");
    }
}
