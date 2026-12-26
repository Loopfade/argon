"""Native toolbar stress with local, permission-free extension action fixtures."""
from contextlib import ExitStack, suppress
import json
import re
import time
from itertools import combinations

from android_adapter import APP, Unavailable, bounds, expect, preserving_cleanup
from android_home import (HOME_READY, NEW_TAB, configure_home_plus, foreground_fixture,
                          home_toolbar_reference, record_home_toolbar)
from android_native_fields import density, snapshot_display, restore_display, fill_native, sample_field
from android_omnibox import position_matches, select_position
from android_theme import decode_frame, frame_png, theme_settings
from ua_fixture import Fixture


COUNTS = (0, 1, 3, 5, 10)
# Run 75: 47 forward swipes reached only fixture 09 (top) / 07 (bottom).
# At 15 px of progress per gesture, reserve 16 observations per fixture.
EXTENSION_MENU_SCAN_LIMIT = 16 * max(COUNTS)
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
    a.find(resource="extensions_menu_items", kind="RecyclerView")


def extension_menu_open(a, tree):
    return bool(a.matches(tree, resource="extensions_menu_main_page")
                or a.matches(tree, resource="extensions_menu_item_title"))


def close_menu(a):
    for _ in range(3):
        if not extension_menu_open(a, a.tree()):
            break
        a.key("KEYCODE_BACK")
    if extension_menu_open(a, a.tree()):
        raise Unavailable("Не подтверждено закрытие меню расширений.")
    a.browser_toolbar()


