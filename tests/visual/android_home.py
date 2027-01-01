"""Cases that use the production Argon home page inside the APK."""

import base64
from contextlib import ExitStack
import json
import math
import os
import re
import subprocess
import time

from android_adapter import (APP, Unavailable, bounds, expect, preserving_cleanup,
                             require_no_browser_prompt)
from android_omnibox import MissingScrollMenu, calibrate, check_hidden, check_scrolled, select_position
from android_settings import switch
from startup_frames import observe_launch
from ua_fixture import Fixture


SHORTCUT_SCALE_MIN = 50
SHORTCUT_SCALE_MAX = 200
HOME_URL = "chrome://argon/"
HOME_BACKGROUNDS = {"light": "rgb(247, 247, 244)", "dark": "rgb(20, 23, 21)", "amoled": "rgb(0, 0, 0)"}
NEW_TAB = r"New tab|Новая вкладка"
APPEARANCE = r"Appearance|Внешний вид|Оформление"


def present(a, selector):
    return bool(a.evaluate(f"!!document.querySelector({json.dumps(selector)})?.getClientRects().length"))


def text(a, selector):
    return a.evaluate(f"document.querySelector({json.dumps(selector)})?.textContent.trim()")


def open_panel(a, selector):
    if present(a, ".dialog-header [data-close]"):
        a.web_click(".dialog-header [data-close]")
    a.web_click("#settings-button")
    if selector:
        a.web_click(selector)


def close_dialog(a):
    a.web_click(".dialog-header [data-close]")
    a.wait_web("!document.querySelector('.dialog')")


def fit(a):
    return a.evaluate("""(() => {
        const dialog = document.querySelector('.dialog');
        return document.documentElement.scrollWidth <= innerWidth &&
            (!dialog || dialog.scrollWidth <= dialog.clientWidth + 1);
    })()""")


def theme(a, choice):
    open_panel(a, "#appearance-settings")
    option = f'.dialog [data-theme-choice="{choice}"]'
    a.web_click(option)
    attribute = option + '[aria-pressed="true"]'
    a.wait_web(f"!!document.querySelector({json.dumps(attribute)})")
    close_dialog(a)


def restart(a):
    a.exit_app()
    a.launch()
    a.browser_toolbar()
    a.devtools_port()


def restart_for_saved_home_settings(a):
    # These cases exercise stored WebUI state across a browser restart. Leave the
    # edited document before using the browser's regular app menu.
    if a.navigate("about:blank"):
        raise Unavailable("Не удалось выйти из WebUI перед проверкой сохранённых настроек.")
    a.wait_web("location.href === 'about:blank' && document.readyState === 'complete' && "
               "document.visibilityState === 'visible'")
    a.wait_keyboard_hidden()
    restart(a)
    a.home()


def native_new_tab(a, private=False):
    before = {tab["id"] for tab in a.tabs()} if not private else set()
    a.hide_keyboard()
    a.browser_toolbar()
    plus = None if private else a.find(r"New tab|Новая вкладка", resource="optional_toolbar_button", required=False)
    if plus is not None:
        a.tap_node(plus)
    else:
        a.open_menu()
        a.tap(r"New incognito tab|Новая вкладка инкогнито" if private else r"New tab|Новая вкладка",
              scroll=True)
    a.use_tab(None)
    if private:
        return None
    return wait_new_tab(a, before)


def wait_new_tab(a, before):
    until = time.monotonic() + 18
    while time.monotonic() < until:
        created = [tab["id"] for tab in a.tabs() if tab["id"] not in before]
        if len(created) == 1:
            a.use_tab(created[0])
            return created[0]
        time.sleep(0.35)
    raise Unavailable("Android DevTools не подтвердил создание независимой вкладки.")


def home_settings(a):
    a.step(1)
    a.home()
    expect(present(a, "#search-input"), "Поле поиска главной страницы недоступно.")
    a.capture("home-ready")
    a.step(2)
    open_panel(a, None)
    panels = [
        ("#search-settings", "#search-settings-options", "#search-back"),
        ("#appearance-settings", ".settings-theme-options", "#appearance-back"),
        ("#shortcut-settings", "#density-select", "#shortcuts-back"),
        ("#data-settings", "#backup-export", "#data-back"),
    ]
    for button, control, back in panels:
        a.web_click(button)
        a.wait_web(f"!!document.querySelector({json.dumps(control)})?.getClientRects().length")
        expect(fit(a), f"Есть горизонтальное обрезание в разделе {button}.")
        a.capture(button.removeprefix("#"))
        a.web_click(back)
    a.step(3)
    close_dialog(a)
    expect(present(a, "#settings-button") and present(a, "#search-input"),
           "После закрытия настроек управление главной страницы не восстановилось.")
    return "На встроенной главной APK доступны поиск и все четыре раздела настроек. Возврат и закрытие работают, горизонтального обрезания нет."


def add_shortcut(a, name, url=None):
    if not present(a, "#edit-done"):
        a.web_click("#edit-bookmarks")
    if present(a, "[data-native-add]"):
        native_add(a, name, url)
        return
    a.web_click("[data-add]")
    if url is None:
        a.web_click('[data-type="folder"]')
    a.web_value("#shortcut-title", name)
    if url:
        a.web_value("#shortcut-url", url)
    a.submit("#shortcut-form")
    a.wait_web("!document.querySelector('#shortcut-form')")


def home_theme(a):
    a.step(1)
    a.home()
    colors = {}
    for choice in ("light", "dark", "amoled", "system"):
        theme(a, choice)
        colors[choice] = a.evaluate("""(async () => {
            const body = document.body;
            const initialColor = getComputedStyle(body).backgroundColor;
            const background = body.getAnimations().filter(animation =>
                animation.transitionProperty === 'background-color');
            await Promise.allSettled(background.map(animation => animation.finished));
            return {
                theme: document.documentElement.dataset.theme,
                browser: document.documentElement.dataset.browserTheme,
                selected: document.querySelector('#theme-menu [aria-pressed=true]')?.dataset.themeChoice,
                initialColor,
                color: getComputedStyle(body).backgroundColor,
                customImage: document.body.classList.contains('has-background')
            };
        })()""")
    a.observe("home-themes", colors)
    for selected, observed in colors.items():
        effective = observed.get("browser") if selected == "system" else selected
        expect(observed["selected"] == selected and observed["theme"] == effective
               and observed["color"] == HOME_BACKGROUNDS.get(effective) and not observed["customImage"],
               f"Режим {selected} показывает неверную тему или фон: {observed}.")
    a.step(2)
    theme(a, "dark")
    restart_for_saved_home_settings(a)
    expect(a.evaluate("""document.documentElement.dataset.theme === 'dark' &&
        document.querySelector('#theme-menu [data-theme-choice=dark]')?.getAttribute('aria-pressed') === 'true'"""),
           "Выбранный режим и тема потерялись после перезапуска.")
    fixture_url = "https://example.org/theme"
    first = a.tabs()[0]["id"]
    add_shortcut(a, "Theme draft", fixture_url)
    a.web_click("#edit-done")
    before = {tab["id"] for tab in a.tabs()}
    # Create an independent foreground WebContents via Android before opening the draft.
    a.open(fixture_url)
    second = wait_new_tab(a, before)
    a.home()
    if second == first:
        raise Unavailable("Не удалось подтвердить независимую вторую вкладку.")
    a.use_tab(first)
    a.web_click("#edit-bookmarks")
    a.web_click("[data-browser-bookmark=" + json.dumps(wait_bookmark(a, "Theme draft")["id"]) + "]")
    a.web_click("#shortcut-edit, #native-edit")
    draft = "#shortcut-title" if present(a, "#shortcut-title") else "#native-title"
    a.web_value(draft, "Unsaved theme draft")
    a.step(3)
    a.use_tab(second)
    theme(a, "light")
    a.use_tab(first)
    a.wait_web("document.documentElement.dataset.theme === 'light'")
    expect(a.evaluate(f"document.querySelector({json.dumps(draft)})?.value") == "Unsaved theme draft",
           "Смена темы во второй вкладке потеряла черновик первой.")
    return "Четыре режима переключаются, AMOLED чёрный, тема пережила перезапуск, а изменение из второй вкладки сохранило черновик первой."


def scale_value(a):
    return a.evaluate("document.querySelector('#shortcut-scale')?.value")


def press_web(a, key):
    for action in ("keyDown", "keyUp"):
        a.cdp("Input.dispatchKeyEvent", {"type": action, "key": key, "code": key,
                                         "windowsVirtualKeyCode": {"Enter": 13, "Tab": 9}[key]})


def set_scale(a, value):
    a.evaluate("document.querySelector('#shortcut-scale')?.focus()")
    a.web_value("#shortcut-scale", str(value))
    press_web(a, "Enter")


def click_settings_done(a):
    point = a.evaluate("""(() => {
        const button = document.querySelector('[data-settings-done]');
        button.scrollIntoView({block: 'center'});
        const rect = button.getBoundingClientRect();
        return {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2};
    })()""")
    for event in ("mousePressed", "mouseReleased"):
        a.cdp("Input.dispatchMouseEvent", {"type": event, **point, "button": "left", "clickCount": 1})


def home_scale(a):
    a.step(1)
    a.home()
    for i in range(2):
        add_shortcut(a, "Scale " + str(i), "https://example.org/scale" + str(i))
    a.web_click("#edit-done")
    open_panel(a, "#shortcut-settings")
    a.web_click('[data-shortcut-size="manual"]')
    limits = a.evaluate("""(() => {
        const scale = document.querySelector('#shortcut-scale');
        return {min:Number(scale.min), max:Number(scale.max), step:Number(scale.step)};
    })()""")
    expect(limits == {"min": SHORTCUT_SCALE_MIN, "max": SHORTCUT_SCALE_MAX, "step": 1},
           "Поле ручного масштаба объявляет неверный диапазон или шаг.")
    sizes = {}
    for value in (SHORTCUT_SCALE_MIN, SHORTCUT_SCALE_MAX):
        set_scale(a, value)
        a.wait_web(f"parseFloat(document.documentElement.style.getPropertyValue('--shortcut-scale')) === {value / 100}")
        expect(scale_value(a) == str(value) and not present(a, "#shortcut-scale-error"),
               f"Валидный масштаб {value}% отклонён.")
        sizes[value] = a.evaluate("""({
            actual: document.querySelector('#shortcut-grid .shortcut-icon')?.getBoundingClientRect().width,
            preview: document.querySelector('#size-preview .shortcut-icon')?.getBoundingClientRect().width
        })""")
        expect(abs((sizes[value].get("actual") or 0) - 0.6 * value) < 0.1
               and sizes[value]["actual"] == sizes[value].get("preview") and fit(a),
               f"При масштабе {value}% размер ярлыка или предпросмотр не соответствует ожидаемому.")
    for value in (SHORTCUT_SCALE_MIN - 1, SHORTCUT_SCALE_MAX + 1, SHORTCUT_SCALE_MIN + 0.5):
        set_scale(a, value)
        expect(present(a, "#shortcut-scale-error")
               and not a.evaluate("document.querySelector('#shortcut-scale').validity.valid"),
               f"Масштаб {value}% принят без сообщения.")
        rendered = a.evaluate("document.querySelector('#shortcut-grid .shortcut-icon').getBoundingClientRect().width")
        expect(rendered == sizes[SHORTCUT_SCALE_MAX]["actual"],
               f"Недопустимый масштаб {value}% изменил размер ярлыков.")
    a.observe("shortcut-scale-boundaries", limits)
    a.observe("shortcut-sizes", sizes)
    a.step(2)
    a.evaluate("""(() => {
        const scale = document.querySelector('#shortcut-scale');
        scale.focus();
        scale.select();
    })()""")
    a.cdp("Input.insertText", {"text": "125"})
    expect(scale_value(a) == "125" and a.evaluate(
        "parseFloat(document.documentElement.style.getPropertyValue('--shortcut-scale'))") == 2,
        "125% должны оставаться черновиком до выхода из поля.")
    click_settings_done(a)
    a.wait_web("!document.querySelector('.dialog') && "
               "parseFloat(document.documentElement.style.getPropertyValue('--shortcut-scale')) === 1.25")
    a.step(3)
    open_panel(a, "#shortcut-settings")
    a.web_click('[data-shortcut-size="compact"]')
    a.web_click('[data-shortcut-size="manual"]')
    expect(scale_value(a) == "125", "Ручной масштаб потерян после смены пресета.")
    close_dialog(a)
    restart_for_saved_home_settings(a)
    open_panel(a, "#shortcut-settings")
    expect(scale_value(a) == "125" and a.evaluate(
        "document.querySelector('#density-select [aria-pressed=true]')?.dataset.shortcutSize") == "manual",
        "Ручной режим или его масштаб потерян после рестарта.")
    return "Границы 50% и 200% меняют ярлыки. 49%, 201% и 50,5% отклонены. 125% сохранён после смены пресета и перезапуска."


