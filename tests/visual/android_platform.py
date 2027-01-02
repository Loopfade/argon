"""Adapters for APK behavior across Android, network and WebContents."""

from contextlib import contextmanager, ExitStack
from itertools import groupby
import json
import os
from pathlib import Path
import re
import subprocess
import time
from threading import Event
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from android_adapter import APP, ROOT, TargetNotReady, Unavailable, bounds, expect, preserving_cleanup
from android_fixture import open_fixture, requests, secure_fixture
from android_home import native_new_tab, restart, wait_new_tab
from android_media import MEDIA_ELEMENT, check_deadline, media_state, moves, open_media, sample_background, wait_state
from android_navigation import nav_modes
from android_settings import add_media, remove_media, settings_page, switch, switch_control
from android_theme import decode_frame, screen_color
from https_fixture import CHILD_HOST, FIRST_HOST, SECOND_HOST
from pwa_fixture import pwa_site


def document(a, url):
    error = a.navigate(url)
    if error:
        return {"requested": url, "error": error}
    host = urlsplit(url).hostname
    expected = json.dumps(host)
    a.wait_web(f"location.hostname === {expected} && document.readyState !== 'loading'")
    return a.evaluate("""({url: location.href, secure: isSecureContext, title:document.title,
                          status:performance.getEntriesByType('navigation')[0]?.responseStatus})""")


def verify_https(a, url):
    result = document(a, url)
    if result.get("error") or not result.get("secure"):
        raise Unavailable(f"Подключение к контрольному HTTPS-хосту {urlsplit(url).hostname} недоступно.")
    return result


def desktop_menu(a):
    a.open_menu(dismiss_keyboard=False)
    item = a.find(r"Desktop site|Версия для ПК", scroll=True)
    description = item.get("content-desc", "").lower()
    if description.startswith(("turn on ", "включить ")):
        previous = False
    elif description.startswith(("turn off ", "выключить ", "отключить ")):
        previous = True
    else:
        raise Unavailable("Android не сообщил состояние пункта «Версия для ПК».")
    return item, previous


def desktop(a, enabled):
    item, previous = desktop_menu(a)
    if enabled == previous:
        a.dismiss_menu()
        return False
    a.tap_node(item)
    return True


def ua_measurement(a):
    return a.evaluate("""({ua:navigator.userAgent, width:innerWidth, height:innerHeight,
                          scale:visualViewport?.scale, scroll:scrollY,
                          layout:document.querySelector('#mode') ? getComputedStyle(document.querySelector('#mode'), '::after').content : null,
                          form:document.querySelector('input')?.value ?? null,
                          url:location.href, time_origin:performance.timeOrigin,
                          ready:document.readyState === 'complete',
                          document_id:window.argonFixtureDocument ?? null})""")


def ua_traffic(traffic, url):
    parts = urlsplit(url)
    query = "?" + parts.query if parts.query else ""
    return tuple(requests(traffic, host=parts.netloc, path=path + query)
                 for path in (parts.path, "/subresource"))


def ua_document_sample(reading, url, navigation, resource, offsets):
    if not reading or reading["url"] != url or not reading["ready"] or not reading["document_id"]:
        return None
    document_id = reading["document_id"]
    nav = next((row for row in reversed(navigation[offsets[0]:]) if row.get("document_id") == document_id), None)
    subresource = next((row for row in reversed(resource[offsets[1]:]) if row.get("document_id") == document_id), None)
    if nav and subresource:
        return {**reading, "navigation": nav, "resource": subresource}
    return None


def coherent_user_agent(sample):
    return sample["ua"] == sample["navigation"]["ua"] == sample["resource"]["ua"]


def measured_ua(a, traffic, url, *, offsets=(0, 0), expectation=1):
    until = time.monotonic() + 8
    while time.monotonic() < until:
        reading = ua_measurement(a)
        navigation, resource = ua_traffic(traffic, url)
        sample = ua_document_sample(reading, url, navigation, resource, offsets)
        if sample:
            if not coherent_user_agent(sample):
                a.observe("ua-mismatch", sample)
                expect(False, "Строки JS, HTTP-навигации и HTTP-подресурса одного документа различаются.", expectation)
            return sample
        time.sleep(0.25)
    raise Unavailable("HTTPS-стенд не связал DOM, навигацию и подресурс одного документа для измерения User-Agent.")


def race_user_agent(a, traffic, url, offsets, expected, label):
    observations = []
    signature = None
    stable_since = None
    settled = None
    until = time.monotonic() + 18
    while time.monotonic() < until:
        try:
            reading = ua_measurement(a)
        except Unavailable:
            reading = None  # The old renderer can disconnect while a new document commits.
        navigation, resource = ua_traffic(traffic, url)
        sample = ua_document_sample(reading, url, navigation, resource, offsets)
        if sample:
            current = (sample, len(navigation), len(resource))
            if current != signature:
                signature = current
                stable_since = time.monotonic()
                settled = None
                observations.append(sample)
            elif time.monotonic() - stable_since >= 1.5:
                settled = sample
                if coherent_user_agent(settled) and settled["ua"] == expected:
                    break
        else:
            signature = stable_since = settled = None
        time.sleep(0.25)

    a.observe(label, {"expected": expected, "actual": settled, "observations": observations,
                      "requests": ua_traffic(traffic, url)[0]})
    if settled is None:
        raise Unavailable("После гонки не подтверждён устойчивый документ с измеряемыми запросами.",
                          passed_expectations=(1, 2))
    expect(coherent_user_agent(settled), "После гонки расходятся строки UA документа и его запросов.", 3)
    expect(settled["ua"] == expected, "После гонки остался User-Agent промежуточного выбора.", 3)
    return settled


def chrome_client_hints(reading, enabled, *, mobile_hint="?1"):
    hints = [reading[item]["client_hints"] for item in ("navigation", "resource")]
    return (hints[0] == hints[1] and bool(hints[0].get("sec-ch-ua"))
            and bool(hints[0].get("sec-ch-ua-platform"))
            and hints[0].get("sec-ch-ua-mobile") == ("?0" if enabled else mobile_hint))


def change_viewport(a):
    before = ua_measurement(a)
    a.cdp("Input.synthesizePinchGesture", {"x": 150, "y": 260, "scaleFactor": 1.65,
                                            "relativeSpeed": 450, "gestureSourceType": "touch"})
    a.evaluate("scrollTo(0, 420)")
    a.wait_web(f"Math.abs(visualViewport.scale - {before['scale']}) > .05 && scrollY > 50")
    return ua_measurement(a)


def wait_for_ua_navigation(a, url, previous, title="Argon UA fixture", *, foreground=False):
    visibility = "document.visibilityState === 'visible' && " if foreground else ""
    try:
        return a.wait_web(f"location.href === {json.dumps(url)} && isSecureContext && "
                          f"{visibility}document.readyState === 'complete' && document.title === {json.dumps(title)} && "
                          f"performance.timeOrigin > {previous} && performance.timeOrigin", timeout=25)
    except Unavailable:
        detail = {"expected_url": url, "previous_time_origin": previous, "target": a.target}
        try:
            detail["tabs"] = a.tabs()
            detail["history"] = a.cdp("Page.getNavigationHistory")
        except Unavailable as error:
            detail["diagnostic_error"] = str(error)
        a.observe("ua-navigation-timeout", detail)
        raise


def foreground_ua_document(a, *, url=None, target=None, allow_interactive=False, timeout=10):
    previous_target = a.target
    until = time.monotonic() + timeout
    tab_ids, observed = [], {}
    while time.monotonic() < until:
        visible = []
        tabs = a.tabs()
        tab_ids = [tab["id"] for tab in tabs]
        observed = {}
        for tab in tabs:
            if (target is not None and tab["id"] != target) or (url is not None and tab["url"] != url):
                continue
            a.use_tab(tab["id"])
            try:
                state = a.evaluate("""({url:location.href, time_origin:performance.timeOrigin,
                    ready:document.readyState === 'complete', interactive:document.readyState === 'interactive',
                    visible:document.visibilityState === 'visible'})""")
            except Unavailable as error:
                observed[tab["id"]] = {"error": str(error)}
                continue
            observed[tab["id"]] = state
            if (state and (state["ready"] or (allow_interactive and state.get("interactive")))
                    and state["visible"] and (url is None or state["url"] == url)):
                visible.append((tab["id"], state))
        if len(visible) == 1:
            tab_id, state = visible[0]
            a.use_tab(tab_id)
            return state
        time.sleep(0.25)
    a.use_tab(previous_target)
    a.observe("foreground-document-timeout", {"target": target, "requested_url": url,
              "timeout_seconds": timeout, "tab_ids": tab_ids, "documents": observed})
    raise Unavailable("DevTools не подтвердил готовый документ в нужной видимой вкладке.")


def open_ua_site(a, url, title="Argon UA fixture"):
    # Page.navigate starts below Android TabImpl.loadUrl, which resolves the
    # destination's desktop-site exception for browser-initiated navigation.
    a.browser_toolbar()
    page = foreground_ua_document(a, target=a.target)
    if page["url"] == "chrome://argon/":
        # Tablet home deliberately hides the central search field. Prefer the
        # real toolbar when it is present; only use the phone WebUI entry point
        # when the native address bar is not exposed yet.
        a.home()
        native_bar = a.find(resource="url_bar", required=False)
        if native_bar is None:
            a.web_click("#search-input")
        elif native_bar.get("focused") != "true":
            a.tap_node(native_bar)
    bar = a.find(resource="url_bar", kind="EditText")
    if bar.get("focused") != "true":
        a.tap_node(bar)
    a.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
    a.text(url)
    a.key("KEYCODE_ENTER")
    committed = wait_for_ua_navigation(a, url, page["time_origin"], title, foreground=True)
    a.wait_keyboard_hidden()
    # Do not let a subsequent menu operation run on a different document.
    if not a.wait_web(f"location.href === {json.dumps(url)} && document.visibilityState === 'visible' && "
                      f"performance.timeOrigin === {committed}", timeout=5):
        raise Unavailable("Документ изменился при закрытии адресной строки.")
    return committed


def chrome_ua_viewport(a):
    with secure_fixture(a, "chrome-viewport") as (port, traffic):
        url = f"https://{FIRST_HOST}:{port}/?case=UA-003"
        evidence = []
        for step, enabled in enumerate((False, True, False), 1):
            a.step(step)
            offsets = tuple(len(rows) for rows in ua_traffic(traffic, url))
            if step == 1:
                started = open_fixture(a, url)
            else:
                expect(desktop(a, enabled), "Меню не переключило режим текущей вкладки.", 3)
                started = wait_for_ua_navigation(a, url, started)
            reading = measured_ua(a, traffic, url, offsets=offsets)
            evidence.append({"desktop": enabled, **reading})
            a.observe("chrome-mobile-desktop-mobile", evidence)
            a.capture(f"chrome-mode-{step}")
            settled = a.evaluate("({started:performance.timeOrigin, scroll:scrollY})")
            if not settled or settled["started"] != started:
                raise Unavailable("Документ изменился между замером и снимком режима сайта.")
            evidence[-1]["settled_scroll"] = settled["scroll"]
            a.observe("chrome-mobile-desktop-mobile", evidence)
            expect("Chrome/" in reading["ua"] and ("Android" in reading["ua"]) != enabled
                   and chrome_client_hints(reading, enabled),
                   "Штатный Chrome не вернул соответствующие режиму UA и Client Hints.", 1)
            mode = "версия для ПК" if enabled else "мобильная версия"
            expect(abs(settled["scroll"]) <= 2,
                   f"{mode}: после загрузки и снимка scrollY={settled['scroll']}, ожидалось начало страницы.", 2)
            if step < 3:
                evidence[-1]["after_gesture"] = change_viewport(a)
        mobile, desktop_reading, returned = evidence
        expect(desktop_reading["width"] > mobile["width"] and desktop_reading["layout"] != mobile["layout"],
               "Версия для ПК не изменила ширину viewport и контрольную разметку.", 1)
        expect(abs(desktop_reading["scale"] - mobile["after_gesture"]["scale"]) > .05,
               "Версия для ПК сохранила ручное увеличение мобильной страницы.", 2)
        expect(returned["ua"] == mobile["ua"] and returned["width"] == mobile["width"]
               and returned["layout"] == mobile["layout"] and abs(returned["scale"] - mobile["scale"]) <= .05,
               "Возврат в мобильный режим не восстановил исходную разметку и начальный масштаб.", 2)
        expect(abs(returned["scale"] - desktop_reading["after_gesture"]["scale"]) > .05,
               "Мобильная версия сохранила ручное увеличение из режима для ПК.", 2)
    return "Штатный Chrome прошёл HTTPS-цикл мобильная → ПК → мобильная. UA, Client Hints, viewport, прокрутка и масштаб измерены на каждой загрузке."


