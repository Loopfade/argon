"""Native Chromium site-search dialogs: geometry and rendered text, not WebUI."""
import re
import time

from android_adapter import ExpectationFailed, Unavailable, bounds, expect, preserving_cleanup
from android_settings import locale
from android_native_fields import (configure_display, field_render_errors, field_value, fill_native,
                                   ink_metrics, read_field, restore_display, sample_field, snapshot_display)

ADD_TITLE = r"Add site search|Добавить поиск по сайту"
EDIT_TITLE = r"Edit site search|Настроить поиск по сайту|Изменить поиск по сайту"
MANAGE = r"Manage search engines and site search|Manage search engines|Управление поисковыми системами и поиском по сайту|Управление поисковыми системами"
ADD = r"Add site|Add site search|Добавить сайт|Добавить поиск по сайту"
URL = "https://example.org/search?source=argon-regression&query=%s&view=long"
PREFIX = "https://example.org"


FIELD_IDS = ("name_input", "shortcut_input", "url_input")
# Pairwise coverage, not an exhaustive cross-product. All profiles use the
# installed APK, not a Playwright viewport or an artificial layout.
PROFILES = (
    ("ru", "1.0", "light", "normal"),
    ("en", "1.0", "dark", "normal"),
    ("ru", "1.3", "dark", "narrow"),
    ("en", "1.3", "light", "narrow"),
    ("ru", "1.0", "dark", "landscape"),
    ("en", "1.3", "light", "landscape"),
)


def ink_height(frame, rect):
    return ink_metrics(frame, rect)["ink_px"]


def layout_errors(rects, ink, dp, *, compare_positions=True):
    """Compare URL against sibling controls and a same-prefix rendered reference."""
    if len(rects) != 3 or len(ink) != 3 or dp <= 0:
        raise ValueError("Invalid site-search geometry")
    name, shortcut, url = rects
    widths = [r-l for l,t,r,b in rects]
    heights = [b-t for l,t,r,b in rects]
    failures = []
    if widths[2] < .90 * min(widths[:2]):
        failures.append("URL заметно уже соседних полей")
    if heights[2] < .85 * min(heights[:2]) or heights[2]/dp < 24:
        failures.append("Недостаточная высота URL-поля")
    if ink[0] < 5*dp:
        raise Unavailable("Не подтверждён видимый контрольный текст имени.")
    if ink[2] < .80*ink[0]:
        failures.append("Видимая высота глифов URL меньше контрольного текста")
    if compare_positions and not (name[3] <= shortcut[1] and shortcut[3] <= url[1]):
        failures.append("Поля перекрывают друг друга")
    return failures


def measure(a, label, values, theme):
    # Individual focused samples also work for scrollable landscape dialogs.
    # Relative width, height and glyph sizes are still compared at the same
    # density; only simultaneous rectangles may be used for overlap checks.
    samples = [sample_field(a, resource, value, label + "-" + resource)
               for resource, value in zip(FIELD_IDS, values, strict=True)]
    dp = samples[0]["density"]
    if any(row["density"] != dp for row in samples):
        raise Unavailable("Плотность изменилась во время измерения диалога.")
    rects = [row["bounds"] for row in samples]
    ink = [row["ink_px"] for row in samples]
    errors = layout_errors(rects, ink, dp, compare_positions=False)
    for resource, row in zip(FIELD_IDS, samples, strict=True):
        errors.extend(resource + ": " + error for error in field_render_errors(row, theme))
    tree = a.tree()
    visible = [a.matches(tree, resource=resource, kind="EditText") for resource in FIELD_IDS]
    if all(len(nodes) == 1 for nodes in visible):
        positions = [bounds(nodes[0]) for nodes in visible]
        if not (positions[0][3] <= positions[1][1] and positions[1][3] <= positions[2][1]):
            errors.append("Поля перекрывают друг друга в одном кадре")
    # Reach both real action buttons even if the dialog has to scroll.
    for resource in ("negative_button", "positive_button"):
        node = a.find(resource=resource, scroll=True)
        expect(node.get("enabled") == "true", "Кнопка диалога недоступна после корректного заполнения: " + resource)
    a.capture(label + "-actions")
    a.observe(label + "-metrics", {"fields": samples, "errors": errors})
    return [label + ": " + error for error in errors], samples[2]


def measure_keyboard(a, label, value, theme, reference):
    try:
        sample = sample_field(a, "url_input", value, label + "-keyboard", keyboard=True)
        return [label + ": " + error for error in field_render_errors(sample, theme, reference=reference)]
    finally:
        a.hide_keyboard()
        a.wait_keyboard_hidden()


def open_list(a):
    a.settings()
    manage = a.find(MANAGE, scroll=True, required=False)
    if manage is None:
        a.tap(r"Search engine|Поисковая система", scroll=True)
        manage = a.find(MANAGE, scroll=True)
    a.tap_node(manage)


