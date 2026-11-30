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

/** Additional permission restrictions for a standalone web app installation. */
@NullMarked
final class ArgonPwaPermissions {
    private static final String PREFS_FILE = "argon_pwa_permissions";

    private ArgonPwaPermissions() {}

    @CalledByNative
    private static boolean isBlockedForWebContents(
            @JniType("content::WebContents*") @Nullable WebContents contents,
            @ContentSettingsType.EnumType int type) {
        if (contents == null || contents.isDestroyed() || contents.isIncognito()) return false;
        var window = contents.getTopLevelNativeWindow();
        if (window == null || !(window.getActivity().get() instanceof WebappActivity activity)) {
            return false;
        }
        var provider = activity.getIntentDataProvider();
        if (provider == null || !provider.isWebappOrWebApkActivity()) return false;
        return isBlocked(WebappInfo.create(provider).id(), type);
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
    }
}
