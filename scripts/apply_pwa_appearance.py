#!/usr/bin/env python3
"""Apply PWA settings after the Android theme and User-Agent overlays."""

import argparse
from pathlib import Path

from apply_dark_themes import replace_once, sections
from apply_scoped_ca import (
    CHROME_ANDROID_GN, TITANIUM_CHROME_JAVA_SOURCES, TITANIUM_CHROME_RESOURCES,
)

ROOT = Path(__file__).resolve().parents[1]
PATCHES = tuple(ROOT / "patches" / f"argon-pwa-{name}.patch"
                for name in ("appearance", "permissions", "registry"))
INPUT_PATHS = tuple(dict.fromkeys(
    [path for patch in PATCHES for path in sections(patch.read_text())]
    + [TITANIUM_CHROME_JAVA_SOURCES, TITANIUM_CHROME_RESOURCES, CHROME_ANDROID_GN]
))
PERMISSIONS_JAVA = "java/src/org/chromium/chrome/browser/webapps/ArgonPwaPermissions.java"
JAVA_SOURCES = (
    "java/src/org/chromium/chrome/browser/webapps/ArgonPwaAppearance.java",
    "java/src/org/chromium/chrome/browser/webapps/ArgonPwaAppearanceSettings.java",
    PERMISSIONS_JAVA,
)
RESOURCES = tuple(f"java/res/{locale}/argon_pwa_appearance.xml"
                  for locale in ("values", "values-ru"))


def apply(src: Path) -> None:
    writes = {}
    for patch in PATCHES:
        for path, hunks in sections(patch.read_text()).items():
            output = src / path
            text = writes[output] if output in writes else output.read_text()
            for before, after in hunks:
                try:
                    text = replace_once(text, before, after)
                except ValueError as error:
                    raise ValueError(f"{path}: {patch.name} context changed") from error
            writes[output] = text

    for catalog, entries, anchor in (
        (TITANIUM_CHROME_JAVA_SOURCES, JAVA_SOURCES,
         "java/src/org/chromium/chrome/browser/settings/search/SearchIndexProviderHooks.java"),
        (TITANIUM_CHROME_RESOURCES, RESOURCES, "java/res/xml/privacy_preferences_ext.xml"),
    ):
        anchor = f'  "{anchor}",'
        output = src / catalog
        writes[output] = replace_once(
            output.read_text(), anchor,
            "\n".join([*(f'  "{path}",' for path in entries), anchor]),
        )

    jni_source = TITANIUM_CHROME_JAVA_SOURCES.parent / PERMISSIONS_JAVA
    jni_catalog = src / CHROME_ANDROID_GN
    jni_anchor = '  generate_jni("chrome_jni_headers") {\n    sources = ['
    writes[jni_catalog] = replace_once(
        jni_catalog.read_text(), jni_anchor, jni_anchor + f'\n      "//{jni_source}",',
    )

    for name in (*JAVA_SOURCES, *RESOURCES):
        path = TITANIUM_CHROME_JAVA_SOURCES.parent / name
        overlay = (ROOT / "chromium_overlay" / path).read_text()
        output = src / path
        if output.exists() and output.read_text() != overlay:
            raise ValueError(f"Unexpected content at {path}")
        writes[output] = overlay

    for path, source in writes.items():
        if path.exists() and path.read_text() == source:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium-src", type=Path, required=True)
    apply(parser.parse_args().chromium_src)
