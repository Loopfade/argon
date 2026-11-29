#!/usr/bin/env python3
"""Apply PWA appearance after the Android theme and User-Agent overlays."""

import argparse
from pathlib import Path

from apply_dark_themes import replace_once, sections
from apply_scoped_ca import TITANIUM_CHROME_JAVA_SOURCES, TITANIUM_CHROME_RESOURCES

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches/argon-pwa-appearance.patch"
INPUT_PATHS = (*sections(PATCH.read_text()),
               TITANIUM_CHROME_JAVA_SOURCES, TITANIUM_CHROME_RESOURCES)
JAVA_SOURCES = (
    "java/src/org/chromium/chrome/browser/webapps/ArgonPwaAppearance.java",
    "java/src/org/chromium/chrome/browser/webapps/ArgonPwaAppearanceSettings.java",
)
RESOURCES = tuple(f"java/res/{locale}/argon_pwa_appearance.xml"
                  for locale in ("values", "values-ru"))


def apply(src: Path) -> None:
    writes = {}
    for path, hunks in sections(PATCH.read_text()).items():
        text = (src / path).read_text()
        for before, after in hunks:
            try:
                text = replace_once(text, before, after)
            except ValueError as error:
                raise ValueError(f"{path}: PWA appearance context changed") from error
        writes[src / path] = text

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
