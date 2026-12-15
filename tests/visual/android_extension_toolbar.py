"""Native toolbar stress with local, permission-free extension action fixtures."""
import json
import re
import time
from itertools import combinations

from android_adapter import APP, Unavailable, bounds, expect
from android_home import (HOME_READY, configure_home_plus, foreground_fixture,
                          home_toolbar_reference, record_home_toolbar)
from android_native_fields import density, snapshot_display, restore_display, fill_native, sample_field
from android_omnibox import position_matches, select_position
from android_theme import decode_frame, frame_png, theme_settings
from ua_fixture import Fixture


COUNTS = (0, 1, 3, 5, 10)
# Four representative stress profiles, not exhaustive pairwise coverage; repeat in both positions.
DISPLAY_PROFILES = ((320, "portrait", "light", "1.0"),
                    (360, "portrait", "dark", "1.3"),
                    (412, "portrait", "dark_amoled", "1.0"),
                    (600, "landscape", "system_default", "1.3"))
PIN = r"Pin(?: to toolbar)?|Закрепить(?: на панели инструментов)?"
UNPIN = r"Unpin(?: from toolbar)?|Открепить(?: от панели инструментов)?"
MANAGER = "document.querySelector('extensions-manager')?.shadowRoot"


def layout_errors(rects, size, dp, *, focused=False):
    """Minimum usable widths are explicit regression thresholds, not upstream dimensions."""
    errors = []
    w, h = size
    minimum = 96 if focused else 48
    for name, (l, t, r, b) in rects.items():
        if not (0 <= l < r <= w and 0 <= t < b <= h):
            errors.append(name + ": clipped or outside the screen")
    bar = rects.get("url_bar")
    if bar and ((bar[2] - bar[0])/dp < minimum or (bar[3] - bar[1])/dp < 24):
        errors.append("url_bar: insufficient useful input area")
    for (name, a), (other, b) in combinations(rects.items(), 2):
        if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
            errors.append(name + " overlaps " + other)
    return errors


def open_menu(a):
    if not a.tap(resource="extensions_menu_button", required=False):
        a.open_menu()
        a.tap(r"Extensions|Расширения|Extensions menu|Меню расширений", scroll=True)
        a.tap(r"Open extensions menu|Открыть меню расширений|Extensions menu|Меню расширений",
              required=False)
    a.find(resource="extensions_menu_item_title")


def close_menu(a):
    for _ in range(3):
        if not a.matches(a.tree(), resource="extensions_menu_item_title"):
            break
        a.key("KEYCODE_BACK")
    if a.matches(a.tree(), resource="extensions_menu_item_title"):
        raise Unavailable("Не подтверждено закрытие меню расширений.")
    a.browser_toolbar()


def open_context(a, name):
    open_menu(a)
    a.find(re.escape(name), resource="extensions_menu_item_title", scroll=True)
    tree = a.tree()
    title = a.matches(tree, re.escape(name), resource="extensions_menu_item_title")
    if len(title) != 1:
        raise Unavailable("Не подтверждена уникальная строка расширения " + name)
    parents = {child: parent for parent in tree.iter() for child in parent}
    node = title[0]
    while node in parents:
        node = parents[node]
        buttons = a.matches(node, resource="extensions_menu_item_context_menu")
        if len(buttons) == 1 and len(a.matches(node, resource="extensions_menu_item_title")) == 1:
            a.tap_node(buttons[0])
            return
    raise Unavailable("Не найдено контекстное действие расширения " + name)


def pin_state(a):
    pin = a.find(PIN, required=False)
    unpin = a.find(UNPIN, required=False)
    if (pin is None) == (unpin is None):
        raise Unavailable("Контекстное меню не подтверждает состояние закрепления.")
    return unpin is not None


def set_pin(a, name, wanted, *, change=True):
    open_context(a, name)
    actual = pin_state(a)
    if change and actual != wanted:
        a.tap(UNPIN if actual else PIN)
        close_menu(a)
        open_context(a, name)
        actual = pin_state(a)
    a.key("KEYCODE_BACK")
    close_menu(a)
    expect(actual == wanted, "Состояние закрепления не соответствует ожидаемому: " + name, 1)


