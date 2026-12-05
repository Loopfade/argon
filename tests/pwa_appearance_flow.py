"""Exercise the installed-app settings and the pinned renderer policy on the host."""

from pathlib import Path
import re
import subprocess
import tempfile

from android_upstream_regressions import methods
from apply_pwa_appearance import (
    JAVA_SOURCES, PERMISSIONS_JAVA, TITANIUM_CHROME_JAVA_SOURCES,
)
from test_exit_android_api import SETTINGS_API

FIXTURES = Path(__file__).resolve().parent / "fixtures/android"
CHROME = Path("chrome/android/java/src/org/chromium/chrome/browser")
TAB_UTILS = CHROME / "tab/TabUtils.java"
WEBAPP_ACTIVITY = CHROME / "webapps/WebappActivity.java"
WEBAPP_REGISTRY = CHROME / "webapps/WebappRegistry.java"
NIGHT_UTILS = Path(
    "chrome/browser/ui/android/night_mode/java/src/org/chromium/chrome/browser/night_mode"
    "/NightModeUtils.java"
)
SITE_BRIDGE = Path("components/browser_ui/site_settings/android/website_preference_bridge.cc")
COMPUTED_STYLE = Path("third_party/blink/renderer/core/style/computed_style.cc")


def verify_upstream(src):
    overlay = TITANIUM_CHROME_JAVA_SOURCES.parent
    declarations = re.compile(r"^(?:package|import) [^;]+;\n", re.MULTILINE)
    prefs = declarations.sub("", (src / overlay / JAVA_SOURCES[0]).read_text())
    prefs = prefs.replace("public final class ArgonPwaAppearance", "final class ArgonPwaAppearance")
    permissions = declarations.sub("", (src / overlay / PERMISSIONS_JAVA).read_text())
    permissions = permissions.replace("private static boolean isBlockedForWebContents(",
                                      "static boolean isBlockedForWebContents(")
    settings_api = declarations.sub("", (src / SETTINGS_API).read_text())
    settings_api = settings_api.replace("public interface SettingsFragment", "interface SettingsFragment")
    appearance_settings = overlay / JAVA_SOURCES[1]
    java = (FIXTURES / "PwaAppearanceFlow.java.in").read_text()
    java = java.replace("/* PREFERENCES */", prefs)
    java = java.replace("/* PERMISSIONS */", permissions)
    java = java.replace("/* SETTINGS_API */", settings_api)
    java = java.replace("/* TRANSITION */", methods(
        src, appearance_settings, "    public @AnimationType int getAnimationType(",
    ))
    java = java.replace("/* USER_AGENT */", methods(
        src, TAB_UTILS, "    static @Nullable WebappActivity getWebappActivity(",
        "    static int getEffectiveUserAgent(",
        "    static boolean shouldUseDesktopUserAgent(",
        "    public static void reconcileWebAppUserAgent(",
        "    public static void switchUserAgent(\n",
    ))
    java = java.replace("/* RESUME */", methods(
        src, WEBAPP_ACTIVITY, "    public void onResumeWithNative(",
    ))
    java = java.replace("/* THEME */", methods(
        src, NIGHT_UTILS, "    public interface ActivityThemeOverride",
        "    public static boolean isNightModeActiveForActivity(",
        "    public static boolean isAmoledActiveForActivity(",
        "    private static @ThemeType int getActivityThemeSetting(",
    ))

    cpp = (FIXTURES / "pwa_amoled.cc.in").read_text()
    cpp = cpp.replace("/* DARK_SETTING */", methods(
        src, SITE_BRIDGE, "static bool JNI_WebsitePreferenceBridge_IsAutoDarkeningAllowedInAmoled(",
    ))
    cpp = cpp.replace("/* COLOR_SCHEME */", methods(
        src, COMPUTED_STYLE, "void ComputedStyleBuilder::SetUsedColorScheme(",
    ))

    apps = (FIXTURES / "PwaInstalledAppsFlow.java.in").read_text()
    apps = apps.replace("/* REGISTRY */", methods(
        src, WEBAPP_REGISTRY, "    List<WebappDataStorage> readStoragesForSettings(",
    ))
    apps = apps.replace("/* APP_LIST */", methods(
        src, appearance_settings, "    private record InstalledApp(",
        "    private static List<InstalledApp> readInstalledApps(",
        "    private static List<ShortcutInfo> getPinnedShortcuts(",
        "    private static void addBoundWebApks(", "    private static void recordApp(",
    ))

    with tempfile.TemporaryDirectory(prefix="argon-pwa-appearance-") as directory:
        path = Path(directory)
        flow = path / "PwaAppearanceFlow.java"
        flow.write_text(java)
        subprocess.run(["java", "-ea", str(flow)], check=True)
        flow = path / "PwaInstalledAppsFlow.java"
        flow.write_text(apps)
        subprocess.run(["java", "-ea", str(flow)], check=True)
        policy = path / "pwa_amoled.cc"
        policy.write_text(cpp)
        binary = path / "pwa_amoled"
        subprocess.run(["c++", "-std=c++20", str(policy), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)
    return "PASS: PWA installed apps, settings transition, resume, permissions and AMOLED site rules"
