"""Apply the measured native-input regression oracle to other Argon editors."""
from android_adapter import ExpectationFailed, Unavailable, expect
from android_home import bookmark_menu, native_add, open_native_bookmarks, present
from android_native_fields import (configure_display, field_render_errors, fill_native, resource_id,
                                   restore_display, sample_field, snapshot_display)
from android_settings import locale, settings_page, switch


DOMAIN = "long.example.org.regression-sample-long-name.example.org"
URL = "https://example.org/regression/very-long-path?source=argon&value=1234567890#fragment"
UA = "ArgonVisualTest/1.0 (Android 15; Regression long custom User-Agent field) Example/123.0"


def only_field(a):
    a.find(kind="EditText")
    tree = a.tree()
    nodes = a.matches(tree, kind="EditText")
    if len(nodes) != 1:
        raise Unavailable("Не подтверждено единственное поле открытого редактора.")
    return resource_id(nodes[0], tree, containers=("custom",))


def open_domain(a, kind):
    settings_page(a, kind)
    if kind == "media":
        switch(a, r"Enable feature|Включить функцию", True)
    if kind == "ca":
        a.tap(r"Add domain|Добавить домен", scroll=True)
    else:
        a.tap(r"Add site|Добавить сайт", scroll=True)
        a.tap(r"Site domain|Домен сайта" if kind == "media" else r"Site or link|Сайт или ссылка", scroll=True)
    return [(only_field(a), "long.example.org", DOMAIN)]


def open_ua(a):
    settings_page(a, "ua")
    a.tap(r"Custom User-Agent|Свой User-Agent")
    return [(only_field(a), "ArgonVisualTest/1.0", UA)]


def open_bookmark(a):
    # Create one reserved-URL bookmark without navigating to it, then use
    # the native bookmark manager, not the WebUI editor.
    title, url = "Regression bookmark control", "https://example.org/"
    a.home()
    native_add(a, title, url)
    if present(a, "#edit-done"):
        a.web_click("#edit-done")
    open_native_bookmarks(a)
    bookmark_menu(a, title)
    a.tap(r"Edit|Edit bookmark|Изменить|Изменить закладку")
    a.find(kind="EditText")
    tree = a.tree()
    nodes = a.matches(tree, kind="EditText")
    by_text = {node.get("text"): node for node in nodes}
    if len(nodes) != 2 or set(by_text) != {title, url}:
        raise Unavailable("Нативный редактор не показал известные имя и URL закладки.")
    return [(resource_id(by_text[title], tree, containers=("title_text",)), "Regression bookmark", "Regression bookmark with a very long descriptive name"),
            (resource_id(by_text[url], tree, containers=("url_text",)), "https://example.org", URL)]


EDITORS = (
    ("ca", lambda a: open_domain(a, "ca")),
    ("navigation", lambda a: open_domain(a, "navigation")),
    ("media", lambda a: open_domain(a, "media")),
    ("user-agent", open_ua),
    ("bookmark", open_bookmark),
)
PROFILES = (("en", "1.0", "light", "normal"), ("ru", "1.3", "dark", "narrow"))


def field_evidence_label(label, resource):
    return label + "-" + ("container-" + resource[1:] if resource.startswith("@") else resource)


def editor_case(a):
    original = snapshot_display(a)
    failures, incomplete, results = [], [], []
    try:
        for profile in PROFILES:
            for name, open_editor in EDITORS:
                label = "dialog-" + name + "-" + profile[0] + "-" + profile[2]
                errors, unknown = [], []
                completed = False
                try:
                    a.step(1 if profile[0] == "en" else 2)
                    a.observe(label + "-display", configure_display(a, profile))
                    fields = open_editor(a)
                    for resource, short, long in fields:
                        # Container selectors start with @, which is not an allowed snapshot label.
                        prefix = field_evidence_label(label, resource)
                        fill_native(a, resource, short, prefix + "-short")
                        reference = sample_field(a, resource, short, prefix + "-short")
                        errors.extend(field_render_errors(reference, profile[2]))
                        fill_native(a, resource, long, prefix + "-long")
                        measured = sample_field(a, resource, long, prefix + "-long")
                        errors.extend(field_render_errors(measured, profile[2], reference=reference))
                        try:
                            active = sample_field(a, resource, long, prefix + "-ime", keyboard=True)
                            errors.extend(field_render_errors(active, profile[2], reference=measured))
                        except Unavailable as error:
                            unknown.append(str(error))
                        finally:
                            a.hide_keyboard()
                            a.wait_keyboard_hidden()
                    # Do not commit any changed rules, user-agent or bookmark
                    # edits. The runner clears only its disposable profile.
                    completed = True
                except ExpectationFailed as error:
                    errors.append(str(error))
                except Unavailable as error:
                    unknown.append(str(error))
                finally:
                    if errors or unknown:
                        a.capture(label + "-incomplete")
                    status = "FAIL" if errors else "NOT_RUN" if unknown or not completed else "PASS"
                    results.append({"editor": name, "profile": list(profile), "status": status,
                                    "errors": errors, "unverified": unknown})
                    a.observe("native-editor-matrix", results)
                    failures.extend(label + ": " + error for error in errors)
                    incomplete.extend(label + ": " + error for error in unknown)
                    restore_display(a, original)
                    a.prepare()
    finally:
        restore_display(a, original)
        locale(a, "")
    expect(not failures, "; ".join(failures))
    if incomplete:
        raise Unavailable("Не все нативные редакторы подтверждены: " + "; ".join(incomplete))
    return "Пять нативных редакторов: фактический текст, размеры, глифы, контраст и IME в двух конфигурациях."