def install_fixture(a, number):
    name = f"Argon pin fixture {number:02}"
    marker = f"Argon popup {number:02}"
    directory = f"argon-EXT-005-{a.run.toolbar_position}-{number:02}"
    remote = "/sdcard/Download/" + directory
    local = a.folder / directory
    local.mkdir(parents=True, exist_ok=True)
    a.shell("mkdir", "-p", remote)
    manifest = {"manifest_version": 3, "name": name, "version": "1.0",
                "action": {"default_title": name, "default_popup": "popup.html"}}
    for filename, value in (("manifest.json", json.dumps(manifest)),
                            ("popup.html", f"<!doctype html><title>{marker}</title><p>{marker}</p>")):
        path = local / filename
        path.write_text(value, encoding="utf-8")
        a.adb("push", str(path), remote + "/" + filename)
    a.navigate("chrome://extensions/")
    a.wait_web("location.href === 'chrome://extensions/' && !!" + MANAGER)
    toolbar = MANAGER + ".querySelector('extensions-toolbar').shadowRoot"
    a.evaluate(f"if (!{toolbar}.querySelector('#devMode').checked) {toolbar}.querySelector('#devMode').click(); true")
    a.wait_web(f"!!{toolbar}.querySelector('#loadUnpacked:not([hidden])')?.getClientRects().length")
    a.evaluate(f"{toolbar}.querySelector('#loadUnpacked').click()")
    a.tap(r"Download|Downloads|Загрузки", required=False)
    a.tap(re.escape(directory), scroll=True)
    a.tap(r"Use this folder|Использовать эту папку")
    a.tap(r"Allow|Разрешить", required=False)
    card = (f"Array.from({MANAGER}?.querySelector('extensions-item-list')?.shadowRoot"
            "?.querySelectorAll('extensions-item') ?? [])"
            f".find(item => item.data?.name === {json.dumps(name)})")
    item = a.wait_web(f"({card})?.data && ({{id:({card}).data.id, state:({card}).data.state}})")
    expect(item["state"] == "ENABLED", "Фикстура расширения не активирована: " + name, 1)
    return {"name": name, "id": item["id"], "marker": marker, "card": card, "remote": remote}


def geometry(a, label, names, *, focused=False):
    tree = a.tree()
    frame = decode_frame(a.adb("exec-out", "screencap"))
    rects = {}
    controls = ("url_bar",) if focused else ("url_bar", "menu_button", "tab_switcher_button",
                                             "optional_toolbar_button")
    for resource in (*controls, "extensions_menu_button"):
        nodes = a.matches(tree, resource=resource)
        if not nodes:
            if resource in controls:
                a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
                expect(False, "Недоступен элемент панели " + resource, 2)
            continue
        rects[resource] = bounds(nodes[-1])
    visible = []
    for node in tree.iter("node"):
        name = node.get("content-desc", "")
        if name in names and node.get("package") == APP and bounds(node):
            rects[name] = bounds(node)
            visible.append(name)
    a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    dp = density(a)
    a.observe(label + "-geometry", {"screen": frame[:2], "density": dp,
                                    "rects": rects, "visible": visible, "focused": focused})
    errors = layout_errors(rects, frame[:2], dp, focused=focused)
    expect(not errors, label + ": " + "; ".join(errors), 2)
    if not focused:
        expect(position_matches(rects["menu_button"], frame[:2], a.run.toolbar_position),
               "Панель сайта переместилась вопреки настройке.", 2)
    return (rects["url_bar"][2] - rects["url_bar"][0])/dp, set(visible)