def find_extension_row(a, name):
    """Search the actual RecyclerView, including the 72 px landscape viewport."""
    samples = []
    pattern = re.escape(name)
    try:
        # A tiny viewport may expose just one clipped row per gesture.
        # Reverse only after an observed edge/no progress, not simply because
        # the previous fixed 48-observation budget has been consumed.
        for down in (True, False):
            previous, unchanged = None, 0
            for attempt in range(EXTENSION_MENU_SCAN_LIMIT):
                tree = a.tree()
                lists = a.matches(tree, resource="extensions_menu_items", kind="RecyclerView")
                if len(lists) != 1:
                    raise Unavailable("Не подтверждён список меню расширений.")
                viewport = lists[0]
                rect = bounds(viewport)
                rows = a.matches(viewport, resource="extensions_menu_item_title")
                # Titles disappear between rows in the 72 px viewport even
                # while the permissions/context controls continue moving.
                # Compare all visible descendants, not just the title list.
                state = [(node.get("resource-id"), node.get("text"),
                          node.get("content-desc"), bounds(node))
                         for node in viewport.iter("node") if node is not viewport and bounds(node)]
                samples.append({"down": down, "viewport": rect,
                                "rows": [(row.get("text"), bounds(row)) for row in rows],
                                "visible_nodes": state})
                matches = a.matches(viewport, pattern, resource="extensions_menu_item_title")
                if len(matches) > 1:
                    raise Unavailable("Не подтверждена уникальная строка расширения " + name)
                if matches:
                    if len(samples) > 48:
                        with suppress(Exception):
                            a.observe("extension-menu-search-complete-" + str(time.monotonic_ns()),
                                      {"name": name, "samples": samples})
                    return tree, matches[0]
                unchanged = unchanged + 1 if state == previous else 0
                previous = state
                if unchanged >= 4 or viewport.get("scrollable") != "true":
                    break
                left, top, right, bottom = rect
                # Use almost the full exposed list without touching header/footer.
                margin = max(2, min(8, (bottom - top) // 10))
                upper, lower = top + margin, bottom - margin
                if lower <= upper:
                    break
                if attempt < EXTENSION_MENU_SCAN_LIMIT - 1:
                    x = (left + right) // 2
                    a.shell("input", "swipe", x, lower if down else upper,
                            x, upper if down else lower, 250)
                    time.sleep(.25)
            else:
                raise Unavailable("Исчерпан бюджет прокрутки до подтверждения границы списка: " + name,
                                  reason="PRECONDITION")
        raise Unavailable("В списке меню не найдено расширение " + name, reason="PRECONDITION")
    except Unavailable:
        label = "extension-menu-search-" + str(time.monotonic_ns())
        with suppress(Exception):
            a.observe(label, {"name": name, "samples": samples})
        with suppress(Exception):
            a.capture(label)
        raise


def open_context(a, name):
    open_menu(a)
    tree, node = find_extension_row(a, name)
    parents = {child: parent for parent in tree.iter() for child in parent}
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


def set_pin(a, name, wanted, *, change=True, expectation=1):
    open_context(a, name)
    actual = pin_state(a)
    if change and actual != wanted:
        a.tap(UNPIN if actual else PIN)
        close_menu(a)
        open_context(a, name)
        actual = pin_state(a)
    a.key("KEYCODE_BACK")
    close_menu(a)
    expect(actual == wanted, "Состояние закрепления не соответствует ожидаемому: " + name, expectation)


def choose_fixture_folder(a, directory):
    use = r"Use this folder|Использовать эту папку"
    target = re.escape(directory)
    a.tap(r"Download|Downloads|Загрузки", required=False)
    for attempt in range(8):
        tree = a.tree()
        buttons = a.matches(tree, use)
        rows = a.matches(tree, target, resource="title")
        # DocumentsUI exposes grid cells behind its fixed confirmation bar.
        if buttons and rows:
            row = rows[-1]
            limit = bounds(buttons[-1])[1]
            if bounds(row)[3] < limit:
                a.tap_node(row)
                break
            # The last grid row can extend behind container_save even at
            # the end of the list. Tap only the exposed part of its own tile.
            tile = next((node for node in a.matches(tree, resource="item_root")
                         if node.get("clickable") == "true" and row in node.iter("node")), None)
            if tile is not None:
                left, top, right, bottom = bounds(tile)
                visible = min(bottom, limit) - top
                if visible >= (bottom - top) / 4:
                    a.shell("input", "tap", (left + right) // 2, top + visible // 2)
                    break
        if buttons and attempt < 7:
            a.swipe(tree, down=attempt < 4)
    else:
        raise Unavailable(f"Папка {directory} не видна над кнопкой DocumentsUI.")

    for _ in range(4):
        tree = a.tree()
        buttons = a.matches(tree, use)
        crumbs = a.matches(tree, resource="breadcrumb_text")
        if (crumbs and crumbs[-1].get("text") == directory and buttons
                and buttons[-1].get("enabled") == "true"):
            a.tap_node(buttons[-1])
            break
    else:
        raise Unavailable(f"DocumentsUI не подтвердил выбор папки {directory}.")
    a.tap(r"Allow|Разрешить", required=False)
    a.wait_web("location.href === 'chrome://extensions/' && document.visibilityState === 'visible'")


def install_fixture(a, number):
    return install_action_fixture(a, name=f"Argon pin fixture {number:02}",
                                  marker=f"Argon popup {number:02}", probe_reload=True,
                                  directory=f"argon-EXT-005-{a.run.toolbar_position}-{number:02}")


def install_action_fixture(a, *, name, marker, directory, probe_reload=False):
    remote = "/sdcard/Download/" + directory
    local = a.folder / directory
    local.mkdir(parents=True, exist_ok=True)
    a.shell("mkdir", "-p", remote)
    manifest = {"manifest_version": 3, "name": name, "version": "1.0",
                "action": {"default_title": name, "default_popup": "popup.html"}}
    html = f"<!doctype html><title>{marker}</title><p>{marker}</p>"
    files = {"manifest.json": json.dumps(manifest), "popup.html": html}
    if probe_reload:
        files["popup.html"] += '<script src="navigation.js"></script>'
        files["navigation.js"] = (
            "if (performance.getEntriesByType('navigation')[0]?.type === 'reload') "
            "document.querySelector('p').textContent += ' reloaded';")
    for filename, value in files.items():
        path = local / filename
        path.write_text(value, encoding="utf-8")
        a.adb("push", str(path), remote + "/" + filename)
    a.navigate("chrome://extensions/")
    a.wait_web("location.href === 'chrome://extensions/' && !!" + MANAGER)
    toolbar = MANAGER + ".querySelector('extensions-toolbar').shadowRoot"
    a.evaluate(f"if (!{toolbar}.querySelector('#devMode').checked) {toolbar}.querySelector('#devMode').click(); true")
    a.wait_web(f"!!{toolbar}.querySelector('#loadUnpacked:not([hidden])')?.getClientRects().length")
    a.evaluate(f"{toolbar}.querySelector('#loadUnpacked').click()")
    card = (f"Array.from({MANAGER}?.querySelector('extensions-item-list')?.shadowRoot"
            "?.querySelectorAll('extensions-item') ?? [])"
            f".find(item => item.data?.name === {json.dumps(name)})")
    stage = "DocumentsUI"
    try:
        choose_fixture_folder(a, directory)
        stage = "extensions-item"
        item = a.wait_web(f"({card})?.data && ({{id:({card}).data.id, state:({card}).data.state}})")
    except Exception:
        # Cleanup removes the fixtures and overwrites screen.xml.
        with suppress(Exception):
            a.observe("install-error", {"directory": directory, "stage": stage})
        with suppress(Exception):
            a.tree()
            (a.folder / "install-error.xml").write_bytes((a.folder / "screen.xml").read_bytes())
        raise
    expect(item["state"] == "ENABLED", "Фикстура расширения не активирована: " + name, 1)
    return {"name": name, "id": item["id"], "marker": marker, "card": card, "remote": remote}


def check_new_tab_menu(a, label):
    a.open_menu()
    with preserving_cleanup(a, label + "-menu", lambda: a.dismiss_native_popup("app_menu_list")):
        tree = a.tree()
        menus = a.matches(tree, resource="app_menu_list")
        if not menus:
            raise Unavailable("Не подтверждено открытие меню браузера.")
        actions = a.matches(menus[-1], NEW_TAB)
        a.capture(label + "-new-tab-menu")
        expect(any(node.get("enabled") == "true" for node in actions),
               "В меню недоступна команда открытия новой вкладки.", 2)


def require_stress_size(a, label, screen, actual):
    if screen is not None and tuple(actual or ()) != screen:
        a.observe(label + "-display-mismatch", {"expected": screen, "actual": actual})
        raise Unavailable(f"{label}: размер кадра изменился с {screen} на {actual}.",
                          reason="PRECONDITION")


def geometry(a, label, names, *, focused=False, allow_menu_action=False, screen=None):
    tree = a.tree()
    frame = decode_frame(a.adb("exec-out", "screencap"))
    a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    require_stress_size(a, label, screen, frame[:2])
    rects = {}
    controls = ("url_bar",) if focused else ("url_bar", "menu_button", "tab_switcher_button",
                                             "optional_toolbar_button")
    for resource in (*controls, "extensions_menu_button"):
        nodes = a.matches(tree, resource=resource)
        if not nodes:
            if resource == "optional_toolbar_button" and allow_menu_action:
                continue
            if resource in controls:
                expect(False, "Недоступен элемент панели " + resource, 2)
            continue
        rects[resource] = bounds(nodes[-1])
    visible = []
    for node in tree.iter("node"):
        name = node.get("content-desc", "")
        if name in names and node.get("package") == APP and bounds(node):
            rects[name] = bounds(node)
            visible.append(name)
    dp = density(a)
    a.observe(label + "-geometry", {"screen": frame[:2], "density": dp,
                                    "rects": rects, "visible": visible, "focused": focused})
    errors = layout_errors(rects, frame[:2], dp, focused=focused)
    expect(not errors, label + ": " + "; ".join(errors), 2)
    if not focused:
        expect(position_matches(rects["menu_button"], frame[:2], a.run.toolbar_position),
               "Панель сайта переместилась вопреки настройке.", 2)
        if allow_menu_action and "optional_toolbar_button" not in rects:
            if abs(frame[0] / dp - 320) > 5 or frame[0] >= frame[1]:
                raise Unavailable("Не подтверждён узкий портретный профиль для проверки меню.")
            check_new_tab_menu(a, label)
    return (rects["url_bar"][2] - rects["url_bar"][0])/dp, set(visible)


def home_extension_geometry(a, label, names, *, minimum_visible=0, screen=None):
    tree = a.tree()
    frame = decode_frame(a.adb("exec-out", "screencap"))
    require_stress_size(a, label, screen, frame[:2])
    rects = {}
    controls = ("menu_button", "tab_switcher_button", "optional_toolbar_button")
    for resource in (*controls, "extensions_menu_button", "home_button"):
        nodes = a.matches(tree, resource=resource)
        if not nodes:
            if resource in controls:
                expect(False, "На Home недоступен элемент панели " + resource, 2)
            continue
        rects[resource] = bounds(nodes[-1])
    visible = set()
    for node in tree.iter("node"):
        name = node.get("content-desc", "")
        if name in names and node.get("package") == APP and bounds(node):
            rects[name] = bounds(node)
            visible.add(name)
    dp = density(a)
    a.observe(label + "-home-extensions", {"screen": frame[:2], "density": dp,
                                           "rects": rects, "visible": sorted(visible),
                                           "minimum_visible": minimum_visible})
    errors = layout_errors(rects, frame[:2], dp, focused=False)
    expect(not errors, label + ": " + "; ".join(errors), 2)
    expect(position_matches(rects["menu_button"], frame[:2], a.run.toolbar_position),
           "Панель Home переместилась вопреки настройке.", 2)
    expect(len(visible) >= minimum_visible,
           f"{label}: на Home видно {len(visible)} закреплённых расширений (ожидалось не меньше {minimum_visible}).", 2)
    return visible


def input_check(a, url, label, names, *, screen=None):
    # Long text is a local fixture URL, never transmitted to an external site.
    draft = url + "?draft=abcdefghijklmnopqrstuvwxyz0123456789"
    # fill_native owns the transition to a focused field. An extra tap here
    # opens IME immediately before focused_field tries to hide it.
    a.observe(label + "-phase", {"phase": "fill-native"})
    fill_native(a, "url_bar", draft, label)
    a.observe(label + "-phase", {"phase": "focused-geometry"})
    geometry(a, label + "-focused", names, focused=True, screen=screen)
    a.observe(label + "-phase", {"phase": "sample-text"})
    sample = sample_field(a, "url_bar", draft, label + "-text")
    require_stress_size(a, label + "-text", screen, sample.get("frame"))
    expect(sample["ink_px"] >= 5*sample["density"] and sample["contrast"] >= 3,
           "Отрисовка введённого адреса недостаточно различима: " + label, 2)
    # A same-URL wait can succeed on the old document before Enter is handled.
    # Submit a distinct local address and require a new document generation.
    destination = url + "?submitted=" + str(time.monotonic_ns())
    before = a.evaluate("performance.timeOrigin")
    if not isinstance(before, (int, float)):
        raise Unavailable("Не подтверждено исходное поколение документа.")
    a.observe(label + "-phase", {"phase": "submit-address"})
    field = a.find(resource="url_bar", kind="EditText")
    a.replace_text(field, destination)
    expect(a.find(resource="url_bar", kind="EditText").get("text") == destination,
           "Не удалось отредактировать адрес после заполнения панели.", 2)
    a.key("KEYCODE_ENTER")
    a.use_tab(None)
    a.wait_web(f"location.href === {json.dumps(destination)} && document.visibilityState === 'visible'"
               f" && performance.timeOrigin !== {json.dumps(before)} && document.readyState === 'complete'")
    a.observe(label + "-phase", {"phase": "settle-ime"})
    a.wait_keyboard_hidden()
    a.observe(label + "-phase", {"phase": "complete"})


def popup(a, item, visible, *, verify_reload=False):
    if verify_reload:
        a.use_tab(None)
        token = a.evaluate("window.argonPopupProbe = String(performance.timeOrigin)")
        if not token:
            raise Unavailable("Не установлен маркер фоновой вкладки.")
    if item["name"] in visible:
        a.tap(re.escape(item["name"]))
    else:
        open_menu(a)
        _, row = find_extension_row(a, item["name"])
        a.tap_node(row)
    wait_popup_marker(a, item, item["marker"])
    a.capture("popup-" + item["id"])
    if verify_reload:
        button = a.find(r"Reload this page|Обновить (?:эту )?страницу|Перезагрузить (?:эту )?страницу",
                        kind="Button")
        a.tap_node(button)
        wait_popup_marker(a, item, item["marker"] + " reloaded")
        a.capture("popup-reloaded-" + item["id"])
    a.key("KEYCODE_BACK")
    a.use_tab(None)
    if verify_reload:
        a.wait_web("document.visibilityState === 'visible' && document.title === 'Argon UA fixture'")
        expect(a.evaluate("window.argonPopupProbe") == token,
               "При обновлении popup потеряно состояние фоновой вкладки.", 3)


def wait_popup_marker(a, item, marker):
    if a.find(re.escape(marker), required=False) is None:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            page = next((tab for tab in a.tabs() if tab["url"] ==
                         f"chrome-extension://{item['id']}/popup.html"), None)
            if page:
                a.use_tab(page["id"])
                if a.evaluate("document.body?.textContent.trim()") == marker:
                    break
            time.sleep(.25)
        else:
            expect(False, "Popup недоступен: " + item["name"], 3)


def stress_label(profile):
    return "stress-" + "-".join(map(str, profile)).replace(".", "_")


def display_cell(a, profile, *, label=None):
    width, orientation, theme, scale = profile
    # Change only the isolated emulator; the caller restores all original values.
    theme_settings(a, theme, select=True)
    a.browser_toolbar()
    dp = density(a)
    landscape = orientation == "landscape"
    rotation = "1" if landscape else "0"
    height = 360 if landscape else 800
    # wm size uses the phone's natural orientation, screencap the rendered one.
    short, long = sorted((round(width * dp), round(height * dp)))
    a.shell("settings", "put", "system", "accelerometer_rotation", "0")
    a.shell("wm", "size", f"{short}x{long}")
    a.shell("settings", "put", "system", "font_scale", scale)
    # Resizing and changing the font can recreate the activity and undo an early lock.
    a.disconnect_devtools()
    a.browser_toolbar()
    a.shell("settings", "put", "system", "user_rotation", rotation)
    started = time.monotonic()
    locks, samples = [], []

    def lock():
        a.shell("wm", "user-rotation", "lock", rotation)
        locks.append(time.monotonic() - started)

    def measure():
        w, h, _ = decode_frame(a.adb("exec-out", "screencap"))
        elapsed = time.monotonic() - started
        font = a.shell("settings", "get", "system", "font_scale").strip()
        samples.append({"elapsed": elapsed, "frame": [w, h], "font_scale": font})
        if (abs(w / dp - width) <= 5 and abs(h / dp - height) <= 5
                and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", font) and float(font) == float(scale)):
            return w, h
        return None

    qualified = False
    try:
        lock()
        stable = None
        while time.monotonic() - started < 15:
            size = measure()
            elapsed = samples[-1]["elapsed"]
            if size is None:
                stable = None
                w, h = samples[-1]["frame"]
                if (w > h) != landscape and len(locks) < 3 and elapsed - locks[-1] >= 2:
                    lock()
            elif size != stable:
                stable, since, count = size, elapsed, 1
            else:
                count += 1
                # In run 73 a valid landscape frame reverted to portrait within 0.854 s.
                if count >= 3 and elapsed - since >= 1.5:
                    break
            time.sleep(.5)
        else:
            raise Unavailable("Не подтверждены стабильные размеры, ориентация и масштаб шрифта.",
                              reason="PRECONDITION")
        a.browser_toolbar()
        select_position(a, a.run.toolbar_position, select=False)
        if measure() != stable:
            raise Unavailable("После проверки положения панели изменился профиль экрана.",
                              reason="PRECONDITION")
        qualified = True
        return stable
    finally:
        try:
            a.observe((label or stress_label(profile)) + "-display",
                      {"profile": profile, "density": dp, "rotation": rotation,
                       "locks": locks, "samples": samples})
        except OSError as error:
            # Preserve a primary toolbar failure even if its evidence cannot be saved.
            message = "Ошибка записи замеров дисплея: " + type(error).__name__
            a.run.mark_isolation_error(message)
            if qualified:
                raise Unavailable(message, reason="MISSING_RESULT") from error


def restore_stress_display(a, original, original_screen):
    # A failed search can leave the landscape extension menu open.
    if extension_menu_open(a, a.tree()):
        close_menu(a)
    restore_display(a, original)
    a.disconnect_devtools()
    a.browser_toolbar()
    values, _ = original
    automatic = values[("system", "accelerometer_rotation")]
    rotation = values[("system", "user_rotation")]
    font = values[("system", "font_scale")]

    def apply_rotation():
        if automatic == "0" and rotation in ("0", "1", "2", "3"):
            a.shell("wm", "user-rotation", "lock", rotation)
        elif automatic == "1":
            a.shell("wm", "user-rotation", "free")

    # Settings alone did not restore worker-1's bottom viewport in run 74.
    apply_rotation()
    started = time.monotonic()
    stable_since, count, samples = None, 0, []
    retried = False
    while time.monotonic() - started < 15:
        size = decode_frame(a.adb("exec-out", "screencap"))[:2]
        current_font = a.shell("settings", "get", "system", "font_scale").strip()
        elapsed = time.monotonic() - started
        samples.append({"elapsed": elapsed, "frame": size, "font_scale": current_font})
        if size == original_screen and current_font == font:
            if stable_since is None:
                stable_since, count = elapsed, 1
            else:
                count += 1
            if count >= 3 and elapsed - stable_since >= 1.5:
                return
        else:
            stable_since, count = None, 0
            if elapsed >= 2 and not retried:
                apply_rotation()
                retried = True
        time.sleep(.5)
    with suppress(Exception):
        a.observe("stress-restore-" + str(time.monotonic_ns()),
                  {"expected": original_screen, "font_scale": font, "samples": samples})
    raise Unavailable("Не восстановлены исходные размеры, ориентация и масштаб шрифта.",
                      reason="PRECONDITION")


def cleanup_extension_stress(a, original, original_screen):
    errors = []
    try:
        restore_stress_display(a, original, original_screen)
    except Exception as error:
        errors.append(("display", error))
    # Attempt every known fixture directory even after a restoration/removal error.
    # The outer preserving_cleanup records all errors and retains the case result.
    for number in range(1, max(COUNTS)+1):
        try:
            a.shell("rm", "-rf", f"/sdcard/Download/argon-EXT-005-{a.run.toolbar_position}-{number:02}")
        except Exception as error:
            errors.append((f"fixture-{number:02}", error))
    if errors:
        details = "; ".join(f"{label}: {type(error).__name__}: {error}"
                            for label, error in errors)
        raise Unavailable(details, reason="MISSING_RESULT") from errors[0][1]


def check_pinned_extensions(a, url, names):
    from android_home import restore_toolbar_pin, toolbar_pin_site
    from android_settings import TOOLBAR_PIN_LABEL, switch_control

    foreground_fixture(a, url)
    a.settings(r"Appearance|Внешний вид")
    row, control = switch_control(a, TOOLBAR_PIN_LABEL)
    with ExitStack() as stack:
        if control.get("checked") != "true":
            # A tap can succeed even if reading back the setting fails.
            stack.enter_context(preserving_cleanup(
                a, "extension-toolbar-pin", lambda: restore_toolbar_pin(a, url)))
            a.tap_node(control if control.get("clickable") == "true" else row)
            _, current = switch_control(a, TOOLBAR_PIN_LABEL)
            expect(current.get("checked") == "true", "Не удалось включить закрепление панели.", 2)
        a.browser_toolbar()
        toolbar_pin_site(a, url, "pins-10-toolbar-pinned")
        input_check(a, url, "pins-10-toolbar-pinned-input", names)


def extension_toolbar_stress(a):
    a.step(1)
    original = snapshot_display(a)
    original_screen = decode_frame(a.adb("exec-out", "screencap"))[:2]
    items = []
    pending = []
    overflow_seen = False
    with preserving_cleanup(a, "extension-stress", lambda: cleanup_extension_stress(a, original, original_screen)):
        configure_home_plus(a)
        theme_settings(a, "light", select=True)
        a.browser_toolbar()
        with Fixture(a.folder / "toolbar-stress-http.jsonl") as port, a.reverse(port):
            url = f"http://127.0.0.1:{port}/"
            # Compare the same narrow site before installing any extensions.
            narrow = next(profile for profile in DISPLAY_PROFILES if profile[0] == 320)
            with preserving_cleanup(a, "stress-control", lambda: restore_stress_display(a, original, original_screen)):
                screen = display_cell(a, narrow, label="stress-control")
                foreground_fixture(a, url)
                tree = a.tree()
                site_plus = bool(a.matches(tree, resource="optional_toolbar_button"))
                a.observe("stress-control", {"profile": narrow, "site_plus": site_plus})
                a.capture("stress-control")
                geometry(a, "stress-control-site", [], allow_menu_action=not site_plus, screen=screen)
                if bool(a.matches(a.tree(), resource="optional_toolbar_button")) != site_plus:
                    raise Unavailable("Состояние кнопки контрольного сайта изменилось при измерении.")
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
                    home_extension_geometry(a, f"pins-{number}-home", names,
                                            minimum_visible=max(len(visible), 1))
                    foreground_fixture(a, url)
            a.step(2)
            names = [x["name"] for x in items]
            for profile in DISPLAY_PROFILES:
                label = stress_label(profile)
                try:
                    with preserving_cleanup(a, label, lambda: restore_stress_display(a, original, original_screen)):
                        screen = display_cell(a, profile)
                        foreground_fixture(a, url)
                        for item in items:
                            set_pin(a, item["name"], True, change=False)
                        _, visible = geometry(a, label, names, screen=screen,
                                              allow_menu_action=profile == narrow and not site_plus)
                        overflow_seen |= len(visible) < len(items)
                        input_check(a, url, label + "-input", names, screen=screen)
                        reference = home_toolbar_reference(a, label + "-control")
                        if reference is not None:
                            require_stress_size(a, label + "-control", screen, reference["size"])
                        a.tap(resource="home_button")
                        a.wait_web(HOME_READY)
                        record_home_toolbar(a, reference, label + "-home", pending, number=2, require_plus=True)
                        home_extension_geometry(a, label + "-home", names,
                                                minimum_visible=max(len(visible), 1) if profile[0] >= 360 else 0,
                                                screen=screen)
                except Unavailable as error:
                    if a.run.isolation_error:
                        raise
                    pending.append(label + ": " + str(error))
                    a.observe(label + "-unqualified", {"reason": str(error)})
            if not overflow_seen:
                pending.append("Не подтверждено переполнение ряда закреплённых действий.")
            try:
                check_pinned_extensions(a, url, names)
            except Unavailable as error:
                if a.run.isolation_error:
                    raise
                pending.append("Закрепление панели с расширениями: " + str(error))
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
                popup(a, item, visible, verify_reload=item is items[0])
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
