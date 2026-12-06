"""Cases that use the production Argon home page inside the APK."""

import base64
import json
import re
import time

from android_adapter import APP, Unavailable, bounds, expect
from android_settings import switch
from ua_fixture import Fixture


SHORTCUT_SCALE_MIN = 50
SHORTCUT_SCALE_MAX = 200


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
    a.wait_web("location.href === 'about:blank' && document.readyState === 'complete'")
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
                initialColor,
                body: getComputedStyle(body).backgroundColor,
                root: getComputedStyle(document.documentElement).backgroundColor
            };
        })()""")
    a.observe("home-themes", colors)
    expect(colors["light"]["theme"] == "light" and colors["dark"]["theme"] == "dark"
           and colors["amoled"]["theme"] == "amoled", "Фактические темы WebUI не соответствуют выбору.")
    expect("rgb(0, 0, 0)" in (colors["amoled"]["body"], colors["amoled"]["root"]),
           "У AMOLED нет чёрного фона.")
    a.step(2)
    theme(a, "dark")
    restart_for_saved_home_settings(a)
    expect(a.evaluate("document.documentElement.dataset.theme") == "dark", "Тема потерялась после перезапуска.")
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
    a.web_click('[data-item], [data-browser-bookmark]')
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
    limits = a.evaluate("""(() => {
        const scale = document.querySelector('#shortcut-scale');
        return {min:Number(scale.min), max:Number(scale.max), step:Number(scale.step)};
    })()""")
    expect(limits == {"min": SHORTCUT_SCALE_MIN, "max": SHORTCUT_SCALE_MAX, "step": 1},
           "Поле ручного масштаба объявляет неверный диапазон или шаг.")
    sizes = {}
    for value in (SHORTCUT_SCALE_MIN, SHORTCUT_SCALE_MAX):
        set_scale(a, value)
        expect(scale_value(a) == str(value) and not present(a, "#shortcut-scale-error"),
               f"Валидный масштаб {value}% отклонён.")
        sizes[value] = a.evaluate("document.querySelector('.shortcut-icon')?.getBoundingClientRect().width")
    for value in (SHORTCUT_SCALE_MIN - 1, SHORTCUT_SCALE_MAX + 1, SHORTCUT_SCALE_MIN + 0.5):
        set_scale(a, value)
        expect(present(a, "#shortcut-scale-error"), f"Масштаб {value}% принят без сообщения.")
        rendered = a.evaluate("document.querySelector('.shortcut-icon')?.getBoundingClientRect().width")
        expect(rendered == sizes[SHORTCUT_SCALE_MAX], f"Недопустимый масштаб {value}% изменил размер ярлыков.")
    smallest, largest = sizes[SHORTCUT_SCALE_MIN], sizes[SHORTCUT_SCALE_MAX]
    expect(smallest and largest and smallest < largest, "Диапазон масштаба не меняет размеры ярлыков.")
    a.observe("shortcut-scale-boundaries", limits)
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
    return "Границы 50% и 200% меняют ярлыки. 49%, 201% и 50,5% отклонены. 125% сохранён после смены пресета и перезапуска."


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
    saved = downloaded(a, lambda: a.web_click("[data-bing-download]:not([disabled])"), ".jpg")
    a.cdp("Page.reload")
    expect(a.wait_web("document.querySelector('#background-credit')?.textContent.trim()") == credit,
           "После скачивания и повторного открытия изменилось авторство выбранного фона.")
    a.observe("bing-credit", {"credit": credit, "download": saved.rsplit("/", 1)[-1]})
    return "Фото Bing применено, файл сохранён, авторство осталось после загрузки страницы. Ветка управляемой ошибки сети недоступна."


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
    a.step(3)
    a.web_click("#engine-trigger")
    a.web_click("#manage-engines")
    a.web_click("[data-edit-engine]")
    a.web_value("#engine-title", "Renamed adapter search")
    a.submit("#engine-form")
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
    name = ("Long folder name " * 4).strip()
    add_shortcut(a, name)
    a.web_click("#edit-done")
    a.web_click("[data-item], [data-browser-bookmark=" + json.dumps(wait_bookmark(a, name)["id"]) + "]")
    expect(fit(a), "Папка с длинным названием выходит за пределы экрана.")
    close_dialog(a)
    open_panel(a, "#data-settings")
    expect(fit(a), "Раздел переноса выходит за пределы экрана.")
    close_dialog(a)
    new_engine(a, "LongSearchEngineNameForNarrowScreen", "https://example.org/?q={query}")
    a.step(2)
    open_panel(a, "#search-settings")
    expect(fit(a), "Список поисковиков выходит за пределы экрана.")
    a.capture("narrow-search-settings")
    a.observe("viewport", {"width": width, "tablet": "unavailable on this device"})
    return "На узком экране папка и оба раздела доступны, горизонтального выхода нет. Планшетный размер на этом устройстве не проверен."


def home_cold(a):
    ready = ("location.href === 'chrome://argon/' && document.visibilityState === 'visible' && "
             "!document.documentElement.classList.contains('argon-home-starting') && "
             "!!document.querySelector('#search-input:not(:disabled)')?.getClientRects().length")

    def capture_home(label, effective, requested_at):
        a.wait_web(ready)
        palette = a.evaluate("""({theme: document.documentElement.dataset.theme,
                                  background: getComputedStyle(document.body).backgroundColor})""")
        a.observe(label, {**palette, "requested_at_ns": requested_at, "ready_at_ns": time.time_ns()})
        expect(palette["theme"] == effective, "Главная после запуска применила другую тему.")
        a.capture(label)

    def exit_and_launch(label, effective):
        a.exit_app()
        requested = time.time_ns()
        a.launch()
        capture_home(label, effective, requested)

    with Fixture(a.folder / "cold-home-http.jsonl") as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/"

        def ordinary_page():
            if a.navigate(url):
                raise Unavailable("Android не открыл контрольную обычную страницу перед выходом.")
            a.wait_web("document.title === 'Argon UA fixture' && document.visibilityState === 'visible'")

        def close_tabs(value):
            a.settings(r"Privacy and security|Конфиденциальность и безопасность")
            switch(a, r"Close tabs on exit|Закрывать вкладки при выходе", value)
            a.launch()

        a.step(1)
        ordinary_page()
        close_tabs(True)
        night = re.search(r"Night mode: (yes|no|auto|custom)\b", a.shell("cmd", "uimode", "night"))
        for choice in ("light", "dark", "amoled"):
            a.home()
            theme(a, choice)
            ordinary_page()
            exit_and_launch("cold-" + choice, choice)
        if night:
            try:
                for mode, effective in (("no", "light"), ("yes", "dark")):
                    a.shell("cmd", "uimode", "night", mode)
                    a.home()
                    theme(a, "system")
                    ordinary_page()
                    exit_and_launch("cold-system-" + effective, effective)
            finally:
                a.shell("cmd", "uimode", "night", night[1])

        a.step(2)
        ordinary_page()
        close_tabs(False)
        before = {tab["id"] for tab in a.tabs()}
        a.open(url + "?active-home")
        wait_new_tab(a, before)
        a.home()
        theme(a, "dark")
        background_panel(a)
        name = fixture_file(a, "cold-home.png", custom_background(a, "image/png", "#583827"))
        a.file_input("#background-file", name)
        a.wait_web("document.body.classList.contains('has-background')")
        close_dialog(a)
        exit_and_launch("cold-restored-background", "dark")
        a.wait_web("document.body.classList.contains('has-background')")

        a.step(3)
        ordinary_page()
        before = {tab["id"] for tab in a.tabs()}
        a.open_menu()
        requested = time.time_ns()
        a.tap(r"New tab|Новая вкладка", scroll=True)
        wait_new_tab(a, before)
        capture_home("cold-new-tab-menu", "dark", requested)

        ordinary_page()
        before = {tab["id"] for tab in a.tabs()}
        plus = a.find(r"New tab|Новая вкладка", resource="optional_toolbar_button")
        requested = time.time_ns()
        a.tap_node(plus)
        wait_new_tab(a, before)
        capture_home("cold-new-tab-plus", "dark", requested)
    system = "" if night else " Режимы ОС недоступны на устройстве."
    raise Unavailable("Холодные запуски и новые вкладки через меню и + записаны. "
                      "Требуется проверка первых кадров на видео и отдельный запуск без сети." + system)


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


def bookmark(a, name):
    return a.evaluate(f"""(() => {{
        const name = {json.dumps(name)};
        const item = [...document.querySelectorAll('[data-browser-bookmark]')].find(
            item => item.textContent.trim() === name || item.getAttribute('aria-label') === name ||
                item.getAttribute('title') === name);
        return item ? {{id: item.dataset.browserBookmark, url: item.getAttribute('href'),
                        icon: item.querySelector('.shortcut-icon')?.innerHTML}} : null;
    }})()""")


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
    a.open("https://example.org/")
    a.wait_web("location.hostname === 'example.org' && document.title")
    title = a.evaluate("document.title")
    a.tap(resource="menu_button")
    if not a.tap(resource="bookmark_this_page_id", required=False):
        a.tap(r"Bookmark|Bookmark this page|Add bookmark|Добавить закладку", resource="button_three")
    if not a.find(resource="menu_button", required=False):
        a.key("KEYCODE_BACK")
    a.home()
    wait_bookmark(a, title)
    first = a.tabs()[0]["id"]
    a.step(2)
    second = native_new_tab(a)
    a.home()
    if first == second:
        raise Unavailable("Не подтверждена независимая вторая домашняя вкладка.")
    wait_bookmark(a, title)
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
        expect(item["url"] == new_url and not bookmark(a, title), "Домашняя вкладка не получила изменения закладки.")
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
    return "Штатное сохранение, правка имени и URL и удаление отразились в обеих домашних вкладках без дубликата."


def bookmarks_move(a):
    a.step(1)
    a.home()
    native_add(a, "Adapter source folder")
    destination = native_add(a, "Adapter destination folder")
    bookmark_action(a, "Adapter destination folder", "#native-open-folder")
    native_add(a, "Nested adapter folder")
    a.web_click("#browser-folder-back")
    url = "https://example.org/kept?a=1#b"
    original = native_add(a, "Adapter moved site", url)
    a.step(2)
    bookmark_action(a, "Adapter moved site", "#native-move")
    a.web_click("#move-destination, #native-move-target")
    a.web_value("#native-parent", destination["id"])
    a.submit("#native-bookmark-form")
    a.wait_web("!document.querySelector('#native-bookmark-form')")
    a.wait_web("document.querySelector('#dialog-title')?.textContent === 'Adapter destination folder'")
    a.web_click("#browser-folder-back")
    expect(not bookmark(a, "Adapter moved site"), "Перенесённая закладка осталась на верхнем уровне.")
    a.step(3)
    bookmark_action(a, "Adapter destination folder", "#native-open-folder")
    moved = wait_bookmark(a, "Adapter moved site")
    expect(moved["id"] == original["id"] and moved["icon"] == original["icon"],
           "Перенос изменил идентичность или иконку закладки.")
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
    return "Перенос сохранил название, полный URL и иконку. Вложенная папка открывается, возврат и отмена переноса сохраняют расположение."


def bookmarks_drop_folder(a):
    a.step(1)
    a.home()
    native_add(a, "Adapter folder")
    bookmark_action(a, "Adapter folder", "#native-open-folder")
    for n in (1, 2):
        native_add(a, f"Adapter kept site {n}", f"https://example.org/folder{n}")
    a.web_click("#browser-folder-back")
    bookmark_action(a, "Adapter folder", "#native-delete")
    a.web_click(".dialog-actions [data-close]")
    bookmark_action(a, "Adapter folder", "#native-open-folder")
    for n in (1, 2):
        wait_bookmark(a, f"Adapter kept site {n}")
    a.web_click("#browser-folder-back")
    a.step(2)
    bookmark_action(a, "Adapter folder", "#native-delete")
    a.web_click("#native-confirm-delete")
    a.wait_web("!document.querySelector('#native-confirm-delete')")
    expect(not bookmark(a, "Adapter folder"), "Подтверждённое удаление не убрало папку.")
    for n in (1, 2):
        wait_bookmark(a, f"Adapter kept site {n}")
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
    expect(sum(record.get("url") == url for record in records) == 2, "Копия потеряла одинаковый URL из разных папок.")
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
    restored = json.loads(a.adb("exec-out", "cat", second))["state"]["browserBookmarks"]
    expect(sum(entry.get("url") == url for entry in restored) == 2, "Повторное восстановление изменило число ссылок.")
    expect(any(entry.get("name") == "Saved Backup A" and entry.get("customIcon") == saved["customIcon"]
               for entry in restored), "После восстановления изменилась пользовательская иконка.")
    return "Восстановлены тема, пользовательская иконка и одинаковый URL в двух папках. Контрольная запись осталась, повторный импорт не создал дубликаты."


def bookmarks_import(a):
    a.step(1)
    a.home()
    native_add(a, "Control existing site", "https://example.org/existing")
    a.web_click("#edit-done")
    content = (b'<!DOCTYPE NETSCAPE-Bookmark-file-1><TITLE>Bookmarks</TITLE><H1>Bookmarks</H1>'
               b'<DL><p><DT><A HREF="https://example.org/existing">Existing copy</A>'
               b'<DT><A HREF="https://example.org/new">Imported new site</A></DL>')
    html = fixture_file(a, "bookmarks.html", content)
    open_panel(a, "#data-settings")
    a.file_input("#bookmarks-file", html)
    a.step(2)
    a.wait_web("!!document.querySelector('#confirm-bookmarks')?.getClientRects().length")
    summary = "[...document.querySelectorAll('.backup-summary strong')].map(node => node.textContent)"
    first = a.evaluate(summary)
    expect(first[2:5] == ["1", "0", "1"], "Предпросмотр не разделил новую закладку и повтор.")
    a.capture("import-preview")
    a.web_click("#confirm-bookmarks")
    a.wait_web("!document.querySelector('#confirm-bookmarks')")
    a.home()
    wait_bookmark(a, "Control existing site")
    wait_bookmark(a, "Imported new site")
    a.step(3)
    open_panel(a, "#data-settings")
    a.file_input("#bookmarks-file", html)
    a.wait_web("!!document.querySelector('#confirm-bookmarks')?.getClientRects().length")
    second = a.evaluate(summary)
    expect(second[2:5] == ["0", "0", "2"] and a.evaluate("document.querySelector('#confirm-bookmarks').disabled"),
           "Повторный импорт незаслуженно предлагает добавить записи.")
    a.capture("import-repeat-preview")
    a.web_click("#cancel-bookmarks")
    backup = downloaded(a, lambda: a.web_click("#backup-export"), ".json")
    records = json.loads(a.adb("exec-out", "cat", backup))["state"]["browserBookmarks"]
    for url in ("https://example.org/existing", "https://example.org/new"):
        expect(sum(record.get("url") == url for record in records) == 1, f"Импорт создал повтор для {url}.")
    return "Предпросмотр показал одну новую запись и один повтор. После импорта обе записи остались в единственном экземпляре, повторное добавление недоступно."


def extensions(a):
    a.step(1)
    a.navigate("chrome://extensions/")
    a.wait_web("!!document.querySelector('extensions-manager')?.shadowRoot")
    test_dir = f"/sdcard/Download/argon-{a.case}"
    fixture_file(a, "manifest.json", b'{"manifest_version":3,"name":"Argon local adapter fixture","version":"1.0","action":{"default_popup":"popup.html"}}')
    fixture_file(a, "popup.html", b'<!doctype html><title>Argon fixture</title><p>Argon adapter popup</p>')
    a.capture("extensions-manager")
    shadow = "document.querySelector('extensions-manager').shadowRoot.querySelector('extensions-toolbar').shadowRoot"
    toggled = a.evaluate(f"""(() => {{
        const button = {shadow}.querySelector('#devMode');
        if (!button) return false;
        if (!button.checked) button.click();
        return true;
    }})()""")
    if not toggled:
        raise Unavailable("В менеджере расширений недоступен режим разработчика.")
    a.evaluate(f"{shadow}.querySelector('#loadUnpacked')?.click()")
    a.tap(r"Download|Downloads|Загрузки", required=False)
    if not a.tap(f"argon-{a.case}", scroll=True, required=False):
        raise Unavailable(f"Файловый выборщик Android не открыл тестовую папку {test_dir}.")
    a.tap(r"Use this folder|Использовать эту папку")
    a.tap(r"Allow|Разрешить", required=False)
    a.step(2)
    a.capture("extension-installed")
    raise Unavailable("Установка локальной фикстуры запрошена через менеджер APK. Popup и изменение состояния требуют отдельного наблюдения.")


CASES = {
    "HOME-001": home_settings, "HOME-002": home_theme, "HOME-003": home_scale, "HOME-004": home_custom_image,
    "HOME-005": home_bing, "HOME-006": home_search_provider, "HOME-007": home_narrow,
    "HOME-008": home_cold, "HOME-009": home_navigation,
    "BM-001": bookmarks_native, "BM-002": bookmarks_move, "BM-003": bookmarks_drop_folder,
    "BM-004": bookmarks_backup, "BM-005": bookmarks_import, "EXT-001": extensions,
}