def input_check(a, url, label, names):
    # Long text is a local fixture URL, never transmitted to an external site.
    draft = url + "?draft=abcdefghijklmnopqrstuvwxyz0123456789"
    a.tap(resource="url_bar")
    fill_native(a, "url_bar", draft, label)
    geometry(a, label + "-focused", names, focused=True)
    sample = sample_field(a, "url_bar", draft, label + "-text")
    expect(sample["ink_px"] >= 5*sample["density"] and sample["contrast"] >= 3,
           "Отрисовка введённого адреса недостаточно различима: " + label, 2)
    # A same-URL wait can succeed on the old document before Enter is handled.
    # Submit a distinct local address and require a new document generation.
    destination = url + "?submitted=" + str(time.monotonic_ns())
    before = a.evaluate("performance.timeOrigin")
    if not isinstance(before, (int, float)):
        raise Unavailable("Не подтверждено исходное поколение документа.")
    field = a.find(resource="url_bar", kind="EditText")
    a.replace_text(field, destination)
    expect(a.find(resource="url_bar", kind="EditText").get("text") == destination,
           "Не удалось отредактировать адрес после заполнения панели.", 2)
    a.key("KEYCODE_ENTER")
    a.use_tab(None)
    a.wait_web(f"location.href === {json.dumps(destination)} && document.visibilityState === 'visible'"
               f" && performance.timeOrigin !== {json.dumps(before)} && document.readyState === 'complete'")
    a.wait_keyboard_hidden()


def popup(a, item, visible):
    if item["name"] in visible:
        a.tap(re.escape(item["name"]))
    else:
        open_menu(a)
        a.tap(re.escape(item["name"]), resource="extensions_menu_item_title", scroll=True)
    if a.find(re.escape(item["marker"]), required=False) is None:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            page = next((tab for tab in a.tabs() if tab["url"] ==
                         f"chrome-extension://{item['id']}/popup.html"), None)
            if page:
                a.use_tab(page["id"])
                if a.evaluate("document.body?.textContent.trim()") == item["marker"]:
                    break
            time.sleep(.25)
        else:
            expect(False, "Popup недоступен: " + item["name"], 3)
    a.capture("popup-" + item["id"])
    a.key("KEYCODE_BACK")
    a.use_tab(None)


def display_cell(a, profile):
    width, orientation, theme, scale = profile
    # Change only the isolated emulator; the caller restores all original values.
    theme_settings(a, theme, select=True)
    a.browser_toolbar()
    dp = density(a)
    size = (width, 800) if orientation == "portrait" else (360, width)
    a.shell("wm", "size", f"{round(size[0]*dp)}x{round(size[1]*dp)}")
    a.shell("settings", "put", "system", "font_scale", scale)
    a.shell("wm", "user-rotation", "lock", "1" if orientation == "landscape" else "0")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        w, h, _ = decode_frame(a.adb("exec-out", "screencap"))
        if abs(w/dp-width) <= 5 and (w > h) == (orientation == "landscape"):
            break
        time.sleep(.4)
    else:
        raise Unavailable("Не подтверждён размер/ориентация стресс-профиля.")
    if float(a.shell("settings", "get", "system", "font_scale").strip()) != float(scale):
        raise Unavailable("Не подтверждён масштаб шрифта.")
    a.disconnect_devtools()
    a.browser_toolbar()
    select_position(a, a.run.toolbar_position, select=False)


