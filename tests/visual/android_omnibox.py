"""Calibrated screen-pixel checks for a residual native address-bar pill."""
import time

from android_adapter import Unavailable, bounds, expect, require_no_browser_prompt


# RGB distance in 8-bit channels; intermediate scores are inconclusive.
TOLERANCE = 6
CONTRAST = 10
MIN_PILL = 0.60
MIN_FLAT = 0.80


def distance(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def pill_scores(frame, rect):
    """Measure broad contrast against the top/bottom edges of the toolbar.

    Use a majority of samples so glyphs/icons do not masquerade as a pill.
    A positive control from the real, unfocused address bar is mandatory.
    """
    width, height, pixels = frame
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    if not (0 <= left < right <= width and 0 <= top < bottom <= height
            and w >= 80 and 16 <= h <= height // 5 and len(pixels) == width * height * 4):
        raise Unavailable("Геометрия области адресной строки не подтверждена.")

    def rgb(x, y):
        index = (y * width + x) * 4
        return pixels[index:index + 3]

    pill = flat = 0
    for i in range(21):
        x = left + w * (i + 5) // 30
        edge = rgb(x, top + h // 16)
        other = rgb(x, bottom - 1 - h // 16)
        if distance(edge, other) > TOLERANCE:
            continue
        center = [rgb(x, top + h * n // 10) for n in (3, 5, 7)]
        if sum(distance(c, edge) <= TOLERANCE and distance(c, other) <= TOLERANCE
               for c in center) >= 2:
            flat += 1
        elif any(distance(a, b) <= TOLERANCE and distance(a, edge) >= CONTRAST
                 and distance(a, other) >= CONTRAST and distance(b, edge) >= CONTRAST
                 and distance(b, other) >= CONTRAST
                 for j, a in enumerate(center) for b in center[j + 1:]):
            pill += 1
    return {"pill": pill / 21, "flat": flat / 21}


def verdict(scores):
    if scores["pill"] >= MIN_PILL:
        return "pill"
    if scores["flat"] >= MIN_FLAT and scores["pill"] <= 0.10:
        return "flat"
    return "ambiguous"


def shifted_rect(reference, menu, size):
    """Anchor to actual controls, not assumed top/bottom screen coordinates."""
    if tuple(size) != tuple(reference["size"]):
        raise Unavailable("Размер экрана изменился после калибровки адресной строки.")
    old = reference["menu"]
    if menu[2] - menu[0] != old[2] - old[0] or menu[3] - menu[1] != old[3] - old[1]:
        raise Unavailable("Размер кнопки меню изменился после калибровки.")
    dx, dy = menu[0] - old[0], menu[1] - old[1]
    l, t, r, b = reference["rect"]
    return l + dx, t + dy, r + dx, b + dy


def control_bounds(a, tree, name):
    nodes = a.matches(tree, resource=name)
    if not nodes or nodes[-1].get("enabled", "true") != "true":
        return None
    return bounds(nodes[-1])


def sample_pill(a, label, reference, menu):
    # Imported lazily: android_theme also uses android_home.
    from android_theme import decode_frame, frame_png

    started = time.monotonic()
    samples = []
    first = frame = None
    while time.monotonic() - started < 25:
        frame = decode_frame(a.adb("exec-out", "screencap"))
        if first is None:
            first = frame
        rect = shifted_rect(reference, menu, frame[:2])
        scores = pill_scores(frame, rect)
        samples.append({"elapsed": time.monotonic() - started, "rect": rect,
                        "scores": scores, "verdict": verdict(scores)})
        if len(samples) >= 3 and samples[-1]["elapsed"] >= 1.5 and len({
                row["verdict"] for row in samples[-3:]}) == 1:
            break
        time.sleep(.30)
    a.observe(label + "-pixels", {"reference": reference, "samples": samples})
    if first is not None:
        a.run.capture.snapshot(label + "-first", png=frame_png(first))
        a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    if len(samples) < 3 or samples[-1]["elapsed"] < 1.5 or len({
            row["verdict"] for row in samples[-3:]}) != 1:
        raise Unavailable("Не подтверждены три стабильных измерения адресной строки.")
    return samples[-1]["verdict"]


def selected_radio(a, position):
    row = a.find(resource="address_bar_" + position, scroll=True)
    nodes = a.matches(row, resource="radio_button")
    if len(nodes) == 1:
        row = nodes[0]
    if row.get("checkable") != "true" or row.get("checked") not in ("true", "false"):
        raise Unavailable("Android не сообщил состояние переключателя положения панели.")
    return row.get("checked") == "true"


def select_position(a, position, *, select=True):
    if position not in {"top", "bottom"}:
        raise ValueError("Invalid address bar position")

    def open_position():
        a.settings()
        if not a.tap(r"Address bar|Адресная строка", resource="title", scroll=True, required=False):
            raise Unavailable("В тестовом APK недоступна настройка положения адресной строки.")

    open_position()
    if select and not selected_radio(a, position):
        a.tap(resource="address_bar_" + position, scroll=True)
        a.browser_toolbar()
        open_position()
    actual = selected_radio(a, position)
    a.observe("toolbar-preference-" + position, {"position": position, "checked": actual, "verified": actual})
    a.capture("toolbar-preference-" + position)
    expect(actual, "Не подтверждена выбранная настройка панели " + position)
    a.browser_toolbar()
    a.wait_keyboard_hidden()
    expect(observe_position(a, position, "toolbar-edge-" + position),
           "Фактическая панель не соответствует выбранному положению " + position)


def position_matches(rect, size, position):
    if position not in ("top", "bottom"):
        raise ValueError("Invalid toolbar position")
    left, top, right, bottom = rect
    width, height = size
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        return False
    center = (top + bottom) / 2
    return center < height / 3 if position == "top" else center > height * 2 / 3


def observe_position(a, position, label):
    from android_theme import decode_frame, frame_png

    menu = control_bounds(a, a.tree(), "menu_button")
    if menu is None:
        raise Unavailable("Не подтверждена геометрия панели браузера.")
    frame = decode_frame(a.adb("exec-out", "screencap"))
    actual = position_matches(menu, frame[:2], position)
    a.observe(label, {"position": position, "menu": menu, "screen": frame[:2], "matches": actual})
    a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    return actual


def calibrate(a, label, position=None):
    """Call on a settled ordinary page with an unfocused native address bar."""
    position = position or getattr(a.run, "toolbar_position", None)
    from android_theme import decode_frame

    a.wait_keyboard_hidden()
    a.wait_web("location.protocol !== 'chrome:' && document.visibilityState === 'visible' && "
               "document.readyState === 'complete'")
    tree = a.tree()
    menu = control_bounds(a, tree, "menu_button")
    toolbar = control_bounds(a, tree, "toolbar")
    bar = control_bounds(a, tree, "url_bar")
    if not (menu and toolbar and bar):
        raise Unavailable("Не подтверждена видимая адресная строка контрольного сайта.")
    frame = decode_frame(a.adb("exec-out", "screencap"))
    if position and not position_matches(menu, frame[:2], position):
        a.capture(label + "-wrong-position")
        expect(False, "Положение панели на сайте не соответствует выбранному: " + position)
    reference = {"size": frame[:2], "menu": menu,
                 "rect": (bar[0], toolbar[1], bar[2], toolbar[3]), "position": position}
    if sample_pill(a, label, reference, menu) != "pill":
        raise Unavailable("Контрольный видимый omnibox не различим по пикселям; отсутствие плашки не доказано.")
    tree = a.tree()
    if (control_bounds(a, tree, "menu_button") != menu
            or control_bounds(a, tree, "url_bar") != bar
            or control_bounds(a, tree, "toolbar") != toolbar):
        raise Unavailable("Геометрия видимой адресной строки изменилась во время калибровки.")
    return reference


def check_scrolled(a, label, *, position, number=2):
    """An omnibox revealed by scrolling must respect the selected edge."""
    from android_theme import decode_frame, frame_png

    predicate = "location.href === 'chrome://argon/' && document.visibilityState === 'visible' && window.scrollY > 0"
    a.wait_web(predicate)
    tree = a.tree()
    require_no_browser_prompt(a, tree, label)
    fields = a.matches(tree, resource="url_bar", kind="EditText")
    field = fields[-1] if fields else None
    frame = decode_frame(a.adb("exec-out", "screencap"))
    a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    require_no_browser_prompt(a, a.tree(), label)
    if a.evaluate(predicate) is not True:
        raise Unavailable("Положение страницы изменилось во время наблюдения прокрутки.")
    rect = bounds(field) if field is not None else None
    a.observe(label + "-scrolled", {"scrollY": a.evaluate("window.scrollY"),
                                     "url_bar": rect, "screen": frame[:2]})
    expect(rect is not None, "Прокрутка Home не показала штатный адресный ввод.", number)
    expect(position_matches(rect, frame[:2], position),
           "При прокрутке Home адресный ввод не соответствует настройке " + position, number)


def check_hidden(a, reference, label, *, number=2, require_plus=False):
    tree = a.tree()
    require_no_browser_prompt(a, tree, label)
    menu = control_bounds(a, tree, "menu_button")
    tabs = control_bounds(a, tree, "tab_switcher_button")
    plus = control_bounds(a, tree, "optional_toolbar_button") if require_plus else True
    if not (menu and tabs and plus):
        a.capture(label + "-controls")
        expect(False, "На готовой Home недоступны штатные кнопки браузера.", number)
    if a.matches(tree, resource="url_bar"):
        a.capture(label + "-native")
        expect(False, "На готовой Home виден нативный omnibox.", number)
    if reference is None:
        a.capture(label + "-uncalibrated")
        raise Unavailable("Проверено UI-дерево; нет квалифицированного контрольного снимка omnibox.")
    result = sample_pill(a, label, reference, menu)
    # The UI tree and RGB sampling are separate observations. Never repair the
    # toolbar, scroll, or focus the field between them to make a test pass.
    a.wait_web("location.href === 'chrome://argon/' && document.visibilityState === 'visible'")
    after = a.tree()
    require_no_browser_prompt(a, after, label)
    if a.matches(after, resource="url_bar"):
        a.capture(label + "-native-after")
        expect(False, "На Home повторно появился нативный omnibox.", number)
    if control_bounds(a, after, "menu_button") != menu:
        raise Unavailable("Положение панели изменилось во время измерения.")
    if not control_bounds(a, after, "tab_switcher_button") or (
            require_plus and not control_bounds(a, after, "optional_toolbar_button")):
        a.capture(label + "-controls-after")
        expect(False, "После отрисовки Home недоступны штатные кнопки браузера.", number)
    # The user's setting is a contract on Home as well as on sites.
    position = reference.get("position")
    if position is None:
        position = "top" if reference["menu"][1] + reference["menu"][3] < reference["size"][1] else "bottom"
    expect(position_matches(menu, reference["size"], position),
           "Телефонная Home не сохранила выбранное положение панели " + position, number)
    if result == "ambiguous":
        raise Unavailable("Отсутствие остаточной плашки адресной строки по пикселям не подтверждено.")
    expect(result == "flat", "На Home осталась плашка адресной строки в кадре композитора.", number)
    # An unexpected move is a failure, never an allowed visual fallback.
