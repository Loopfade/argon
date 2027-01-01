"""Measured, focused native text input on the disposable Android test device."""
import re
import time
from collections import Counter

from android_adapter import APP, Unavailable, bounds, expect
from android_list_visual import density
from android_settings import locale
from android_theme import decode_frame, frame_png, theme_settings


def field_value(node):
    # UIAutomator exposes the hint as text when an EditText is empty.
    value = node.get("text", "")
    return "" if value == node.get("hint") else value


def adb_text_chunks(value):
    """Android input text decodes %s to a space within EACH invocation."""
    if not value.isascii():
        raise ValueError("ASCII native input only")
    return [chunk.replace(" ", "%s") for chunk in re.split(r"(?<=%)(?=s)", value) if chunk]


def app_edit(node):
    return (node.get("package") == APP and
            node.get("class", "").endswith("EditText") and bounds(node) is not None)


def resource_id(node, tree=None, *, containers=()):
    name = node.get("resource-id", "").rsplit(":id/", 1)
    if len(name) == 2 and name[1]:
        return name[1]
    # Native AlertDialog and bookmark editors may expose an ID only on
    # their enclosing custom/title_text/url_text container. Never select
    # an arbitrary EditText by ordinal, label or current text.
    if tree is not None:
        for container in containers:
            selector = "@" + container
            matches = field_nodes(tree, selector)
            if len(matches) == 1 and matches[0] is node:
                return selector
    raise Unavailable("Не подтверждён стабильный resource-id или контейнер нативного поля.")


def field_nodes(tree, resource):
    if resource.startswith("@"):
        name = resource[1:]
        parents = [n for n in tree.iter("node") if bounds(n) and
                   n.get("package") == APP and
                   n.get("resource-id") in (APP + ":id/" + name, "android:id/" + name)]
        if len(parents) != 1:
            return []
        return [n for n in parents[0].iter("node") if app_edit(n)]
    return [n for n in tree.iter("node") if app_edit(n) and
            n.get("resource-id", "").endswith(":id/" + resource)]


SITE_FIELDS = frozenset(("name_input", "shortcut_input", "url_input"))


def obstructed_site_field(tree, resource):
    """Recognize the observed non-scrollable native site-search dialog.

    An absent resource alone is not proof: require the actual modal,
    expected input layouts, both actions, and a non-scrollable custom body.
    """
    if resource not in SITE_FIELDS or field_nodes(tree, resource):
        return False
    def identified(name):
        return [n for n in tree.iter("node") if bounds(n) and
                n.get("package") == APP and n.get("resource-id") == APP + ":id/" + name]
    modals = identified("modal_dialog_view")
    if len(modals) != 1:
        return False
    # Match the actual modal subtree, never a sibling activity or overlay.
    tree = modals[0]
    bodies = identified("custom_view_not_in_scrollable")
    titles = identified("title")
    if (len(bodies) != 1 or len(titles) != 1 or
            not re.fullmatch(r"Add site search|Edit site search|Добавить поиск по сайту|Настроить поиск по сайту|Изменить поиск по сайту",
                             titles[0].get("text", ""), re.I) or
            any(len(identified(button)) != 1 for button in ("positive_button", "negative_button"))):
        return False
    if any(n.get("scrollable") == "true" for n in bodies[0].iter("node")):
        return False
    return any(field_nodes(bodies[0], sibling) for sibling in SITE_FIELDS - {resource})


def field_scroll_container(tree, resource):
    """Only swipe an identified app-owned scrollable region.

    Never use a keyboard window or the outer screen as a fallback.
    """
    if resource in SITE_FIELDS:
        modals = [n for n in tree.iter("node") if bounds(n) and
                  n.get("package") == APP and
                  n.get("resource-id") == APP + ":id/modal_dialog_view"]
        if len(modals) != 1:
            return None
        tree = modals[0]
        regions = [n for n in tree.iter("node") if bounds(n) and
                   n.get("package") == APP and n.get("scrollable") == "true" and
                   n.get("resource-id") == APP + ":id/modal_dialog_scroll_view"]
    else:
        regions = [n for n in tree.iter("node") if bounds(n) and
                   n.get("package") == APP and n.get("scrollable") == "true"]
    return regions[0] if len(regions) == 1 else None