def extension_toolbar_stress(a):
    a.step(1)
    original = snapshot_display(a)
    items = []
    pending = []
    overflow_seen = False
    try:
        configure_home_plus(a)
        theme_settings(a, "light", select=True)
        a.browser_toolbar()
        with Fixture(a.folder / "toolbar-stress-http.jsonl") as port, a.reverse(port):
            url = f"http://127.0.0.1:{port}/"
            foreground_fixture(a, url)
            baseline, _ = geometry(a, "pins-0", [])
            reference = home_toolbar_reference(a, "pins-0-control")
            a.tap(resource="home_button")
            a.wait_web(HOME_READY)
            record_home_toolbar(a, reference, "pins-0-home", pending, number=2, require_plus=True)
            foreground_fixture(a, url)
            for number in range(1, max(COUNTS)+1):
                item = install_fixture(a, number)
                expect(item["id"] not in {x["id"] for x in items}, "Фикстура не получила отдельный ID.", 1)
                items.append(item)
                foreground_fixture(a, url)
                set_pin(a, item["name"], True)
                if number in COUNTS:
                    # Do not infer the number of pins from the visible icons.
                    for installed in items:
                        set_pin(a, installed["name"], True, change=False)
                    a.observe(f"pins-{number}-verified", [x["id"] for x in items])
                    names = [x["name"] for x in items]
                    _, visible = geometry(a, f"pins-{number}", names)
                    overflow_seen |= len(visible) < number
                    input_check(a, url, f"pins-{number}-input", names)
                    reference = home_toolbar_reference(a, f"pins-{number}-control")
                    a.tap(resource="home_button")
                    a.wait_web(HOME_READY)
                    record_home_toolbar(a, reference, f"pins-{number}-home", pending, number=2, require_plus=True)
                    foreground_fixture(a, url)
            a.step(2)
            names = [x["name"] for x in items]
            for profile in DISPLAY_PROFILES:
                label = "stress-" + "-".join(map(str, profile)).replace(".", "_")
                try:
                    display_cell(a, profile)
                    foreground_fixture(a, url)
                    for item in items:
                        set_pin(a, item["name"], True, change=False)
                    _, visible = geometry(a, label, names)
                    overflow_seen |= len(visible) < len(items)
                    input_check(a, url, label + "-input", names)
                    reference = home_toolbar_reference(a, label + "-control")
                    a.tap(resource="home_button")
                    a.wait_web(HOME_READY)
                    record_home_toolbar(a, reference, label + "-home", pending, number=2, require_plus=True)
                except Unavailable as error:
                    pending.append(label + ": " + str(error))
                    a.observe(label + "-unqualified", {"reason": str(error)})
                finally:
                    restore_display(a, original)
                    a.disconnect_devtools()
                    a.browser_toolbar()
            if not overflow_seen:
                pending.append("Не подтверждено переполнение ряда закреплённых действий.")
            a.step(3)
            foreground_fixture(a, url)
            a.shell("am", "force-stop", APP)
            a.disconnect_devtools()
            a.launch()
            foreground_fixture(a, url)
            select_position(a, a.run.toolbar_position, select=False)
            for item in items:
                set_pin(a, item["name"], True, change=False)
                _, visible = geometry(a, "restored-" + item["id"], names)
                popup(a, item, visible)
                foreground_fixture(a, url)
            a.step(4)
            for item in reversed(items):
                set_pin(a, item["name"], False)
            # Compare at the exact baseline theme and restored display.
            theme_settings(a, "light", select=True)
            a.browser_toolbar()
            foreground_fixture(a, url)
            # Geometry is compared after all extension actions are unpinned;
            # exact width is measured rather than inferred from preference.
            width, visible = geometry(a, "unpinned", names)
            expect(not visible and width >= baseline * .90,
                   "После открепления не восстановилась полезная ширина омнибокса.", 4)
            a.navigate("chrome://extensions/")
            a.wait_web("location.href === 'chrome://extensions/' && !!" + MANAGER)
            for item in reversed(items):
                a.evaluate(f"({item['card']}).shadowRoot.querySelector('#removeButton').click()")
                a.tap(r"Remove|Удалить", required=False)
                a.wait_web(f"!({item['card']})")
                a.shell("rm", "-rf", item["remote"])
            a.capture("extensions-removed")
        if pending:
            a.finish_step()
            raise Unavailable("; ".join(pending), reason="PRECONDITION")
        return "Проверены 0/1/3/5/10 закреплений, переполнение, размеры и темы, адресный ввод, Home, popup, перезапуск и открепление."
    finally:
        restore_display(a, original)
        # Test profile is disposable; only its own known fixture directories are removed.
        for number in range(1, max(COUNTS)+1):
            a.shell("rm", "-rf", f"/sdcard/Download/argon-EXT-005-{a.run.toolbar_position}-{number:02}")
