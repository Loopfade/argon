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
import org.chromium.webapk.lib.client.WebApkIdentityServiceClient;

import java.lang.ref.WeakReference;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.IntConsumer;

/** Appearance and permission settings for installed web apps. */
@NullMarked
public final class ArgonPwaAppearanceSettings extends ChromeBaseSettingsFragment {
    private static final String APP_ID = "argon_pwa_app_id";
    private static final String APP_NAME = "argon_pwa_app_name";
    private static final int INHERIT_PERMISSION = 0;
    private static final int BLOCK_PERMISSION = 1;
    // Shell versions before 16 do not expose a WebAPK Identity service.
    private static final int FIRST_SHELL_WITH_IDENTITY_SERVICE = 16;

    private record InstalledApp(String id, String name, String url) {}

    private record WebApkCandidate(String packageName, InstalledApp app) {}

    private record InstalledApps(
            Map<String, InstalledApp> rows, List<WebApkCandidate> webApksToVerify) {}

    private record PinnedShortcuts(List<ShortcutInfo> entries, boolean available) {}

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
    }

    @Override
    public void onResume() {
        super.onResume();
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
                    InstalledApps installed = readInstalledApps(context);
                    PostTask.postTask(
                            TaskTraits.UI_DEFAULT,
                            () -> resolveInstalledApps(apps, installed, request));
                });
    }

    private void resolveInstalledApps(
            PreferenceCategory apps, InstalledApps installed, int request) {
        if (request != mAppsRequest) return;
        if (installed.webApksToVerify().isEmpty() || !installed.rows().isEmpty()) {
            showApps(apps, sortedApps(installed.rows()));
        } else {
            apps.removeAll();
            addListStatus(apps, R.string.argon_pwa_loading_apps);
        }
        verifyNextWebApk(new WeakReference<>(this), installed, request, 0);
    }

    private static void verifyNextWebApk(
            WeakReference<ArgonPwaAppearanceSettings> owner,
            InstalledApps installed,
            int request,
            int index) {
        ArgonPwaAppearanceSettings settings = owner.get();
        if (settings == null || request != settings.mAppsRequest) return;
        PreferenceCategory category = settings.mApps;
        if (category == null) return;
        if (index >= installed.webApksToVerify().size()) {
            if (installed.rows().isEmpty()) settings.showApps(category, List.of());
            return;
        }

        WebApkCandidate candidate = installed.webApksToVerify().get(index);
        WebApkIdentityServiceClient.checkBrowserBacksWebApkOnce(
                ContextUtils.getApplicationContext(),
                candidate.packageName(),
                (backsApp, host) -> {
                    ArgonPwaAppearanceSettings current = owner.get();
                    if (current == null || request != current.mAppsRequest) return;
                    PreferenceCategory apps = current.mApps;
                    if (apps == null) return;
                    if (updateWebApkHost(installed.rows(), candidate.app(), backsApp, host)) {
                        current.showApps(apps, sortedApps(installed.rows()));
                    }
                    PostTask.postTask(
                            TaskTraits.UI_DEFAULT,
                            () -> verifyNextWebApk(owner, installed, request, index + 1));
                });
    }

    private void showApps(PreferenceCategory apps, List<InstalledApp> installed) {
        apps.removeAll();
        if (installed.isEmpty()) {
            addListStatus(apps, R.string.argon_pwa_no_apps);
            return;
        }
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
        // The settings host caches card styles by row position.
        notifyPreferencesUpdated();
    }

    private void addListStatus(PreferenceCategory apps, @StringRes int title) {
        Preference status = new Preference(requireContext());
        status.setTitle(title);
        status.setSelectable(false);
        apps.addPreference(status);
        notifyPreferencesUpdated();
    }

    private static InstalledApps readInstalledApps(Context context) {
        Map<String, InstalledApp> apps = new LinkedHashMap<>();
        List<WebappDataStorage> storedApps = WebappRegistry.getInstance().readStoragesForSettings();
        addStandaloneShortcuts(context, storedApps, apps);
        return new InstalledApps(apps, addWebApkCandidates(context, storedApps, apps));
    }

    private static List<InstalledApp> sortedApps(Map<String, InstalledApp> apps) {
        List<InstalledApp> result = new ArrayList<>(apps.values());
        result.sort(
                Comparator.comparing(InstalledApp::name, String.CASE_INSENSITIVE_ORDER)
                        .thenComparing(InstalledApp::id));
        return result;
    }

    private static void addStandaloneShortcuts(
            Context context, List<WebappDataStorage> storedApps, Map<String, InstalledApp> apps) {
        PinnedShortcuts pins = getPinnedShortcuts(context);
        Set<String> enabledIds = new HashSet<>();
        Set<String> disabledIds = new HashSet<>();
        Map<String, InstalledApp> pinnedApps = new LinkedHashMap<>();
        for (ShortcutInfo shortcut : pins.entries()) {
            if (!shortcut.isEnabled()) {
                disabledIds.add(shortcut.getId());
                continue;
            }
            Intent intent = shortcut.getIntent();
            if (intent == null) {
                // The saved record can still describe a pin without intent details.
                enabledIds.add(shortcut.getId());
                continue;
            }
            String action = intent.getAction();
            if (!WebappLauncherActivity.ACTION_START_WEBAPP.equals(action)
                    && !WebappLauncherActivity.ACTION_START_SECURE_WEBAPP.equals(action)) {
                continue;
            }
            String id = WebappIntentUtils.getIdForHomescreenShortcut(intent);
            if (id == null || id.isEmpty()) continue;
            enabledIds.add(id);
            var label = shortcut.getShortLabel();
            recordApp(
                    pinnedApps,
                    id,
                    label == null ? "" : label.toString(),
                    WebappIntentUtils.getUrl(intent));
        }
        // Keep legacy broadcast installs visible. ShortcutManager can only report
        // on shortcuts that were created or observed through its API.
        for (WebappDataStorage storage : storedApps) {
            if (storage.getWebApkPackageName() != null) continue;
            String id = storage.getId();
            boolean pinned = enabledIds.contains(id);
            boolean disabled = disabledIds.contains(id);
            if (pinned || disabled) storage.markLauncherManagedShortcut();
            if (disabled || (pins.available() && !pinned && storage.isLauncherManagedShortcut())) {
                continue;
            }
            recordApp(apps, id, storage.getNameForSettings(), storage.getUrl());
        }
        pinnedApps.forEach(apps::putIfAbsent);
    }

    private static PinnedShortcuts getPinnedShortcuts(Context context) {
        ShortcutManager manager = context.getSystemService(ShortcutManager.class);
        if (manager != null) {
            try {
                return new PinnedShortcuts(manager.getPinnedShortcuts(), true);
            } catch (IllegalStateException e) {
                // The profile can be locked while Android is loading the shortcuts.
            }
        }
        return new PinnedShortcuts(List.of(), false);
    }

    @SuppressWarnings("QueryPermissionsNeeded")
    private static List<WebApkCandidate> addWebApkCandidates(
            Context context, List<WebappDataStorage> storedApps, Map<String, InstalledApp> apps) {
        Set<String> registeredPackages = new HashSet<>();
        for (WebappDataStorage storage : storedApps) {
            String packageName = storage.getWebApkPackageName();
            if (packageName != null) registeredPackages.add(packageName);
        }

        PackageManager packages = context.getPackageManager();
        String browserPackage = context.getPackageName();
        List<WebApkCandidate> candidates = new ArrayList<>();
        for (ApplicationInfo info : packages.getInstalledApplications(PackageManager.GET_META_DATA)) {
            if (!info.enabled || info.metaData == null) continue;
            String url = IntentUtils.safeGetString(info.metaData, WebApkMetaDataKeys.START_URL);
            if (url == null || url.isEmpty()) continue;
            if (!WebApkValidator.isValidWebApk(context, info.packageName)) continue;

            InstalledApp app =
                    createInstalledApp(
                            WebappIntentUtils.getIdForWebApkPackage(info.packageName),
                            info.loadLabel(packages).toString(),
                            url);
            if (app == null) continue;
            String host = IntentUtils.safeGetString(info.metaData, WebApkMetaDataKeys.RUNTIME_HOST);
            int shellVersion =
                    IntentUtils.safeGetInt(info.metaData, WebApkMetaDataKeys.SHELL_APK_VERSION, 0);
            // Keep known apps visible while querying the shell's actual host. The manifest
            // alone cannot describe apps rebound after an uninstall or a default browser change.
            if (browserPackage.equals(host) || registeredPackages.contains(info.packageName)) {
                apps.putIfAbsent(app.id(), app);
            }
            if (shellVersion >= FIRST_SHELL_WITH_IDENTITY_SERVICE) {
                candidates.add(new WebApkCandidate(info.packageName, app));
            }
        }
        return candidates;
    }

    private static boolean updateWebApkHost(
            Map<String, InstalledApp> apps, InstalledApp app, boolean backsApp, @Nullable String host) {
        if (backsApp) return apps.putIfAbsent(app.id(), app) == null;
        return host != null && apps.remove(app.id()) != null;
    }

    private static void recordApp(
            Map<String, InstalledApp> apps,
            @Nullable String id,
            String name,
            @Nullable String url) {
        InstalledApp app = createInstalledApp(id, name, url);
        if (app != null) apps.putIfAbsent(app.id(), app);
    }

    private static @Nullable InstalledApp createInstalledApp(
            @Nullable String id, String name, @Nullable String url) {
        if (id == null || id.isEmpty()) return null;
        String webUrl = url != null && UrlUtilities.isHttpOrHttps(new GURL(url)) ? url : "";
        if (name.isEmpty() && webUrl.isEmpty()) return null;
        String title = name.isEmpty() ? webUrl : name;
        return new InstalledApp(id, title, webUrl);
    }
}
