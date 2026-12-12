#!/usr/bin/env python3
"""Make the shared Chromium Android site-search editor scrollable and readable."""

import argparse
from pathlib import Path
import xml.etree.ElementTree as ET

BASE = Path("chrome/browser/search_engines/android/java")
LAYOUT = BASE / "res/layout/site_search_dialog.xml"
COORDINATOR = BASE / (
    "src/org/chromium/chrome/browser/search_engines/settings/dialog/"
    "SiteSearchDialogCoordinator.java"
)
ANDROID = "{http://schemas.android.com/apk/res/android}"
FIELDS = ("name_input", "shortcut_input", "url_input")
SCROLL = ".with(ModalDialogProperties.WRAP_CUSTOM_VIEW_IN_SCROLLABLE, true)"
CUSTOM = ".with(ModalDialogProperties.CUSTOM_VIEW, customView)"


def patch_coordinator(source):
    if source.count(CUSTOM) != 1 or source.count("createAddEditDialogModel(") != 3:
        raise ValueError("Unexpected shared site-search add/edit coordinator")
    old = "                " + CUSTOM
    new = old + "\n                " + SCROLL
    if "WRAP_CUSTOM_VIEW_IN_SCROLLABLE" in source:
        if source.count("WRAP_CUSTOM_VIEW_IN_SCROLLABLE") != 1 or source.count(new) != 1:
            raise ValueError("Unexpected existing site-search scroll policy")
        return source
    if source.count(old) != 1:
        raise ValueError("Missing site-search custom view anchor")
    return source.replace(old, new)


def patch_layout(source):
    result = _transform_layout(source)
    try:
        ET.fromstring(result)
    except ET.ParseError as error:
        raise ValueError("Invalid patched site-search layout") from error
    return result


def _transform_layout(source):
    root = ET.fromstring(source)
    if root.tag != "LinearLayout" or root.get(ANDROID + "layout_height") != "wrap_content":
        raise ValueError("Site-search custom view must be a non-scrolling wrap-content layout")
    children = list(root)
    if len(children) != 3:
        raise ValueError("Unexpected site-search field count")
    for field, outer in zip(FIELDS, children, strict=True):
        if (outer.tag != "com.google.android.material.textfield.TextInputLayout"
                or outer.get(ANDROID + "id") != "@+id/" + field + "_layout"
                or outer.get(ANDROID + "layout_width") != "match_parent"
                or outer.get(ANDROID + "layout_height") != "wrap_content"
                or len(outer) != 1):
            raise ValueError("Unexpected site-search input layout: " + field)
        edit = outer[0]
        if (edit.tag != "com.google.android.material.textfield.TextInputEditText"
                or edit.get(ANDROID + "id") != "@+id/" + field
                or edit.get(ANDROID + "layout_height") != "wrap_content"
                or edit.get(ANDROID + "layout_width") != "match_parent"
                or edit.get(ANDROID + "singleLine") != "true"):
            raise ValueError("Unexpected site-search text field: " + field)
    if any(edit.get(ANDROID + "imeOptions") not in
           (None, "flagNoExtractUi|flagNoFullscreen") for outer in children for edit in outer):
        raise ValueError("Unexpected existing site-search IME options")
    # Keep URL as a single-line textUri editor, including literal %s,
    # horizontal cursor scrolling, validation and the existing error messages.
    # A minimum (not a fixed height) allows larger system font metrics.
    old = '            android:layout_height="wrap_content"\n            android:hint='
    sized = '            android:layout_height="wrap_content"\n            android:minHeight="48dp"\n            android:hint='
    # In landscape, an extract-mode IME can cover the entire modal and
    # leave UIAutomator reporting the underlying invisible EditText.
    # Request a non-fullscreen IME for these editors, not globally.
    new = ('            android:layout_height="wrap_content"\n'
           '            android:minHeight="48dp"\n'
           '            android:imeOptions="flagNoExtractUi|flagNoFullscreen"\n'
           '            android:hint=')
    padding = ('android:paddingStart="24dp"', 'android:paddingEnd="24dp"')
    patched_padding = tuple(item.replace("24dp", "16dp") for item in padding)
    if source.count(new) == 3 and all(source.count(p) == 1 for p in patched_padding):
        if source.count(old) or any(source.count(p) for p in padding):
            raise ValueError("Mixed site-search layout state")
        return source
    if source.count(sized) == 3 and not source.count(new) and all(
            source.count(p) == 1 for p in patched_padding):
        if source.count(old) or any(source.count(p) for p in padding):
            raise ValueError("Mixed site-search layout state")
        return source.replace(sized, new)
    if (source.count(old) != 3 or source.count(new) or source.count(sized)
            or any(source.count(p) != 1 for p in padding)):
        raise ValueError("Unexpected site-search field sizing anchors")
    for before, after in zip(padding, patched_padding, strict=True):
        source = source.replace(before, after)
    return source.replace(old, new)


def apply(root):
    layout, coordinator = root / LAYOUT, root / COORDINATOR
    # Validate both transformations before writing either one.
    layout_after = patch_layout(layout.read_text())
    coordinator_after = patch_coordinator(coordinator.read_text())
    layout.write_text(layout_after)
    coordinator.write_text(coordinator_after)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium-src", type=Path, required=True)
    apply(parser.parse_args().chromium_src)
