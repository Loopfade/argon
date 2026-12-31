"""Measure the rendered theme on Android and on an ordinary HTTP page."""

from collections import Counter
import json
import re
import struct
import time
import zlib

from android_adapter import Unavailable, bounds, expect
from android_home import restart, wait_foreground_document
from startup_frames import observe_launch
from ua_fixture import Fixture


THEME_PAGE = b"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Argon rendered theme fixture</title>
<style>html,body{height:100%;margin:0;background:#fff;color:#000}</style>
<h1>Argon rendered theme fixture</h1>"""


def decode_frame(raw):
    if len(raw) < 16:
        raise Unavailable("Android не предоставил данные снимка для измерения цветов.")
    width, height, pixel_format = struct.unpack_from("<III", raw)
    offset = len(raw) - width * height * 4
    if pixel_format not in (1, 2) or offset not in (12, 16) or min(width, height) < 12:
        raise Unavailable("Формат Android screencap не подходит для измерения RGB.")
    return width, height, raw[offset:]


def screen_color(frame, rect=None):
    width, height, pixels = frame
    left, top, right, bottom = rect or (width // 4, height * 5 // 9, width * 3 // 4, height * 7 // 9)
    right, bottom = min(right, width), min(bottom, height)
    left, top = max(left, 0), max(top, 0)
    if right <= left or bottom <= top:
        raise Unavailable("Границы измеряемой поверхности вышли за рамки снимка.")
    dx, dy = max(1, (right - left) // 20), max(1, (bottom - top) // 20)
    colors = Counter()
    for y in range(top + dy // 2, bottom, dy):
        for x in range(left + dx // 2, right, dx):
            start = (y * width + x) * 4
            colors[pixels[start:start + 3]] += 1
    return tuple(colors.most_common(1)[0][0])


def frame_png(frame):
    """Losslessly save the RGB pixels from the same raw Android frame."""
    width, height, pixels = frame
    rgb = bytearray(width * height * 3)
    for channel in range(3):
        rgb[channel::3] = pixels[channel::4]
    stride = width * 3
    scanlines = b"".join(b"\0" + rgb[start:start + stride] for start in range(0, len(rgb), stride))
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


def stable_tail(samples):
    return len(samples) >= 3 and samples[-1]["elapsed"] >= 1.5 and all(
        sample["colors"] == samples[-1]["colors"] for sample in samples[-3:])


def sample_rendered(a, label, regions, *, timeout=25):
    """Judge settled pixels irrespective of whether they match the expected theme.

    ADB screencap can take several seconds on loaded reDroid workers. Allow
    enough time for three independent captures without changing the RGB oracle.
    """
    started = time.monotonic()
    samples = []
    first = frame = None
    while time.monotonic() - started < timeout:
        frame = decode_frame(a.adb("exec-out", "screencap"))
        if first is None:
            first = frame
        colors = {name: screen_color(frame, rect) for name, rect in regions.items()}
        samples.append({"elapsed": time.monotonic() - started, "colors": colors})
        if stable_tail(samples):
            break
        time.sleep(.30)
    a.observe(label + "-samples", samples)
    if first is not None:
        a.run.capture.snapshot(label + "-first-sample", png=frame_png(first))
        a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
    if not stable_tail(samples):
        raise Unavailable(f"Не подтверждена стабильная отрисовка поверхности {label}.")
    return samples[-1]["colors"]


def theme_settings(a, mode, *, select):
    a.settings(r"Appearance|Внешний вид", r"Theme|Тема")
    expect(a.find(resource="radio_button_layout", required=False) is not None,
           "Экран темы не показал нативную группу вариантов.")
    row = a.find(resource=mode, scroll=True)
    if select:
        a.tap_node(row)
        # A theme change can recreate settings. Reopen to read the settled activity.
        a.browser_toolbar()
        a.settings(r"Appearance|Внешний вид", r"Theme|Тема")
        row = a.find(resource=mode, scroll=True)
    radio = a.matches(row, resource="radio_button")
    if len(radio) != 1:
        raise Unavailable(f"Android не сообщил состояние переключателя темы {mode}.")
    expect(radio[0].get("checked") == "true", f"На экране темы не подтверждён выбранный режим {mode}.")
    if select and mode in {"dark", "system_default"}:
        darken = a.find(resource="darken_websites", scroll=True)
        if darken.get("checked") != "true":
            a.tap_node(darken)
        expect(a.find(resource="darken_websites").get("checked") == "true",
               "Не включилось автоматическое затемнение обычной страницы.")


def measure_theme(a, url, label, expected):
    left, top, right, bottom = bounds(a.find(resource="recycler_view"))
    # Theme cards are elevated. Sample the flat settings background at the outside edge.
    inset = max(1, (right - left) // 50)
    colors = sample_rendered(a, label + "-settings",
                             {"settings": (left + inset, top, left + inset * 2, bottom)})

    a.browser_toolbar()
    a.use_tab(None)
    if a.navigate(url):
        raise Unavailable("Тестовая страница для измерения темы недоступна.")
    a.wait_web(f"location.href === {json.dumps(url)} && document.readyState === 'complete'"
               " && document.visibilityState === 'visible' && document.title === 'Argon rendered theme fixture'")
    toolbar = bounds(a.find(resource="menu_button"))
    colors.update(sample_rendered(a, label + "-site-and-toolbar", {"site": None, "toolbar": toolbar}))
    a.wait_web(f"location.href === {json.dumps(url)} && document.readyState === 'complete'"
               " && document.visibilityState === 'visible' && document.title === 'Argon rendered theme fixture'")

    a.open_menu(dismiss_keyboard=False)
    menu = bounds(a.find(resource="app_menu_list"))
    colors.update(sample_rendered(a, label + "-menu", {"menu": menu}))
    a.find(resource="app_menu_list")
    a.dismiss_menu()
    a.observe(label + "-rgb", colors)
    if expected == "light":
        expect(all(min(rgb) >= 160 for rgb in colors.values()),
               f"В режиме {label} одна из поверхностей не получила светлую тему.")
    else:
        expect(all(max(rgb) <= 96 for rgb in colors.values()),
               f"В режиме {label} одна из поверхностей не получила тёмную тему.")
        if expected == "amoled":
            expect(all(colors[surface] == (0, 0, 0) for surface in ("settings", "toolbar", "site")),
                   "AMOLED не отрисовал чёрный фон настроек, панели или тестовой страницы.")
    return colors


def current_os_theme(a):
    captured = re.search(r"Night mode: (yes|no|auto|custom)\b", a.shell("cmd", "uimode", "night"))
    return captured[1] if captured else None


def set_os_theme(a, mode):
    if current_os_theme(a) != mode:
        a.shell("cmd", "uimode", "night", mode)
    if current_os_theme(a) != mode:
        raise Unavailable("Устройство не позволило переключить системную тему Android.", reason="PRECONDITION")


def theme_native(a, *, settled_only=False):
    with Fixture(a.folder / "theme-http.jsonl", page=THEME_PAGE) as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/"
        os_theme = current_os_theme(a)
        try:
            a.step(1)
            for mode, expected in (("light", "light"), ("dark", "dark"), ("dark_amoled", "amoled")):
                theme_settings(a, mode, select=True)
                measure_theme(a, url, mode, expected)
            if os_theme is None:
                raise Unavailable("Три ручных режима проверены, команда системной темы Android недоступна.",
                                  reason="PRECONDITION")
            set_os_theme(a, "no")
            theme_settings(a, "system_default", select=True)
            measure_theme(a, url, "system-light", "light")

            a.step(2)
            theme_settings(a, "dark_amoled", select=True)
            a.browser_toolbar()
            restart(a)
            theme_settings(a, "dark_amoled", select=False)
            measure_theme(a, url, "amoled-after-restart", "amoled")
            theme_settings(a, "system_default", select=True)
            set_os_theme(a, "yes")
            theme_settings(a, "system_default", select=False)
            measure_theme(a, url, "system-dark", "dark")

            if settled_only:
                return "Измерены четыре режима, сохранение AMOLED и смена системной темы; первые кадры проверяются отдельно."
            a.step(3)
            for mode, expected in (("no", "light"), ("yes", "dark")):
                set_os_theme(a, mode)
                a.exit_app()
                a.run.capture.wait_for_transition()
                requested_at = time.time_ns()
                cold_url = url + "?cold=" + expected
                a.open(cold_url)
                wait_foreground_document(a, cold_url, "document.readyState === 'complete'"
                                         " && document.title === 'Argon rendered theme fixture'",
                                         label="cold-" + expected)
                observe_launch(a, "cold-" + expected, {"launch_requested_at_ns": requested_at,
                                                       "page_ready_at_ns": time.time_ns()})
                a.capture("cold-" + expected)
            a.finish_step()
        finally:
            if os_theme is not None:
                set_os_theme(a, os_theme)
    raise Unavailable("Подтверждены цвета настроек, панели, меню и сайта, сохранение темы и смена темы Android. "
                      "Для светлого и тёмного запуска сохранены временные метки. Первый кадр требует просмотра видео.",
                      reason="MANUAL_REVIEW")


def theme_settled(a):
    return theme_native(a, settled_only=True)
