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
COORDINATOR_TEST = BASE.parent / (
    "junit/src/org/chromium/chrome/browser/search_engines/settings/dialog/"
    "SiteSearchDialogCoordinatorUnitTest.java"
)
ANDROID = "{http://schemas.android.com/apk/res/android}"
FIELDS = ("name_input", "shortcut_input", "url_input")
SCROLL = ".with(ModalDialogProperties.WRAP_CUSTOM_VIEW_IN_SCROLLABLE, true)"
TITLE_SCROLL = ".with(ModalDialogProperties.TITLE_SCROLLABLE, true)"
CUSTOM = ".with(ModalDialogProperties.CUSTOM_VIEW, customView)"


TITLE_ID = "site_search_dialog_title"
TITLE_REF = "R.id." + TITLE_ID
TITLE_BIND = (
    "        ((TextView) customView.findViewById(R.id.site_search_dialog_title))\n"
    "                .setText(titleResId);\n"
    "        ViewCompat.setAccessibilityPaneTitle(customView, mContext.getString(titleResId));\n"
)
COORDINATOR_IMPORTS = (
    "import android.view.View;\n"
    "import android.widget.TextView;\n\n"
    "import androidx.core.view.ViewCompat;"
)
TITLE_HEADER = """
    <TextView
        android:id="@+id/site_search_dialog_title"
        android:layout_width="match_parent"
        android:layout_height="wrap_content"
        android:layout_marginStart="8dp"
        android:layout_marginEnd="8dp"
        android:layout_marginBottom="20dp"
        android:accessibilityHeading="true"
        android:textAppearance="@style/TextAppearance.AlertDialogTitleStyle"
        android:textAlignment="viewStart" />
"""
FIRST_FIELD = '\n    <com.google.android.material.textfield.TextInputLayout\n        android:id="@+id/name_input_layout"'


def _replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("Unexpected site-search anchor: " + old[:80])
    return source.replace(old, new)


def patch_coordinator(source):
    if source.count(CUSTOM) != 1 or source.count("createAddEditDialogModel(") != 3:
        raise ValueError("Unexpected shared site-search add/edit coordinator")
    # Chromium M159 has two independent, equally weighted ScrollViews:
    # modal_dialog_title_scroll_view and modal_dialog_scroll_view. In the
    # resized landscape window the former steals half the editor viewport.
    # Place the localized heading inside the existing custom body, keeping
    # the standard fixed actions, mediator, validation and removal model.
    signature = "            int positiveButtonResId) {\n"
    old_title = "                .with(ModalDialogProperties.TITLE, mContext.getString(titleResId))\n"
    custom = "                " + CUSTOM
    scroll_only = custom + "\n                " + SCROLL
    if TITLE_REF in source:
        if (source.count(TITLE_REF) != 1 or source.count(signature + TITLE_BIND) != 1
                or source.count(COORDINATOR_IMPORTS) != 1
                or source.count(scroll_only) != 1
                or source.count("WRAP_CUSTOM_VIEW_IN_SCROLLABLE") != 1
                or "TITLE_SCROLLABLE" in source or old_title in source):
            raise ValueError("Unexpected existing unified site-search heading")
        return source
    if "ViewCompat" in source or "import android.widget.TextView;" in source:
        raise ValueError("Unexpected existing site-search heading imports")
    variants = (
        (old_title + scroll_only + "\n                " + TITLE_SCROLL, 1, 1),
        (old_title + scroll_only, 1, 0),
        (old_title + custom, 0, 0),
    )
    for old, wrap_count, title_count in variants:
        if (source.count(old) == 1
                and source.count("WRAP_CUSTOM_VIEW_IN_SCROLLABLE") == wrap_count
                and source.count("TITLE_SCROLLABLE") == title_count):
            source = _replace_once(source, old, scroll_only)
            source = _replace_once(source, "import android.view.View;", COORDINATOR_IMPORTS)
            return _replace_once(source, signature, signature + TITLE_BIND)
    raise ValueError("Unexpected existing site-search scroll policy")


def patch_coordinator_test(source):
    # Keep upstream's add/edit title assertions, but assert the actual visible
    # heading and accessible pane instead of a separate native modal title.
    expected = []
    for mode in ("add", "edit"):
        title = "mContext.getString(R.string.site_search_dialog_title_" + mode + ")"
        old = (
            "        // Title\n"
            "        assertEquals(\n"
            "                " + title + ",\n"
            "                dialogModel.get(ModalDialogProperties.TITLE));"
        )
        new = (
            "        // Title shares the editor scroll area rather than a second ScrollView.\n"
            "        assertNull(dialogModel.get(ModalDialogProperties.TITLE));\n"
            "        assertFalse(dialogModel.get(ModalDialogProperties.TITLE_SCROLLABLE));\n"
            "        assertTrue(dialogModel.get(ModalDialogProperties.WRAP_CUSTOM_VIEW_IN_SCROLLABLE));\n"
            "        TextView title = dialogModel.get(ModalDialogProperties.CUSTOM_VIEW)\n"
            "                .findViewById(R.id.site_search_dialog_title);\n"
            "        assertEquals(" + title + ", title.getText().toString());\n"
            "        assertEquals(" + title + ",\n"
            "                ViewCompat.getAccessibilityPaneTitle(\n"
            "                        dialogModel.get(ModalDialogProperties.CUSTOM_VIEW)));"
        )
        expected.append((old, new))
    imports = (
        ("import static org.junit.Assert.assertNotNull;",
         "import static org.junit.Assert.assertNotNull;\nimport static org.junit.Assert.assertNull;"),
        ("import android.widget.EditText;",
         "import android.widget.EditText;\nimport android.widget.TextView;\n\nimport androidx.core.view.ViewCompat;"),
    )
    if TITLE_REF in source:
        if (source.count(TITLE_REF) != 2 or any(source.count(new) != 1 for _, new in expected)
                or any(source.count(new) != 1 for _, new in imports)):
            raise ValueError("Unexpected existing site-search coordinator assertions")
        return source
    for old, new in imports + tuple(expected):
        source = _replace_once(source, old, new)
    return source


def patch_layout(source):
    if TITLE_ID in source:
        if (source.count(TITLE_ID) != 1
                or source.count(TITLE_HEADER + FIRST_FIELD) != 1):
            raise ValueError("Unexpected existing site-search title header")
        source = _replace_once(source, TITLE_HEADER, "")
    result = _transform_layout(source)
    result = _replace_once(result, FIRST_FIELD, TITLE_HEADER + FIRST_FIELD)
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
    coordinator_test = root / COORDINATOR_TEST
    # Validate all transformations before writing any file.
    layout_after = patch_layout(layout.read_text())
    coordinator_after = patch_coordinator(coordinator.read_text())
    test_after = patch_coordinator_test(coordinator_test.read_text())
    layout.write_text(layout_after)
    coordinator.write_text(coordinator_after)
    coordinator_test.write_text(test_after)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium-src", type=Path, required=True)
    apply(parser.parse_args().chromium_src)