def background_panel(a):
    open_panel(a, "#appearance-settings")
    a.web_click("#background-settings")


def fail_bing_manifest_once(a):
    return a.evaluate("""(async () => {
        const {webUIResponse} = await import('chrome://resources/js/cr.js');
        if (typeof webUIResponse !== 'function') return 'unavailable';
        const send = chrome.send;
        const button = document.querySelector('#background-bing');
        let settle;
        const observed = new Promise(resolve => { settle = resolve; });
        const timer = setTimeout(() => settle('no-request'), 3000);
        const fail = function(message, args) {
            if (message === 'getArgonIconResource' && args?.[1] === 'manifest' &&
                args[2].startsWith('https://www.bing.com/HPImageArchive.aspx?')) {
                webUIResponse(args[0], false, 'Argon fixture: Bing manifest unavailable');
                settle('intercepted');
                return;
            }
            return send.call(this, message, args);
        };
        try {
            chrome.send = fail;
            if (chrome.send !== fail) return 'unavailable';
            button.click();
            return await observed;
        } finally {
            chrome.send = send;
            clearTimeout(timer);
        }
    })()""")


def home_bing(a):
    a.step(1)
    a.home()
    background_panel(a)
    a.web_click("#background-bing")
    a.wait_web("!!document.querySelector('[data-bing-set]:not([disabled])')")
    a.step(2)
    a.web_click("[data-bing-set]:not([disabled])")
    a.wait_web("document.body.classList.contains('has-background')")
    applied = background_image(a)
    credit = a.evaluate("""(() => {
        const node = document.querySelector('#background-credit');
        return {text: node.textContent.trim(), link: node.href, visible: !node.hidden};
    })()""")
    expect(applied and credit["visible"] and credit["text"] and credit["link"].startswith("https://"),
           "После применения фото отсутствует изображение или ссылка на авторство.")
    a.step(3)
    download = a.evaluate("!!document.querySelector('[data-bing-download]:not([disabled])')")
    if not download:
        raise Unavailable("Для доступных фотографий Bing не подтверждено разрешение на скачивание.",
                          reason="PRECONDITION")
    saved = downloaded(a, lambda: a.web_click("[data-bing-download]:not([disabled])"), ".jpg")
    expect(a.adb("exec-out", "cat", saved).startswith(b"\xff\xd8"), "Скачанный файл Bing не является JPEG.")
    expect(background_image(a) == applied, "Скачивание изменило выбранный фон.")
    before_reload = a.evaluate("performance.timeOrigin")
    a.cdp("Page.reload")
    a.wait_web(f"performance.timeOrigin !== {before_reload} && document.body.classList.contains('has-background')")
    expect(background_image(a) == applied and text(a, "#background-credit") == credit["text"]
           and a.evaluate("document.querySelector('#background-credit')?.href") == credit["link"],
           "После повторного открытия изменился фон или его авторство.")
    a.observe("bing-credit", {"credit": credit, "download": saved.rsplit("/", 1)[-1]})

    a.step(4)
    background_panel(a)
    interception = fail_bing_manifest_once(a)
    if interception == "unavailable":
        raise Unavailable("Не удалось подать контролируемый отказ загрузки списка Bing в WebUI.",
                          reason="PRECONDITION")
    expect(interception == "intercepted", "Открытие списка Bing не отправило запрос на загрузку.")
    message = a.wait_web("document.querySelector('#background-error:not([hidden])')?.textContent.trim()")
    expect(message in {"Could not load Bing backgrounds. Try again.",
                       "Не удалось загрузить фоны Bing. Повторите попытку."}
           and background_image(a) == applied, "Отказ списка Bing изменил фон или не предложил повтор.")
    a.capture("bing-list-error")
    a.web_click("#background-bing")
    a.wait_web("!!document.querySelector('[data-bing-set]:not([disabled])') && document.querySelector('#background-error').hidden")
    expect(background_image(a) == applied and text(a, "#background-credit") == credit["text"],
           "Повторная загрузка списка изменила сохранённый фон или его авторство.")
    return ("Фото Bing и авторство сохранены, JPEG скачан отдельно. Отказ ответа списка показал ошибку, "
            "повтор загрузился, выбранный фон сохранился.")


def new_engine(a, name, address):
    a.web_click("#engine-trigger")
    a.web_click("#add-engine")
    a.web_value("#engine-title", name)
    a.web_value("#engine-url", address)
    a.submit("#engine-form")


def home_search_provider(a):
    a.step(1)
    a.home()
    url = "https://example.org/?q={query}"
    new_engine(a, "Argon adapter search", url)
    a.wait_web("document.querySelector('#selected-engine-name')?.textContent.trim() === 'Argon adapter search'")
    a.web_click("#search-input")
    if a.evaluate("document.querySelector('#search-input').tagName") == "BUTTON":
        bar = a.find(resource="url_bar", kind="EditText")
        a.tap_node(bar)
        a.text("argonadapter", via_maestro=True)
        a.find(r"argonadapter", resource="url_bar", kind="EditText")
        a.key("KEYCODE_ENTER")
    else:
        a.web_value("#search-input", "argonadapter")
        a.submit("#search-form")
    a.wait_web("location.href === 'https://example.org/?q=argonadapter'")
    a.step(2)
    a.home()
    new_engine(a, "Duplicate adapter search", url)
    a.wait_web("!!document.querySelector('#form-error')?.getClientRects().length")
    close_dialog(a)
    expect(text(a, "#selected-engine-name") == "Argon adapter search",
           "Проверка дубликата изменила действующий поисковик.")
    a.step(3)
    a.web_click("#engine-trigger")
    a.web_click("#manage-engines")
    expect(a.evaluate("document.querySelectorAll('.custom-engine-row').length") == 1,
           "Список своих поисковиков сохранил повтор URL.")
    a.web_click("[data-edit-engine]")
    a.web_value("#engine-title", "Renamed adapter search")
    a.submit("#engine-form")
    a.wait_web("document.querySelector('#selected-engine-name')?.textContent.trim() === 'Renamed adapter search'")
    if not present(a, "[data-delete-engine]"):
        a.web_click("#engine-trigger")
        a.web_click("#manage-engines")
    a.web_click("[data-delete-engine]")
    a.wait_web("document.querySelector('#selected-engine-name')?.textContent.trim() === 'Google'")
    expect(a.evaluate("document.querySelectorAll('.custom-engine-row').length") == 0,
           "Удалённый поисковик остался в списке.")
    return "Поиск использовал добавленный URL, дубликат отклонён, переименование сохранено, удаление вернуло Google."


def home_narrow(a):
    a.step(1)
    a.home()
    width = a.evaluate("innerWidth")
    if not isinstance(width, int) or not 320 <= width <= 360:
        raise Unavailable(f"Фактическая ширина WebUI {width} CSS px вместо 320–360.", reason="PRECONDITION")
    name = ("Long folder name " * 4).strip()
    add_shortcut(a, name)
    a.web_click("#edit-done")
    a.web_click("[data-item], [data-browser-bookmark=" + json.dumps(wait_bookmark(a, name)["id"]) + "]")
    expect(text(a, "#dialog-title") == name and wrapped(a, "#dialog-title") and fit(a),
           "Папка с длинным названием обрезана или не переносит текст.")
    close_dialog(a)
    open_panel(a, "#data-settings")
    expect(fit(a) and scroll_to_home_control(a, "#bookmarks-import"),
           "Раздел переноса обрезан или прокрутка не открывает кнопку импорта.")
    close_dialog(a)
    new_engine(a, "W" * 40, "https://example.org/?q={query}")
    a.step(2)
    open_panel(a, "#search-settings")
    expect(fit(a) and scroll_to_home_control(a, "#settings-add-engine"),
           "Список поисковиков обрезан или кнопка добавления недоступна.")
    a.capture("narrow-search-settings")
    close_dialog(a)
    a.web_click("#engine-trigger")
    a.web_click("#manage-engines")
    expect(fit(a) and wrapped(a, ".custom-engine-row strong"),
           "Длинное название поисковика не перенеслось в пределах диалога.")
    a.capture("narrow-engine-name")
    a.observe("viewport", {"width": width, "tablet": "unavailable on this device"})
    return ("На узком экране длинные названия переносятся, прокрутка открывает кнопки импорта и добавления. "
            "Планшетный размер на этом устройстве не проверен.")


def wrapped(a, selector):
    return a.evaluate(f"""(() => {{
        const node = document.querySelector({json.dumps(selector)});
        if (!node) return false;
        const range = document.createRange();
        range.selectNodeContents(node);
        const lines = [...new Set([...range.getClientRects()].filter(rect => rect.width).map(rect => rect.top))];
        return lines.length > 1;
    }})()""")


def scroll_to_home_control(a, selector):
    return a.evaluate(f"""(() => {{
        const node = document.querySelector({json.dumps(selector)});
        if (!node || node.disabled) return false;
        node.scrollIntoView({{block: 'center'}});
        const rect = node.getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight &&
            node.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
    }})()""")


HOME_READY = ("location.href === 'chrome://argon/' && document.visibilityState === 'visible' && "
              "document.readyState === 'complete' && "
              "!document.documentElement.classList.contains('argon-home-starting') && "
              "!!document.querySelector('#search-input:not(:disabled)')?.getClientRects().length && "
              "!!document.querySelector('#shortcut-grid')?.getClientRects().length")


def wait_foreground_document(a, url, condition, *, label, timeout=22):
    # Session restoration and ACTION_VIEW can expose several DevTools pages.
    # A background page can keep its URL while its renderer is suspended.
    expected = f"location.href === {json.dumps(url)} && document.visibilityState === 'visible' && ({condition})"
    target_urls = {url}
    if url == HOME_URL:
        # Chromium can advertise the virtual new-tab URL for the Argon document.
        target_urls.add("chrome://newtab/")
    deadline = time.monotonic() + timeout
    targets = []
    last_error = None
    while time.monotonic() < deadline:
        try:
            targets = a.tabs()
        except Unavailable as error:
            last_error = error
            time.sleep(0.35)
            continue
        for tab in targets:
            if tab["url"] not in target_urls:
                continue
            a.use_tab(tab["id"])
            try:
                if a.evaluate(expected):
                    return
            except Unavailable as error:
                last_error = error
        time.sleep(0.35)
    a.use_tab(None)
    a.observe(label + "-targets", targets)
    raise Unavailable(f"Android DevTools не подтвердил готовый активный документ {url}.") from last_error