def read_field(a, resource, *, scroll=False, label=None):
    # Scroll only a real scroll container. Swiping across a clipped
    # non-scrollable modal can hit the IME or move focus to another field.
    for attempt in range(9 if scroll else 1):
        tree = a.tree()
        nodes = field_nodes(tree, resource)
        if len(nodes) == 1:
            return nodes[0]
        if len(nodes) > 1:
            break
        if obstructed_site_field(tree, resource):
            evidence = (label + "-" if label else "") + "obstruction-" + resource
            a.observe(evidence, {"resource": resource,
                      "keyboard": a.keyboard_shown(), "reason": "non-scrollable-site-search",
                      "visible_fields": sorted(name for name in SITE_FIELDS if field_nodes(tree, name))})
            a.capture(evidence)
            expect(False, "Поле " + resource + " скрыто в нескроллируемом диалоге поиска по сайту.")
        if not scroll:
            break
        region = field_scroll_container(tree, resource)
        if region is None:
            break
        if attempt < 8:
            left, top, right, bottom = bounds(region)
            x = (left + right) // 2
            upper = top + (bottom - top) // 8
            lower = bottom - (bottom - top) // 8
            down = attempt < 4
            a.shell("input", "swipe", x, lower if down else upper,
                    x, upper if down else lower, 380)
    raise Unavailable("Не подтверждено единственное поле " + resource)


def focused_field(a, resource, *, show_keyboard=False, label=None):
    a.hide_keyboard()
    a.wait_keyboard_hidden()
    node = read_field(a, resource, scroll=True, label=label)
    if node.get("focused") == "true" and not show_keyboard:
        return node
    a.tap_node(node)
    for _ in range(4):
        try:
            node = read_field(a, resource, scroll=True, label=label)
            if node.get("focused") == "true" and (not show_keyboard or a.keyboard_shown()):
                return node
        except Unavailable:
            pass
        time.sleep(.25)
    raise Unavailable("Не подтверждён фокус" + (" и IME" if show_keyboard else "") + " поля " + resource)


def clear_focused(a, resource, *, label=None):
    node = read_field(a, resource, label=label)
    if node.get("focused") != "true":
        raise Unavailable("Нельзя очищать неподтверждённое поле " + resource)
    old = field_value(node)
    if not old:
        return
    a.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
    a.key("KEYCODE_DEL")
    current = read_field(a, resource, label=label)
    if field_value(current):
        if current.get("focused") != "true":
            raise Unavailable("Фокус изменился при очистке " + resource)
        a.key("KEYCODE_MOVE_END")
        a.shell("input", "keyevent", *("KEYCODE_DEL" for _ in field_value(current)))
    node = read_field(a, resource, label=label)
    if node.get("focused") != "true" or field_value(node):
        raise Unavailable("Не подтверждена очистка поля " + resource)


def fill_native(a, resource, value, label):
    attempts = []
    # The URL test failed even though Maestro reported inputText COMPLETED.
    # Send ASCII key events directly, splitting literal %s across invocations.
    # One fallback is allowed only after reselecting and verifying the field.
    for method in (("adb", "maestro") if value.isascii() else ("maestro",)):
        focused_field(a, resource, label=label)
        clear_focused(a, resource, label=label)
        try:
            if method == "adb":
                for chunk in adb_text_chunks(value):
                    a.shell("input", "text", chunk)
            else:
                a.text(value, via_maestro=True)
        except Unavailable as error:
            attempts.append({"method": method, "error": str(error)})
            a.observe(label + "-input", attempts)
            continue
        node = read_field(a, resource, label=label)
        attempts.append({"method": method, "text": field_value(node),
                         "focused": node.get("focused"), "expected": value})
        a.observe(label + "-input", attempts)
        if node.get("focused") == "true" and field_value(node) == value:
            a.hide_keyboard()
            a.wait_keyboard_hidden()
            node = read_field(a, resource, scroll=True, label=label)
            expect(field_value(node) == value, "Текст поля " + resource + " потерян после скрытия IME.")
            return
    raise Unavailable("Ввод не подтверждён для поля " + resource + "; см. " + label + "-input.json")


