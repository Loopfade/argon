"""Measured, focused native text input on the disposable Android test device."""
import re
import time
from collections import Counter

from android_adapter import Unavailable, bounds, expect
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


def resource_id(node):
    name = node.get("resource-id", "").rsplit(":id/", 1)
    if len(name) != 2 or not name[1]:
        raise Unavailable("Не подтверждён стабильный resource-id нативного поля.")
    return name[1]


def read_field(a, resource, *, scroll=False):
    if scroll:
        a.find(resource=resource, kind="EditText", scroll=True)
    nodes = a.matches(a.tree(), resource=resource, kind="EditText")
    if len(nodes) != 1:
        raise Unavailable("Не подтверждено единственное поле " + resource)
    return nodes[0]


def focused_field(a, resource, *, show_keyboard=False):
    a.hide_keyboard()
    a.wait_keyboard_hidden()
    node = read_field(a, resource, scroll=True)
    a.tap_node(node)
    for _ in range(4):
        try:
            node = read_field(a, resource)
            if node.get("focused") == "true" and (not show_keyboard or a.keyboard_shown()):
                return node
        except Unavailable:
            pass
        time.sleep(.25)
    raise Unavailable("Не подтверждён фокус" + (" и IME" if show_keyboard else "") + " поля " + resource)


def clear_focused(a, resource):
    node = read_field(a, resource)
    if node.get("focused") != "true":
        raise Unavailable("Нельзя очищать неподтверждённое поле " + resource)
    old = field_value(node)
    if not old:
        return
    a.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
    a.key("KEYCODE_DEL")
    current = read_field(a, resource)
    if field_value(current):
        if current.get("focused") != "true":
            raise Unavailable("Фокус изменился при очистке " + resource)
        a.key("KEYCODE_MOVE_END")
        a.shell("input", "keyevent", *("KEYCODE_DEL" for _ in field_value(current)))
    node = read_field(a, resource)
    if node.get("focused") != "true" or field_value(node):
        raise Unavailable("Не подтверждена очистка поля " + resource)


def fill_native(a, resource, value, label):
    attempts = []
    # The URL test failed even though Maestro reported inputText COMPLETED.
    # Send ASCII key events directly, splitting literal %s across invocations.
    # One fallback is allowed only after reselecting and verifying the field.
    for method in (("adb", "maestro") if value.isascii() else ("maestro",)):
        focused_field(a, resource)
        clear_focused(a, resource)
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
        node = read_field(a, resource)
        attempts.append({"method": method, "text": field_value(node),
                         "focused": node.get("focused"), "expected": value})
        a.observe(label + "-input", attempts)
        if node.get("focused") == "true" and field_value(node) == value:
            a.hide_keyboard()
            a.wait_keyboard_hidden()
            node = read_field(a, resource, scroll=True)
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
    bands, band = [], []
    for row in rows:
        fg = [color for color in row if max(abs(c-d) for c,d in zip(color, background)) >= 40]
        # At least 3% of the field width; a cursor alone is not text evidence.
        if max(5, width//35) <= len(fg) < width*.65:
            band.append(fg)
        else:
            if band:
                bands.append(band)
            band = []
    if band:
        bands.append(band)
    best = max(bands, key=len, default=[])
    ratios = sorted(contrast_ratio(background, color) for row in best for color in row)
    # Use a strong interior-pixel quantile rather than the single brightest pixel.
    ratio = ratios[min(len(ratios)-1, int(len(ratios)*.9))] if ratios else 1.0
    return {"ink_px": len(best), "contrast": ratio, "background": list(background)}


def sample_field(a, resource, value, label, *, keyboard=False):
    focused_field(a, resource, show_keyboard=keyboard)
    a.key("KEYCODE_MOVE_HOME")
    if not keyboard:
        a.hide_keyboard()
        a.wait_keyboard_hidden()
    node = read_field(a, resource, scroll=not keyboard)
    expect(field_value(node) == value, "Перед измерением поле " + resource + " потеряло текст.")
    if keyboard and (not a.keyboard_shown() or node.get("focused") != "true"):
        raise Unavailable("IME или фокус изменились до измерения " + resource)
    rect = bounds(node)
    frame = decode_frame(a.adb("exec-out", "screencap"))
    actual = read_field(a, resource)
    if bounds(actual) != rect or field_value(actual) != value:
        raise Unavailable("Нестабильная геометрия или текст во время снимка " + resource)
    if keyboard and (not a.keyboard_shown() or actual.get("focused") != "true"):
        raise Unavailable("IME или фокус изменились во время снимка " + resource)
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
    if reference is not None and sample["ink_px"] < .80*reference["ink_px"]:
        errors.append("Вертикально обрезаны символы относительно контрольного текста")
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
    return values, override[1] if override else None


def restore_display(a, original):
    values, override = original
    a.shell("wm", "size", override or "reset")
    for (namespace, key), value in values.items():
        if value == "null":
            a.shell("settings", "delete", namespace, key)
        else:
            a.shell("settings", "put", namespace, key, value)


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
    if float(a.shell("settings", "get", "system", "font_scale").strip()) != float(scale):
        raise Unavailable("Android не подтвердил масштаб шрифта.")
    w, h, _ = decode_frame(a.adb("exec-out", "screencap"))
    dp = density(a)
    if (viewport == "landscape" and w <= h) or (viewport != "landscape" and w >= h):
        raise Unavailable("Не подтверждена ориентация физического кадра.")
    if viewport == "narrow" and not 315 <= w/dp <= 325:
        raise Unavailable("Не подтверждён узкий экран 320dp.")
    return {"profile": list(profile), "frame": [w, h], "density": dp}
