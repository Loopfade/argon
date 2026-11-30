package org.chromium.chrome.browser.webapps;

import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Bundle;

import androidx.annotation.StringRes;
import androidx.preference.ListPreference;
import androidx.preference.Preference;
import androidx.preference.PreferenceCategory;
import androidx.preference.PreferenceScreen;

import org.chromium.base.supplier.MonotonicObservableSupplier;
import org.chromium.base.supplier.ObservableSuppliers;
import org.chromium.base.supplier.SettableMonotonicObservableSupplier;
import org.chromium.build.annotations.NullMarked;
import org.chromium.build.annotations.Nullable;
import org.chromium.chrome.R;
import org.chromium.chrome.browser.night_mode.ThemeType;
import org.chromium.chrome.browser.settings.ChromeBaseSettingsFragment;
import org.chromium.chrome.browser.tab.TabUserAgent;
import org.chromium.components.content_settings.ContentSettingsType;

import java.util.function.IntConsumer;

/** Appearance and permission settings for installed web apps. */
@NullMarked
public final class ArgonPwaAppearanceSettings extends ChromeBaseSettingsFragment {
    private static final String APP_ID = "argon_pwa_app_id";
    private static final String APP_NAME = "argon_pwa_app_name";
    private static final int INHERIT_PERMISSION = 0;
    private static final int BLOCK_PERMISSION = 1;

    private final SettableMonotonicObservableSupplier<String> mPageTitle =
            ObservableSuppliers.createMonotonic();
    private final WebappRegistry.Observer mRegistryObserver = this::updateApps;
    private @Nullable PreferenceCategory mApps;

    static Bundle forApp(String id, String name) {
        Bundle args = new Bundle();
        args.putString(APP_ID, id);
        args.putString(APP_NAME, name);
        return args;
    }

    @Override
    public void onCreatePreferences(@Nullable Bundle savedInstanceState, @Nullable String rootKey) {
        Context context = requireContext();
        Bundle args = getArguments();
        String appId = args == null ? null : args.getString(APP_ID);
        String appName = args == null ? null : args.getString(APP_NAME);
        mPageTitle.set(
                appName == null || appName.isEmpty()
                        ? getString(R.string.argon_pwa_settings)
                        : appName);

        PreferenceScreen screen = getPreferenceManager().createPreferenceScreen(context);
        setPreferenceScreen(screen);

        PreferenceCategory appearance = new PreferenceCategory(context);
        appearance.setTitle(
                appId == null ? R.string.argon_pwa_defaults : R.string.argon_pwa_appearance);
        screen.addPreference(appearance);

        int inherit = appId == null ? R.string.argon_pwa_inherit_browser : R.string.argon_pwa_inherit;
        ArgonPwaAppearance.Selection selection = ArgonPwaAppearance.getSelection(appId);
        addList(
                appearance,
                "argon_pwa_theme",
                R.string.theme_settings,
                new int[] {
                    inherit, R.string.light_mode, R.string.dark_mode, R.string.argon_dark_amoled_mode
                },
                new int[] {
                    ThemeType.SYSTEM_DEFAULT, ThemeType.LIGHT, ThemeType.DARK, ThemeType.DARK_AMOLED
                },
                selection.theme(),
                theme -> ArgonPwaAppearance.setTheme(appId, theme));
        addList(
                appearance,
                "argon_pwa_site_version",
                R.string.argon_pwa_site_version,
                new int[] {inherit, R.string.argon_pwa_mobile, R.string.menu_request_desktop_site},
                new int[] {TabUserAgent.DEFAULT, TabUserAgent.MOBILE, TabUserAgent.DESKTOP},
                selection.siteVersion(),
                version -> ArgonPwaAppearance.setSiteVersion(appId, version));

        if (appId == null) {
            PreferenceCategory apps = new PreferenceCategory(context);
            apps.setTitle(R.string.argon_pwa_installed_apps);
            screen.addPreference(apps);
            mApps = apps;
        } else {
            PreferenceCategory permissions = new PreferenceCategory(context);
            permissions.setTitle(R.string.argon_pwa_permissions);
            screen.addPreference(permissions);
            addPermission(
                    permissions, appId, ContentSettingsType.MEDIASTREAM_CAMERA,
                    R.string.argon_pwa_camera);
            addPermission(
                    permissions, appId, ContentSettingsType.MEDIASTREAM_MIC,
                    R.string.argon_pwa_microphone);
            addPermission(
                    permissions, appId, ContentSettingsType.GEOLOCATION,
                    R.string.argon_pwa_location);
        }
    }