def luminance(rgb):
    def linear(channel):
        c = channel / 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
    return sum(weight * linear(c) for weight, c in zip((.2126, .7152, .0722), rgb))


def contrast_ratio(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + .05) / (low + .05)


def ink_metrics(frame, rect):
    """Text band, excluding narrow caret and nearly full-width underlines."""
    w, h, raw = frame
    l, t, r, b = rect
    if not (0 <= l < r <= w and 0 <= t < b <= h):
        raise Unavailable("Поле выходит за границы кадра.")
    rows = [[tuple(raw[(y*w+x)*4:(y*w+x)*4+3]) for x in range(l, r)]
            for y in range(t, b)]
    background = Counter(color for row in rows for color in row).most_common(1)[0][0]
    width = r-l
    # In a focused Android editor the cursor can share the accent of the
    # bottom rule. Four blinking pixels can join sparse descenders to the
    # main band. Exclude only the matching tall, narrow stroke, never a
    # full column or all pixels of the accent color.
    for row in reversed(rows[len(rows)//2:]):
        accent, count = Counter(row).most_common(1)[0]
        if accent == background or count < .90 * width or max(accent)-min(accent) < 30:
            continue
        stroke = [x for x in range(width)
                  if sum(line[x] == accent for line in rows) >= .45 * len(rows)]
        if stroke and stroke[-1] - stroke[0] + 1 <= max(4, width//35):
            for line in rows:
                for x in stroke:
                    if line[x] == accent:
                        line[x] = background
        break
    bands, band = [], []
    gap = 0
    for row in rows:
        # Browser text contrasts with its background in all channels.
        # A saturated spell-check underline (red in the recorded dark
        # dialog) is decoration, not extra height of the text glyphs.
        foreground = []
        for color in row:
            delta = [c-d for c,d in zip(color, background)]
            foreground.append(min(delta) >= 30 or max(delta) <= -30)
        fg = [color for color, active in zip(row, foreground) if active]
        # Dense letters in a long URL can occupy over 65% of a row.
        # Exclude straight rules by their continuous run, not by treating
        # dense but disconnected glyph strokes as a horizontal underline.
        run = longest = 0
        for active in foreground:
            run = run + 1 if active else 0
            longest = max(longest, run)
        if max(5, width//35) <= len(fg) < width*.90 and longest < width*.50:
            # A blinking caret can move a sparse descender row just above
            # or below the foreground threshold. Keep nearby detected rows
            # in one text band, but never count the intervening empty rows
            # as glyph pixels. Separate distant labels and decorations.
            if gap > 2:
                if band:
                    bands.append(band)
                band = []
            band.append(fg)
            gap = 0
        else:
            gap += 1
    if band:
        bands.append(band)
    best = max(bands, key=len, default=[])
    ratios = sorted(contrast_ratio(background, color) for row in best for color in row)
    # Use a strong interior-pixel quantile rather than the single brightest pixel.
    ratio = ratios[min(len(ratios)-1, int(len(ratios)*.9))] if ratios else 1.0
    return {"ink_px": len(best), "contrast": ratio, "background": list(background)}


def fullscreen_ime(dump):
    return bool(re.search(r"\b(?:mInFullscreenMode|mIsFullscreen|mFullscreenMode)=true\b", dump))


def verify_field_ime(a, resource, label):
    if fullscreen_ime(a.shell("dumpsys", "input_method")):
        a.capture(label + "-fullscreen-ime")
        a.observe(label + "-ime-mode", {"fullscreen": True})
        if resource in SITE_FIELDS:
            expect(False, "Полноэкранная IME закрывает диалог поиска по сайту.")
        raise Unavailable("Полноэкранная IME закрывает измеряемое нативное поле.")


def sample_field(a, resource, value, label, *, keyboard=False):
    focused_field(a, resource, show_keyboard=keyboard, label=label)
    a.key("KEYCODE_MOVE_HOME")
    if not keyboard:
        a.hide_keyboard()
        a.wait_keyboard_hidden()
    node = read_field(a, resource, scroll=True, label=label)
    expect(field_value(node) == value, "Перед измерением поле " + resource + " потеряло текст.")
    if keyboard and (not a.keyboard_shown() or node.get("focused") != "true"):
        raise Unavailable("IME или фокус изменились до измерения " + resource)
    if keyboard:
        verify_field_ime(a, resource, label)
    rect = bounds(node)
    frame = decode_frame(a.adb("exec-out", "screencap"))
    actual = read_field(a, resource, label=label)
    if bounds(actual) != rect or field_value(actual) != value:
        raise Unavailable("Нестабильная геометрия или текст во время снимка " + resource)
    if keyboard and (not a.keyboard_shown() or actual.get("focused") != "true"):
        raise Unavailable("IME или фокус изменились во время снимка " + resource)
    if keyboard:
        verify_field_ime(a, resource, label)
    result = {"bounds": rect, "frame": list(frame[:2]), "density": density(a),
              "text": value, "keyboard": keyboard, **ink_metrics(frame, rect)}
    a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    a.observe(label + "-metrics", result)
    return result


def field_render_errors(sample, theme, *, reference=None):
    dp = sample["density"]
    l, t, r, b = sample["bounds"]
    errors = []
    if (b-t)/dp < 24 or (r-l)/dp < 48:
        errors.append("Недостаточная высота или ширина поля")
    if sample["ink_px"] < 5*dp:
        errors.append("Не видны отрисованные символы введённого текста")
    if reference is not None:
        if sample["ink_px"] < .80*reference["ink_px"]:
            errors.append("Вертикально обрезаны символы относительно контрольного текста")
        rl, rt, rr, rb = reference["bounds"]
        ref_dp = reference["density"]
        if (r-l)/dp < .90*(rr-rl)/ref_dp:
            errors.append("Поле заметно сужено относительно контрольного состояния")
        if (b-t)/dp < .85*(rb-rt)/ref_dp:
            errors.append("Поле заметно уменьшено по высоте относительно контрольного состояния")
    if sample["contrast"] < 3:
        errors.append("Недостаточный контраст отрисованного текста")
    level = luminance(sample["background"])
    if (theme == "dark" and level > .30) or (theme == "light" and level < .50):
        errors.append("Фон поля не соответствует подтверждённой теме")
    return errors


def snapshot_display(a):
    values = {}
    for namespace, key in (("system", "font_scale"), ("system", "accelerometer_rotation"),
                           ("system", "user_rotation"), ("secure", "show_ime_with_hard_keyboard")):
        raw = a.shell("settings", "get", namespace, key).strip()
        if raw != "null" and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
            raise Unavailable("Не подтверждено исходное значение " + key)
        values[(namespace, key)] = raw
    size = a.shell("wm", "size")
    physical = re.search(r"Physical size: (\d+x\d+)", size)
    override = re.search(r"Override size: (\d+x\d+)", size)
    if not physical:
        raise Unavailable("Не подтверждён исходный размер дисплея.")
    rotation = a.shell("wm", "user-rotation").strip()
    if not re.fullmatch(r"free|lock [0-3]", rotation):
        raise Unavailable("Не подтверждён исходный режим поворота дисплея.")
    frame = decode_frame(a.adb("exec-out", "screencap"))[:2]
    return values, override[1] if override else None, rotation, frame


def restore_display(a, original):
    values, override, rotation, frame = original
    # Redroid can retain the final landscape lock after settings writes.
    # Return to the saved angle before releasing a free rotation on a device
    # without a physical orientation sensor.
    if rotation == "free":
        angle = values[("system", "user_rotation")]
        a.shell("wm", "user-rotation", "lock", "0" if angle == "null" else angle)
    a.shell("wm", "size", override or "reset")
    for (namespace, key), value in values.items():
        if value == "null":
            a.shell("settings", "delete", namespace, key)
        else:
            a.shell("settings", "put", namespace, key, value)
    a.shell("wm", "user-rotation", *rotation.split())
    deadline = time.monotonic() + 15
    stable = 0
    samples = 0
    while time.monotonic() < deadline:
        # A late activity rotation can override the first lock (run 115).
        # Reapply only on mismatch, with the same bound as configure_display.
        if samples in (4, 12) and not stable:
            a.shell("wm", "user-rotation", *rotation.split())
        samples += 1
        actual = decode_frame(a.adb("exec-out", "screencap"))[:2]
        mode = a.shell("wm", "user-rotation").strip()
        stable = stable + 1 if actual == frame and mode == rotation else 0
        if stable == 2:
            return
        time.sleep(.5)
    raise Unavailable(f"Не восстановлен дисплей: ожидалось {rotation} {frame}, получено {mode} {actual}.")


def configure_display(a, profile):
    lang, scale, theme, viewport = profile
    # Select and verify the actual native browser theme before changing the
    # viewport; settings can have different navigation in landscape.
    locale(a, lang)
    theme_settings(a, theme, select=True)
    a.browser_toolbar()
    a.shell("settings", "put", "system", "font_scale", scale)
    a.shell("settings", "put", "secure", "show_ime_with_hard_keyboard", "1")
    a.shell("settings", "put", "system", "accelerometer_rotation", "0")
    a.shell("settings", "put", "system", "user_rotation", "1" if viewport == "landscape" else "0")
    if viewport == "narrow":
        dp = density(a)
        a.shell("wm", "size", f"{round(320*dp)}x{round(640*dp)}")
    locale(a, lang)
    # Relaunch for the locale/font can reset the window manager's
    # applied rotation. Lock it after recreation, not just before it.
    rotation = "1" if viewport == "landscape" else "0"
    a.shell("wm", "user-rotation", "lock", rotation)
    if float(a.shell("settings", "get", "system", "font_scale").strip()) != float(scale):
        raise Unavailable("Android не подтвердил масштаб шрифта.")
    dp = density(a)
    # Activity recreation and SurfaceFlinger rotation are asynchronous.
    # Require two consecutive correctly oriented frames; never infer the
    # actual viewport merely from the settings command.
    deadline = time.monotonic() + 15
    previous = None
    samples = []
    while time.monotonic() < deadline:
        if len(samples) in (4, 12):
            a.shell("wm", "user-rotation", "lock", rotation)
        w, h, _ = decode_frame(a.adb("exec-out", "screencap"))
        samples.append([w, h])
        valid = (w > h if viewport == "landscape" else w < h)
        valid = valid and (viewport != "narrow" or 315 <= w/dp <= 325)
        if valid and previous == (w, h):
            return {"profile": list(profile), "frame": [w, h], "density": dp,
                    "frame_samples": samples}
        previous = (w, h) if valid else None
        time.sleep(.5)
    a.observe("display-orientation-" + "-".join(profile),
              {"frames": samples, "density": dp, "requested_rotation": rotation,
               "wm_rotation": a.shell("wm", "user-rotation").strip(),
               "settings_rotation": a.shell("settings", "get", "system", "user_rotation").strip()})
    raise Unavailable("Не подтверждены стабильные физические размеры и ориентация кадра.")