def confirm_ua_restart(a):
    previous = a.process_id()
    a.tap(r"Restart|Перезапустить", resource="button1")
    a.disconnect_devtools()
    a.wait_process_replaced(previous)
    a.browser_toolbar()


def preset_strings(a):
    checkout = Path(os.environ.get("ARGON_VISUAL_SOURCE", ROOT / "_regression_source"))
    location = "chromium_overlay/chrome/android/java/src/org/chromium/chrome/browser/base/ArgonUserAgent.java"
    sha = a.run.identity["candidate"]["source_sha"]
    try:
        source = subprocess.check_output(["git", "-C", str(checkout), "show", f"{sha}:{location}"],
                                         text=True, timeout=15, stderr=subprocess.PIPE)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable(f"Исходник пресетов UA для APK {sha} недоступен.", reason="DEPENDENCY") from error

    literal = r'"(?:[^"\\]|\\.)*"'
    constants = {name: json.loads(value) for name, value in
                 re.findall(rf"\bString\s+(\w+)\s*=\s*({literal})\s*;", source)}
    token = rf"(?:{literal}|[A-Z_]+)"
    expression = rf"{token}(?:\s*\+\s*{token})*"

    def expand(value):
        return "".join(json.loads(part) if part.startswith('"') else constants[part]
                       for part in re.findall(token, value))

    try:
        return {name: {False: expand(mobile), True: expand(desktop_value)} for name, desktop_value, mobile in
                re.findall(rf"case\s+(FIREFOX|YANDEX)\s*->\s*desktop\s*\?\s*({expression})\s*:\s*({expression})\s*;",
                           source)}
    except (KeyError, ValueError) as error:
        raise Unavailable(f"Не удалось извлечь точные строки пресетов UA из исходника {sha}.") from error


def rds_settings(a):
    a.settings(r"Site settings|Настройки сайтов", r"Desktop site|Версия для ПК")


def rds_controls(a):
    for attempt in range(3):
        tree = a.tree()
        choices = {}
        for mode, resource in ((True, "positive"), (False, "negative")):
            for row in a.matches(tree, resource=resource):
                buttons = a.matches(row, resource="radio_button", kind="RadioButton")
                if len(buttons) == 1:
                    choices[mode] = (row, buttons[0].get("checked") == "true")
        if len(choices) == 2:
            break
        if attempt < 2:
            a.swipe(tree, down=False)
    if not choices:
        row, switch_node = switch_control(a, r"Desktop site|Версия для ПК")
        target = switch_node if switch_node.get("clickable") == "true" else row
        enabled = switch_node.get("checked") == "true"
        choices = {True: (target, enabled), False: (target, not enabled)}
    selected = [mode for mode, (_, checked) in choices.items() if checked]
    if len(choices) != 2 or len(selected) != 1:
        raise Unavailable("Экран «Версия для ПК» не показал однозначный выбранный режим.")
    return selected[0], choices


def set_rds_mode(a, desktop_mode):
    mode, choices = rds_controls(a)
    if mode == desktop_mode:
        return
    a.tap_node(choices[desktop_mode][0])
    mode, _ = rds_controls(a)
    expect(mode == desktop_mode, "Глобальный режим сайта не изменился после выбора.")


def add_rds_exception(a, host):
    a.tap(r"Add site(?: exception)?|Добавить сайт|Добавить исключение", scroll=True)
    a.replace_text(a.find(kind="EditText"), host)
    scope = a.find(resource="add_site_dialog_checkbox", required=False)
    if scope is not None:
        checkboxes = a.matches(scope, resource="checkbox", kind="CheckBox")
        if len(checkboxes) != 1:
            raise Unavailable("Диалог исключения не показал, на какие хосты распространяется правило.")
        if checkboxes[0].get("checked") == "true":
            a.tap_node(scope)
            expect(a.find(resource="checkbox", kind="CheckBox").get("checked") == "false",
                   "Исключение не ограничено выбранным хостом.")
    a.tap(r"Add|Добавить", resource="button1")


def rds_rules(a):
    for desktop_mode, host in ((True, FIRST_HOST), (False, SECOND_HOST)):
        rule = rf"(?:\[\*\.\])?{re.escape(host)}"
        if a.find(rule, resource="title", scroll=True, required=False) is None:
            category = (r"Always request desktop site|Всегда запрашивать версию для ПК" if desktop_mode else
                        r"Always request mobile site|Всегда запрашивать мобильную версию")
            a.tap(rf"(?:{category})(?: \(\d+\))?", resource="title", scroll=True)
            a.find(rule, resource="title", scroll=True)


def rds_defaults(a):
    rds_settings(a)
    for default, host in ((False, FIRST_HOST), (True, SECOND_HOST)):
        set_rds_mode(a, default)
        add_rds_exception(a, host)
    set_rds_mode(a, False)
    rds_rules(a)
    a.capture("automatic-site-rules")
    a.browser_toolbar()


def user_agent_families(a):
    presets = preset_strings(a)
    if set(presets) != {"FIREFOX", "YANDEX"}:
        raise Unavailable("Исходник APK не содержит двух однозначно заданных пар пресетов UA.")
    readings = []
    custom = "ArgonVisualTest/1.0"
    apply_label = r"Apply User-Agent|Применить User-Agent"
    with secure_fixture(a, "families") as (port, traffic):
        url = f"https://{SECOND_HOST}:{port}/"
        control_title = "Argon UA desktop rule control"
        control = f"https://{FIRST_HOST}:{port}/?" + urlencode({"restore": "control", "title": control_title})

        def measure(family, enabled, phase):
            unique_url = url + f"?measurement={len(readings)}"
            document_started = open_ua_site(a, unique_url)
            if desktop(a, enabled):
                # The native desktop command reloads the document. Its navigation must
                # finish before reading the UA and headers of that same document.
                wait_for_ua_navigation(a, unique_url, document_started, foreground=True)
            reading = {"family": family, "desktop": enabled, "phase": phase,
                       **measured_ua(a, traffic, unique_url, expectation=4)}
            readings.append(reading)
            a.observe("user-agent-matrix", readings)
            if family == "Chrome":
                expect("Chrome/" in reading["ua"] and chrome_client_hints(reading, enabled),
                       "Штатный Chrome не вернул соответствующие режиму UA/Client Hints.", 1)
            else:
                expect(not reading["navigation"]["client_hints"] and not reading["resource"]["client_hints"],
                       "Подменённое семейство отправило Sec-CH-UA заголовки.", 4)
            return reading

        def verify_control(ua):
            a.use_tab(None)
            a.tap(resource="tab_switcher_button")
            expect(a.tap(re.escape(control_title), scroll=True, required=False),
                   "Перезапуск не восстановил независимую вкладку с сохранённым правилом.", 5)
            try:
                offsets = tuple(len(rows) for rows in ua_traffic(traffic, control))
                reload_ua_document(a, control, title=control_title)
                reading = measured_ua(a, traffic, control, offsets=offsets, expectation=4)
                expect(reading["ua"] == ua, "Независимая вкладка перестала применять сохранённое правило ПК.", 5)
            finally:
                a.use_tab(None)

        a.step(1)
        rds_defaults(a)
        open_ua_site(a, control, control_title)
        control_ua = measured_ua(a, traffic, control)
        native_new_tab(a)
        original = {enabled: measure("Chrome", enabled, "initial") for enabled in (False, True)}
        a.observe("automatic-desktop-control", {"actual": control_ua, "expected": original[True]["ua"]})
        expect(control_ua["ua"] == original[True]["ua"] and chrome_client_hints(control_ua, True),
               "Настольное правило независимой вкладки не сработало.", 5)
        a.step(2)

        settings_page(a, "ua")
        previous = a.process_id()
        a.tap("Firefox")
        a.tap(r"Undo change|Отменить изменение")
        expect(a.process_id() == previous and a.find(apply_label, required=False) is None,
               "Отмена ожидающего выбора оставила изменение или перезапустила браузер.", 3)
        expect(measure("Chrome", False, "cancelled")["ua"] == original[False]["ua"],
               "Отменённое семейство изменило действующую строку.", 3)

        active_family = "Chrome"
        expected_before = original[False]["ua"]
        for label, key in (("Firefox", "FIREFOX"), ("Yandex Browser", "YANDEX"), ("Custom User-Agent", "CUSTOM")):
            settings_page(a, "ua")
            a.tap(re.escape(label))
            if key == "CUSTOM":
                a.replace_text(a.find(kind="EditText"), custom)
                a.tap(r"Save|OK|Сохранить|ОК", resource="button1")
            a.tap(r"Later|Позже")
            a.find(r"Active:.*Saved:.*|Активн.*Сохран.*", scroll=True)
            a.capture("ua-pending-" + label.replace(" ", "-"))
            pending = measure(active_family, False, "pending-" + label)
            expect(pending["ua"] == expected_before, "Отложенное семейство User-Agent применилось преждевременно.", 3)
            a.settings(r"Privacy and security|Конфиденциальность и безопасность")
            a.tap(apply_label, scroll=True)
            confirm_ua_restart(a)
            a.step(3)
            mobile, desktop_reading, returned = (measure(label, enabled, phase) for enabled, phase in
                                                ((False, "active"), (True, "active"), (False, "returned-mobile")))
            wanted = presets.get(key, {False: custom, True: custom})
            expect(mobile["ua"] == returned["ua"] == wanted[False] and desktop_reading["ua"] == wanted[True],
                   f"Строки мобильного и ПК-режима {label} не совпали с исходником APK или введённым значением.", 2)
            expect(desktop_reading["width"] > mobile["width"] == returned["width"],
                   "Режим viewport не переключился в обе стороны в пределах семейства.", 2)
            verify_control(wanted[True])
            native_new_tab(a)
            automatic_url = url + f"?new={key}"
            open_ua_site(a, automatic_url)
            expect(measured_ua(a, traffic, automatic_url)["ua"] == wanted[False],
                   "Новая обычная вкладка потеряла сохранённое мобильное правило.", 5)
            expected_before, active_family = mobile["ua"], label
        a.step(4)

        previous = a.process_id()
        before_repeat = a.evaluate("performance.timeOrigin")
        settings_page(a, "ua")
        a.tap("Custom User-Agent")
        a.tap(r"Save|OK|Сохранить|ОК", resource="button1")
        expect(a.find(apply_label, required=False) is None and a.process_id() == previous,
               "Повторный выбор действующей строки потребовал перезапуска.", 3)
        a.browser_toolbar()
        expect(a.evaluate("performance.timeOrigin") == before_repeat,
               "Повторный выбор действующего семейства перезагрузил открытую страницу.", 3)
        settings_page(a, "ua")
        a.tap(r"Default \(Chrome\)|По умолчанию \(Chrome\)")
        confirm_ua_restart(a)
        for enabled in (False, True):
            restored = measure("Chrome", enabled, "restored")
            expect(restored["ua"] == original[enabled]["ua"] and
                   restored["navigation"]["client_hints"] == original[enabled]["navigation"]["client_hints"],
                   "При возврате не восстановились штатные Chrome UA и Client Hints.", 1)
        verify_control(original[True]["ua"])
        native_new_tab(a)
        restored_rule = url + "?restore=mobile-exception"
        open_ua_site(a, restored_rule)
        expect(measured_ua(a, traffic, restored_rule)["ua"] == original[False]["ua"],
               "Возврат Chrome изменил сохранённое мобильное правило.", 5)
        rds_settings(a)
        expect(not rds_controls(a)[0], "Возврат Chrome изменил глобальную версию сайта.", 5)
        rds_rules(a)
        a.capture("site-rules-after-chrome-restore")
    return "В HTTPS подтверждены восемь комбинаций UA и сетевые заголовки, отложенное применение и отмена, восстановление Chrome и независимые правила двух сайтов."


RELOAD_LABEL = r"Refresh(?: page)?|Reload(?: page)?|Обновить(?: страницу)?|Перезагрузить(?: страницу)?"


def reload_node(a, screen):
    for resource in ("reload_menu_id", "reload_button", "refresh_button"):
        nodes = [node for node in a.matches(screen, resource=resource)
                 if node.get("enabled") != "false" and not re.search(
                     r"Stop|Остановить", node.get("content-desc", ""), re.IGNORECASE)]
        if len(nodes) == 1:
            return nodes[0]
    nodes = [node for node in a.matches(screen, RELOAD_LABEL)
             if node.get("enabled") != "false"
             and node.get("resource-id", "").startswith(APP + ":id/")]
    return nodes[0] if len(nodes) == 1 else None


