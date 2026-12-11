"""Native Chromium site-search dialogs: geometry and rendered text, not WebUI."""
import re
import time

from android_adapter import APP, ExpectationFailed, Unavailable, bounds, expect
from android_list_visual import density
from android_settings import locale
from android_theme import decode_frame, frame_png

ADD_TITLE = r"Add site search|Добавить поиск по сайту"
EDIT_TITLE = r"Edit site search|Настроить поиск по сайту|Изменить поиск по сайту"
MANAGE = r"Manage search engines and site search|Manage search engines|Управление поисковыми системами и поиском по сайту|Управление поисковыми системами"
ADD = r"Add site|Add site search|Добавить сайт|Добавить поиск по сайту"
URL = "https://example.org/search?source=argon-regression&query=%s&view=long"
PREFIX = "https://example.org"


def fields(a, title):
    a.find(title)
    tree = a.tree()
    nodes = sorted(a.matches(tree, kind="EditText"), key=lambda node: bounds(node)[1])
    if len(nodes) != 3:
        raise Unavailable("Не подтверждены три нативных поля диалога поиска по сайту.")
    return nodes


def fill(a, title, index, value):
    node = fields(a, title)[index]
    a.tap_node(node)
    a.key("KEYCODE_MOVE_END")
    old = node.get("text", "")
    if old:
        a.shell("input", "keyevent", *("KEYCODE_DEL" for _ in old))
    # Android input text treats %s as a space; Maestro must preserve it.
    a.text(value, via_maestro=True)
    a.hide_keyboard()
    a.wait_keyboard_hidden()
    node = fields(a, title)[index]
    expect(node.get("text") == value, "Нативное поле не сохранило точный введённый текст.")


def ink_height(frame, rect):
    """Height of the largest text band, excluding full-width underline."""
    w, h, raw = frame
    l, t, r, b = rect
    if not (0 <= l < r <= w and 0 <= t < b <= h):
        raise Unavailable("Поле выходит за границы кадра.")
    # Sample the modal's background in this exact field; use foreground
    # contrast rather than hard-coded light/dark palette values.
    from collections import Counter
    colors = Counter(bytes(raw[(y*w+x)*4:(y*w+x)*4+3])
                     for y in range(t, b) for x in range(l, r))
    background = colors.most_common(1)[0][0]
    width = r-l
    runs, run = [], 0
    for y in range(t, b):
        count = sum(max(abs(c-d) for c,d in zip(raw[(y*w+x)*4:(y*w+x)*4+3], background)) >= 40
                    for x in range(l, r))
        if max(3, width//100) <= count < width*.65:
            run += 1
        else:
            runs.append(run)
            run = 0
    return max([run, *runs])


def layout_errors(rects, ink, dp):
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
    if not (name[3] <= shortcut[1] and shortcut[3] <= url[1]):
        failures.append("Поля перекрывают друг друга")
    return failures


def measure(a, title, label, expected_url=URL):
    # Both fields begin with the same string, so ascenders/descenders and
    # font-scale are compared in the same frame. Home positions the URL at
    # the beginning; moving focus to name would scroll a long URL on blur.
    url = fields(a, title)[2]
    a.tap_node(url)
    a.key("KEYCODE_MOVE_HOME")
    a.hide_keyboard()
    a.wait_keyboard_hidden()
    time.sleep(.5)
    nodes = fields(a, title)
    rects = [bounds(n) for n in nodes]
    frame = decode_frame(a.adb("exec-out", "screencap"))
    dp = density(a)
    ink = [ink_height(frame, rect) for rect in rects]
    a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    a.observe(label + "-metrics", {"bounds": rects, "ink_px": ink, "density": dp,
                                    "text": [n.get("text") for n in nodes]})
    expect(nodes[2].get("text") == expected_url, "URL изменён при редактировании или скрытии клавиатуры.")
    return [label + ": " + error for error in layout_errors(rects, ink, dp)]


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
    errors = []
    unavailable = []
    original = a.shell("settings", "get", "system", "font_scale").strip()
    if original != "null" and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", original):
        raise Unavailable("Не подтверждён исходный масштаб шрифта.")
    try:
        for index, (lang, scale) in enumerate((("ru", "1.0"), ("en", "1.0"),
                                               ("ru", "1.3"), ("en", "1.3"))):
            label = f"site-search-{lang}-{scale.replace('.', '-')}"
            try:
                a.shell("settings", "put", "system", "font_scale", scale)
                locale(a, lang)
                if float(a.shell("settings", "get", "system", "font_scale").strip()) != float(scale):
                    raise Unavailable("Android не подтвердил масштаб шрифта.")
                a.step(1 if index == 0 else 3)
                open_list(a)
                a.tap(ADD, scroll=True)
                name = PREFIX + f" {index}"
                fill(a, ADD_TITLE, 0, name)
                fill(a, ADD_TITLE, 1, f"argonqa{index}")
                fill(a, ADD_TITLE, 2, URL)
                errors.extend(measure(a, ADD_TITLE, label + "-add"))
                a.tap(r"Add|Добавить")
                a.step(2 if index == 0 else 3)
                open_edit(a, name)
                expect(fields(a, EDIT_TITLE)[2].get("text") == URL, "Сохранённый URL не совпал с введённым.")
                errors.extend(measure(a, EDIT_TITLE, label + "-edit"))
                edited_url = URL + "&edited=1"
                fill(a, EDIT_TITLE, 2, edited_url)
                a.tap(r"Save|Сохранить")
                open_edit(a, name)
                expect(fields(a, EDIT_TITLE)[2].get("text") == edited_url,
                       "Изменённый URL не сохранился после повторного открытия.")
                errors.extend(measure(a, EDIT_TITLE, label + "-edit-saved", edited_url))
                a.tap(r"Cancel|Отмена")
                # Clear only the disposable test profile between configurations.
                a.prepare()
            except (Unavailable, ExpectationFailed) as error:
                (unavailable if isinstance(error, Unavailable) else errors).append(label + ": " + str(error))
                a.capture(label + "-incomplete")
                a.prepare()
    finally:
        if original == "null":
            a.shell("settings", "delete", "system", "font_scale")
        else:
            a.shell("settings", "put", "system", "font_scale", original)
        # The runner owns an isolated browser profile; remove the locale override.
        locale(a, "")
    expect(not errors, "; ".join(errors))
    if unavailable:
        raise Unavailable("Не все конфигурации SEARCH-004 подтверждены: " + "; ".join(unavailable))
    return "Проверены оба нативных диалога, точный URL и видимые глифы при RU/EN и масштабе 1.0/1.3."
