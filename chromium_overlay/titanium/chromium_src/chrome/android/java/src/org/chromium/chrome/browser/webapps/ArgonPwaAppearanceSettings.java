package org.chromium.chrome.browser.webapps;

import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.content.pm.ShortcutInfo;
import android.content.pm.ShortcutManager;
import android.os.Bundle;

import androidx.annotation.StringRes;
import androidx.preference.ListPreference;
import androidx.preference.Preference;
import androidx.preference.PreferenceCategory;
import androidx.preference.PreferenceScreen;

import org.chromium.base.ContextUtils;
import org.chromium.base.IntentUtils;
import org.chromium.base.supplier.MonotonicObservableSupplier;
import org.chromium.base.supplier.ObservableSuppliers;
import org.chromium.base.supplier.SettableMonotonicObservableSupplier;
import org.chromium.base.task.PostTask;
import org.chromium.base.task.TaskTraits;
import org.chromium.build.annotations.NullMarked;
import org.chromium.build.annotations.Nullable;
import org.chromium.chrome.R;
import org.chromium.chrome.browser.browserservices.intents.WebappIntentUtils;
import org.chromium.chrome.browser.night_mode.ThemeType;
import org.chromium.chrome.browser.settings.ChromeBaseSettingsFragment;
import org.chromium.chrome.browser.tab.TabUserAgent;
import org.chromium.components.content_settings.ContentSettingsType;
import org.chromium.components.embedder_support.util.UrlUtilities;
import org.chromium.components.webapk.lib.client.WebApkValidator;
import org.chromium.components.webapk.lib.common.WebApkMetaDataKeys;
import org.chromium.url.GURL;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.IntConsumer;

/** Appearance and permission settings for installed web apps. */
@NullMarked
public final class ArgonPwaAppearanceSettings extends ChromeBaseSettingsFragment {
    private static final String APP_ID = "argon_pwa_app_id";
    private static final String APP_NAME = "argon_pwa_app_name";
    private static final int INHERIT_PERMISSION = 0;
    private static final int BLOCK_PERMISSION = 1;

    private record InstalledApp(String id, String name, String url) {}

    private final SettableMonotonicObservableSupplier<String> mPageTitle =
            ObservableSuppliers.createMonotonic();
    private final WebappRegistry.Observer mRegistryObserver = this::refreshApps;
    private @Nullable PreferenceCategory mApps;
    private int mAppsRequest;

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
        refreshApps();
    }

    @Override
    public void onStop() {
        if (mApps != null) WebappRegistry.getInstance().unregisterObserver(mRegistryObserver);
        ++mAppsRequest;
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

    private void refreshApps() {
        PreferenceCategory apps = mApps;
        if (apps == null) return;
        if (apps.getPreferenceCount() == 0) {
            addListStatus(apps, R.string.argon_pwa_loading_apps);
        }
        int request = ++mAppsRequest;
        Context context = ContextUtils.getApplicationContext();
        PostTask.postTask(
                TaskTraits.USER_VISIBLE_MAY_BLOCK,
                () -> {
                    List<InstalledApp> installed = readInstalledApps(context);
                    PostTask.postTask(
                            TaskTraits.UI_DEFAULT,
                            () -> {
                                if (request == mAppsRequest) showApps(apps, installed);
                            });
                });
    }

    private void showApps(PreferenceCategory apps, List<InstalledApp> installed) {
        apps.removeAll();
        Context context = requireContext();
        for (InstalledApp app : installed) {
            Preference row = new Preference(context);
            row.setKey("argon_pwa_app_" + app.id());
            row.setTitle(app.name());
            if (!app.url().isEmpty()) row.setSummary(app.url());
            row.setFragment(ArgonPwaAppearanceSettings.class.getName());
            row.getExtras().putAll(forApp(app.id(), app.name()));
            apps.addPreference(row);
        }
        if (installed.isEmpty()) addListStatus(apps, R.string.argon_pwa_no_apps);
    }

    private void addListStatus(PreferenceCategory apps, @StringRes int title) {
        Preference status = new Preference(requireContext());
        status.setTitle(title);
        status.setSelectable(false);
        apps.addPreference(status);
    }

    private static List<InstalledApp> readInstalledApps(Context context) {
        Map<String, InstalledApp> apps = new LinkedHashMap<>();
        PackageManager packages = context.getPackageManager();
        for (WebappDataStorage storage : WebappRegistry.getInstance().readStoragesForSettings()) {
            String name = storage.getNameForSettings();
            String packageName = storage.getWebApkPackageName();
            if (packageName != null) {
                try {
                    name = packages.getApplicationInfo(packageName, 0).loadLabel(packages).toString();
                } catch (PackageManager.NameNotFoundException e) {
                    continue;
                }
            }
            recordApp(apps, storage.getId(), name, storage.getUrl());
        }
        for (ShortcutInfo shortcut : getPinnedShortcuts(context)) {
            Intent intent = shortcut.getIntent();
            if (!shortcut.isEnabled() || intent == null) continue;
            String action = intent.getAction();
            if (!WebappLauncherActivity.ACTION_START_WEBAPP.equals(action)
                    && !WebappLauncherActivity.ACTION_START_SECURE_WEBAPP.equals(action)) {
                continue;
            }
            var label = shortcut.getShortLabel();
            recordApp(
                    apps,
                    WebappIntentUtils.getIdForHomescreenShortcut(intent),
                    label == null ? "" : label.toString(),
                    WebappIntentUtils.getUrl(intent));
        }
        addBoundWebApks(context, packages, apps);
        List<InstalledApp> result = new ArrayList<>(apps.values());
        result.sort(
                Comparator.comparing(InstalledApp::name, String.CASE_INSENSITIVE_ORDER)
                        .thenComparing(InstalledApp::id));
        return result;
    }

    private static List<ShortcutInfo> getPinnedShortcuts(Context context) {
        ShortcutManager manager = context.getSystemService(ShortcutManager.class);
        if (manager == null) return List.of();
        try {
            return manager.getPinnedShortcuts();
        } catch (IllegalStateException e) {
            // The profile can be locked while Android is loading the shortcuts.
            return List.of();
        }
    }

    @SuppressWarnings("QueryPermissionsNeeded")
    private static void addBoundWebApks(
            Context context, PackageManager packages, Map<String, InstalledApp> apps) {
        // A WebAPK may have been installed before its data was recorded by this profile.
        for (ApplicationInfo info :
                packages.getInstalledApplications(PackageManager.GET_META_DATA)) {
            if (!info.enabled || info.metaData == null) continue;
            String host = IntentUtils.safeGetString(info.metaData, WebApkMetaDataKeys.RUNTIME_HOST);
            if (!context.getPackageName().equals(host)) continue;
            String id = WebappIntentUtils.getIdForWebApkPackage(info.packageName);
            if (apps.containsKey(id) || !WebApkValidator.isValidWebApk(context, info.packageName)) {
                continue;
            }
            String url = IntentUtils.safeGetString(info.metaData, WebApkMetaDataKeys.START_URL);
            recordApp(apps, id, info.loadLabel(packages).toString(), url);
        }
    }

    private static void recordApp(
            Map<String, InstalledApp> apps,
            @Nullable String id,
            String name,
            @Nullable String url) {
        if (id == null || id.isEmpty()) return;
        String webUrl = url != null && UrlUtilities.isHttpOrHttps(new GURL(url)) ? url : "";
        if (name.isEmpty() && webUrl.isEmpty()) return;
        String title = name.isEmpty() ? webUrl : name;
        apps.putIfAbsent(id, new InstalledApp(id, title, webUrl));
    }
}