def native_reload(a):
    """Native refresh: toolbar, entire live popup (including icon row), or Ctrl+R."""
    a.wait_keyboard_hidden()
    for _ in range(2):
        screen = a.tree()
        node = reload_node(a, screen)
        if node is not None:
            a.tap_node(node)
            return "native-button"
        a.open_menu(dismiss_keyboard=False)
        screen = a.tree()
        node = reload_node(a, screen)
        if node is not None:
            a.tap_node(node)
            return "native-menu"
        a.dismiss_menu()
    a.capture("native-reload-keyboard-fallback")
    a.wait_keyboard_hidden()
    a.browser_toolbar()
    a.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_R")
    return "native-ctrl-r"


def reload_ua_document(a, url, *, title="Argon UA fixture"):
    page = foreground_ua_document(a, url=url, target=a.target)
    action = native_reload(a)
    try:
        committed = wait_for_ua_navigation(a, url, page["time_origin"], title, foreground=True)
    finally:
        a.observe("native-reload-action", {"action": action, "url": url, "target": a.target,
                                           "previous_time_origin": page["time_origin"]})
    return committed


@contextmanager
def tablet_tabs(a):
    old_size = re.search(r"Override size: (\d+x\d+)", a.shell("wm", "size"))
    old_density = re.search(r"Override density: (\d+)", a.shell("wm", "density"))
    try:
        a.shell("wm", "size", "1280x1600")
        a.shell("wm", "density", "192")
        a.browser_toolbar()
        yield
    finally:
        a.shell("wm", "density", old_density[1] if old_density else "reset")
        a.shell("wm", "size", old_size[1] if old_size else "reset")


DUPLICATE_TAB = r"Duplicate(?: tab)?|Дублировать(?: вкладку)?"


