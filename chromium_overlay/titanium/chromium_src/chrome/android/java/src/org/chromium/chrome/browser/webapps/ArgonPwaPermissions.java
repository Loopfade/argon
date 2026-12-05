// Copyright 2026 Argon contributors
// SPDX-License-Identifier: GPL-2.0-only
package org.chromium.chrome.browser.webapps;

import android.content.Context;
import android.content.SharedPreferences;

import org.jni_zero.CalledByNative;
import org.jni_zero.JniType;
import org.jni_zero.NativeMethods;

import org.chromium.base.ContextUtils;
import org.chromium.build.annotations.NullMarked;
import org.chromium.build.annotations.Nullable;
import org.chromium.chrome.browser.browserservices.intents.WebappInfo;
import org.chromium.chrome.browser.profiles.Profile;
import org.chromium.components.content_settings.ContentSettingsType;
import org.chromium.content_public.browser.WebContents;
import org.chromium.ui.base.WindowAndroid;

import java.util.Objects;

/** Additional permission restrictions for a standalone web app installation. */
@NullMarked
public final class ArgonPwaPermissions {
    private static final String PREFS_FILE = "argon_pwa_permissions";
    private static final int[] APP_PERMISSIONS = {
        ContentSettingsType.MEDIASTREAM_CAMERA,
        ContentSettingsType.MEDIASTREAM_MIC,
        ContentSettingsType.GEOLOCATION
    };

    private ArgonPwaPermissions() {}

    @CalledByNative
    private static boolean isBlockedForWebContents(
            @JniType("content::WebContents*") @Nullable WebContents contents,
            @ContentSettingsType.EnumType int type) {
        if (contents == null || contents.isDestroyed() || contents.isIncognito()) return false;
        String appId = getWebAppId(contents.getTopLevelNativeWindow());
        return appId != null && isBlocked(appId, type);
    }

    /** Returns the permission scope of a standalone app window. */
    public static @Nullable String getWebAppId(@Nullable WindowAndroid window) {
        if (window == null || !(window.getActivity().get() instanceof WebappActivity activity)) {
            return null;
        }
        var provider = activity.getIntentDataProvider();
        if (provider == null || !provider.isWebappOrWebApkActivity()) return null;
        return WebappInfo.create(provider).id();
    }

    /** Rechecks active permission subscriptions after a live tab changes windows. */
    public static void onReparented(WebContents contents, @Nullable String previousAppId) {
        if (contents.isDestroyed() || contents.isIncognito()) return;
        String appId = getWebAppId(contents.getTopLevelNativeWindow());
        if (Objects.equals(previousAppId, appId)) return;

        for (int type : APP_PERMISSIONS) {
            boolean wasBlocked = previousAppId != null && isBlocked(previousAppId, type);
            boolean nowBlocked = appId != null && isBlocked(appId, type);
            if (wasBlocked != nowBlocked) {
                ArgonPwaPermissionsJni.get().onReparented(contents, type);
            }
        }
    }

    static boolean isBlocked(String appId, @ContentSettingsType.EnumType int type) {
        String key = preferenceKey(appId, type);
        return key != null && preferences().getBoolean(key, false);
    }

    static void setBlocked(
            Profile profile, String appId, @ContentSettingsType.EnumType int type, boolean blocked) {
        String key = preferenceKey(appId, type);
        if (key == null) throw new IllegalArgumentException("Invalid web app permission");
        SharedPreferences prefs = preferences();
        if (prefs.getBoolean(key, false) == blocked) return;

        SharedPreferences.Editor editor = prefs.edit();
        if (blocked) {
            editor.putBoolean(key, true);
        } else {
            editor.remove(key);
        }
        editor.apply();
        ArgonPwaPermissionsJni.get().onSettingChanged(profile, type);
    }

    private static @Nullable String preferenceKey(
            String appId, @ContentSettingsType.EnumType int type) {
        if (appId.isEmpty()) return null;
        String permission =
                switch (type) {
                    case ContentSettingsType.MEDIASTREAM_CAMERA -> "camera";
                    case ContentSettingsType.MEDIASTREAM_MIC -> "microphone";
                    case ContentSettingsType.GEOLOCATION,
                            ContentSettingsType.GEOLOCATION_WITH_OPTIONS ->
                            "location";
                    default -> null;
                };
        return permission == null ? null : permission + ":" + appId;
    }

    private static SharedPreferences preferences() {
        return ContextUtils.getApplicationContext()
                .getSharedPreferences(PREFS_FILE, Context.MODE_PRIVATE);
    }

    @NativeMethods
    interface Natives {
        void onSettingChanged(
                @JniType("Profile*") Profile profile, @ContentSettingsType.EnumType int type);

        void onReparented(
                @JniType("content::WebContents*") WebContents contents,
                @ContentSettingsType.EnumType int type);
    }
}