def foreground_fixture(a, url):
    a.open(url)
    a.use_tab(None)
    a.wait_web(f"location.href === {json.dumps(url)} && "
               "document.title === 'Argon UA fixture' && document.visibilityState === 'visible'")


def configure_home_plus(a):
    shortcut = r"Toolbar shortcut|Toolbar button|Кнопка на панели инструментов"
    a.settings(APPEARANCE, shortcut)
    switch(a, shortcut, True)
    a.tap(resource="adaptive_option_new_tab", scroll=True)
    a.browser_toolbar()


def cover_events(logs, requested, pid):
    """Keep only this tap's draw/removal events from the current browser process."""
    events = []
    active = False
    for line in logs.splitlines():
        if "ArgonCoverCheck:" in line:
            if active:
                break
            active = line.split("ArgonCoverCheck:", 1)[1].strip() == str(requested)
        if active:
            match = re.fullmatch(
                r"\s*(\d+\.\d+)\s+(\d+)\s+\d+ I cr_ArgonHomeCover:\s+(draw|presented|cancel) tab=(\d+)\s*", line)
            if match and match[2] == pid:
                events.append([match[1], match[3], match[4]])
    return events


def open_home_tab(a, action, *, measured=False):
    before = {tab["id"] for tab in a.tabs()}
    if action == "menu":
        a.open_menu()
        button = a.find(NEW_TAB, scroll=True)
    elif action == "overview":
        a.tap(resource="tab_switcher_button")
        button = a.find(NEW_TAB, resource="toolbar_action_button", required=False)
        if button is None:
            button = a.find(resource="toolbar_new_tab_button")
    else:
        button = a.find(NEW_TAB, resource="optional_toolbar_button", required=False)
        expect(button is not None, "Настроенная кнопка + недоступна на панели телефона.")
    if measured:
        # Resolving the button can scroll or open the menu. Leave the entire
        # 2.5 s anchor interval after that interaction and before the tap.
        a.run.capture.wait_for_transition()
        time.sleep(3.5)
    requested = time.time_ns()
    if measured:
        a.shell("log", "-t", "ArgonCoverCheck", str(requested))
    a.tap_node(button)
    wait_new_tab(a, before)
    try:
        a.wait_web(HOME_READY)
    except Unavailable:
        url = a.evaluate("document.readyState === 'complete' && location.href")
        if not url or url == "about:blank":
            raise
        expect(url == HOME_URL, f"Новая вкладка через {action} открыла {url}.")
        expect(False, "Новая вкладка открыла Argon без доступного поиска или избранного.")
    return requested


def home_default_network(a):
    report = a.shell("dumpsys", "connectivity", timeout=5)
    default = re.search(r"^[ \t]*Active default network:[ \t]*(\d+)[ \t]*$", report, re.MULTILINE)
    if not default:
        return None
    network = re.search(rf"^.*NetworkAgentInfo.*\bnetwork\{{{default[1]}\}}.*$", report, re.MULTILINE)
    if not network:
        return None
    transports = re.search(r"\bTransports:\s*([A-Z_|&]+)", network[0])
    return transports[1] if transports else None