def open_edit(a, name):
    a.find(re.escape(name), scroll=True)
    tree = a.tree()
    parents = {child: parent for parent in tree.iter() for child in parent}
    matches = a.matches(tree, re.escape(name))
    if len(matches) != 1:
        raise Unavailable("Не подтверждена единственная добавленная запись поиска.")
    row = matches[0]
    for _ in range(5):
        buttons = [n for n in row.iter("node") if bounds(n) and n.get("clickable") == "true"
                   and re.search(r"more|menu|overflow|действи|ещ[её]", " ".join(
                       n.get(k, "") for k in ("resource-id", "content-desc")), re.I)]
        if len(buttons) == 1:
            a.tap_node(buttons[0])
            a.tap(r"Edit|Изменить|Настроить")
            a.find(EDIT_TITLE)
            return
        if row not in parents:
            break
        row = parents[row]
    raise Unavailable("Не найдено меню действий именно добавленной записи поиска.")


def site_search_dialogs(a):
    errors, unavailable, matrix = [], [], []
    original = snapshot_display(a)
    def cleanup():
        # Locale recreation and profile reset can change the applied rotation.
        # Verify the display only after the final activity has been stopped.
        try:
            try:
                locale(a, "", relaunch=False)
            finally:
                a.disconnect_devtools()
                a.run.reset_test_profile()
        finally:
            restore_display(a, original)

    with preserving_cleanup(a, "site-search", cleanup):
        for index, profile in enumerate(PROFILES):
            lang, scale, theme, viewport = profile
            label = f"site-search-{lang}-{scale.replace('.', '-')}-{theme}-{viewport}"
            error_start, unknown_start = len(errors), len(unavailable)
            completed = False
            try:
                a.observe(label + "-display", configure_display(a, profile))
                a.step(1 if index == 0 else 3)
                open_list(a)
                a.tap(ADD, scroll=True)
                a.find(ADD_TITLE)
                a.hide_keyboard()
                a.wait_keyboard_hidden()
                for resource in FIELD_IDS:
                    read_field(a, resource, scroll=True, label=label + "-add-empty")
                a.capture(label + "-add-empty")
                # Same prefix as URL for the glyph comparison; the constrained
                # viewport configurations exercise a longer name as well.
                name = PREFIX + f" {index}" + (" Regression very long search name" if viewport != "normal" else "")
                values = (name, f"argonqa{index}", URL)
                for resource, value in zip(FIELD_IDS, values, strict=True):
                    fill_native(a, resource, value, label + "-add-" + resource)
                    # Verify every input is still accessible after each IME
                    # transition. Do not equate a missing non-scrollable
                    # field with an automation timeout.
                    for candidate in FIELD_IDS:
                        read_field(a, candidate, scroll=True, label=label + "-after-" + resource)
                found, reference = measure(a, label + "-add", values, theme)
                errors.extend(found)
                try:
                    errors.extend(measure_keyboard(a, label + "-add", URL, theme, reference))
                except Unavailable as error:
                    unavailable.append(label + "-add-keyboard: " + str(error))
                a.tap(resource="positive_button", scroll=True)
                a.step(2 if index == 0 else 3)
                open_edit(a, name)
                expect(field_value(read_field(a, "url_input", scroll=True, label=label + "-edit")) == URL,
                       "Сохранённый URL не совпал с введённым.")
                found, reference = measure(a, label + "-edit", values, theme)
                errors.extend(found)
                try:
                    errors.extend(measure_keyboard(a, label + "-edit", URL, theme, reference))
                except Unavailable as error:
                    unavailable.append(label + "-edit-keyboard: " + str(error))
                edited_url = URL + "&edited=1"
                fill_native(a, "url_input", edited_url, label + "-edited-url")
                a.tap(resource="positive_button", scroll=True)
                open_edit(a, name)
                expect(field_value(read_field(a, "url_input", scroll=True, label=label + "-edit-saved")) == edited_url,
                       "Изменённый URL не сохранился после повторного открытия.")
                found, _ = measure(a, label + "-edit-saved", (*values[:2], edited_url), theme)
                errors.extend(found)
                a.tap(resource="negative_button", scroll=True)
                completed = True
            except (Unavailable, ExpectationFailed) as error:
                (unavailable if isinstance(error, Unavailable) else errors).append(label + ": " + str(error))
                a.capture(label + "-incomplete")
            finally:
                row_errors, row_unknown = errors[error_start:], unavailable[unknown_start:]
                matrix.append({"profile": list(profile), "completed": completed,
                               "status": "FAIL" if row_errors else
                               "NOT_RUN" if row_unknown or not completed else "PASS",
                               "errors": row_errors, "unverified": row_unknown})
                a.observe("site-search-matrix", matrix)
                # Restore device-wide settings before preparing the next
                # disposable profile, including when a configuration failed.
                if index + 1 < len(PROFILES):
                    restore_display(a, original)
                    a.prepare()
    expect(not errors, "; ".join(errors))
    if unavailable:
        raise Unavailable("Не все конфигурации SEARCH-004 подтверждены: " + "; ".join(unavailable))
    return "Проверены оба нативных диалога, точный URL, глифы, контраст, IME и шесть конфигураций RU/EN, тем, шрифтов и viewport."
