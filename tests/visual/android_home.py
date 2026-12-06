"""Cases that use the production Argon home page inside the APK."""

import json
import time

from android_adapter import APP, Unavailable, expect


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
    a.web_click(f'[data-theme-choice="{choice}"]')
    attribute = f'[data-theme-choice="{choice}"][aria-pressed="true"]'
    a.wait_web(f"!!document.querySelector({json.dumps(attribute)})")
    close_dialog(a)


def restart(a):
    a.shell("am", "force-stop", APP)
    if a.port:
        a.adb("forward", "--remove", f"tcp:{a.port}")
    a.port = a.target = None
    a.launch()
    a.devtools_port()


def native_new_tab(a, private=False):
    a.tap(resource="menu_button")
    a.tap(r"New incognito tab|Новая вкладка инкогнито" if private else r"New tab|Новая вкладка",
          scroll=True)
    a.use_tab(None)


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
    a.web_click("[data-add]")
    if url is None:
        a.web_click('[data-type="folder"]')
    a.web_value("#shortcut-title", name)
    if url:
        a.web_value("#shortcut-url", url)
    a.web_click("#shortcut-form button[type=submit]")
    a.wait_web("!document.querySelector('#shortcut-form')")


def home_theme(a):
    a.step(1)
    a.home()
    colors = {}
    for choice in ("light", "dark", "amoled", "system"):
        theme(a, choice)
        colors[choice] = a.evaluate("""({
            theme: document.documentElement.dataset.theme,
            body: getComputedStyle(document.body).backgroundColor,
            root: getComputedStyle(document.documentElement).backgroundColor
        })""")
    a.observe("home-themes", colors)
    expect(colors["light"]["theme"] == "light" and colors["dark"]["theme"] == "dark"
           and colors["amoled"]["theme"] == "amoled", "Фактические темы WebUI не соответствуют выбору.")
    expect("rgb(0, 0, 0)" in (colors["amoled"]["body"], colors["amoled"]["root"]),
           "У AMOLED нет чёрного фона.")
    a.step(2)
    theme(a, "dark")
    restart(a)
    a.home()
    expect(a.evaluate("document.documentElement.dataset.theme") == "dark", "Тема потерялась после перезапуска.")
    first = a.tabs()[0]["id"]
    a.use_tab(first)
    add_shortcut(a, "Theme draft", "https://example.org/theme")
    a.web_click('[data-item], [data-browser-bookmark]')
    a.web_click("#shortcut-edit, #native-edit")
    draft = "#shortcut-title" if present(a, "#shortcut-title") else "#native-title"
    a.web_value(draft, "Unsaved theme draft")
    a.step(3)
    native_new_tab(a)
    a.home()
    second = a.tabs()[0]["id"]
    if second == first:
        raise Unavailable("Не удалось подтвердить независимую вторую вкладку.")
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


def set_scale(a, value, *, submit=True):
    a.evaluate("document.querySelector('#shortcut-scale')?.focus()")
    a.web_value("#shortcut-scale", str(value))
    if submit:
        press_web(a, "Enter")


def home_scale(a):
    a.step(1)
    a.home()
    for i in range(2):
        add_shortcut(a, "Scale " + str(i), "https://example.org/scale" + str(i))
    a.web_click("#edit-done")
    open_panel(a, "#shortcut-settings")
    a.web_click('[data-shortcut-size="manual"]')
    sizes = {}
    for value in (50, 200):
        set_scale(a, value)
        expect(scale_value(a) == str(value) and not present(a, "#shortcut-scale-error"),
               f"Валидный масштаб {value}% отклонён.")
        sizes[value] = a.evaluate("document.querySelector('.shortcut-icon')?.getBoundingClientRect().width")
    for value in (49, 201):
        set_scale(a, value)
        expect(present(a, "#shortcut-scale-error"), f"Масштаб {value}% принят без сообщения.")
    expect(sizes[50] and sizes[200] and sizes[50] < sizes[200], "Диапазон масштаба не меняет размеры ярлыков.")
    a.observe("shortcut-sizes", sizes)
    a.step(2)
    set_scale(a, 125, submit=False)
    a.web_click("[data-settings-done]")
    expect(not present(a, ".dialog"), "Первое нажатие Готово не закрыло настройки.")
    a.step(3)
    open_panel(a, "#shortcut-settings")
    a.web_click('[data-shortcut-size="compact"]')
    a.web_click('[data-shortcut-size="manual"]')
    expect(scale_value(a) == "125", "Ручной масштаб потерян после смены пресета.")
    close_dialog(a)
    restart(a)
    a.home()
    open_panel(a, "#shortcut-settings")
    expect(scale_value(a) == "125", "Ручной масштаб потерян после рестарта.")
    return "Границы 50% и 200% меняют ярлыки, 49% и 201% отклоняются, 125% сохранён после смены пресета и перезапуска."


def background_panel(a):
    open_panel(a, "#appearance-settings")
    a.web_click("#background-settings")


def home_bing(a):
    a.step(1)
    a.home()
    background_panel(a)
    a.web_click("#background-bing")
    a.wait_web("!!document.querySelector('[data-bing-set]:not([disabled])')")
    a.step(2)
    a.web_click("[data-bing-set]:not([disabled])")
    a.wait_web("!!document.querySelector('#home-background')?.getClientRects().length")
    credit = text(a, "#background-credit")
    expect(bool(credit), "После применения фото отсутствует авторство.")
    a.step(3)
    download = a.evaluate("!!document.querySelector('[data-bing-download]:not([disabled])')")
    if not download:
        raise Unavailable("Для доступных фотографий Bing не подтверждено разрешение на скачивание.")
    a.web_click("[data-bing-download]:not([disabled])")
    a.cdp("Page.reload")
    expect(a.wait_web("document.querySelector('#background-credit')?.textContent.trim()") == credit,
           "После скачивания и повторного открытия изменилось авторство выбранного фона.")
    a.observe("bing-credit", {"credit": credit})
    raise Unavailable("Применение и авторство проверены. Для проверки файла и сценария повторного запроса нужна контролируемая фикстура Bing.")