    @Override
    public void onStart() {
        super.onStart();
        if (mApps == null) return;
        WebappRegistry.getInstance().registerObserver(mRegistryObserver);
        updateApps();
    }

    @Override
    public void onStop() {
        if (mApps != null) WebappRegistry.getInstance().unregisterObserver(mRegistryObserver);
        super.onStop();
    }

    @Override
    public MonotonicObservableSupplier<String> getPageTitle() {
        return mPageTitle;
    }

    @Override
    public @AnimationType int getAnimationType() {
        return AnimationType.PROPERTY;
    }

    private void addPermission(
            PreferenceCategory category,
            String appId,
            @ContentSettingsType.EnumType int type,
            @StringRes int title) {
        addList(
                category,
                "argon_pwa_permission_" + type,
                title,
                new int[] {
                    R.string.argon_pwa_use_site_permission, R.string.argon_pwa_block_permission
                },
                new int[] {INHERIT_PERMISSION, BLOCK_PERMISSION},
                ArgonPwaPermissions.isBlocked(appId, type) ? BLOCK_PERMISSION : INHERIT_PERMISSION,
                value ->
                        ArgonPwaPermissions.setBlocked(
                                getProfile(), appId, type, value == BLOCK_PERMISSION));
    }

    private void addList(
            PreferenceCategory category,
            String key,
            @StringRes int title,
            int[] labelIds,
            int[] values,
            int selected,
            IntConsumer onChange) {
        ListPreference preference = new ListPreference(requireContext());
        preference.setKey(key);
        preference.setTitle(title);
        preference.setPersistent(false);
        CharSequence[] labels = new CharSequence[values.length];
        CharSequence[] entries = new CharSequence[values.length];
        for (int i = 0; i < values.length; ++i) {
            labels[i] = getText(labelIds[i]);
            entries[i] = Integer.toString(values[i]);
        }
        preference.setEntries(labels);
        preference.setEntryValues(entries);
        preference.setValue(Integer.toString(selected));
        preference.setSummaryProvider(ListPreference.SimpleSummaryProvider.getInstance());
        preference.setOnPreferenceChangeListener(
                (pref, value) -> {
                    onChange.accept(Integer.parseInt((String) value));
                    return true;
                });
        category.addPreference(preference);
    }

    private void updateApps() {
        PreferenceCategory apps = mApps;
        if (apps == null) return;
        apps.removeAll();
        Context context = requireContext();
        for (WebappDataStorage storage : WebappRegistry.getInstance().getStoragesForSettings()) {
            String url = storage.getUrl();
            String id = storage.getId();
            if (id.isEmpty()) continue;
            String name = storage.getNameForSettings();
            String packageName = storage.getWebApkPackageName();
            if (packageName != null) {
                PackageManager packages = context.getPackageManager();
                try {
                    name = packages.getApplicationInfo(packageName, 0).loadLabel(packages).toString();
                } catch (PackageManager.NameNotFoundException e) {
                    continue;
                }
            }
            if (name.isEmpty()) {
                if (url.isEmpty()) continue;
                name = url;
            }

            Preference row = new Preference(context);
            row.setTitle(name);
            if (!url.isEmpty()) row.setSummary(url);
            row.setFragment(ArgonPwaAppearanceSettings.class.getName());
            row.getExtras().putAll(forApp(id, name));
            apps.addPreference(row);
        }
        if (apps.getPreferenceCount() == 0) {
            Preference empty = new Preference(context);
            empty.setTitle(R.string.argon_pwa_no_apps);
            empty.setSelectable(false);
            apps.addPreference(empty);
        }
    }
}