def home_ethernet(container, state):
    try:
        subprocess.run(["docker", "exec", container, "/system/bin/ip", "link", "set", "dev", "eth0", state],
                       check=True, capture_output=True, timeout=10)
        link = subprocess.run(["docker", "exec", container, "/system/bin/ip", "link", "show", "dev", "eth0"],
                              check=True, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable("Не удалось переключить Ethernet одноразового reDroid.", reason="PRECONDITION") from error
    flags = re.search(r"<([^>]+)>", link.stdout)
    if not flags or ("UP" in flags[1].split(",")) != (state == "up"):
        raise Unavailable("Не подтверждено состояние Ethernet одноразового reDroid.", reason="PRECONDITION")


def restore_home_ethernet(a, container):
    home_ethernet(container, "up")
    deadline = time.monotonic() + 15
    last_error = None
    while time.monotonic() < deadline:
        try:
            if home_default_network(a) == "ETHERNET":
                return
        except Unavailable as error:
            last_error = error
        time.sleep(0.5)
    raise Unavailable("Android не восстановил Ethernet как сеть по умолчанию.",
                      reason="PRECONDITION") from last_error


def offline_home_tab(a, observe):
    mode = a.shell("settings", "get", "global", "airplane_mode_on").strip()
    if mode not in {"0", "1"}:
        return "Android не показал состояние авиарежима."
    with ExitStack() as restore:
        if mode == "0":
            restore.enter_context(preserving_cleanup(a, "home-airplane-mode",
                lambda: a.shell("cmd", "connectivity", "airplane-mode", "disable")))
            a.shell("cmd", "connectivity", "airplane-mode", "enable")
        try:
            a.wait_web("navigator.onLine === false", timeout=10)
        except Unavailable:
            if a.evaluate("navigator.onLine") is not True:
                raise
            try:
                transport = home_default_network(a)
            except Unavailable as error:
                transport = None
                a.observe("home-offline-default-network", {"navigator_online": True, "error": str(error)})
            else:
                a.observe("home-offline-default-network", {"navigator_online": True, "transports": transport})
            container = os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER")
            relay = os.environ.get("ARGON_VISUAL_OFFLINE_ETHERNET") == "1"
            if transport != "ETHERNET" or not container or not relay:
                return "После включения авиарежима Android продолжил сообщать о сети."
            restore.enter_context(preserving_cleanup(a, "home-offline-ethernet",
                                                     lambda: restore_home_ethernet(a, container)))
            home_ethernet(container, "down")
            try:
                a.wait_web("navigator.onLine === false", timeout=10)
            except Unavailable:
                if a.evaluate("navigator.onLine") is not True:
                    raise
                a.observe("home-offline-ethernet", {"navigator_online": True})
                return "Android продолжил сообщать о сети после отключения Ethernet reDroid."
            a.observe("home-offline-ethernet", {"navigator_online": False})
        requested = open_home_tab(a, "plus", measured=True)
        expect(a.evaluate("navigator.onLine === false"), "Во время проверки новой вкладки сеть возобновилась.", 3)
        observe("cold-new-tab-offline", "dark", requested)
        a.wait_web("document.body.classList.contains('has-background')")
        return None


def set_cold_home_night_mode(a, mode):
    a.shell("cmd", "uimode", "night", mode)
    # A UI-mode change can recreate ChromeTabbedActivity and reparent its tabs.
    a.disconnect_devtools()
    active_mode = a.shell("cmd", "uimode", "night")
    if not re.search(rf"Night mode: {mode}\b", active_mode):
        raise Unavailable("Android не подтвердил переключение системной темы.", reason="PRECONDITION")


def home_cold(a):
    pending = []
    reference = None

    def capture_home(label, effective, requested_at):
        if a.target is None:
            wait_foreground_document(a, HOME_URL, HOME_READY, label=label)
        else:
            a.wait_web(HOME_READY)
        palette = a.evaluate("""({theme: document.documentElement.dataset.theme,
                                  background: getComputedStyle(document.body).backgroundColor})""")
        state = {**palette, "requested_at_ns": requested_at, "ready_at_ns": time.time_ns()}
        if label.startswith("cold-new-tab-"):
            pid = a.shell("pidof", APP).strip()
            if pid.isdigit():
                logs = a.shell("logcat", "-d", "-v", "epoch", "-s",
                               "ArgonCoverCheck:I", "cr_ArgonHomeCover:I")
                state["cover_events"] = cover_events(logs, requested_at, pid)
        observe_launch(a, label, state)
        expect(palette["theme"] == effective and palette["background"] == HOME_BACKGROUNDS[effective],
               f"Главная после запуска применила другую тему или фон: {palette}.")
        a.capture(label)
        record_home_toolbar(a, reference, label + "-toolbar", pending, number=2, require_plus=True)

    def exit_and_launch(label, effective):
        # The restored-background case deliberately exits with Home active.
        # Its native controls can be clipped after editing; Ctrl+Q invokes the
        # same verified Exit command without changing the active document.
        if a.evaluate("location.href === 'chrome://argon/' && document.visibilityState === 'visible'"):
            from android_exit import explicit_exit
            explicit_exit(a, keyboard=True)
        else:
            a.exit_app()
        a.run.capture.wait_for_transition()
        requested = time.time_ns()
        a.launch()
        capture_home(label, effective, requested)

    with Fixture(a.folder / "cold-home-http.jsonl") as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/"

        def close_tabs(value):
            a.settings(r"Privacy and security|Конфиденциальность и безопасность")
            switch(a, r"Close tabs on exit|Закрывать вкладки при выходе", value)
            a.browser_toolbar()

        a.step(1)
        foreground_fixture(a, url)
        configure_home_plus(a)
        close_tabs(True)
        night = re.search(r"Night mode: (yes|no|auto|custom)\b", a.shell("cmd", "uimode", "night"))
        for choice in ("light", "dark", "amoled"):
            foreground_fixture(a, url)
            selected = record_toolbar_position(a, a.run.toolbar_position, pending)
            a.home()
            theme(a, choice)
            foreground_fixture(a, url)
            reference = home_toolbar_reference(a, "cold-" + choice + "-control", selected)
            exit_and_launch("cold-" + choice, choice)
        if night:
            a.home()
            theme(a, "system")
            try:
                for mode, effective in (("no", "light"), ("yes", "dark")):
                    foreground_fixture(a, url)
                    set_cold_home_night_mode(a, mode)
                    foreground_fixture(a, url)
                    reference = home_toolbar_reference(a, "cold-system-" + effective + "-control")
                    exit_and_launch("cold-system-" + effective, effective)
            finally:
                set_cold_home_night_mode(a, night[1])

        a.step(2)
        foreground_fixture(a, url)
        close_tabs(False)
        native_new_tab(a, private=True)
        a.find(resource="new_tab_incognito_title")
        foreground_fixture(a, url)
        reference = home_toolbar_reference(a, "cold-restored-control")
        open_home_tab(a, "menu")
        theme(a, "dark")
        native_add(a, "Cold home bookmark", url)
        bookmark_action(a, "Cold home bookmark", "#native-icon")
        a.web_click("#custom-choice")
        icon = fixture_file(a, "cold-icon.png", custom_background(a, "image/png", "#346b52"))
        a.file_input("#icon-file", icon)
        a.wait_web("document.querySelector('#icon-preview img')?.src.startsWith('data:image/')")
        a.submit("#shortcut-form")
        a.wait_web("!document.querySelector('#shortcut-form')")
        a.web_click("#edit-done")
        open_panel(a, "#shortcut-settings")
        a.web_click('[data-shortcut-size="manual"]')
        set_scale(a, 125)
        a.wait_web("parseFloat(document.documentElement.style.getPropertyValue('--shortcut-scale')) === 1.25")
        background_panel(a)
        name = fixture_file(a, "cold-home.png", custom_background(a, "image/png", "#583827"))
        a.file_input("#background-file", name)
        a.wait_web("document.body.classList.contains('has-background')")
        background = background_image(a)
        close_dialog(a)
        exit_and_launch("cold-restored-background", "dark")
        a.wait_web("document.body.classList.contains('has-background')")
        restored = wait_bookmark(a, "Cold home bookmark")
        expect(background_image(a) == background and "data:image/" in (restored.get("icon") or "")
               and a.evaluate("parseFloat(document.documentElement.style.getPropertyValue('--shortcut-scale'))") == 1.25,
               "Восстановленная вкладка потеряла фон, масштаб или иконку.", 2)

        a.step(3)
        foreground_fixture(a, url)
        reference = home_toolbar_reference(a, "cold-new-tab-control")
        requested = open_home_tab(a, "menu", measured=True)
        capture_home("cold-new-tab-menu", "dark", requested)
        # A previous Home matching the final Home cannot anchor a visual
        # first-frame transition. Start each measured new-tab action on the
        # visible control site; the resulting tabs still use the same menu,
        # configured + button and offline state.
        foreground_fixture(a, url)
        requested = open_home_tab(a, "plus", measured=True)
        capture_home("cold-new-tab-plus", "dark", requested)
        foreground_fixture(a, url)
        offline = offline_home_tab(a, capture_home)
    if not night:
        pending.append("Android не показал исходный системный режим темы.")
    if offline:
        pending.append(offline)
    if pending:
        raise Unavailable(" ".join(pending) + " Для первых кадров нужна сверка видео.", reason="PRECONDITION")
    raise Unavailable("Холодный запуск, восстановление, меню, + и запуск без сети записаны. "
                      "Требуется сверить первые кадры на видео.", reason="MANUAL_REVIEW")


def valid_home_offset(offset):
    return type(offset) in (int, float) and math.isfinite(offset) and offset >= 0


def home_compositor_bounds(a, label, tree=None):
    if tree is None:
        tree = a.tree()
        require_no_browser_prompt(a, tree, label)
    nodes = a.matches(tree, resource="compositor_view_holder")
    rect = bounds(nodes[-1]) if nodes else None
    if rect is None:
        a.capture(label + "-compositor-unavailable")
        raise Unavailable("Не подтверждены границы композитора Home для жеста.",
                          reason="PRECONDITION")
    return rect


def return_home_to_top(a, label):
    """Establish the resting state after a test deliberately opened page controls."""
    a.wait_web(HOME_READY)
    offsets = []
    max_swipes = 10
    for attempt in range(max_swipes + 1):
        tree = a.tree()
        require_no_browser_prompt(a, tree, label)
        offset = a.evaluate("window.scrollY")
        offsets.append(offset)
        a.observe(label + "-scroll-before", {"offsets": offsets})
        if valid_home_offset(offset) and offset == 0:
            return
        if (attempt == max_swipes or not valid_home_offset(offset)
                or len(offsets) >= 3 and offset >= offsets[-2] >= offsets[-3]):
            break
        left, top, right, bottom = home_compositor_bounds(a, label, tree)
        x = (left + right) // 2
        upper, lower = top + (bottom - top) // 4, bottom - (bottom - top) // 4
        a.shell("input", "swipe", x, upper, x, lower, 380)
        time.sleep(.5)
    a.capture(label + "-scroll-not-restored")
    raise Unavailable("Не подтверждён возврат Home к нулевому смещению.",
                      reason="PRECONDITION")


def expect_home_omnibox_hidden(a, phase, number=2):
    a.wait_web(HOME_READY + " && !!document.querySelector('#search-input.native-search-box')")
    deadline = time.monotonic() + 6
    while True:
        tree = a.tree()
        require_no_browser_prompt(a, tree, "home-omnibox")
        visible = bool(a.matches(tree, resource="url_bar"))
        offset = a.evaluate("window.scrollY")
        a.observe("home-omnibox-rest-state", {"phase": phase, "scrollY": offset})
        at_top = valid_home_offset(offset) and offset == 0
        if not visible and at_top:
            return
        if time.monotonic() >= deadline:
            a.capture("visible-native-omnibox" if visible else "home-rest-unconfirmed")
            if not at_top:
                raise Unavailable("Не подтверждено нулевое смещение Home.", reason="PRECONDITION")
            expect(False, f"Панель адреса остаётся видимой на главной странице телефона {phase}.", number)
        time.sleep(0.25)


def record_toolbar_position(a, position, pending):
    try:
        select_position(a, position, select=False)
    except Unavailable as error:
        pending.append(position + ": " + str(error))
        a.observe("toolbar-position-" + position, {"reason": str(error)})
        a.browser_toolbar()
        return None
    return position


def home_toolbar_reference(a, label, position=None):
    try:
        return calibrate(a, label, position)
    except Unavailable as error:
        a.observe(label + "-unqualified", {"reason": str(error)})
        return None


def record_home_toolbar(a, reference, label, pending, *, number=2, require_plus=False):
    """Continue other phases on missing evidence, never turn an omission into PASS."""
    try:
        expect_home_omnibox_hidden(a, label, number)
        check_hidden(a, reference, label, number=number, require_plus=require_plus)
    except Unavailable as error:
        pending.append(label + ": " + str(error))
        a.observe(label + "-unqualified", {"reason": str(error)})


def home_toolbar_matrix(a, url, pending):
    from android_theme import theme_settings

    for position in (a.run.toolbar_position,):
        foreground_fixture(a, url)
        selected = record_toolbar_position(a, position, pending)
        if selected is None:
            continue
        for mode, home_mode in (("light", "light"), ("dark", "dark"), ("dark_amoled", "amoled")):
            label = "toolbar-" + position + "-" + home_mode
            try:
                theme_settings(a, mode, select=True)
                a.browser_toolbar()
                foreground_fixture(a, url)
                reference = home_toolbar_reference(a, label + "-control", selected)
                open_home_tab(a, "plus")
                record_home_toolbar(a, reference, label + "-new", pending, require_plus=True)
                theme(a, home_mode)
                return_home_to_top(a, label + "-theme")
                record_home_toolbar(a, reference, label + "-theme", pending, require_plus=True)
                a.web_click("#search-input.native-search-box")
                field = a.find(resource="url_bar", kind="EditText")
                expect(field.get("focused") == "true", "Поиск Home не активировал omnibox: " + label, 2)
                cancel_home_omnibox(a)
                record_home_toolbar(a, reference, label + "-cancel", pending, require_plus=True)
                a.web_click("#search-input.native-search-box")
                a.replace_text(a.find(resource="url_bar", kind="EditText"), url)
                a.key("KEYCODE_ENTER")
                a.wait_web(f"location.href === {json.dumps(url)} && document.title === 'Argon UA fixture'")
                a.wait_keyboard_hidden()
                reference = home_toolbar_reference(a, label + "-return-control", selected)
                a.tap(resource="home_button")
                a.wait_web(HOME_READY)
                record_home_toolbar(a, reference, label + "-home", pending, require_plus=True)
                left, top, right, bottom = home_compositor_bounds(a, label)
                x = (left + right) // 2
                upper, lower = top + (bottom - top) // 4, bottom - (bottom - top) // 4
                travel = a.evaluate("document.scrollingElement.scrollHeight - document.scrollingElement.clientHeight")
                offsets = [a.evaluate("window.scrollY")]
                if not valid_home_offset(offsets[0]):
                    pending.append(label + ": исходное смещение страницы не подтверждено")
                for name, start, end in (("up", lower, upper), ("down", upper, lower)):
                    a.shell("input", "swipe", x, start, x, end, 380)
                    time.sleep(.5)
                    a.wait_web(HOME_READY)
                    offset = a.evaluate("window.scrollY")
                    offsets.append(offset)
                    gesture = label + "-gesture-" + name
                    if not valid_home_offset(offset):
                        pending.append(gesture + ": смещение страницы не подтверждено")
                    elif offset > 0:
                        # Scrolling may reveal the native field at the selected edge.
                        try:
                            check_scrolled(a, gesture, position=position, reference=reference)
                        except Unavailable as error:
                            pending.append(gesture + ": " + str(error))
                            a.observe(gesture + "-unqualified", {"reason": str(error)})
                    else:
                        record_home_toolbar(a, reference, gesture, pending, require_plus=True)
                valid_offsets = [offset for offset in offsets if valid_home_offset(offset)]
                if not valid_home_offset(travel) or (travel > 0 and len(set(valid_offsets)) < 2):
                    pending.append(label + ": движение на прокручиваемой Home не подтверждено")
                a.observe(label + "-scroll", {"offsets": offsets, "travel": travel,
                                               "moved": len(set(valid_offsets)) > 1})
                if not valid_home_offset(offsets[-1]) or offsets[-1] != 0:
                    pending.append(label + ": возврат к исходному положению после прокрутки не подтверждён")
            except Unavailable as error:
                pending.append(label + ": " + str(error))
                a.observe(label + "-unqualified", {"reason": str(error)})


HOME_FLING_TILES = 48
HOME_FLING_DURATIONS = (50, 100, 150)


def import_home_tiles(a, start, stop):
    """Import real native bookmarks, not synthetic DOM height or scroll events."""
    records = [{"name": f"Fling fixture {i:02d}", "url": f"https://example.org/argon-fling/{i}"}
               for i in range(start, stop)]
    path = fixture_file(a, f"home-tiles-{start}-{stop}.json", json.dumps(records).encode())
    open_panel(a, "#data-settings")
    a.file_input("#bookmarks-file", path)
    a.wait_web("!!document.querySelector('#confirm-bookmarks:not(:disabled)')?.getClientRects().length")
    a.web_click("#confirm-bookmarks")
    a.wait_web("!document.querySelector('#confirm-bookmarks')")
    if present(a, ".dialog-header [data-close]"):
        close_dialog(a)
    links = a.evaluate("""[...document.querySelectorAll('#shortcut-grid [data-browser-bookmark]')]
        .map(node => node.getAttribute('href'))""")
    metrics = a.evaluate("""({height: document.scrollingElement.scrollHeight,
        viewport: document.scrollingElement.clientHeight})""")
    if stop == HOME_FLING_TILES:
        a.observe("home-fling-fixture", {"links": links, "metrics": metrics})
    a.observe(f"home-tiles-{stop}", {"count": len(links) if isinstance(links, list) else None,
                                    "metrics": metrics})
    if (not isinstance(links, list) or not all(f"https://example.org/argon-fling/{i}" in links
                                             for i in range(stop))
            or not isinstance(metrics, dict) or not valid_home_offset(metrics.get("height"))
            or not valid_home_offset(metrics.get("viewport")) or metrics["viewport"] <= 0
            or metrics["height"] < metrics["viewport"]):
        a.capture(f"home-tiles-{stop}-unqualified")
        raise Unavailable("Не подтверждены плитки или размеры Home.", reason="PRECONDITION")
    return metrics["height"] - metrics["viewport"], metrics["viewport"]


def check_home_tap(a, label, offset):
    """Tap the native field once, without a programmatic click or a recovery swipe."""
    tree = a.tree()
    require_no_browser_prompt(a, tree, label)
    fields = a.matches(tree, resource="url_bar", kind="EditText")
    if (len(fields) != 1 or not bounds(fields[0]) or fields[0].get("focused") != "false"
            or a.keyboard_shown()):
        raise Unavailable("Не подтверждено единственное поле без фокуса перед касанием.")
    before = bounds(fields[0])
    if a.evaluate(f"({HOME_READY}) && window.scrollY === {offset}") is not True:
        raise Unavailable("Home сместилась до касания.")
    a.observe(label + "-before-tap", {"offset": offset, "field": before,
                                     "enabled": fields[0].get("enabled"),
                                     "clickable": fields[0].get("clickable")})
    a.tap_node(fields[0])
    unchanged = True
    for attempt in range(4):
        tree = a.tree()
        require_no_browser_prompt(a, tree, label)
        fields = a.matches(tree, resource="url_bar", kind="EditText")
        focused = len(fields) == 1 and fields[0].get("focused") == "true"
        ime = a.keyboard_shown()
        current = bounds(fields[0]) if len(fields) == 1 else None
        unchanged &= (current == before and not ime and fields[0].get("focused") == "false")
        a.observe(f"{label}-tap-{attempt}", {"current": current, "focused": focused, "ime": ime})
        if focused and ime:
            a.capture(label + "-focus")
            return
        time.sleep(.25)
    a.capture(label + "-no-focus")
    if not unchanged or a.evaluate(f"({HOME_READY}) && window.scrollY === {offset}") is not True:
        raise Unavailable("После касания не подтверждены активная Home, поле или клавиатура.")
    expect(False, "Видимая адресная строка на короткой Home не принимает касание.", 2)


def short_home_scroll(a, reference, position):
    # Add small batches until the first real overflow. No artificial DOM height.
    start = 0
    for stop in range(4, 25, 4):
        travel, viewport = import_home_tiles(a, start, stop)
        start = stop
        if travel > 0:
            break
    if not 0 < travel <= viewport / 2:
        raise Unavailable("Не получена короткая Home с ходом до половины экрана.")
    label = "home-short"
    return_home_to_top(a, label)
    expect_home_omnibox_hidden(a, label)
    check_hidden(a, reference, label + "-before", require_plus=True)
    missing = None
    try:
        offset = home_fling_gesture(a, reference, position, label, (("up", 150),), require_up=True)
    except MissingScrollMenu as error:
        # Keep the missing evidence pending even if the physical tap succeeds.
        missing = error
        offset = wait_home_fling_settled(a, label + "-before-tap")
        if offset <= 0:
            raise Unavailable("До касания короткая Home вернулась в начало.")
    check_home_tap(a, label, offset)
    # Dismiss editing before returning to the top. The scrolled field may stay visible.
    a.key("KEYCODE_BACK")
    a.wait_keyboard_hidden()
    field = a.find(resource="url_bar", kind="EditText", required=False)
    if field is not None and field.get("focused") == "true":
        a.key("KEYCODE_BACK")
    return_home_to_top(a, label + "-return")
    expect_home_omnibox_hidden(a, label + "-return")
    check_hidden(a, reference, label + "-return", require_plus=True)
    if missing is not None:
        raise missing


def stable_home_scroll(samples):
    """Require four identical valid observations spanning at least 0.75 seconds."""
    tail = samples[-4:]
    if (len(tail) == 4 and tail[-1][0] - tail[0][0] >= .75
            and all(valid_home_offset(offset) for _, offset in tail)
            and all(offset == tail[0][1] for _, offset in tail)):
        return tail[0][1]
    return None


def wait_home_fling_settled(a, label):
    started = time.monotonic()
    samples = []
    offset = None
    while time.monotonic() - started < 12:
        value = a.evaluate(f"({HOME_READY}) ? window.scrollY : null")
        samples.append((time.monotonic() - started, value))
        offset = stable_home_scroll(samples)
        if offset is not None:
            break
        time.sleep(.26)
    a.observe(label + "-offsets", samples)
    if offset is None:
        a.capture(label + "-unsettled")
        raise Unavailable("Не подтверждена остановка инерционной прокрутки Home.",
                          reason="PRECONDITION")
    return offset


def home_fling_gesture(a, reference, position, label, gestures, *, require_up=False):
    a.wait_web(HOME_READY)
    before = a.evaluate("window.scrollY")
    if not valid_home_offset(before):
        raise Unavailable("Не подтверждено исходное смещение Home.", reason="PRECONDITION")
    left, top, right, bottom = home_compositor_bounds(a, label)
    x = (left + right) // 2
    upper, lower = top + (bottom - top) // 5, bottom - (bottom - top) // 5
    # One shell invocation: no UIAutomator/CDP waits between successive swipes.
    commands = []
    for direction, duration in gestures:
        start, end = (lower, upper) if direction == "up" else (upper, lower)
        commands.append(f"input swipe {x} {start} {x} {end} {duration}")
    started = time.monotonic()
    a.shell("sh", "-c", " && ".join(commands))
    a.observe(label + "-gestures", {"before": before, "gestures": gestures,
                                   "shell_seconds": time.monotonic() - started})
    a.run.capture.snapshot(label + "-first")
    offset = wait_home_fling_settled(a, label)
    a.observe(label + "-movement", {"before": before, "after": offset})
    if (require_up and offset <= before) or offset == before:
        raise Unavailable("Жест не подтвердил фактическое движение Home.",
                          reason="PRECONDITION")
    # Capture WebUI state without scrolling or invoking its click handler.
    a.observe(label + "-web", a.evaluate("""(() => {
        const form = document.querySelector('#search-form');
        if (!form) return null;
        const rect = form.getBoundingClientRect();
        return {top: rect.top, bottom: rect.bottom, opacity: getComputedStyle(form).opacity,
                inert: form.inert, offset: scrollY, viewport: innerHeight};
    })()"""))
    # Check the final state before any recovery swipe or focus change.
    if offset > 0:
        check_scrolled(a, label, position=position, reference=reference)
    else:
        expect_home_omnibox_hidden(a, label)
        check_hidden(a, reference, label + "-rest", require_plus=True)
    after = a.evaluate(f"({HOME_READY}) ? window.scrollY : null")
    if not valid_home_offset(after) or after != offset:
        raise Unavailable("Смещение изменилось во время проверки панели.", reason="PRECONDITION")
    return offset


def home_fling_matrix(a, url, pending):
    """Stress the light theme separately; preserve the existing three-theme matrix."""
    from android_theme import theme_settings

    position = a.run.toolbar_position
    foreground_fixture(a, url)
    select_position(a, position, select=False)
    theme_settings(a, "light", select=True)
    a.browser_toolbar()
    foreground_fixture(a, url)
    reference = calibrate(a, "home-fling-control", position)
    open_home_tab(a, "plus")
    theme(a, "light")
    try:
        short_home_scroll(a, reference, position)
    except Unavailable as error:
        pending.append("Короткая Home: " + str(error))
        a.observe("home-short-unqualified", {"reason": str(error)})
        foreground_fixture(a, url)
        open_home_tab(a, "plus")
    # Native import deduplicates the prefix already present on short Home.
    travel, viewport = import_home_tiles(a, 0, HOME_FLING_TILES)
    if travel < viewport:
        a.capture("home-fling-fixture-unqualified")
        raise Unavailable("Не подтверждён запас прокрутки длинной Home.", reason="PRECONDITION")
    return_home_to_top(a, "home-fling-fixture")
    for duration in (600, *HOME_FLING_DURATIONS):
        label = f"home-fling-{duration}ms"
        expect_home_omnibox_hidden(a, label + "-before")
        check_hidden(a, reference, label + "-before", require_plus=True)
        try:
            home_fling_gesture(a, reference, position, label, (("up", duration),), require_up=True)
        except Unavailable as error:
            pending.append(label + ": " + str(error))
            a.observe(label + "-unqualified", {"reason": str(error)})
        return_home_to_top(a, label + "-return")
        expect_home_omnibox_hidden(a, label + "-return")
        check_hidden(a, reference, label + "-return", require_plus=True)
    home_fling_gesture(a, reference, position, "home-fling-burst",
                       (("up", 50), ("up", 100), ("up", 150)), require_up=True)
    home_fling_gesture(a, reference, position, "home-fling-reverse",
                       (("down", 50), ("up", 100), ("down", 150)))
    return_home_to_top(a, "home-fling-final")
    expect_home_omnibox_hidden(a, "home-fling-final")
    check_hidden(a, reference, "home-fling-final", require_plus=True)


def set_toolbar_pin(a, enabled=None):
    """Read or change the native Appearance switch without resetting the profile."""
    from android_settings import TOOLBAR_PIN_LABEL, checked_switch, switch_control

    a.settings(r"Appearance|Внешний вид")
    if enabled is not None:
        checked_switch(a, TOOLBAR_PIN_LABEL, enabled)
    _, control = switch_control(a, TOOLBAR_PIN_LABEL)
    actual = control.get("checked") == "true"
    a.browser_toolbar()
    return actual


def toolbar_controls_visible(a, tree, size):
    """Disabled native controls still occupy screen space; empty bounds do not."""
    width, height = size
    for name in ("menu_button", "url_bar", "toolbar"):
        for node in a.matches(tree, resource=name):
            rect = bounds(node)
            if rect is not None:
                left, top, right, bottom = rect
                if left < width and top < height and right > 0 and bottom > 0:
                    return True
    return False


def restore_toolbar_pin(a, url):
    foreground_fixture(a, url)
    if set_toolbar_pin(a, False):
        raise Unavailable("Не подтверждено отключение закрепления панели.")


def exit_toolbar_fullscreen(a):
    a.evaluate("document.fullscreenElement ? document.exitFullscreen() : Promise.resolve()")
    a.wait_web("!document.fullscreenElement")


def toolbar_pin_fullscreen(a, reference):
    # CDP evaluate is dispatched with a user gesture by the existing adapter.
    if a.evaluate("document.documentElement.requestFullscreen().then(()=>true,()=>false)") is not True:
        raise Unavailable("Не подтверждён вход сайта в полноэкранный режим.")
    with preserving_cleanup(a, "toolbar-pin-fullscreen", lambda: exit_toolbar_fullscreen(a)):
        a.wait_web("!!document.fullscreenElement")
        time.sleep(1.5)
        tree = a.tree()
        require_no_browser_prompt(a, tree, "toolbar-pin-fullscreen")
        a.capture("toolbar-pin-fullscreen")
        expect(not toolbar_controls_visible(a, tree, reference["size"]),
               "Закрепление нарушило полноэкранный режим сайта.")


def toolbar_pin_site(a, url, label, *, pinned=True):
    """Verify a real site gesture and the resulting native control geometry."""
    from android_omnibox import control_bounds

    foreground_fixture(a, url)
    reference = calibrate(a, label + "-before", a.run.toolbar_position)
    before = a.evaluate("window.scrollY")
    if not valid_home_offset(before) or before != 0:
        raise Unavailable("Не подтверждён исходный скролл контрольного сайта.")
    left, top, right, bottom = home_compositor_bounds(a, label)
    x = (left + right) // 2
    upper, lower = top + (bottom - top) // 5, bottom - (bottom - top) // 5
    # Outlast Chromium's temporary minimum-visible duration before testing
    # whether the user preference, rather than a transient token, holds it.
    time.sleep(3.2)
    a.shell("sh", "-c", f"input swipe {x} {lower} {x} {upper} 150 && "
            f"input swipe {x} {lower} {x} {upper} 100")
    time.sleep(1.5)
    tree = a.tree()
    require_no_browser_prompt(a, tree, label)
    offset = a.evaluate("window.scrollY")
    menu = control_bounds(a, tree, "menu_button")
    bar = control_bounds(a, tree, "url_bar")
    a.observe(label + "-movement", {"before": before, "after": offset, "menu": menu,
                                    "bar": bar, "reference": reference})
    a.capture(label + "-after")
    if not valid_home_offset(offset) or offset <= before:
        raise Unavailable("Прокрутка контрольного сайта не подтверждена.")
    if pinned:
        expect(menu == tuple(reference["menu"]) and bar == tuple(reference["field"]),
               "Закреплённая панель сместилась или скрылась при прокрутке сайта.")
    else:
        # A disabled control still occupies screen space. Require a live page
        # and no visible native controls, even if their bounds shifted slightly.
        home_compositor_bounds(a, label, tree)
        expect(not toolbar_controls_visible(a, tree, reference["size"]),
               "После отключения закрепления панель не скрывается при прокрутке.")
    return reference


def check_pinned_home(a, before, reference):
    from android_omnibox import control_bounds, full_scrolled_field

    tree = a.tree()
    require_no_browser_prompt(a, tree, "toolbar-pin-home-fling")
    after = control_bounds(a, tree, "toolbar")
    menu = control_bounds(a, tree, "menu_button")
    field = control_bounds(a, tree, "url_bar")
    location = control_bounds(a, tree, "location_bar")
    a.observe("toolbar-pin-home-position", {"before": before, "after": after,
              "menu": menu, "field": field, "location": location})
    expect(after is not None and after == before,
           "Закреплённая панель Home изменила положение.")
    if menu is not None:
        expect(menu == tuple(reference["menu"]), "Кнопка меню закреплённой панели сместилась.")
    else:
        # check_scrolled already sampled the expanded field during this gesture.
        expect(full_scrolled_field(field, after, menu, reference, location=location),
               "После прокрутки закреплённой Home не сохранилась раскрытая строка.")


def toolbar_pin_matrix(a, url):
    """New switch: default off, live update, persistence, fullscreen and Home."""
    from android_omnibox import control_bounds

    foreground_fixture(a, url)
    expect(not set_toolbar_pin(a), "В новом профиле панель закреплена по умолчанию.")
    with preserving_cleanup(a, "toolbar-pin-setting", lambda: restore_toolbar_pin(a, url)):
        expect(set_toolbar_pin(a, True), "Не удалось включить закрепление.")
        reference = toolbar_pin_site(a, url, "toolbar-pin-site")
        toolbar_pin_fullscreen(a, reference)
        a.shell("am", "force-stop", APP)
        a.disconnect_devtools()
        a.launch()
        expect(set_toolbar_pin(a), "Настройка закрепления потеряна после перезапуска.")
        reference = toolbar_pin_site(a, url, "toolbar-pin-restored")
        open_home_tab(a, "plus")
        theme(a, "light")
        return_home_to_top(a, "toolbar-pin-home")
        expect_home_omnibox_hidden(a, "toolbar-pin-home")
        check_hidden(a, reference, "toolbar-pin-home", require_plus=True)
        before = control_bounds(a, a.tree(), "toolbar")
        if before is None:
            raise Unavailable("Не подтверждены границы закреплённой панели Home до жеста.")
        home_fling_gesture(a, reference, a.run.toolbar_position, "toolbar-pin-home-fling",
                           (("up", 100),), require_up=True)
        check_pinned_home(a, before, reference)
        return_home_to_top(a, "toolbar-pin-home-return")
        expect_home_omnibox_hidden(a, "toolbar-pin-home-return")
        check_hidden(a, reference, "toolbar-pin-home-return", require_plus=True)
    toolbar_pin_site(a, url, "toolbar-pin-disabled", pinned=False)


def cancel_home_omnibox(a):
    ime_shown = re.search(r"\bmInputShown=true\b", a.shell("dumpsys", "input_method")) is not None
    a.key("KEYCODE_BACK")
    if ime_shown:
        deadline = time.monotonic() + 6
        while re.search(r"\bmInputShown=true\b", a.shell("dumpsys", "input_method")):
            if time.monotonic() >= deadline:
                expect(False, "Android не скрыл клавиатуру после нажатия «Назад».", 2)
            time.sleep(0.25)
        # Android's first Back can be consumed by the IME. Close the editing
        # session only if its native input remained focused after the IME hid.
        current = a.find(resource="url_bar", kind="EditText", required=False)
        if current is not None and current.get("focused") == "true":
            a.key("KEYCODE_BACK")
    expect_home_omnibox_hidden(a, "после отмены ввода")


def home_navigation(a):
    pending = []
    with Fixture(a.folder / "home-navigation-http.jsonl") as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/"
        custom = url + "?custom-home"
        a.step(1)
        foreground_fixture(a, url)
        configure_home_plus(a)
        reference = home_toolbar_reference(a, "home-navigation-control")
        open_home_tab(a, "menu")
        record_home_toolbar(a, reference, "home-menu-toolbar", pending, require_plus=True)
        open_home_tab(a, "overview")
        previous_home = a.target
        record_home_toolbar(a, reference, "home-overview-toolbar", pending, require_plus=True)
        open_home_tab(a, "plus")
        new_home = a.target
        record_home_toolbar(a, reference, "home-plus-toolbar", pending, require_plus=True)
        a.capture("normal-new-tab")
        try:
            a.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_SHIFT_LEFT", "KEYCODE_TAB")
            a.use_tab(previous_home)
            a.wait_web(HOME_READY)
            record_home_toolbar(a, reference, "home-tab-previous", pending, require_plus=True)
            a.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_TAB")
            a.use_tab(new_home)
            a.wait_web(HOME_READY)
            record_home_toolbar(a, reference, "home-tab-next", pending, require_plus=True)
        except Unavailable as error:
            pending.append("Переключение вкладок: " + str(error))
            a.use_tab(None)
            wait_foreground_document(a, HOME_URL, HOME_READY, label="home-after-tab-switch")

        a.step(2)
        expect_home_omnibox_hidden(a, "до ввода")
        a.web_click("#search-input.native-search-box")
        field = a.find(resource="url_bar", kind="EditText")
        expect(field.get("focused") == "true", "После нажатия поиск не перевёл фокус в адресную строку.", 2)
        cancel_home_omnibox(a)
        record_home_toolbar(a, reference, "home-navigation-cancel", pending, require_plus=True)
        a.web_click("#search-input.native-search-box")
        a.replace_text(a.find(resource="url_bar", kind="EditText"), url)
        a.key("KEYCODE_ENTER")
        a.wait_web(f"location.href === {json.dumps(url)} && document.title === 'Argon UA fixture'")
        expect(a.find(resource="url_bar", kind="EditText", required=False) is not None,
               "На обычной странице не появился штатный адресный ввод.")
        a.wait_keyboard_hidden()
        reference = home_toolbar_reference(a, "home-navigation-return-control")
        a.key("KEYCODE_BACK")
        record_home_toolbar(a, reference, "home-navigation-return", pending, require_plus=True)
        home_toolbar_matrix(a, url, pending)
        try:
            home_fling_matrix(a, url, pending)
        except Unavailable as error:
            pending.append("Быстрая прокрутка Home: " + str(error))
            a.observe("home-fling-unqualified", {"reason": str(error)})
        try:
            toolbar_pin_matrix(a, url)
        except Unavailable as error:
            if a.run.isolation_error:
                raise
            pending.append("Закрепление панели: " + str(error))
            a.observe("toolbar-pin-unqualified", {"reason": str(error)})

        a.step(3)
        foreground_fixture(a, url)
        a.tap(resource="home_button")
        a.wait_web(HOME_READY)
        foreground_fixture(a, url)
        a.settings()
        a.tap(r"Homepage|Home page|Главная страница", resource="title", scroll=True)
        a.tap(resource="radio_button_uri_edit", scroll=True)
        a.replace_text(a.find(resource="edit_text", kind="EditText"), custom)
        a.hide_keyboard()
        a.browser_toolbar()
        a.tap(resource="home_button")
        wait_foreground_document(a, custom, "document.title === 'Argon UA fixture'", label="custom-home")
        a.capture("custom-home")

        a.step(4)
        native_new_tab(a, private=True)
        expect(a.find(resource="new_tab_incognito_title", required=False) is not None,
               "Приватная вкладка не показала штатный экран инкогнито.", 3)
        a.capture("incognito-new-tab")
    if pending:
        a.finish_step()
        raise Unavailable("Не подтверждены все области панели: " + "; ".join(pending), reason="PRECONDITION")
    return ("Меню, обзор, кнопка + и Домой открыли Argon. В выбранной настройке панели и трёх "
            "ручных темах подтверждены скрытие omnibox, пиксели плашки и кнопки браузера. "
            "Быстрая прокрутка длинной Home и переключение закрепления проверены в светлой теме. "
            "Домой использует заданный URL, инкогнито открывает штатный приватный экран.")


def fixture_file(a, name, data):
    root = f"/sdcard/Download/argon-{a.case}"
    local = a.folder / name
    local.write_bytes(data)
    a.shell("mkdir", "-p", root)
    remote = root + "/" + name
    a.adb("push", str(local), remote)
    return remote


def custom_background(a, kind, color):
    kind, color = json.dumps(kind), json.dumps(color)
    encoded = a.evaluate(f"""(() => {{
        const canvas = document.createElement('canvas');
        canvas.width = 480;
        canvas.height = 320;
        const context = canvas.getContext('2d');
        context.fillStyle = {color};
        context.fillRect(0, 0, canvas.width, canvas.height);
        const url = canvas.toDataURL({kind});
        return url.startsWith('data:' + {kind} + ';') ? url.split(',')[1] : '';
    }})()""")
    if not encoded:
        raise Unavailable("APK не сгенерировал тестовое изображение нужного формата.")
    return base64.b64decode(encoded, validate=True)


def background_image(a):
    return a.evaluate("""(() => {
        const image = document.querySelector('#home-background');
        return image && !image.hidden ? (image.currentSrc || image.src || image.style.backgroundImage) : '';
    })()""")


def home_custom_image(a):
    a.step(1)
    a.home()
    background_panel(a)
    for kind, suffix, color in (("image/png", "png", "#814c20"), ("image/jpeg", "jpg", "#3b6a24"),
                                ("image/webp", "webp", "#3479aa")):
        old = background_image(a)
        name = fixture_file(a, "test-background." + suffix, custom_background(a, kind, color))
        a.file_input("#background-file", name)
        a.wait_web("document.body.classList.contains('has-background') && "
                   f"document.querySelector('#home-background').style.backgroundImage !== {json.dumps(old or '')}")
        actual = background_image(a)
        expect(actual and actual != old, f"Фон {suffix} не применился.")
        a.capture("background-" + suffix)
    a.step(2)
    bad = fixture_file(a, "broken.png", b"not an image")
    a.file_input("#background-file", bad)
    a.wait_web("!!document.querySelector('#background-error')?.getClientRects().length")
    expect(background_image(a) == actual, "Повреждённый файл изменил применённый фон.")
    a.step(3)
    close_dialog(a)
    restart_for_saved_home_settings(a)
    a.wait_web("document.body.classList.contains('has-background')")
    expect(background_image(a) == actual, "После перезапуска изменился установленный фон.")
    background_panel(a)
    a.web_click("#background-clear")
    a.wait_web("!document.body.classList.contains('has-background')")
    return "На APK применены PNG, JPEG и WebP, повреждённый файл отклонён, сохранённый фон очищается."


def matching_bookmarks(a, name):
    return a.evaluate(f"""(() => {{
        const name = {json.dumps(name)};
        const grid = document.querySelector('#browser-folder-grid') || document.querySelector('#shortcut-grid');
        return [...(grid?.querySelectorAll('[data-browser-bookmark]') ?? [])].filter(
            item => item.textContent.trim() === name || item.getAttribute('aria-label') === name ||
                item.getAttribute('title') === name).map(item => ({{
            id: item.dataset.browserBookmark, url: item.getAttribute('href'),
            icon: item.querySelector('.shortcut-icon')?.innerHTML
        }}));
    }})()""")


def bookmark(a, name):
    matches = matching_bookmarks(a, name)
    return matches[0] if matches else None


def wait_bookmark(a, name):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        item = bookmark(a, name)
        if item:
            return item
        time.sleep(0.3)
    raise Unavailable(f"В нативном списке главной страницы не появился «{name}».")


def native_add(a, title, url=None):
    if not present(a, "#edit-done"):
        a.web_click("#edit-bookmarks")
    grid = "#browser-folder-grid" if present(a, "#browser-folder-grid") else "#shortcut-grid"
    a.web_click(grid + " [data-native-add]")
    if url is None:
        a.web_value("#native-kind", "folder")
    a.web_value("#native-title", title)
    if url:
        a.web_value("#native-url", url)
    a.submit("#native-bookmark-form")
    a.wait_web("!document.querySelector('#native-bookmark-form')")
    return wait_bookmark(a, title)


def bookmark_action(a, name, selector):
    item = wait_bookmark(a, name)
    if not present(a, "#edit-done"):
        a.web_click("#edit-bookmarks")
    a.web_click("[data-browser-bookmark=" + json.dumps(item["id"]) + "]")
    a.web_click(selector)


def open_native_bookmarks(a):
    a.web_click("#browser-bookmarks-manager")
    a.tap(r"Mobile bookmarks.*|Мобильные закладки.*", scroll=True)


def bookmark_menu(a, title):
    label = re.escape(title)
    a.find(label, scroll=True)
    tree = a.tree()
    parents = {child: parent for parent in tree.iter() for child in parent}
    item = row = a.matches(tree, label)[-1]
    _, top, _, bottom = bounds(item)
    while row in parents:
        row = parents[row]
        if row.get("scrollable") == "true" or row.get("resource-id", "").endswith(":id/recycler_view"):
            break
        for button in a.matches(row, r"More options.*|Ещё.*|Другие действия.*"):
            _, y1, _, y2 = bounds(button)
            if y1 < bottom and y2 > top:
                a.tap_node(button)
                return
    a.long_press(item)
    a.find(r"Cancel selection|Отменить выбор|Снять выделение")
    a.tap(r"More options|Ещё|Другие действия")


def bookmarks_native(a):
    a.step(1)
    url = "https://example.org/"
    a.open(url)
    a.wait_web(f"location.href === {json.dumps(url)} && document.title")
    title = a.evaluate("document.title")
    a.tap(resource="menu_button")
    if not a.tap(resource="bookmark_this_page_id", required=False):
        a.tap(r"Bookmark|Bookmark this page|Add bookmark|Добавить закладку", resource="button_three")
    if not a.find(resource="menu_button", required=False):
        a.key("KEYCODE_BACK")
    a.home()
    original = wait_bookmark(a, title)
    expect(original["url"] == url and len(matching_bookmarks(a, title)) == 1,
           "Штатное сохранение не создало одну закладку с исходным URL.")
    first = a.tabs()[0]["id"]
    a.step(2)
    second = native_new_tab(a)
    a.home()
    if first == second:
        raise Unavailable("Не подтверждена независимая вторая домашняя вкладка.")
    expect(wait_bookmark(a, title)["id"] == original["id"],
           "Вторая вкладка показывает другую закладку вместо записи BookmarkModel.")
    open_native_bookmarks(a)
    bookmark_menu(a, title)
    a.tap(r"Edit|Edit bookmark|Изменить|Изменить закладку")
    a.find(kind="EditText")
    inputs = a.matches(a.tree(), kind="EditText")
    if len(inputs) != 2:
        raise Unavailable("Штатный редактор не показал отдельно название и URL.")
    new_title, new_url = "Argon adapter renamed", "https://example.org/renamed?q=1#test"
    for node, value in zip(inputs, (new_title, new_url), strict=True):
        a.replace_text(node, value)
    a.hide_keyboard()
    if not a.tap(r"Save|Done|Сохранить|Готово", required=False):
        a.tap(r"Navigate up|Перейти вверх|Назад")
    a.capture("native-bookmarks-manager")
    a.launch()
    for target in (first, second):
        a.use_tab(target)
        item = wait_bookmark(a, new_title)
        expect(item["url"] == new_url and item["id"] == original["id"] and not bookmark(a, title)
               and len(matching_bookmarks(a, new_title)) == 1,
               "Домашняя вкладка не получила изменение исходной закладки или показывает дубликат.")
    a.step(3)
    open_native_bookmarks(a)
    bookmark_menu(a, new_title)
    delete = r"Delete(?: bookmarks?)?|Remove(?: bookmarks?)?|Удалить(?: закладки| закладку)?"
    a.tap(delete)
    a.tap(delete, kind="Button", required=False)
    a.launch()
    selector = json.dumps("[data-browser-bookmark=" + json.dumps(item["id"]) + "]")
    for target in (first, second):
        a.use_tab(target)
        a.wait_web(f"!document.querySelector({selector})")
        expect(not bookmark(a, new_title) and not bookmark(a, title),
               "Удаление оставило одноимённую запись в домашней вкладке.")
    return "Штатное сохранение, правка имени и URL и удаление отразились в обеих домашних вкладках без дубликата."


def bookmarks_move(a):
    a.step(1)
    a.home()
    native_add(a, "Adapter source folder")
    destination = native_add(a, "Adapter destination folder")
    bookmark_action(a, "Adapter destination folder", "#native-open-folder")
    nested_id = native_add(a, "Nested adapter folder")["id"]
    a.web_click("#browser-folder-back")
    bookmark_action(a, "Adapter source folder", "#native-open-folder")
    url = "https://example.org/kept?a=1#b"
    native_add(a, "Adapter moved site", url)
    icon = fixture_file(a, "move-icon.png", custom_background(a, "image/png", "#583827"))
    bookmark_action(a, "Adapter moved site", "#native-icon")
    a.web_click("#custom-choice")
    a.file_input("#icon-file", icon)
    a.wait_web("document.querySelector('#icon-preview img')?.src.startsWith('data:image/')")
    a.submit("#shortcut-form")
    a.wait_web("!document.querySelector('#shortcut-form') && !!document.querySelector('#browser-folder-grid')")
    original = wait_bookmark(a, "Adapter moved site")
    expect("data:image/" in (original.get("icon") or ""), "Не подтверждена контрольная иконка закладки.")
    a.step(2)
    bookmark_action(a, "Adapter moved site", "#native-move")
    a.web_click("#move-destination, #native-move-target")
    a.web_value("#native-parent", destination["id"])
    a.web_value("#native-position", nested_id)
    a.submit("#native-bookmark-form")
    a.wait_web("!document.querySelector('#native-bookmark-form')")
    a.wait_web("document.querySelector('#dialog-title')?.textContent === 'Adapter destination folder'")
    a.web_click("#browser-folder-back")
    bookmark_action(a, "Adapter source folder", "#native-open-folder")
    expect(not bookmark(a, "Adapter moved site"), "Перенесённая закладка осталась в исходной папке.")
    a.web_click("#browser-folder-back")
    a.step(3)
    bookmark_action(a, "Adapter destination folder", "#native-open-folder")
    moved = wait_bookmark(a, "Adapter moved site")
    expect(moved["id"] == original["id"] and moved["icon"] == original["icon"],
           "Перенос изменил идентичность или иконку закладки.")
    order = a.evaluate("[...document.querySelectorAll('#browser-folder-grid [data-browser-bookmark]')]"
                       ".map(item => item.dataset.browserBookmark)")
    expect(order == [moved["id"], nested_id], "Перенос не сохранил выбранную позицию перед вложенной папкой.")
    a.web_click("[data-browser-bookmark=" + json.dumps(moved["id"]) + "]")
    a.web_click("#native-edit")
    expect(a.evaluate("document.querySelector('#native-url')?.value") == url,
           "Перенос изменил полный URL.")
    a.web_click(".dialog-header [data-close]")
    a.wait_web("!document.querySelector('#native-bookmark-form') && !!document.querySelector('#browser-folder-grid')")
    bookmark_action(a, "Nested adapter folder", "#native-open-folder")
    expect(text(a, "#dialog-title") == "Nested adapter folder", "Вложенная папка не открылась.")
    a.web_click("#browser-folder-back")
    expect(text(a, "#dialog-title") == "Adapter destination folder", "Возврат из вложенной папки изменил путь.")
    bookmark_action(a, "Adapter moved site", "#native-move")
    a.web_click("#native-move-target")
    a.web_value("#native-parent", "")
    a.web_click("#native-bookmark-form button[data-close]")
    expect((wait_bookmark(a, "Adapter moved site"))["id"] == moved["id"],
           "Отмена переноса изменила расположение закладки.")
    a.web_click("#browser-folder-back")
    expect(not bookmark(a, "Adapter moved site"), "Отменённый перенос создал закладку на верхнем уровне.")
    return "Перенос сохранил название, полный URL и иконку. Вложенная папка открывается, возврат и отмена переноса сохраняют расположение."


def bookmarks_drop_folder(a):
    a.step(1)
    a.home()
    native_add(a, "Adapter parent folder")
    bookmark_action(a, "Adapter parent folder", "#native-open-folder")
    native_add(a, "Adapter folder")
    bookmark_action(a, "Adapter folder", "#native-open-folder")
    original = {}
    for n in (1, 2):
        name = f"Adapter kept site {n}"
        original[name] = native_add(a, name, f"https://example.org/folder{n}")["id"]
    a.web_click("#browser-folder-back")
    bookmark_action(a, "Adapter folder", "#native-delete")
    a.web_click(".dialog-actions [data-close]")
    bookmark_action(a, "Adapter folder", "#native-open-folder")
    for name, saved_id in original.items():
        expect(wait_bookmark(a, name)["id"] == saved_id, "Отмена изменила исходную закладку.")
    a.web_click("#browser-folder-back")
    a.step(2)
    bookmark_action(a, "Adapter folder", "#native-delete")
    a.web_click("#native-confirm-delete")
    a.wait_web("!document.querySelector('#native-confirm-delete')")
    expect(not bookmark(a, "Adapter folder"), "Подтверждённое удаление не убрало папку.")
    expect(text(a, "#dialog-title") == "Adapter parent folder", "Удаление открыло другой уровень дерева.")
    for name, saved_id in original.items():
        expect(wait_bookmark(a, name)["id"] == saved_id and len(matching_bookmarks(a, name)) == 1,
               "Удаление папки потеряло исходную закладку или продублировало её.")
    a.web_click("#browser-folder-back")
    expect(all(not bookmark(a, name) for name in original), "Ссылки попали на верхний уровень вместо родительской папки.")
    return "Отмена сохранила папку с двумя ссылками. Подтверждение удалило папку и переместило обе ссылки на уровень выше."


def downloaded(a, action, suffix):
    before = set(a.shell("ls", "-1", "/sdcard/Download").splitlines())
    action()
    confirmed = 0
    until = time.monotonic() + 28
    while time.monotonic() < until:
        now = set(a.shell("ls", "-1", "/sdcard/Download").splitlines())
        files = [filename for filename in now - before if filename.endswith(suffix) and "/" not in filename]
        if len(files) == 1:
            path = "/sdcard/Download/" + files[0]
            size = a.shell("stat", "-c", "%s", path).strip()
            if size.isdigit() and int(size) > 0:
                return path
        if confirmed < 2:
            buttons = a.matches(a.tree(), r"Download|Скачать", resource="positive_button")
            if buttons:
                a.tap_node(buttons[-1])
                confirmed += 1
        time.sleep(0.5)
    raise Unavailable("Android не подтвердил сохранение скачанного файла.")


def bookmarks_backup(a):
    a.step(1)
    a.home()
    url = "https://example.org/backup?q=1#two"
    icon = fixture_file(a, "backup-icon.png", custom_background(a, "image/png", "#583827"))
    for folder in ("Backup A", "Backup B"):
        native_add(a, folder)
        bookmark_action(a, folder, "#native-open-folder")
        native_add(a, "Saved " + folder, url)
        if folder == "Backup A":
            bookmark_action(a, "Saved " + folder, "#native-icon")
            a.web_click("#custom-choice")
            a.file_input("#icon-file", icon)
            a.wait_web("document.querySelector('#icon-preview img')?.src.startsWith('data:image/')")
            a.submit("#shortcut-form")
            a.wait_web("!document.querySelector('#shortcut-form')")
        a.web_click("#browser-folder-back")
    if present(a, "#edit-done"):
        a.web_click("#edit-done")
    theme(a, "amoled")
    open_panel(a, "#data-settings")
    backup = downloaded(a, lambda: a.web_click("#backup-export"), ".json")
    body = json.loads(a.adb("exec-out", "cat", backup))
    records = body.get("state", {}).get("browserBookmarks", [])
    original_paths = [["Backup A"], ["Backup B"]]
    expect(sorted(record.get("path", []) for record in records if record.get("url") == url) == original_paths,
           "Копия потеряла одинаковый URL или его точные папки.")
    saved = next((record for record in records if record.get("name") == "Saved Backup A"), {})
    expect(bool(saved.get("customIcon")), "Пользовательская иконка отсутствует в резервной копии.")
    a.step(2)
    a.prepare()
    a.home()
    native_add(a, "Control retained bookmark", "https://example.org/retained")
    a.web_click("#edit-done")
    open_panel(a, "#data-settings")
    a.file_input("#backup-file", backup)
    a.web_click("#confirm-restore")
    a.wait_web("!document.querySelector('#confirm-restore')")
    a.home()
    wait_bookmark(a, "Control retained bookmark")
    wait_bookmark(a, "Backup A")
    wait_bookmark(a, "Backup B")
    expect(a.evaluate("document.documentElement.dataset.theme") == "amoled", "Копия не восстановила оформление.")
    a.step(3)
    open_panel(a, "#data-settings")
    a.file_input("#backup-file", backup)
    a.web_click("#confirm-restore")
    a.wait_web("!document.querySelector('#confirm-restore')")
    open_panel(a, "#data-settings")
    second = downloaded(a, lambda: a.web_click("#backup-export"), ".json")
    restored_state = json.loads(a.adb("exec-out", "cat", second))["state"]
    restored = restored_state["browserBookmarks"]
    expect(sorted(entry.get("path", []) for entry in restored if entry.get("url") == url) == original_paths,
           "Повторное восстановление изменило количество или пути ссылок.")
    expect(any(entry.get("name") == "Saved Backup A" and entry.get("customIcon") == saved["customIcon"]
               for entry in restored), "После восстановления изменилась пользовательская иконка.")
    expect(restored_state.get("theme") == "amoled" and sum(
        entry.get("name") == "Control retained bookmark" and entry.get("url") == "https://example.org/retained"
        for entry in restored) == 1, "Повторное восстановление потеряло тему или контрольную закладку.")
    return "Восстановлены тема, пользовательская иконка и одинаковый URL в двух папках. Контрольная запись осталась, повторный импорт не создал дубликаты."


def bookmarks_import(a):
    a.step(1)
    a.home()
    existing_name = "Control existing site"
    existing_url = "https://example.org/shared?q=original#item"
    control = native_add(a, existing_name, existing_url)["id"]
    a.web_click("#edit-done")
    html_name, html_url = "From HTML", "https://example.org/shared?q=html#item"
    json_name, json_url = "From JSON", "https://example.org/shared?q=html#other"
    html = ('<!DOCTYPE NETSCAPE-Bookmark-file-1><TITLE>Bookmarks</TITLE><H1>Bookmarks</H1><DL><p>'
            f'<DT><A HREF="{existing_url}">Existing copy</A><DT><A HREF="{html_url}">{html_name}</A></DL>')
    records = [{"name": "Existing copy", "url": existing_url}, {"name": json_name, "url": json_url}]
    inputs = [
        ("HTML", fixture_file(a, "bookmarks.html", html.encode()), html_name, html_url),
        ("JSON", fixture_file(a, "bookmarks.json", json.dumps(records).encode()), json_name, json_url),
    ]

    def preview(path, kind, expected, enabled):
        open_panel(a, "#data-settings")
        a.file_input("#bookmarks-file", path)
        a.wait_web("!!document.querySelector('#confirm-bookmarks')?.getClientRects().length")
        data = a.evaluate("[...document.querySelectorAll('.backup-summary strong')].map(node => node.textContent)")
        expect(data[1] == kind and data[2:] == expected
               and a.evaluate("!document.querySelector('#confirm-bookmarks').disabled") == enabled,
               f"Предпросмотр {kind} показывает неверные новые, повторные или пропущенные записи.")

    a.step(2)
    for kind, path, title, url in inputs:
        preview(path, kind, ["1", "0", "1", "0"], True)
        a.capture(f"import-{kind.lower()}-preview")
        a.web_click("#confirm-bookmarks")
        a.wait_web("!document.querySelector('#confirm-bookmarks')")
        expect(wait_bookmark(a, title)["url"] == url and wait_bookmark(a, existing_name)["id"] == control,
               f"Импорт {kind} изменил исходную запись или новый полный URL.")
    a.step(3)
    for kind, path, _, _ in inputs:
        preview(path, kind, ["0", "0", "2", "0"], False)
        a.capture(f"import-{kind.lower()}-repeat")
        a.web_click("#cancel-bookmarks")
    backup = downloaded(a, lambda: a.web_click("#backup-export"), ".json")
    records = json.loads(a.adb("exec-out", "cat", backup))["state"]["browserBookmarks"]
    for url in (existing_url, html_url, json_url):
        expect(sum(record.get("url") == url for record in records) == 1, f"Импорт создал повтор для {url}.")
    return ("Предпросмотр HTML и JSON различает новые записи и точные повторы. "
            "Разные параметры и фрагменты сохранены, контрольная запись осталась, повторный импорт отключён.")


def extensions(a):
    name = "Argon local adapter fixture"
    popup_text = "Argon adapter popup"
    manager_url = "chrome://extensions/"
    manager = "document.querySelector('extensions-manager')?.shadowRoot"
    card = (f"Array.from({manager}?.querySelector('extensions-item-list')?.shadowRoot"
            "?.querySelectorAll('extensions-item') ?? [])"
            f".find(item => item.data?.name === {json.dumps(name)})")
    toggle = f"({card})?.shadowRoot?.querySelector('#enableToggle')"

    def open_manager():
        a.navigate(manager_url)
        a.wait_web(f"location.href === {json.dumps(manager_url)} && !!{manager}")

    def open_extensions_menu():
        a.open_menu()
        a.tap(r"Extensions|Расширения|Extensions menu|Меню расширений", scroll=True)
        a.tap(r"Open extensions menu|Открыть меню расширений|Extensions menu|Меню расширений",
              required=False)

    def open_popup():
        open_extensions_menu()
        expect(a.tap(re.escape(name), required=False), "Установленное расширение отсутствует в меню.")
        if a.find(popup_text, required=False) is None:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                tabs = a.tabs()
                page = next((tab for tab in tabs if tab["url"] == f"chrome-extension://{item['id']}/popup.html"), None)
                if page:
                    a.use_tab(page["id"])
                    try:
                        if a.evaluate("document.body?.textContent.trim()") == popup_text:
                            break
                    finally:
                        a.use_tab(None)
                time.sleep(0.25)
            else:
                expect(False, "Меню не открыло popup установленного расширения.")
        a.capture("extension-popup")
        a.key("KEYCODE_BACK")

    a.step(1)
    open_manager()
    test_dir = f"/sdcard/Download/argon-{a.case}"
    fixture_file(a, "manifest.json", json.dumps({"manifest_version": 3, "name": name, "version": "1.0",
                                                "action": {"default_popup": "popup.html"}}).encode())
    fixture_file(a, "popup.html", f"<!doctype html><title>Argon fixture</title><p>{popup_text}</p>".encode())
    a.capture("extensions-manager")
    shadow = f"{manager}.querySelector('extensions-toolbar').shadowRoot"
    toggled = a.evaluate(f"""(() => {{
        const button = {shadow}.querySelector('#devMode');
        if (!button) return false;
        if (!button.checked) button.click();
        return true;
    }})()""")
    if not toggled:
        raise Unavailable("В менеджере расширений недоступен режим разработчика.")
    a.wait_web(f"!!{shadow}.querySelector('#loadUnpacked:not([hidden])')?.getClientRects().length")
    a.evaluate(f"{shadow}.querySelector('#loadUnpacked').click()")
    a.tap(r"Download|Downloads|Загрузки", required=False)
    if not a.tap(f"argon-{a.case}", scroll=True, required=False):
        raise Unavailable(f"Файловый выборщик Android не открыл тестовую папку {test_dir}.")
    a.tap(r"Use this folder|Использовать эту папку")
    a.tap(r"Allow|Разрешить", required=False)
    item = a.wait_web(f"({card})?.data && ({{id:({card}).data.id, state:({card}).data.state}})")
    expect(item["state"] == "ENABLED" and a.evaluate(f"{toggle}?.checked === true"),
           "Карточка установленного расширения не показывает активное состояние.")
    a.observe("extension-installed", item)
    a.capture("extension-installed")
    with Fixture(a.folder / "extension-traffic.jsonl") as port, a.reverse(port):
        page = f"http://127.0.0.1:{port}/"

        def open_page():
            a.navigate(page)
            a.wait_web(f"location.href === {json.dumps(page)} && document.readyState === 'complete'")

        a.step(2)
        open_page()
        open_popup()

        a.step(3)
        open_manager()
        a.evaluate(f"{toggle}.click()")
        a.wait_web(f"({card})?.data?.state === 'DISABLED' && {toggle}?.checked === false")
        a.capture("extension-disabled")
        open_page()
        open_extensions_menu()
        expect(a.find(re.escape(name), required=False) is None,
               "Выключенное расширение осталось доступно в меню.")
        a.key("KEYCODE_BACK")

        open_manager()
        a.evaluate(f"{toggle}.click()")
        a.wait_web(f"({card})?.data?.state === 'ENABLED' && {toggle}?.checked === true")
        a.capture("extension-reenabled")
        open_page()
        open_popup()

    open_manager()
    a.evaluate(f"({card}).shadowRoot.querySelector('#removeButton').click()")
    a.tap(r"Remove|Удалить", required=False)
    a.wait_web(f"!({card})")
    a.capture("extension-removed")
    return "Локальная фикстура появилась в карточке и открыла свой popup. Выключение убрало её из меню, включение восстановило состояние, удаление убрало карточку."


CASES = {
    "HOME-001": home_settings, "HOME-002": home_theme, "HOME-003": home_scale, "HOME-004": home_custom_image,
    "HOME-005": home_bing, "HOME-006": home_search_provider, "HOME-007": home_narrow,
    "HOME-008": home_cold, "HOME-009": home_navigation,
    "BM-001": bookmarks_native, "BM-002": bookmarks_move, "BM-003": bookmarks_drop_folder,
    "BM-004": bookmarks_backup, "BM-005": bookmarks_import, "EXT-001": extensions,
}