def new_engine(a, name, address):
    a.web_click("#engine-trigger")
    a.web_click("#add-engine")
    a.web_value("#engine-title", name)
    a.web_value("#engine-url", address)
    a.web_click("#engine-form button[type=submit]")


def home_search_provider(a):
    a.step(1)
    a.home()
    url = "https://example.org/?q={query}"
    new_engine(a, "Argon adapter search", url)
    expect(a.wait_web("document.querySelector('#selected-engine-name')?.textContent.trim()") == "Argon adapter search",
           "Добавленный поисковик не выбран.")
    a.web_click("#search-input")
    bar = a.find(resource="url_bar", required=False)
    if bar:
        a.replace_text(bar, "argonadapter")
        a.key("KEYCODE_ENTER")
    else:
        a.web_value("#search-input", "argonadapter")
        a.web_click("#search-form button[type=submit]")
    a.wait_web("location.href === 'https://example.org/?q=argonadapter'")
    a.step(2)
    a.home()
    new_engine(a, "Duplicate adapter search", url)
    a.wait_web("!!document.querySelector('#form-error')?.getClientRects().length")
    close_dialog(a)
    a.step(3)
    a.web_click("#engine-trigger")
    a.web_click("#manage-engines")
    a.web_click("[data-edit-engine]")
    a.web_value("#engine-title", "Renamed adapter search")
    a.web_click("#engine-form button[type=submit]")
    a.wait_web("document.querySelector('#selected-engine-name')?.textContent.trim() === 'Renamed adapter search'")
    if not present(a, "[data-delete-engine]"):
        a.web_click("#engine-trigger")
        a.web_click("#manage-engines")
    a.web_click("[data-delete-engine]")
    a.wait_web("document.querySelector('#selected-engine-name')?.textContent.trim() === 'Google'")
    return "Поиск использовал добавленный URL, дубликат отклонён, переименование сохранено, удаление вернуло Google."


def home_narrow(a):
    a.step(1)
    a.home()
    width = a.evaluate("innerWidth")
    if not isinstance(width, int) or not 320 <= width <= 360:
        raise Unavailable(f"Фактическая ширина WebUI {width} CSS px вместо 320–360.")
    add_shortcut(a, "Long folder name " * 4)
    a.web_click("#edit-done")
    a.web_click("[data-item], [data-browser-bookmark]")
    expect(fit(a), "Папка с длинным названием выходит за пределы экрана.")
    close_dialog(a)
    open_panel(a, "#data-settings")
    expect(fit(a), "Раздел переноса выходит за пределы экрана.")
    close_dialog(a)
    new_engine(a, "Long search engine name " * 3, "https://example.org/?q={query}")
    a.step(2)
    open_panel(a, "#search-settings")
    expect(fit(a), "Список поисковиков выходит за пределы экрана.")
    a.capture("narrow-search-settings")
    a.observe("viewport", {"width": width, "tablet": "unavailable on this device"})
    return "На узком экране папка и оба раздела доступны, горизонтального выхода нет. Планшетный размер на этом устройстве не проверен."


def home_cold(a):
    a.step(1)
    a.home()
    theme(a, "dark")
    restart(a)
    a.wait_web("location.href === 'chrome://argon/' && document.documentElement.dataset.theme === 'dark'")
    a.capture("cold-home")
    a.step(2)
    native_new_tab(a)
    a.wait_web("location.href === 'chrome://argon/' && document.documentElement.dataset.theme === 'dark'")
    a.capture("new-tab-home")
    a.step(3)
    a.navigate("https://example.org/")
    a.wait_web("location.hostname === 'example.org'")
    a.cdp("Page.getNavigationHistory")
    a.key("KEYCODE_BACK")
    a.wait_web("location.href === 'chrome://argon/'")
    a.capture("back-home")
    raise Unavailable("Холодный запуск, новая вкладка и возврат зафиксированы. Требуется сверить первые кадры видео между заставкой и готовым WebUI.")


def home_navigation(a):
    a.step(1)
    native_new_tab(a)
    a.wait_web("location.href === 'chrome://argon/'")
    a.step(2)
    a.web_click("#search-input")
    a.find(resource="url_bar")
    a.key("KEYCODE_BACK")
    a.wait_web("location.href === 'chrome://argon/'")
    a.open("https://example.org/")
    a.use_tab(None)
    a.wait_web("location.hostname === 'example.org'")
    a.find(resource="url_bar")
    a.step(3)
    a.tap(resource="home_button")
    a.wait_web("location.href === 'chrome://argon/'")
    a.step(4)
    native_new_tab(a, private=True)
    a.find(r"(?s).*incognito.*|(?s:.*инкогнито.*)")
    a.capture("incognito-new-tab")
    raise Unavailable("Штатная и приватная новые вкладки, поиск и Домой проверены. Требуется отдельная сверка собственного домашнего URL и скрытия omnibox.")


CASES = {
    "HOME-001": home_settings, "HOME-002": home_theme, "HOME-003": home_scale,
    "HOME-005": home_bing, "HOME-006": home_search_provider, "HOME-007": home_narrow,
    "HOME-008": home_cold, "HOME-009": home_navigation,
}