def rendered_active_tab(a, *, label="ua-duplicate-rendered-strip"):
    """Find a visible active tab when Chromium omits the strip's virtual nodes."""
    def unavailable(reason, **observed):
        a.observe(label + "-unavailable", {"reason": reason, **observed})
        return None

    tree = a.tree()
    toolbars = a.matches(tree, resource="toolbar_tablet_layout")
    compositors = a.matches(tree, resource="compositor_view_holder")
    if len(toolbars) != 1 or len(compositors) != 1:
        return unavailable("Не подтверждена единственная планшетная панель с композитором.",
                           toolbar_count=len(toolbars), compositor_count=len(compositors))
    toolbar, compositor = bounds(toolbars[0]), bounds(compositors[0])
    if toolbar is None or compositor is None:
        return unavailable("Не подтверждены границы панели или композитора.",
                           toolbar_bounds=toolbar, compositor_bounds=compositor)
    left, top, right, bottom = toolbar
    if compositor[1] < 0 or not 14 <= top - compositor[1] <= 100:
        return unavailable("Высота видимой полосы вкладок вне ожидаемых границ.",
                           toolbar_bounds=toolbar, compositor_bounds=compositor)
    frame = decode_frame(a.adb("exec-out", "screencap"))
    width, height, pixels = frame
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        return unavailable("Границы панели вышли за рамки снимка.",
                           toolbar_bounds=toolbar, frame_size=(width, height))
    if top + 4 > bottom:
        return unavailable("Недостаточно строк панели для измерения цвета.", toolbar_bounds=toolbar)
    # The visible active tab and the top edge of its toolbar share a color.
    # Require one wide segment in both scanlines and use their overlap.
    active_color = screen_color(frame, (left, top + 1, right, top + 4))
    rows = (top - 10, top - 6)
    scanlines = []
    minimum_width = max(1, (right - left) // 9)
    maximum_width = (right - left) * 2 // 3
    for y in rows:
        offset = (y * width + left) * 4
        colors = (all(abs(pixels[pixel + channel] - expected) <= 3
                      for channel, expected in enumerate(active_color))
                  for pixel in range(offset, offset + (right - left) * 4, 4))
        spans = []
        cursor = left
        for matches, group in groupby(colors):
            length = sum(1 for _ in group)
            if matches and minimum_width <= length <= maximum_width:
                spans.append((cursor, cursor + length))
            cursor += length
        scanlines.append({"y": y, "segments": spans})
    if any(len(line["segments"]) != 1 for line in scanlines):
        return unavailable("Не найден единственный широкий сегмент в каждой строке.",
                           toolbar_top=top, active_rgb=active_color, scanlines=scanlines)
    (first_left, first_right), (second_left, second_right) = (line["segments"][0] for line in scanlines)
    start, end = max(first_left, second_left), min(first_right, second_right)
    if end - start < minimum_width:
        return unavailable("Сегменты строк не подтверждают одну активную вкладку.",
                           toolbar_top=top, active_rgb=active_color, scanlines=scanlines)
    rect = f"[{start},{rows[0]}][{end},{rows[1] + 1}]"
    a.observe(label, {"bounds": rect, "toolbar_top": top})
    return {"bounds": rect}


def native_duplicate_tab(a, strip, *, allow_rendered=False, confirm_foreground=None):
    """Use only the actual Chromium duplicate action, never a new-tab substitute."""
    def rendered(label):
        try:
            return rendered_active_tab(a, label=label)
        except Unavailable as error:
            a.observe(label + "-unavailable", {"reason": str(error)})
            return None

    def duplicate_from_strip(node):
        a.long_press(node)
        if a.tap(DUPLICATE_TAB, required=False):
            return True
        a.capture("ua-duplicate-strip-action-unavailable")
        a.dismiss_native_popup("context_menu_list_view")
        a.dismiss_menu()
        return False

    a.browser_toolbar()
    if strip is None and allow_rendered:
        strip = rendered("ua-duplicate-rendered-strip")
    if strip is not None and duplicate_from_strip(strip):
        return "tab-strip"
    a.open_menu(dismiss_keyboard=False)
    if a.tap(DUPLICATE_TAB, scroll=True, required=False):
        return "app-menu"
    a.dismiss_menu()
    # The archived post-dismiss frame exposes the strip even when its first
    # measurement, immediately after returning from settings, did not.
    if strip is None and allow_rendered:
        if confirm_foreground is not None:
            confirm_foreground()
        recovered = rendered("ua-duplicate-rendered-strip-after-menu")
        if recovered is not None and duplicate_from_strip(recovered):
            return "tab-strip"
    a.capture("ua-duplicate-action-unavailable")
    return None


def user_agent_tab(a):
    with secure_fixture(a, "tab") as (port, traffic), tablet_tabs(a):
        first = f"https://{FIRST_HOST}:{port}/"
        second = f"https://{SECOND_HOST}:{port}/"
        independent_title = "Argon UA independent tab"
        pinned_title = "Argon UA manually pinned"
        duplicate_title = "Argon UA duplicate tab"
        restored_title = "Argon UA restart target"
        independent_url = second + "?" + urlencode({"case": "independent", "title": independent_title})
        pinned_url = second + "?" + urlencode({"title": pinned_title})
        duplicate_url = second + "?" + urlencode({"title": duplicate_title})
        restored_url = second + "?" + urlencode({"title": restored_title})

        def tab_control(title, *, required=True):
            return a.find(rf"(?s)(?!.*(?:Close|Закрыть)).*{re.escape(title)}.*", required=required)

        def select_tab(title, url, *, target=None):
            strip = tab_control(title, required=False)
            if strip is not None:
                a.tap_node(strip)
            else:
                a.tap(resource="tab_switcher_button")
                a.tap(re.escape(title), scroll=True)
            foreground_ua_document(a, url=url, target=target)

        def measure_reload(url, *, title="Argon UA fixture"):
            offsets = tuple(len(rows) for rows in ua_traffic(traffic, url))
            reload_ua_document(a, url, title=title)
            return measured_ua(a, traffic, url, offsets=offsets)

        def read_rules():
            rds_settings(a)
            expect(not rds_controls(a)[0],
                   "Ручной режим вкладки изменил глобальную настройку версии сайта.")
            rds_rules(a)
            a.capture("tab-site-rules-unchanged")
            a.browser_toolbar()

        a.step(1)
        rds_defaults(a)
        independent = native_new_tab(a)
        baseline_url = f"https://{CHILD_HOST}:{port}/?case=tablet-default"
        open_ua_site(a, baseline_url)
        baseline = measured_ua(a, traffic, baseline_url)
        mobile_hint = "?1" if " Mobile " in baseline["ua"] else "?0"
        expect("Chrome/" in baseline["ua"] and "Android" in baseline["ua"]
               and chrome_client_hints(baseline, False, mobile_hint=mobile_hint)
               and baseline["navigation"]["client_hints"].get("sec-ch-ua-platform") == '"Android"',
               "Контрольный хост без исключения не получил штатный Android UA и Client Hints планшета.")
        open_ua_site(a, independent_url, independent_title)
        mobile = measured_ua(a, traffic, independent_url)
        original = native_new_tab(a)
        stamp = open_ua_site(a, first)
        automatic_desktop = measured_ua(a, traffic, first)
        a.observe("automatic-tab-modes", {"tablet_default": baseline, "mobile_rule": mobile,
                                         "desktop_rule": automatic_desktop})
        expect(mobile["ua"] == baseline["ua"] and "Android" not in automatic_desktop["ua"]
               and chrome_client_hints(mobile, False, mobile_hint=mobile_hint)
               and mobile["navigation"]["client_hints"] == baseline["navigation"]["client_hints"]
               and chrome_client_hints(automatic_desktop, True)
               and automatic_desktop["navigation"]["client_hints"].get("sec-ch-ua-platform") == '"Linux"',
               "Независимые вкладки не получили противоположные автоматические правила сайтов.")

        a.step(2)
        for enabled in (False, True):
            expect(desktop(a, enabled), "Меню не включило пользовательский режим текущей вкладки.")
            stamp = wait_for_ua_navigation(a, first, stamp, foreground=True)
        open_ua_site(a, pinned_url, pinned_title)
        arrived = measured_ua(a, traffic, pinned_url)
        reloaded = measure_reload(pinned_url, title=pinned_title)
        expect(arrived["ua"] == reloaded["ua"] == automatic_desktop["ua"],
               "Явно выбранная версия для ПК потерялась при переходе через домен или обновлении.")
        select_tab(independent_title, independent_url, target=independent)
        independent_reading = measure_reload(independent_url, title=independent_title)
        expect(independent_reading["ua"] == mobile["ua"], "Ручной режим изменил независимую вкладку.")
        select_tab(pinned_title, pinned_url, target=original)
        a.observe("user-agent-tab-state", {"automatic_desktop": automatic_desktop, "automatic_mobile": mobile,
                  "after_navigation": arrived, "after_reload": reloaded, "independent": independent_reading})
        read_rules()

        a.step(3)
        clone = None
        # Settings may leave the prior DevTools target selected but not the
        # corresponding Android tab. Reconfirm the visible pinned document.
        foreground_ua_document(a, url=pinned_url, target=original)
        strip = tab_control(pinned_title, required=False)
        offsets = tuple(len(rows) for rows in ua_traffic(traffic, pinned_url))
        previous = {tab["id"] for tab in a.tabs()}
        action = native_duplicate_tab(
            a, strip, allow_rendered=True,
            confirm_foreground=lambda: foreground_ua_document(a, url=pinned_url, target=original))
        a.observe("native-duplicate-action", {"action": action, "target": original})
        if action:
            clone = wait_new_tab(a, previous)
            foreground_ua_document(a, url=pinned_url, target=clone)
            duplicate = measured_ua(a, traffic, pinned_url, offsets=offsets, expectation=2)
            first_request = ua_traffic(traffic, pinned_url)[0][offsets[0]]
            a.observe("first-load-of-duplicate", {"first_request": first_request, "document": duplicate})
            expect(first_request["ua"] == duplicate["ua"] == automatic_desktop["ua"],
                   "Первый запрос дубликата потерял закреплённый режим.", 2)
            a.capture("ua-duplicated-tab")
            # Give the duplicate its own title using the real address bar so
            # later native tab selections can distinguish the two copies.
            open_ua_site(a, duplicate_url, duplicate_title)
            expect(measured_ua(a, traffic, duplicate_url, expectation=2)["ua"] == automatic_desktop["ua"],
                   "Дубликат потерял закреплённый режим при навигации.", 2)
        native_new_tab(a)
        ordinary = second + "?case=ordinary"
        open_ua_site(a, ordinary)
        expect(measured_ua(a, traffic, ordinary)["ua"] == mobile["ua"],
               "Чистая вкладка получила ручной режим соседней вкладки.", 2)

        a.step(4)
        select_tab(pinned_title, pinned_url, target=original)
        open_ua_site(a, restored_url, restored_title)
        restart(a)
        select_tab(restored_title, restored_url)
        preserved = measure_reload(restored_url, title=restored_title)
        expect(preserved["ua"] == automatic_desktop["ua"], "Перезапуск потерял ручную версию для ПК.")
        stamp = a.evaluate("performance.timeOrigin")
        offsets = tuple(len(rows) for rows in ua_traffic(traffic, restored_url))
        a.open_menu()
        a.tap(r"Use automatic site mode|Автоматический режим сайта", scroll=True)
        wait_for_ua_navigation(a, restored_url, stamp, restored_title, foreground=True)
        automatic = measured_ua(a, traffic, restored_url, offsets=offsets, expectation=3)
        expect(automatic["ua"] == mobile["ua"], "Снятие закрепления не применило мобильное правило сайта.", 3)

        for url, expected, title in ((independent_url, mobile["ua"], independent_title),
                                     (duplicate_url, automatic_desktop["ua"], duplicate_title)):
            if url == duplicate_url and clone is None:
                continue
            select_tab(title, url)
            expect(measure_reload(url, title=title)["ua"] == expected,
                   "Автоматический режим изменил UA другой вкладки.", 3)
        read_rules()
        a.observe("tab-mode-after-restart", {"restored": preserved, "automatic": automatic})
        if clone is None:
            raise Unavailable("Два HTTPS-правила, изоляция, перезапуск и сброс измерены. В полосе вкладок и меню недоступно штатное дублирование.",
                              reason="PRECONDITION")
    return "Подтверждены отдельные HTTPS-правила, совпадающий ручной выбор, первый запрос дубликата, восстановление закрепления и автоматический сброс только текущей вкладки."


def user_agent_history(a):
    release = Event()
    expired = Event()
    held_path = None

    def hold_requested_document(path):
        if path == held_path and not release.wait(75):
            expired.set()

    def loaded(url, after=None):
        condition = (f"location.href === {json.dumps(url)} && isSecureContext && "
                     "document.visibilityState === 'visible' && document.readyState === 'complete' && "
                     "document.title === 'Argon UA fixture'")
        if after is not None:
            condition += f" && performance.timeOrigin > {json.dumps(after)}"
        return a.wait_web(condition + " && performance.timeOrigin", timeout=18)

    def history():
        result = a.cdp("Page.getNavigationHistory")
        return [entry["url"] for entry in result["entries"]], result["currentIndex"]

    def view_state(label, reference, *, reset=False):
        condition = f"Math.abs(visualViewport.scale - {reference['scale']}) <= .05"
        if reset:
            condition += " && Math.abs(scrollY) <= 2"
        try:
            a.wait_web(condition, timeout=5)
        except Unavailable:
            pass  # Confirm a mismatch with the settled document, or surface an unavailable read.
        reading = ua_measurement(a)
        a.observe(label, {"reference": reference, "actual": reading})
        expect(abs(reading["scale"] - reference["scale"]) <= .05
               and (not reset or abs(reading["scroll"]) <= 2),
               f"Масштаб или прокрутка не соответствуют режиму записи: {label}.")
        return reading

    with secure_fixture(a, "ua-history", before_get=hold_requested_document) as (port, traffic):
        host = f"{FIRST_HOST}:{port}"
        origin = f"https://{host}"
        first, second = origin + "/?case=UA-004-a", origin + "/b?case=UA-004-b"

        def offsets(url):
            return tuple(map(len, ua_traffic(traffic, url)))

        def posted():
            return requests(traffic, host=host, path="/form", method="POST")

        a.step(1)
        started = open_fixture(a, first)
        mobile = measured_ua(a, traffic, first)["ua"]
        expect("Chrome/" in mobile and "Android" in mobile, "Запись A не использует штатный мобильный Chrome.")
        scaled_a = change_viewport(a)
        previous = offsets(first)
        a.cdp("Page.reload")
        loaded(first, started)
        expect(measured_ua(a, traffic, first, offsets=previous)["ua"] == mobile,
               "При обычном обновлении изменился User-Agent записи A.")
        view_state("mobile-reload", scaled_a)
        a.evaluate("document.querySelector('input').focus({preventScroll: true}); true")
        a.wait_web("document.activeElement === document.querySelector('input')")
        a.cdp("Input.insertText", {"text": "argon-ua-history"})
        a.wait_web("document.querySelector('input')?.value === 'argon-ua-history'")
        a.evaluate("document.querySelector('input').blur(); true")
        # Never send KEYCODE_BACK after blur; the browser can already own it.
        a.wait_keyboard_hidden()
        prepared = ua_measurement(a)
        a.observe("history-form-prepared", prepared)
        if prepared["url"] != first or prepared["form"] != "argon-ua-history":
            raise Unavailable("После скрытия IME не подтверждены документ A и контрольный текст.")
        a.evaluate(f"document.querySelector('a').href = {json.dumps(second)}; true")
        a.web_click("a[href]")
        loaded(second)
        expect(measured_ua(a, traffic, second)["ua"] == mobile, "При переходе на B изменился мобильный UA.")
        scaled_b = change_viewport(a)
        entries, index = history()
        expect(index > 0 and entries[index - 1:index + 1] == [first, second],
               "Переход не создал последовательные записи A и B.", 2)
        a.key("KEYCODE_BACK")
        loaded(first)
        back = view_state("mobile-back", scaled_a)
        expect(back["ua"] == mobile and back["form"] == "argon-ua-history",
               "При возврате на A изменились мобильный UA или введённое поле.", 2)
        a.open_menu()
        if not a.tap(resource="forward_menu_id", required=False):
            a.tap(r"Forward|Вперёд|Вперед")
        started = loaded(second)
        forward = view_state("mobile-forward", scaled_b)
        expect(forward["ua"] == mobile and history() == (entries, index),
               "Переход вперёд изменил запись истории либо её UA.", 2)
        a.capture("same-mode-history")

        a.step(2)
        previous = offsets(second)
        expect(desktop(a, True), "Штатное меню не включило настольный режим для B.")
        loaded(second, started)
        desktop_b = measured_ua(a, traffic, second, offsets=previous)
        desktop_ua = desktop_b["ua"]
        expect("Chrome/" in desktop_ua and "Android" not in desktop_ua, "B не получил настольный Chrome UA.")
        previous = offsets(first)
        a.key("KEYCODE_BACK")
        loaded(first)
        expect(measured_ua(a, traffic, first, offsets=previous)["ua"] == desktop_ua,
               "Сохранённая мобильная запись A не загрузилась в выбранном настольном режиме.")
        cross_mode = view_state("desktop-history-a", desktop_b, reset=True)
        expect(abs(cross_mode["scale"] - scaled_a["scale"]) > .05,
               "При смене режима записи сохранился мобильный масштаб.")
        expect(cross_mode["form"] == "argon-ua-history" and history() == (entries, index - 1),
               "При смене режима целевой записи изменилась форма или история.", 2)
        a.capture("cross-mode-history")

        form = origin + "/form"
        a.web_click("form button")
        started = loaded(form)
        sent = posted()
        expect(len(sent) == 1 and sent[-1]["js"] == {"form": "fixture-value=argon-ua-history"}
               and sent[-1]["ua"] == desktop_ua, "Форма не отправила сохранённый ввод ровно один раз.", 2)
        form_history = history()
        expect(desktop(a, False), "Штатное меню не запросило мобильный режим для записи POST.", 2)
        confirmation = re.compile(r"Confirm form resubmission|Подтверждение повторной отправки формы", re.IGNORECASE)
        confirmed = False
        deadline = time.monotonic() + 16
        while time.monotonic() < deadline and len(posted()) == 1:
            tree = a.tree()
            if not confirmed and any(confirmation.search(node.get("text", "")) for node in tree.iter("node")):
                a.capture("form-resubmission-confirmation")
                a.tap(resource="positive_button")
                confirmed = True
            time.sleep(.25)
        loaded(form, started)
        resent = posted()
        a.observe("form-resubmission", {"confirmation": confirmed, "requests": resent})
        expect(len(resent) == 2 and resent[-1]["js"] == sent[-1]["js"]
               and resent[-1]["ua"] == ua_measurement(a)["ua"] == mobile and history() == form_history,
               "Смена режима повредила повторную отправку POST, историю либо User-Agent формы.", 2)

        a.step(3)
        for enabled, expected in ((False, mobile), (True, desktop_ua)):
            label = "desktop" if enabled else "mobile"
            path = f"/b?case=UA-004-race-{label}"
            url = origin + path
            started = open_fixture(a, url)
            if enabled:
                expect(desktop(a, True), "Не удалось подготовить настольный режим перед гонкой.", 3)
                started = loaded(url, started)
            previous = offsets(url)
            held_path = path
            release.clear()
            expired.clear()
            try:
                a.evaluate("setTimeout(() => location.reload(), 0); true")
                deadline = time.monotonic() + 8
                while offsets(url)[0] == previous[0] and time.monotonic() < deadline:
                    time.sleep(.2)
                if offsets(url)[0] == previous[0]:
                    raise Unavailable("HTTPS-стенд не получил намеренно задержанный запрос.",
                                      passed_expectations=(1, 2))
                expect(desktop(a, not enabled), "Меню не применило первый ручной выбор во время загрузки.", 3)
                expect(desktop(a, enabled), "Меню не приняло последний ручной выбор во время загрузки.", 3)
                # The fixture is withholding the document response. Checking JS in the
                # renderer being replaced can block until that response is released.
                held_offsets = offsets(url)
                if expired.is_set() or held_offsets[1] != previous[1]:
                    raise Unavailable("Нельзя подтвердить, что документ оставался незагруженным при втором выборе.",
                                      passed_expectations=(1, 2))
                a.observe(f"race-held-{label}", {"before": previous, "before_release": held_offsets})
            finally:
                release.set()
                held_path = None
            loaded(url, started)
            _, selected_mode = desktop_menu(a)
            a.dismiss_menu()
            expect(selected_mode == enabled, "Меню не сохранило последний ручной выбор во время загрузки.", 3)
            observation = f"race-last-{label}"
            final = race_user_agent(a, traffic, url, previous, expected, observation)
            a.capture(observation)
            shown = ua_measurement(a)
            if not shown or shown["document_id"] != final["document_id"]:
                final = race_user_agent(a, traffic, url, previous, expected, observation)
                a.capture(observation)
                shown = ua_measurement(a)
            navigation, resource = ua_traffic(traffic, url)
            photographed = ua_document_sample(shown, url, navigation, resource, previous)
            expect(photographed and photographed["document_id"] == final["document_id"]
                   and coherent_user_agent(photographed) and photographed["ua"] == expected,
                   "Итоговый документ изменил User-Agent после задержанной загрузки.", 3)
    return "На HTTPS подтверждены масштаб в истории, сброс при смене режима записи, сохранение формы и отправка POST. Последний ручной выбор сохранился в двух гонках загрузки."


def video_state(a):
    return a.evaluate("""(() => {
        const media = """ + MEDIA_ELEMENT + """;
        return media ? {time:media.currentTime,duration:media.duration,paused:media.paused,muted:media.muted,volume:media.volume} : null;
    })()""")


def youtube_watch_url(url, video_id):
    endpoint = urlsplit(url)
    return (endpoint.scheme == "https"
            and endpoint.netloc.lower() in {"youtube.com", "m.youtube.com", "www.youtube.com"}
            and endpoint.path == "/watch" and parse_qs(endpoint.query).get("v") == [video_id])


def open_youtube_watch(a, url, video_id):
    error = a.navigate(url)
    if error:
        a.observe("youtube-navigation-error", {"error": error})
        raise Unavailable("Не удалось открыть YouTube по HTTPS: " + error, reason="DEPENDENCY",
                          passed_expectations=(1,))
    # A mobile link may legitimately redirect to the desktop watch page.
    try:
        page = a.wait_web(f"""document.readyState !== 'loading' && document.visibilityState === 'visible' &&
            location.protocol === 'https:' && ['youtube.com','m.youtube.com','www.youtube.com'].includes(location.host) &&
            location.pathname === '/watch' && new URL(location.href).searchParams.get('v') === {json.dumps(video_id)} &&
            ({{url: location.href, secure: isSecureContext}})""", timeout=25)
    except Unavailable as error:
        a.capture("youtube-watch-unavailable")
        raise Unavailable("Не дождались страницы выбранного ролика YouTube.", reason="DEPENDENCY",
                          passed_expectations=(1,)) from error
    host = urlsplit(page["url"]).hostname
    valid = page["secure"] and youtube_watch_url(page["url"], video_id)
    a.observe("youtube-watch-navigation", {"host": host, "selected_video": valid})
    if not valid:
        raise Unavailable("Не подтверждён переход к выбранному ролику YouTube по HTTPS.",
                          reason="DEPENDENCY", passed_expectations=(1,))


def youtube_player_state(a):
    return a.evaluate(r"""(() => {
        const player = document.querySelector('#movie_player, ytm-player, #player');
        const video = player?.querySelector('video') ?? document.querySelector('video');
        const prompt = /sign in to confirm you[’']re not a bot|войдите.{0,80}(?:не робот|не бот)/isu;
        const awaitingVideo = !video || (video.currentTime === 0 && video.readyState < 2);
        const pageText = awaitingVideo ? document.body?.innerText ?? '' : '';
        // The mobile playback gate can be rendered next to the player.
        const pageGate = prompt.test(pageText) &&
            /this helps protect our community|это помогает защитить наше сообщество/iu.test(pageText);
        const signInRequired = /^(?:(?:m|www)\.)?youtube\.com$/i.test(location.hostname) &&
            (prompt.test(player?.innerText ?? '') || pageGate);
        const adPlaying = !!document.querySelector('#movie_player')?.classList?.contains('ad-showing');
        return {signInRequired, adPlaying, video: video && {time: video.currentTime, duration: video.duration,
            muted: video.muted, volume: video.volume, paused: video.paused, readyState: video.readyState, error: video.error?.code ?? null}};
    })()""")


def start_media(a):
    deadline = time.monotonic() + 30
    requested_play = False
    while True:
        observed = youtube_player_state(a)
        if observed["signInRequired"]:
            a.observe("youtube-playback-unavailable", observed)
            a.capture("youtube-sign-in-required")
            raise Unavailable("YouTube требует вход для воспроизведения в этом окружении.",
                              reason="DEPENDENCY", passed_expectations=(1,))
        state = observed["video"]
        if (state and not observed["adPlaying"] and not state["paused"] and not state["muted"]
                and state["volume"] > 0 and state["time"] > 0 and (state["duration"] or 0) >= 480):
            return state
        if time.monotonic() >= deadline:
            a.observe("youtube-playback-unavailable", observed)
            a.capture("youtube-foreground-not-playing")
            reason = "YouTube не подтвердил воспроизведение подходящего видео на переднем плане."
            if observed["adPlaying"]:
                reason = "За время ожидания YouTube не завершил показ рекламы."
            elif state and state["error"]:
                reason = f"Плеер YouTube сообщил ошибку MediaError {state['error']}."
            raise Unavailable(reason, reason="DEPENDENCY", passed_expectations=(1,))
        if state and state["paused"] and not requested_play:
            a.evaluate("""(() => {
                document.querySelector('video')?.play().catch(() => {});
                return true;
            })()""")
            requested_play = True
        time.sleep(.5)


def background_sample(a, *, label, seconds=16, screen_off=False):
    before = video_state(a)
    started = time.monotonic()
    a.key("KEYCODE_SLEEP" if screen_off else "KEYCODE_HOME")
    try:
        if screen_off:
            time.sleep(2)
            power = a.shell("dumpsys", "power")
            if not re.search(r"mWakefulness=(?:Asleep|Dozing)\b", power):
                raise Unavailable("Android не подтвердил выключение экрана.", reason="PRECONDITION",
                                  passed_expectations=(1, 2))
        time.sleep(seconds)
        during = video_state(a)
        sessions = a.shell("dumpsys", "media_session")
        (a.folder / f"{label}-session.log").write_text(sessions)
    finally:
        if screen_off:
            a.key("KEYCODE_WAKEUP")
            a.shell("wm", "dismiss-keyguard")
        a.launch()
    result = {"elapsed": time.monotonic() - started, "before": before, "during": during, "after": video_state(a)}
    a.observe(label, result)
    return result


def media_fixture_pages(a):
    a.step(1)
    settings_page(a, "media")
    enable = r"Enable feature|Включить функцию"
    switch(a, enable, True)
    add_media(a, FIRST_HOST)
    a.capture("allow-first-site")
    with secure_fixture(a, "media-policy") as (port, _):
        a.step(2)
        a.browser_toolbar()
        for host, permitted in ((FIRST_HOST, True), (SECOND_HOST, False)):
            open_media(a, port, host)
            sample = sample_background(a, label=f"background-{host}")
            expect(sample["after"]["paused"] != permitted,
                   f"Фоновое воспроизведение на {host} не соответствует разрешению сайта.")
            if permitted:
                expect(moves(sample["before"], sample["after"], minimum=5),
                       "Разрешённый плеер не продвинулся в фоне.")

        a.step(3)
        open_media(a, port, FIRST_HOST)
        settings_page(a, "media")
        running = media_state(a)
        time.sleep(3)
        later = media_state(a)
        expect(not later["paused"] and moves(running, later),
               "Открытие настроек уже остановило фоновый сеанс разрешённого сайта.")
        expect(switch(a, enable, False), "Общий переключатель уже выключен перед проверкой.")
        off = wait_state(a, playing=False)
        expect(switch(a, enable, True), "Общий переключатель не сохранил выключенное состояние.")
        time.sleep(3)
        on = media_state(a)
        a.observe("master-switch-during-playback", {"running": running, "later": later, "off": off, "on": on})
        expect(on["paused"] and not moves(off, on), "Включение функции само возобновило фоновое аудио.")
        a.capture("master-switch-restored")
    return "Разрешённый HTTPS-сайт продолжил воспроизведение, второй остановился. Отключение остановило активный сеанс, включение его не возобновило."



PUBLIC_MEDIA_HOST = "wikimedia.org"
PUBLIC_MEDIA_URL = "https://commons.wikimedia.org/wiki/File:Sintel_movie_4K.webm"


def public_video_state(a, clicked_controls=()):
    """Observe the selected Commons page, including its lazy player controls."""
    return a.evaluate("""((clicked) => {
        const video = """ + MEDIA_ELEMENT + """;
        // Commons can initialize Video.js only after its own overlay was
        // clicked. Treat nested/aliased Commons controls as one stage.
        const selectors = [
            ['.mw-tmh-play-button', '.mw-tmh-play-button, .mw-tmh-play'],
            ['.vjs-big-play-button', '.vjs-big-play-button'],
            ['.vjs-play-control.vjs-paused', '.vjs-play-control.vjs-paused'],
        ];
        const controls = selectors.flatMap(([kind, selector]) =>
            [...document.querySelectorAll(selector)].map(el => ({el, kind})));
        // Some versions expose a native video poster, others a play button.
        // Never tap a loaded, running video merely because it is buffering.
        if (video && !video.currentSrc && video.readyState === 0) {
            controls.push({el: video, kind: 'video-poster'});
        }
        let play = null;
        for (const {el: control, kind} of controls) {
            if (clicked.includes(kind)) continue;
            const rect = control.getBoundingClientRect();
            const x = rect.x + rect.width / 2;
            const y = rect.y + rect.height / 2;
            const hit = document.elementFromPoint(x, y);
            if (rect.width && rect.height && hit && control.contains(hit) &&
                    getComputedStyle(control).visibility === 'visible') {
                play = {x, y, kind};
                break;
            }
        }
        return {url: location.href, secure: isSecureContext,
            visible: document.visibilityState === 'visible', play,
            video: video && {time:video.currentTime, duration:video.duration,
                paused:video.paused, muted:video.muted, volume:video.volume,
                readyState:video.readyState, networkState:video.networkState,
                error:video.error?.code ?? null, sourceSelected:!!video.currentSrc}};
    })(""" + json.dumps(sorted(clicked_controls)) + ")")


def selected_public_video(page):
    return bool(page and page["secure"] and page["visible"]
                and urlsplit(page["url"]).scheme == "https"
                and urlsplit(page["url"]).netloc == urlsplit(PUBLIC_MEDIA_URL).netloc
                and unquote(urlsplit(page["url"]).path) == urlsplit(PUBLIC_MEDIA_URL).path)


def start_public_video(a):
    """Activate the actual Wikimedia player, never confuse a poster with playback."""
    deadline = time.monotonic() + 55
    clicked_controls = set()
    requested_native = False
    while True:
        try:
            page = public_video_state(a, tuple(sorted(clicked_controls)))
        except Unavailable:
            # The previous renderer can disappear while Commons is loading.
            page = None
        valid = selected_public_video(page)
        state = page["video"] if valid else None
        if (state and state["readyState"] >= 2 and state["sourceSelected"]
                and not state["error"] and not state["paused"] and not state["muted"]
                and state["volume"] > 0 and state["time"] > 0
                and (state["duration"] or 0) >= 480):
            return state
        if time.monotonic() >= deadline:
            a.observe("public-media-unavailable", {"url": PUBLIC_MEDIA_URL, "page": page,
                       "clicked_controls": sorted(clicked_controls), "native_requested": requested_native})
            a.capture("public-media-foreground-not-playing")
            raise Unavailable("Открытое видео не подтвердило воспроизведение длительностью >= 8 минут на переднем плане.",
                              reason="DEPENDENCY", passed_expectations=(1,))
        play = page["play"] if valid else None
        control_kind = (play or {}).get("kind", "overlay")
        if (play and control_kind not in clicked_controls and len(clicked_controls) < 3
                and (not state or state["paused"] or not state["sourceSelected"])):
            # File pages expose a poster/play overlay that initializes the real
            # player. The placeholder can report paused=false, duration=NaN.
            # Dispatch an actual input gesture at the hit-tested control, not
            # a programmatic video.play() to the uninitialized element.
            point = {"x": play["x"], "y": play["y"]}
            a.cdp("clickAt", point)
            a.observe("public-media-play-control", {**point, "kind": control_kind})
            clicked_controls.add(control_kind)
        elif (state and state["sourceSelected"] and state["paused"] and not requested_native
              and (not play or control_kind in clicked_controls or len(clicked_controls) >= 3)):
            # Also handle a loaded video with native controls, including
            # restarting after expiry of the background budget.
            a.evaluate("""(() => {
                const video = """ + MEDIA_ELEMENT + """;
                if (video) { video.muted = false; video.volume = 1; video.play().catch(() => {}); }
                return true;
            })()""")
            requested_native = True
        time.sleep(0.5)


def public_video_background(a):
    """MEDIA-003 using an open HTTPS HTML5 video (>= 8 min) without login or DRM."""
    enable = r"Enable feature|Включить функцию"
    allowed = r"Allow in background|Разрешить в фоне"
    subdomains = r"Include subdomains|Включая поддомены"
    host = PUBLIC_MEDIA_HOST
    url = PUBLIC_MEDIA_URL

    def enabled(label):
        return switch_control(a, label)[1].get("checked") == "true"

    def check_rule(allow):
        a.tap(re.escape(host), scroll=True)
        expect(enabled(allowed) == allow and enabled(subdomains)
               and a.find(resource="seekbar_value", scroll=True).get("text") == "3",
               "Правило медиасайта не сохранило разрешение, поддомены и три минуты.")
        a.capture("public-media-saved-rule" if allow else "public-media-disabled-rule")
        a.key("KEYCODE_BACK")

    a.step(1)
    settings_page(a, "media")
    original = enabled(enable)
    switch(a, enable, True)
    add_media(a, host, minutes=3)
    try:
        check_rule(True)
        expect(enabled(enable), "Общий переключатель фонового воспроизведения не включён.")
        a.browser_toolbar()
        a.step(2)
        a.observe("public-media-selected", {"url": url, "host": host})
        error = a.navigate(url)
        if error:
            raise Unavailable("Не удалось открыть открытый видеосайт по HTTPS: " + error,
                              reason="DEPENDENCY", passed_expectations=(1,))
        state = start_public_video(a)
        time.sleep(2)
        expect(moves(state, video_state(a)), "Позиция видео не изменяется на переднем плане.", 2)
        a.observe("public-media-foreground", {"url": a.evaluate("location.href"), **state})
        a.capture("public-media-foreground")
        for step, label, seconds, screen_off in ((3, "public-media-background", 17, False),
                                                  (4, "public-media-screen-off", 22, True)):
            a.step(step)
            sample = background_sample(a, label=label, seconds=seconds, screen_off=screen_off)
            expect(not sample["during"]["paused"] and not sample["after"]["paused"]
                   and moves(sample["before"], sample["during"], minimum=5),
                   "Видео не продолжило воспроизводиться после сворачивания или выключения экрана.", 3)

        a.step(5)
        check_deadline(a, minutes=3, expectation=4, reload=False)
        a.step(6)
        paused = video_state(a)
        time.sleep(2)
        expect(video_state(a)["paused"] and not moves(paused, video_state(a)),
               "Возврат на вкладку сам запустил приостановленное видео.", 5)
        start_public_video(a)
        new_budget = background_sample(a, label="public-media-new-budget")
        expect(moves(new_budget["before"], new_budget["during"], minimum=5),
               "После возврата и ручного запуска новый фоновый сеанс не начался.", 5)

        settings_page(a, "media")
        a.tap(re.escape(host), scroll=True)
        switch(a, allowed, False)
        a.tap(r"Save|Сохранить", scroll=True)
        check_rule(False)
        a.browser_toolbar()
        start_public_video(a)
        denied = background_sample(a, label="public-media-site-disabled")
        expect(denied["during"]["paused"], "Видео продолжило играть при выключенном разрешении сайта.", 6)

        settings_page(a, "media")
        a.tap(re.escape(host), scroll=True)
        switch(a, allowed, True)
        a.tap(r"Save|Сохранить", scroll=True)
        switch(a, enable, False)
        check_rule(True)
        a.browser_toolbar()
        start_public_video(a)
        disabled = background_sample(a, label="public-media-master-disabled")
        expect(disabled["during"]["paused"], "Видео продолжило играть при выключенной общей функции.", 6)
        a.step(7)
    finally:
        settings_page(a, "media")
        remove_media(a, host)
        switch(a, enable, original)
        a.capture("public-media-rule-removed")
    return "Подтверждены правило wikimedia.org, фон и выключенный экран, остановка по лимиту 3 мин и оба запрета на открытом видео без авторизации."


def youtube(a):
    enable = r"Enable feature|Включить функцию"
    allowed = r"Allow in background|Разрешить в фоне"
    subdomains = r"Include subdomains|Включая поддомены"
    host = "youtube.com"
    video_id = "xW6iEugZy_E"
    url = f"https://m.youtube.com/watch?v={video_id}"

    def enabled(label):
        return switch_control(a, label)[1].get("checked") == "true"

    def check_rule(allow):
        a.tap(re.escape(host), scroll=True)
        expect(enabled(allowed) == allow and enabled(subdomains)
               and a.find(resource="seekbar_value", scroll=True).get("text") == "3",
               "Правило YouTube не сохранило разрешение, поддомены и три минуты.")
        a.capture("youtube-saved-rule" if allow else "youtube-disabled-rule")
        a.key("KEYCODE_BACK")

    a.step(1)
    settings_page(a, "media")
    original = enabled(enable)
    switch(a, enable, True)
    add_media(a, host, minutes=3)
    try:
        check_rule(True)
        expect(enabled(enable), "Общий переключатель фонового воспроизведения не включён.")
        a.browser_toolbar()
        a.step(2)
        a.observe("youtube-video-selected", {"url": url})
        open_youtube_watch(a, url, video_id)
        state = start_media(a)
        final = a.evaluate("location.href")
        if not youtube_watch_url(final, video_id):
            raise Unavailable("YouTube сменил адрес выбранного видео.", reason="DEPENDENCY",
                              passed_expectations=(1,))
        time.sleep(2)
        expect(moves(state, video_state(a)), "Позиция видео не изменяется на переднем плане.", 2)
        a.observe("youtube-foreground", {"url": final, **state})
        a.capture("youtube-foreground")
        for step, label, seconds, screen_off in ((3, "youtube-background", 17, False),
                                                  (4, "youtube-screen-off", 22, True)):
            a.step(step)
            sample = background_sample(a, label=label, seconds=seconds, screen_off=screen_off)
            expect(not sample["during"]["paused"] and not sample["after"]["paused"]
                   and moves(sample["before"], sample["during"], minimum=5),
                   "Видео не продолжило воспроизводиться после сворачивания или выключения экрана.", 3)

        a.step(5)
        check_deadline(a, minutes=3, expectation=4, reload=False)
        a.step(6)
        paused = video_state(a)
        time.sleep(2)
        expect(video_state(a)["paused"] and not moves(paused, video_state(a)),
               "Возврат на вкладку сам запустил приостановленное видео.", 5)
        start_media(a)
        new_budget = background_sample(a, label="youtube-new-budget")
        expect(moves(new_budget["before"], new_budget["during"], minimum=5),
               "После возврата и ручного запуска новый фоновый сеанс не начался.", 5)

        settings_page(a, "media")
        a.tap(re.escape(host), scroll=True)
        switch(a, allowed, False)
        a.tap(r"Save|Сохранить", scroll=True)
        check_rule(False)
        a.browser_toolbar()
        start_media(a)
        denied = background_sample(a, label="youtube-site-disabled")
        expect(denied["during"]["paused"], "Видео продолжило играть при выключенном разрешении YouTube.", 6)

        settings_page(a, "media")
        a.tap(re.escape(host), scroll=True)
        switch(a, allowed, True)
        a.tap(r"Save|Сохранить", scroll=True)
        switch(a, enable, False)
        check_rule(True)
        a.browser_toolbar()
        start_media(a)
        disabled = background_sample(a, label="youtube-master-disabled")
        expect(disabled["during"]["paused"], "Видео продолжило играть при выключенной общей функции.", 6)
        a.step(7)
    finally:
        settings_page(a, "media")
        remove_media(a, host)
        switch(a, enable, original)
        a.capture("youtube-rule-removed")
    return "Подтверждены правило YouTube, фон и выключенный экран, остановка по исходному лимиту после паузы и Play, новый сеанс после ручного запуска и оба запрета."


PWA_THEME = r"Theme|Тема"
PWA_VERSION = r"Site version|Версия сайта"


def pwa_setting(a, label, value, *, verify=False):
    a.tap(label, scroll=True)
    if verify:
        node = a.find(value)
        if node.get("checkable") != "true":
            raise Unavailable(f"Android не сообщил выбранное значение {label}.")
        expect(node.get("checked") == "true", f"Сохранённое значение {label} изменилось.")
        a.key("KEYCODE_BACK")
    else:
        a.tap(value)


class WebApkServerUnavailable(Unavailable):
    """The browser reported SERVER_URL_INVALID during native installation."""


PAIR_HOSTS = {"local-first": FIRST_HOST, "local-second": SECOND_HOST}


def local_pair_site(case, label, url):
    if case not in ("PWA-002", "PWA-004", "PWA-006") or label not in PAIR_HOSTS:
        return False
    parsed = urlsplit(url)
    return bool(parsed.port and url == f"https://{PAIR_HOSTS[label]}:{parsed.port}/pwa/")


@contextmanager
def installed_pair(a):
    first = ("airhorner", "https://pwa.alfastrah.ru/", r"https://pwa\.alfastrah\.ru(?:/[^\s]*)?")
    second = ("pwa-today", "https://whatpwacando.today/", r"What PWA Can Do Today\??|PWA Today")
    apps = (first, second)
    packages = {}
    try:
        for label, url, _ in apps:
            if a.case == "PWA-004":
                a.browser_toolbar()
            packages[label] = a.run.install_pwa(a.case, label, url)
    except WebApkServerUnavailable:
        # Never mix install modes or replace the migration scenario.
        if (packages or a.case not in ("PWA-002", "PWA-004")
                or not os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER")):
            raise
    else:
        yield apps, packages
        return

    with local_installed_pair(a) as pair:
        yield pair


@contextmanager
def local_installed_pair(a):
    packages = {}
    if not os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER"):
        raise Unavailable("Нужен изолированный reDroid.", reason="PRECONDITION")
    with ExitStack() as sites:
        apps = []
        windows = {}
        for label, host in PAIR_HOSTS.items():
            title = "Argon " + os.urandom(4).hex()
            url = sites.enter_context(pwa_site(a, label, title=title, host=host))
            a.browser_toolbar()
            verify_https(a, url)
            a.wait_web(f"location.href === {json.dumps(url)} && window.argonPwaReady === true && "
                       "!!navigator.serviceWorker.controller")
            if title not in manifest_names(a):
                raise Unavailable("Не подтверждено имя локального приложения.", reason="DEPENDENCY")
            package = a.run.install_pwa(a.case, label, url, standalone_probe=True)
            if package is not None:
                raise Unavailable("Неожиданный WebAPK локального стенда.", reason="DEPENDENCY")
            target = launcher_permission_app(a, title, url, pin=True)
            if target in windows.values():
                raise Unavailable("Два PWA используют одно окно.", reason="DEPENDENCY")
            windows[label] = target
            a.capture(label + "-standalone")
            apps.append((label, url, title))
            packages[label] = None
            a.use_tab(None)
            a.launch()
        a.observe("local-pwa-windows", windows)
        yield apps, packages


def launch_webapk(a, package, url):
    a.use_tab(None)
    start = a.shell("am", "start", "-W", "-a", "android.intent.action.MAIN", "-c",
                    "android.intent.category.LAUNCHER", "-p", package, timeout=40)
    a.observe("launch-" + package, start)
    if "Error:" in start:
        raise Unavailable(f"Android не запустил отдельное окно {package}.")
    return wait_webapp_window(a, url)


def wait_webapp_window(a, url, *, local_launcher=False):
    origin = urlsplit(url)
    port = origin.port if origin.port is not None else 443
    expected = json.dumps(url)
    address = (f"location.href === {expected}" if local_launcher
               else f"location.origin === new URL({expected}).origin")
    ready = address + """ && document.visibilityState === 'visible' &&
        document.readyState === 'complete' && isSecureContext &&
        ['standalone', 'fullscreen', 'minimal-ui'].some(mode => matchMedia(`(display-mode: ${mode})`).matches)"""
    deadline = time.monotonic() + 20
    stalled = set()
    last_error = None
    while time.monotonic() < deadline:
        # A suspended browser tab can have the same URL as the foreground
        # WebappActivity. Inspect other matching targets before retrying it.
        for tab in sorted(a.tabs(), key=lambda page: page["id"] in stalled):
            if local_launcher and tab["url"] != url:
                continue
            current = urlsplit(tab["url"])
            if current.scheme != "https" or current.hostname != origin.hostname:
                continue
            if (current.port if current.port is not None else 443) != port:
                continue
            a.use_tab(tab["id"])
            try:
                if a.evaluate(ready):
                    return tab["id"]
            except TargetNotReady as error:
                a.use_tab(None)
                stalled.add(tab["id"])
                last_error = error
                if time.monotonic() >= deadline:
                    raise
                continue
            except Unavailable:
                # WebappActivity may replace a target between /json/list and
                # Runtime.evaluate. Only rescan if that target actually vanished.
                a.use_tab(None)
                if any(page["id"] == tab["id"] for page in a.tabs()):
                    raise
                break
        a.use_tab(None)
        time.sleep(0.35)
    if last_error is not None:
        raise last_error
    if local_launcher:
        raise Unavailable("Launcher3 не открыл отдельное HTTPS-окно тестового PWA.", reason="DEPENDENCY")
    raise Unavailable(f"Не обнаружено отдельное HTTPS-окно WebAPK для {origin.hostname}.")


def pwa_local_upgrade(a):
    run = a.run
    baseline = run.identity.get("baseline")
    candidate = run.identity["candidate"]
    if not os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER") or not baseline:
        raise Unavailable("Нужны reDroid и подтверждённая предыдущая сборка Argon Test.",
                          reason="PRECONDITION")
    if baseline["build_run_id"] == candidate["build_run_id"] or run.webapks():
        raise Unavailable("Нужны разные сборки и профиль без WebAPK.", reason="PRECONDITION")

    def restore():
        if not run.candidate_ready:
            a.disconnect_devtools()
            run.restore_candidate(a.case)

    with preserving_cleanup(a, "upgrade-apk", restore):
        a.step(1)
        a.disconnect_devtools()
        run.candidate_ready = False
        a.adb("uninstall", APP, timeout=60)
        run.verify_install(run.root / "baseline/test.apk", baseline)
        a.prepare()
        return pwa_choices(a, upgrade=True)


def check_upgrade_marker(a, label, url, token, *, before, window_url=None):
    # Read both values from the same document. Never log the storage value.
    state = a.evaluate("({href: location.href, marker: localStorage.getItem('argon-upgrade')})")
    phase = "baseline" if before else "candidate"
    address = state["href"] == url and (window_url is None or window_url == url)
    marker = state["marker"]
    result = "missing" if marker is None else "matched" if marker == token else "different"
    a.observe(f"upgrade-{phase}-{label}", {"url_matches": address, "marker": result})
    problem = None
    if not address:
        problem = "изменился адрес"
    elif result != "matched":
        problem = "маркер отсутствует" if marker is None else "маркер изменился"
    if problem:
        if before:
            raise Unavailable(f"После перезапуска базовой сборки {label}: {problem}. "
                              "Обновление не начиналось.", reason="PRECONDITION")
        expect(False, f"После обновления {label}: {problem}.")


def upgrade_local_pair(a, apps):
    from android_omnibox import select_position

    markers = {}
    for label, url, title in apps:
        launcher_permission_app(a, title, url)
        token = os.urandom(16).hex()
        markers[label] = token
        value = a.evaluate(f"localStorage.setItem('argon-upgrade', {json.dumps(token)}); "
                           "localStorage.getItem('argon-upgrade')")
        if value != token:
            raise Unavailable("Не подтверждена запись маркера PWA.", reason="PRECONDITION")
    # An immediate read only confirms the in-memory write. Background the
    # last standalone window and exit normally before testing durable state.
    a.use_tab(None)
    a.launch()
    a.browser_toolbar()
    a.exit_app()
    for label, url, title in apps:
        launcher_permission_app(a, title, url)
        check_upgrade_marker(a, label, url, markers[label], before=True)
    a.step(3)
    a.disconnect_devtools()
    a.shell("am", "force-stop", APP)
    run = a.run
    run.verify_install(run.root / "candidate/test.apk", run.identity["candidate"], replace=True)
    # prepare() clears the profile. Never call it after the in-place update.
    a.launch()
    a.browser_toolbar()
    if run.toolbar_position:
        run.position_verified = False
        select_position(a, run.toolbar_position, select=False)
        run.position_verified = True
    a.observe("upgrade-builds", {role: run.identity[role]["build_run_id"]
                                 for role in ("baseline", "candidate")})
    a.step(4)
    return markers


def pwa_choices(a, *, upgrade=False):
    dark = r"Dark|Тёмная"
    desktop_value = r"Desktop site|Desktop|Версия для ПК"
    light = r"Light|Светлая"
    mobile = r"Mobile|Мобильная"
    inherited = r"Use web app default|Как в общих настройках"

    def check_settings():
        settings_page(a, "pwa")
        pwa_setting(a, PWA_THEME, dark, verify=True)
        pwa_setting(a, PWA_VERSION, desktop_value, verify=True)
        a.tap(first[2], scroll=True)
        pwa_setting(a, PWA_THEME, light, verify=True)
        pwa_setting(a, PWA_VERSION, mobile, verify=True)
        # Wait for the version picker to close. Two consecutive Back
        # events can both be consumed by the outgoing Android dialog.
        a.find(PWA_VERSION)
        a.tap(r"Navigate up|Перейти вверх|Назад", kind="ImageButton")
        a.tap(second[2], scroll=True)
        pwa_setting(a, PWA_THEME, inherited, verify=True)
        pwa_setting(a, PWA_VERSION, inherited, verify=True)

    def set_defaults():
        settings_page(a, "pwa")
        pwa_setting(a, PWA_THEME, dark)
        pwa_setting(a, PWA_VERSION, desktop_value)
        a.capture("pwa-defaults-set")
        if upgrade:
            a.browser_toolbar()

    original = a.run.webapks()
    try:
        pair = local_installed_pair if upgrade else installed_pair
        if not upgrade:
            a.step(1)
            set_defaults()
            a.step(2)
        with pair(a) as ((first, second), packages):
            if upgrade:
                a.step(2)
                set_defaults()
            a.observe("pwa-packages", packages)
            settings_page(a, "pwa")
            a.tap(first[2], scroll=True)
            pwa_setting(a, PWA_THEME, light)
            pwa_setting(a, PWA_VERSION, mobile)
            a.capture("pwa-individual-values")

            a.browser_toolbar()
            local_pair = not any(packages.values())
            if upgrade:
                check_settings()
                a.capture("pwa-baseline-settings")
                a.browser_toolbar()
                markers = upgrade_local_pair(a, (first, second))
            else:
                a.step(3)
            if local_pair and not upgrade:
                # The verification launches must not reuse the activities
                # opened before individual appearance settings were applied.
                restart(a)
            windows = {}
            for label, url, title in (first, second):
                target = (launch_webapk(a, packages[label], url) if packages[label] else
                          launcher_permission_app(a, title, url))
                probe = """({ua:navigator.userAgent,dark:matchMedia('(prefers-color-scheme: dark)').matches,
                              href:location.href, viewport:innerWidth})"""
                try:
                    state = a.evaluate(probe)
                except TargetNotReady:
                    # Revalidate visibility, URL and display mode after replacement.
                    a.use_tab(None)
                    target = wait_webapp_window(a, url, local_launcher=local_pair)
                    state = a.evaluate(probe)
                if upgrade:
                    check_upgrade_marker(a, label, url, markers[label], before=False, window_url=state["href"])
                windows[label] = {"target": target, "package": packages[label], **state}
                a.capture("pwa-window-" + label)
            a.observe("pwa-windows", windows)
            first_window, second_window = windows[first[0]], windows[second[0]]
            if local_pair:
                targets = {page["id"] for page in a.tabs()}
                expect(all(window["target"] in targets for window in windows.values()),
                       "Не подтверждено одновременное наличие обоих окон PWA.")
            expect(first_window["target"] != second_window["target"],
                   "Установленные PWA не открылись в отдельных самостоятельных окнах.")
            expect(not first_window["dark"] and "Android" in first_window["ua"] and "Mobile" in first_window["ua"],
                   "Первое PWA не применило собственную светлую тему и мобильный UA.")
            expect(second_window["dark"] and "Android" not in second_window["ua"] and "Mobile" not in second_window["ua"],
                   "Второе PWA не унаследовало тёмную тему и настольный UA.")

            a.use_tab(None)
            a.launch()
            check_settings()
            a.capture("pwa-reopened-settings")
    finally:
        a.run.remove_new_webapks(a.case, original)
    if upgrade:
        return ("После обновления Argon Test без очистки оба локальных PWA сохранили "
                "адреса, данные, тему и UA в отдельных окнах. Выпуск WebAPK проверяется отдельно.")
    mode = "Локальные standalone PWA (WebAPK SERVER_URL_INVALID). " if local_pair else "WebAPK. "
    return mode + "Оба PWA открылись в отдельных окнах. Измерены тема и UA, подтверждены индивидуальные настройки, наследование и сохранение после повторного входа."


PWA_PERMISSIONS = {"camera": r"Camera|Камера", "microphone": r"Microphone|Микрофон",
                   "geolocation": r"Location|Местоположение"}
PWA_PROMPT_TIMEOUT = 14
PWA_PERMISSION_RESULT_TIMEOUT = 15
PWA_LOCATION_TIMEOUT = 20
PWA_LOCATION_RESULT_TIMEOUT = PWA_LOCATION_TIMEOUT + 5


def pwa_permission_control(a, tree, site, permission):
    """Only approve persistent site permission or the foreground Android grant."""
    labels = {"camera": "camera|камер", "microphone": "microphone|микрофон",
              "geolocation": "location|местополож|геолокац"}
    host = re.escape(urlsplit(site).netloc)
    prompt = rf".*(?<![\w.:-])(?:https://)?{host}(?![\w.:-]).*(?:{labels[permission]}).*"
    matches = [node for node in a.matches(tree, prompt, resource="text") if node.get("package") == APP]
    candidates = []
    if len(matches) == 1:
        for group in a.matches(tree, resource="button_group"):
            if group.get("package") == APP:
                candidates.extend(button for button in a.matches(
                    group, r"Allow while visiting the site|Allow|Разрешить при посещении сайта|Разрешить",
                    kind="Button") if button.get("package") == APP)
    system = {"com.android.permissioncontroller", "com.google.android.permissioncontroller"}
    grant_type = {"camera": "camera|take pictures|камер|фото",
                  "microphone": "microphone|record audio|микрофон|записыв.*звук",
                  "geolocation": "location|местополож|геолокац"}
    messages = [node for node in a.matches(tree, resource="permission_message")
                if node.get("package") in system]
    if len(messages) == 1:
        question = messages[0].get("text", "")
        if (re.search(r"(?i)\b(?:Argon Test|Titanium)\b", question)
                and re.search(grant_type[permission], question, re.I)):
            candidates.extend(button for button in a.matches(
                tree, resource="permission_allow_foreground_only_button", kind="Button")
                if button.get("package") == messages[0].get("package"))
    active = [node for node in candidates if node.get("clickable") == node.get("enabled") == "true"]
    return active[0] if len(active) == 1 else None


def pwa_permission_snapshot(a, source):
    """Report browser grants separately from hardware/request availability."""
    endpoint = json.dumps(source)
    if not a.evaluate(f"isSecureContext && location.origin === new URL({endpoint}).origin"):
        raise Unavailable("Не подтверждён HTTPS-источник диагностики разрешений PWA.")
    return a.evaluate("""(async () => {
        const grants = {};
        for (const name of ['camera', 'microphone', 'geolocation']) {
            try { grants[name] = (await navigator.permissions.query({name})).state; }
            catch (error) { grants[name] = error.name; }
        }
        let devices = null;
        try {
            const listed = await navigator.mediaDevices.enumerateDevices();
            devices = {camera:listed.filter(device => device.kind === 'videoinput').length,
                       microphone:listed.filter(device => device.kind === 'audioinput').length};
        } catch (error) { devices = {error:error.name}; }
        return {grants, devices};
    })()""")


def refresh_pwa_location(a, phase):
    """Refresh only the synthetic providers created in the disposable worker."""
    if phase not in {"before", "after"} or os.environ.get("ARGON_VISUAL_SYNTHETIC_LOCATION") != "1":
        return
    results = {}
    for provider in ("gps", "network", "fused"):
        try:
            a.shell("cmd", "location", "providers", "set-test-provider-location",
                    provider, "--location", "0.0,0.0", "--accuracy", "5", timeout=5)
            results[provider] = "submitted"
        except Unavailable:
            results[provider] = "unavailable"
    a.observe(f"pwa-{phase}-location-refresh", results)


def pwa_location_failure(a, phase, origin, attempt):
    # Report only fixed labels, never coordinates or arbitrary page/error text.
    status = a.evaluate(f"""(async () => {{
        if (!({origin}) || window.argonPermissionResult !== 'error-2') return null;
        let grant = 'unknown';
        try {{ grant = (await navigator.permissions.query({{name: 'geolocation'}})).state; }}
        catch {{ /* No verified grant, so don't repeat the request. */ }}
        return [grant, window.argonLocationFailure];
    }})()""")
    if not isinstance(status, list) or len(status) != 2:
        return False
    grant, reason = status
    details = {
        "grant": grant if grant in ("granted", "denied", "prompt") else "unknown",
        "cause": reason if reason in ("permission", "provider", "network", "empty", "approximate") else "other",
    }
    try:
        package = a.shell("dumpsys", "package", APP, timeout=5)
        for level in ("FINE", "COARSE"):
            match = re.search(rf"android\.permission\.ACCESS_{level}_LOCATION: granted=(true|false)", package)
            details[level.lower()] = match.group(1) if match else "unknown"
    except Unavailable:
        details["package"] = "unavailable"
    a.observe(f"pwa-{phase}-location-unavailable-{attempt}", details)
    return details["cause"] if grant == "granted" and reason != "permission" else None


def pwa_permission_requests(a, source, phase, *, allow_prompt=False):
    outcomes = {}
    for permission in PWA_PERMISSIONS:
        name = json.dumps(permission)
        origin = f"isSecureContext && location.origin === new URL({json.dumps(source)}).origin"
        if not a.evaluate(origin):
            raise Unavailable("Не подтверждён HTTPS-источник запроса разрешения PWA.")
        # Seed a fresh fix before starting the request, not only after it.
        # Request GPS accuracy in the synthetic worker; never change site grants.
        synthetic_location = (permission == "geolocation" and phase in {"before", "after"}
                              and os.environ.get("ARGON_VISUAL_SYNTHETIC_LOCATION") == "1")
        if synthetic_location:
            refresh_pwa_location(a, phase)
        high_accuracy = json.dumps(synthetic_location)
        request = f"""(() => {{
            if (!({origin})) return false;
            const name = {name};
            window.argonPermissionResult = null;
            const finish = result => {{ window.argonPermissionResult = result; }};
            if (name === 'geolocation') {{
                navigator.geolocation.getCurrentPosition(() => finish('allowed'),
                    error => {{
                        const message = error.message || '';
                        window.argonLocationFailure = !message ? 'empty' :
                            message === 'Cannot generate approximate location.' ? 'approximate' :
                            /permission|denied/i.test(message) ? 'permission' :
                            /network/i.test(message) ? 'network' :
                            /provider|unavailable/i.test(message) ? 'provider' : 'other';
                        finish(error.code === 1 ? 'denied' : 'error-' + error.code);
                    }},
                    {{timeout: {PWA_LOCATION_TIMEOUT * 1000}, maximumAge: 0,
                      enableHighAccuracy: {high_accuracy}}});
            }} else {{
                navigator.mediaDevices.getUserMedia({{[name === 'camera' ? 'video' : 'audio']: true}}).then(
                    stream => {{ stream.getTracks().forEach(track => track.stop()); finish('allowed'); }},
                    error => finish(error.name === 'NotAllowedError' ? 'denied' : error.name));
            }}
            return true;
        }})()"""
        if not a.evaluate(request):
            raise Unavailable("Сменился источник запроса разрешения PWA.")
        if permission == "geolocation":
            refresh_pwa_location(a, phase)
        if allow_prompt:
            deadline = time.monotonic() + PWA_PROMPT_TIMEOUT
            pending = f"({origin}) && window.argonPermissionResult === null"
            while time.monotonic() < deadline and a.evaluate(pending):
                button = pwa_permission_control(a, a.tree(), source, permission)
                if button is not None:
                    # A native tree dump and CDP call may both be slow. Never
                    # click a prompt after expiry or after the request completed.
                    if (time.monotonic() >= deadline or not a.evaluate(pending)
                            or time.monotonic() >= deadline):
                        break
                    a.tap_node(button)
                    if permission == "geolocation":
                        refresh_pwa_location(a, phase)
                time.sleep(0.35)
        # Acquiring a position can take the full JS timeout after the grant;
        # the Web API timeout excludes the time spent obtaining permission.
        result_timeout = (PWA_LOCATION_RESULT_TIMEOUT if permission == "geolocation"
                          else PWA_PERMISSION_RESULT_TIMEOUT)
        try:
            result = f"({origin}) && window.argonPermissionResult"
            outcomes[permission] = a.wait_web(result, timeout=result_timeout)
            # A position update issued at tap time may precede registration of
            # the Android listener. Request one fresh sample after a confirmed
            # site grant without touching the prompt or the WebAPK phase.
            if (synthetic_location and outcomes[permission] == "error-2"
                    and (cause := pwa_location_failure(a, phase, origin, 1))):
                if cause == "approximate":
                    # Keep the high-accuracy subscription alive across a coarse first fix.
                    request = f"""(() => {{
                        if (!({origin})) return false;
                        window.argonPermissionResult = null;
                        const geo = navigator.geolocation;
                        const finish = result => {{
                            if (window.argonPermissionResult !== null) return;
                            clearTimeout(timer);
                            geo.clearWatch(id);
                            window.argonPermissionResult = result;
                        }};
                        const timer = setTimeout(() => finish('error-3'), {PWA_LOCATION_TIMEOUT * 1000});
                        const id = geo.watchPosition(() => finish('allowed'), error => {{
                            if (error.code === 2 &&
                                error.message === 'Cannot generate approximate location.') return;
                            window.argonLocationFailure = error.code === 1 ? 'permission' : 'other';
                            finish(error.code === 1 ? 'denied' : 'error-' + error.code);
                        }}, {{maximumAge: 0, enableHighAccuracy: true}});
                        return true;
                    }})()"""
                if not a.evaluate(request):
                    raise Unavailable("Сменился источник запроса геолокации PWA.")
                refresh_pwa_location(a, phase)
                outcomes[permission] = a.wait_web(result, timeout=result_timeout)
                if outcomes[permission] == "error-2":
                    pwa_location_failure(a, phase, origin, 2)
        except Unavailable as error:
            a.capture(f"pwa-{phase}-{permission}-unresolved")
            raise Unavailable(f"Не получен ответ на запрос {permission} ({phase}).",
                              reason="DEPENDENCY" if allow_prompt else "PRECONDITION") from error
        a.observe(f"pwa-{phase}-progress", outcomes.copy())
    return outcomes


def require_ordinary_permissions(outcomes):
    """Actual ordinary-tab requests must succeed; a grant alone is not enough."""
    missing = ", ".join(f"{name}={outcomes.get(name, 'missing')}" for name in PWA_PERMISSIONS
                        if outcomes.get(name) != "allowed")
    if missing:
        raise Unavailable("Эмулятор не подтвердил разрешение и запрос в обычной вкладке: " + missing + ".",
                          reason="DEPENDENCY")


@contextmanager
def synthetic_pwa_media(a):
    path = "/data/local/tmp/chrome-command-line"
    backup = path + ".argon-pwa-backup"
    absent = backup + ".absent"
    restore = (f"if test -e {backup}; then mv {backup} {path}; "
               f"elif test -e {absent}; then rm -f {path} && rm -f {absent}; fi")
    a.disconnect_devtools()
    a.shell("am", "force-stop", APP)
    # Recover an interrupted previous invocation before taking a new snapshot.
    a.shell("sh", "-c", restore)
    a.shell("sh", "-c", f"if test -e {path}; then cp -p {path} {backup}.tmp && "
            f"mv {backup}.tmp {backup}; else touch {absent}; fi")
    failure = None
    try:
        a.shell("sh", "-c", f"if test -e {backup}; then "
                f"line=$(tr -d '\\r\\n' < {backup}); else line=chrome; fi; "
                f"printf '%s --use-fake-device-for-media-stream\\n' \"$line\" > {path} && chmod 644 {path}")
        a.launch()
        yield
    except BaseException as exc:
        failure = exc
        raise
    finally:
        try:
            a.disconnect_devtools()
            a.shell("am", "force-stop", APP)
            a.shell("sh", "-c", restore)
            a.launch()
        except Exception as cleanup:
            if failure is None:
                raise
            failure.add_note(f"PWA media cleanup failed: {cleanup}")


def pwa_permissions(a):
    with synthetic_pwa_media(a):
        return pwa_permissions_fixture(a)


def launcher_permission_app(a, title, source, *, pin=False):
    """Only for a locally hosted app on the disposable reDroid worker."""
    launcher = "com.android.launcher3"
    local = any(local_pair_site(a.case, key, source) for key in PAIR_HOSTS)
    if not os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER") or not (local or a.case == "PWA-005"):
        raise Unavailable("Для установки требуется изолированный reDroid.", reason="DEPENDENCY")
    if pin:
        tree = a.tree()
        def nodes(pattern):
            return [n for n in a.matches(tree, pattern) if n.get("package") == launcher]
        buttons = nodes("Add to home screen")
        # The "Installing …" toast can disappear before UIAutomator runs.
        cells = [n for n in a.matches(tree, resource="widget_cell") if n.get("package") == launcher]
        if len(buttons) != 1 or len(cells) != 1 or not nodes("Argon Test"):
            raise Unavailable("Не подтверждён запрос Launcher3 для тестового PWA.", reason="DEPENDENCY")
        a.tap_node(buttons[0])
        time.sleep(1)
    a.use_tab(None)
    a.key("KEYCODE_HOME")
    for page in range(3):
        time.sleep(.5)
        tree = a.tree()
        icons = [n for n in a.matches(tree, re.escape(title)) if n.get("package") == launcher]
        if len(icons) == 1:
            a.tap_node(icons[0])
            return wait_webapp_window(a, source, local_launcher=True)
        workspace = [n for n in a.matches(tree, resource="workspace") if n.get("package") == launcher]
        if icons or not workspace or page == 2:
            break
        left, top, right, bottom = bounds(workspace[0])
        y = (top + bottom) // 2
        a.shell("input", "swipe", right - 60, y, left + 60, y, 350)
    raise Unavailable("Нет однозначной иконки тестового PWA в Launcher3.", reason="DEPENDENCY")


def pwa_permissions_fixture(a):
    configured = os.environ.get("ARGON_PWA_PERMISSIONS_FIXTURE", "")
    if configured:
        return check_pwa_permissions(a, configured)
    title = "Argon PWA " + os.urandom(3).hex()
    with pwa_site(a, title=title) as source:
        return check_pwa_permissions(a, source, local=True, title=title)


def manifest_names(a):
    manifest = a.evaluate("""(async () => {
        const link = document.querySelector('link[rel=manifest]');
        if (!link) return null;
        const {name, short_name} = await (await fetch(link.href)).json();
        return [name, short_name].filter(Boolean);
    })()""")
    if not manifest:
        raise Unavailable("Тестовый HTTPS-сайт не сообщил название устанавливаемого PWA.", reason="PRECONDITION")
    return manifest


def check_pwa_permissions(a, source, *, local=False, title=None):
    from android_theme import sample_rendered

    endpoint = urlsplit(source)
    if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username or endpoint.password:
        raise Unavailable("Для PWA-005 не настроен устанавливаемый тестовый HTTPS-сайт с контролируемым светлым фоном.",
                          reason="PRECONDITION")
    dark = r"AMOLED|Dark AMOLED|Тёмная AMOLED"
    blocked = r"Block|Запретить"
    original = a.run.webapks()
    try:
        a.step(1)
        a.settings(r"Appearance|Внешний вид", PWA_THEME)
        a.tap(r"Light|Светлая")
        a.browser_toolbar()
        verify_https(a, source)
        if local:
            a.wait_web(f"location.href === {json.dumps(source)} && window.argonPwaReady === true && "
                       "!!navigator.serviceWorker.controller")
        manifest = manifest_names(a)
        normal_color = sample_rendered(a, "pwa-ordinary-color", {"site": None})["site"]
        if min(normal_color) < 225:
            raise Unavailable("Светлый контрольный фон PWA не подтверждён в обычной вкладке.", reason="PRECONDITION")
        allowed = pwa_permission_requests(a, source, "before", allow_prompt=True)
        a.observe("permission-control-before", allowed)
        a.observe("permission-browser-before", pwa_permission_snapshot(a, source))
        require_ordinary_permissions(allowed)

        settings_page(a, "pwa")
        pwa_setting(a, PWA_THEME, dark)
        a.capture("pwa-amoled")
        a.step(2)
        a.browser_toolbar()
        probe = bool(local and title and title in manifest and os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER"))
        package = a.run.install_pwa(a.case, "permission-fixture", source, standalone_probe=probe)
        if package is None:
            if not probe:
                raise Unavailable("Не подтверждена установка WebAPK.", reason="DEPENDENCY")
            launcher_permission_app(a, title, source, pin=True)
            a.capture("pwa-standalone-before-settings")
            a.use_tab(None)
            a.launch()
            a.browser_toolbar()
        a.observe("permission-install-mode", {"mode": "webapk" if package else "launcher-standalone"})
        settings_page(a, "pwa")
        a.tap("|".join(re.escape(name) for name in manifest), scroll=True)
        for label in PWA_PERMISSIONS.values():
            pwa_setting(a, label, blocked)
        a.capture("pwa-permissions-blocked")
        a.browser_toolbar()

        a.step(3)
        if package is None:
            launcher_permission_app(a, title, source)
        else:
            launch_webapk(a, package, source)
        a.wait_web("matchMedia('(prefers-color-scheme: dark)').matches")
        pwa_color = sample_rendered(a, "pwa-amoled-color", {"site": None})["site"]
        a.observe("pwa-theme-colors", {"ordinary": normal_color, "webapp": pwa_color})
        expect(pwa_color == (0, 0, 0), "Автозатемнение PWA в AMOLED не отрисовало чёрный фон.")
        denied = pwa_permission_requests(a, source, "webapk")
        a.observe("pwa-permission-results", denied)
        expect(all(value == "denied" for value in denied.values()), "Не все отдельные запреты сработали в PWA.")
        a.capture("pwa-amoled-and-blocks")

        a.use_tab(None)
        a.launch()
        a.browser_toolbar()
        native_new_tab(a)
        verify_https(a, source)
        after = pwa_permission_requests(a, source, "after")
        a.observe("permission-control-after", after)
        a.observe("permission-browser-after", pwa_permission_snapshot(a, source))
        expect(after == allowed, "Запреты PWA изменили разрешения того же сайта в обычной вкладке.")
        a.capture("ordinary-tab-permissions-preserved")
    finally:
        a.run.remove_new_webapks(a.case, original)
    return "После выбора AMOLED фон стал чёрным. Три отдельных запрета PWA сработали, запросы на том же HTTPS-сайте в обычной вкладке остались разрешены."


CASES = {
    "UA-001": user_agent_families, "UA-002": user_agent_tab, "UA-003": chrome_ua_viewport, "UA-004": user_agent_history,
    "NAV-001": nav_modes,
    "MEDIA-001": media_fixture_pages, "MEDIA-003": public_video_background,
    "PWA-004": pwa_choices, "PWA-005": pwa_permissions, "PWA-006": pwa_local_upgrade,
}
