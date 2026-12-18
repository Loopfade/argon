"""Resolve the registered Argon search titles from the two exact APK source trees."""

import base64
import re
from xml.etree import ElementTree


RESOURCE_ROOT = "chromium_overlay/titanium/chromium_src/chrome/android/java/res"
CHROME_RESOURCE_ROOT = "chromium_overlay/chrome/android/java/res"
TITLES = {
    "pwa": ("argon_pwa_appearance.xml", "argon_pwa_settings"),
    "navigation": ("argon_external_navigation_strings.xml", "argon_external_title"),
    "media": ("argon_background_playback_strings.xml", "argon_background_title"),
    "ua": ("argon_user_agent_strings.xml", "argon_user_agent_title"),
    "ca": ("argon_certificate_domains_strings.xml", "argon_certificates_title"),
    "exit": ("argon_exit_strings.xml", "argon_exit_settings_title"),
    "about": ("argon_about_strings.xml", "argon_about_title"),
    "toolbar_pinning": ("argon_toolbar_pinning.xml", "argon_toolbar_always_visible"),
}
LOCALES = {"en-US": "values", "ru-RU": "values-ru"}
REGISTRATION = re.compile(r"SearchIndexProvider|addEntryForKey|app:keywords|"
                          r"android:title=.*@string/argon_", re.IGNORECASE)


def title_at(api, ref, path, name):
    entry = api(f"contents/{path}?ref={ref}")
    if entry.get("encoding") != "base64" or not entry.get("content") or entry.get("size", 0) > 131_072:
        raise ValueError(f"Недоступны локализованные ресурсы настроек {path}.")
    try:
        root = ElementTree.fromstring(base64.b64decode(entry["content"]))
    except ElementTree.ParseError as error:
        raise ValueError(f"Не удалось прочитать локализованные ресурсы настроек {path}.") from error
    value = root.find(f'./string[@name="{name}"]')
    return "".join(value.itertext()).strip() if value is not None else None


def resolve_search_upgrade(api, before, after, files):
    """Keep title changes separate from changes to descriptions, prompts and status text."""
    by_path = {row["filename"]: row for row in files}
    changes = []
    for key, (filename, name) in TITLES.items():
        root = CHROME_RESOURCE_ROOT if key == "toolbar_pinning" else RESOURCE_ROOT
        old, new = {}, {}
        for language, folder in LOCALES.items():
            path = f"{root}/{folder}/{filename}"
            row = by_path.get(path)
            if row:
                status = row.get("status")
                old[language] = None if status == "added" else title_at(api, before, path, name)
                new[language] = None if status == "removed" else title_at(api, after, path, name)
        if old != new:
            for language, folder in LOCALES.items():
                if language not in old:
                    path = f"{root}/{folder}/{filename}"
                    old[language] = new[language] = title_at(api, after, path, name)
            changes.append({"key": key, "before": old, "after": new})

    unmapped = []
    changed_names = {TITLES[change["key"]][1] for change in changes if all(change["after"].values())}
    for path, row in by_path.items():
        patch = row.get("patch")
        if not (path.startswith(("scripts/apply_", "patches/", "chromium_overlay/"))
                and path.endswith((".py", ".patch", ".java", ".xml"))):
            continue
        if ("/settings/search/" in path or "SearchIndexProvider" in path) and not patch:
            unmapped.append(path)
        for line in (patch or "").splitlines():
            if line.startswith(("+", "-")) and not line.startswith(("+++", "---")) and REGISTRATION.search(line):
                names = re.findall(r"(?:R\.string\.|@string/)(argon_\w+)", line)
                if not names or any(name not in changed_names for name in names):
                    unmapped.append(path)
                    break
    return {"changes": changes, "unmapped": sorted(set(unmapped))}
