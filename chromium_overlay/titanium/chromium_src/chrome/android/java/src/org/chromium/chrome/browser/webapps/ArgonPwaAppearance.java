package org.chromium.chrome.browser.webapps;

import android.content.Context;
import android.content.SharedPreferences;

import org.chromium.base.ContextUtils;
import org.chromium.build.annotations.NullMarked;
import org.chromium.build.annotations.Nullable;
import org.chromium.chrome.browser.night_mode.ThemeType;
import org.chromium.chrome.browser.tab.TabUserAgent;

/** Appearance preferences keyed by the installation ID of a standalone web app. */
@NullMarked
public final class ArgonPwaAppearance {
    private static final String PREFS_FILE = "argon_pwa_appearance";
    private static final String THEME = "theme";
    private static final String SITE_VERSION = "site_version";

    static final Selection INHERITED = new Selection(ThemeType.SYSTEM_DEFAULT, TabUserAgent.DEFAULT);

    public record Selection(@ThemeType int theme, @TabUserAgent int siteVersion) {}

    private ArgonPwaAppearance() {}

    static Selection getSelection(@Nullable String appId) {
        SharedPreferences prefs = preferences();
        int theme = prefs.getInt(key(THEME, appId), ThemeType.SYSTEM_DEFAULT);
        int siteVersion = prefs.getInt(key(SITE_VERSION, appId), TabUserAgent.DEFAULT);
        return new Selection(
                switch (theme) {
                    case ThemeType.LIGHT, ThemeType.DARK, ThemeType.DARK_AMOLED -> theme;
                    default -> ThemeType.SYSTEM_DEFAULT;
                },
                switch (siteVersion) {
                    case TabUserAgent.MOBILE, TabUserAgent.DESKTOP -> siteVersion;
                    default -> TabUserAgent.DEFAULT;
                });
    }

    static Selection resolve(@Nullable String appId) {
        Selection defaults = getSelection(null);
        if (appId == null) return defaults;

        Selection app = getSelection(appId);
        return new Selection(
                app.theme() == ThemeType.SYSTEM_DEFAULT ? defaults.theme() : app.theme(),
                app.siteVersion() == TabUserAgent.DEFAULT
                        ? defaults.siteVersion()
                        : app.siteVersion());
    }

    static void setTheme(@Nullable String appId, @ThemeType int theme) {
        set(THEME, appId, theme, ThemeType.SYSTEM_DEFAULT);
    }

    static void setSiteVersion(@Nullable String appId, @TabUserAgent int siteVersion) {
        set(SITE_VERSION, appId, siteVersion, TabUserAgent.DEFAULT);
    }

    private static void set(String setting, @Nullable String appId, int value, int inherited) {
        String key = key(setting, appId);
        SharedPreferences.Editor editor = preferences().edit();
        if (value == inherited) {
            editor.remove(key);
        } else {
            editor.putInt(key, value);
        }
        editor.apply();
    }

    private static String key(String setting, @Nullable String appId) {
        return appId == null ? setting : setting + ":" + appId;
    }

    private static SharedPreferences preferences() {
        return ContextUtils.getApplicationContext()
                .getSharedPreferences(PREFS_FILE, Context.MODE_PRIVATE);
    }
}
