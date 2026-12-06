"""Exit and cleanup scenarios using disposable Android browser data."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
from threading import Thread
import time

from android_adapter import APP, Unavailable, expect
from android_home import (background_panel, close_dialog, custom_background, fixture_file, native_add,
                          native_new_tab, open_panel, set_scale, theme, wait_bookmark, wait_new_tab)
from android_settings import clear_period, settings_page, switch


DATA = (
    r"Browsing history|История браузера|История просмотров",
    r"Cookies and site data|Cookies and other site data|Файлы cookie и данные сайтов",
    r"Cached images and files|Изображения и другие файлы, сохранённые в кеше",
    r"Site settings|Настройки сайтов",
    r"Autofill form data|Данные для автозаполнения",
    r"Saved passwords|Passwords|Сохранённые пароли",
)

BACKGROUND_SIGNATURE = r"""(async () => {
    const layer = document.querySelector('#home-background');
    if (!layer || layer.hidden || !document.body.classList.contains('has-background')) return false;
    const url = /^url\((["']?)(data:image\/[^"')]+)\1\)$/.exec(layer.style.backgroundImage)?.[2];
    if (!url) return false;
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement('canvas');
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    const context = canvas.getContext('2d');
    context.drawImage(image, 0, 0);
    // The test uses a solid-color image. Compare the decoded pixels and dimensions.
    const sample = (x, y) => Array.from(context.getImageData(x, y, 1, 1).data);
    return {width: canvas.width, height: canvas.height, center: sample(canvas.width >> 1, canvas.height >> 1),
        corners: [sample(0, 0), sample(canvas.width - 1, canvas.height - 1)]};
})()"""


class FixturePage(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/download":
            body = b"Argon exit fixture\n" * 100
            self.send_response(200)
            self.send_header("Content-Disposition", 'attachment; filename="argon-exit-fixture.txt"')
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = b"""<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Argon adapter exit fixture</title><h1>Argon adapter exit fixture</h1>
        <a id="visit" href="/another">Another fixture page</a>
        <a id="download" href="/download">Download test file</a>
        <button id="data" onclick="document.cookie='argon_adapter=present; Max-Age=3600; Path=/';localStorage.setItem('argon_adapter','present')">Create test data</button>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "max-age=3600")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def fixture(a):
    with ThreadingHTTPServer(("127.0.0.1", 0), FixturePage) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with a.reverse(server.server_port):
                yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()


def exit_settings(a, selected, close_tabs):
    settings_page(a, "exit")
    for i, label in enumerate(DATA):
        switch(a, label, i in selected)
    a.capture("selected-exit-data")
    a.key("KEYCODE_BACK")
    a.launch()
    a.settings(r"Privacy and security|Конфиденциальность и безопасность")
    switch(a, r"Close tabs on exit|Закрывать вкладки при выходе", close_tabs)
    a.capture("close-tabs-on-exit")
    a.launch()


def seed_state(a, url):
    a.home()
    native_add(a, "Argon adapter retained bookmark", url + "bookmark")
    a.web_click("#edit-done")
    theme(a, "amoled")
    background_panel(a)
    name = fixture_file(a, "exit-background.png", custom_background(a, "image/png", "#583827"))
    a.file_input("#background-file", name)
    background = a.wait_web(BACKGROUND_SIGNATURE)
    a.observe("background-before-exit", background)
    a.home()
    open_panel(a, "#shortcut-settings")
    a.web_click('[data-shortcut-size="manual"]')
    set_scale(a, 125)
    close_dialog(a)
    # DevTools can list the virtual new-tab URL while the document is Argon Home.
    a.wait_web("location.href === 'chrome://argon/'")
    native_new_tab(a, private=True)
    private = a.find(r".*incognito.*|.*инкогнито.*", required=False)
    if private is None:
        raise Unavailable("Не подтверждена приватная вкладка до выхода.")
    # An external VIEW intent opens the regular profile and lets us address the
    # control tab directly even when DevTools lists the private tab first.
    before = {tab["id"] for tab in a.tabs()}
    a.open(url)
    wait_new_tab(a, before)
    a.wait_web("document.title === 'Argon adapter exit fixture' && document.visibilityState === 'visible'")
    a.web_click("#data")
    expect(site_data(a) == {"cookie": True, "storage": True}, "Контрольные cookie и хранилище не созданы.")
    a.web_click("#visit")
    a.wait_web("location.pathname === '/another'")
    a.capture("regular-fixture-tab")
    a.observe("before-exit-tabs", a.tabs())
    return background


def site_data(a):
    return a.evaluate("""({
        cookie: document.cookie.split('; ').includes('argon_adapter=present'),
        storage: localStorage.getItem('argon_adapter') === 'present'
    })""")


def explicit_exit(a):
    a.exit_app()


def after_launch(a):
    a.launch()
    a.find(resource="menu_button")
    return a.tabs()


def expect_restored_home(a):
    try:
        a.wait_web("location.href === 'chrome://argon/' && document.readyState === 'complete'")
    except Unavailable:
        url = a.evaluate("document.readyState === 'complete' && location.href")
        if not url:
            raise
        expect(url == "chrome://argon/", "После явного выхода восстановилась другая страница.")


def preserved_home(a, background, label="restored-home-settings"):
    home = next((tab for tab in a.tabs() if tab["url"] in {"chrome://argon/", "chrome://newtab/"}), None)
    if home:
        a.use_tab(home["id"])
    a.home()
    wait_bookmark(a, "Argon adapter retained bookmark")
    expect(a.evaluate("document.documentElement.dataset.theme") == "amoled", "Явный выход изменил сохранённую тему.", 2)
    try:
        actual = a.wait_web(BACKGROUND_SIGNATURE)
    except Unavailable:
        if a.evaluate("document.body.classList.contains('has-background')"):
            raise
        actual = None
    a.observe(label + "-background", actual)
    expect(actual == background, "После явного выхода фоновое изображение отличается от исходного.", 2)
    open_panel(a, "#shortcut-settings")
    expect(a.evaluate("document.querySelector('#shortcut-scale')?.value") == "125", "Явный выход потерял масштаб ярлыков.", 2)
    a.capture(label)
    close_dialog(a)


def check_history(a, expected, *, before_exit=False):
    a.launch()
    a.open_menu()
    a.tap(r"History|История", scroll=True)
    if a.find(resource="submenu_header_menu_id", required=False) is not None:
        a.tap(r"Open history|Открыть историю", resource="menu_item_text")
    a.find(r"History|История|История просмотров")
    if a.find(resource="submenu_header_menu_id", required=False) is not None:
        raise Unavailable("Android остался в подменю и не открыл саму историю.")
    actual = a.find(r".*Argon adapter exit fixture.*", scroll=True, required=False) is not None
    a.capture("history-before-exit" if before_exit else "history-after-exit")
    if before_exit and not actual:
        raise Unavailable("Контрольный визит отсутствовал в истории до выхода.")
    expect(actual == expected, "История контрольной страницы после выхода не соответствует выбранной очистке.")
    a.key("KEYCODE_BACK")


def exit_matrix(a, selected, close_tabs):
    with fixture(a) as url:
        a.step(1)
        exit_settings(a, selected, close_tabs)
        a.step(2)
        background = seed_state(a, url)
        a.key("KEYCODE_HOME")
        a.launch()
        before = site_data(a)
        a.observe("site-data-before-exit", before)
        expect(before == {"cookie": True, "storage": True}, "Сворачивание удалило контрольные данные.")
        check_history(a, True, before_exit=True)
        a.step(3)
        explicit_exit(a)
        tabs = after_launch(a)
        a.observe("restored-tabs", tabs)
        restored = next((tab for tab in tabs if tab["url"].startswith(url)), None)
        expect((restored is None) == close_tabs, "Состояние обычных вкладок не соответствует настройке закрытия.")
        if close_tabs:
            expect_restored_home(a)
        a.step(4)
        check_history(a, 0 not in selected)
        if restored:
            a.use_tab(restored["id"])
        elif a.navigate(url):
            raise Unavailable("Не удалось открыть контрольный сайт после закрытия вкладок.")
        a.wait_web("document.title === 'Argon adapter exit fixture' && document.readyState === 'complete'")
        stored = 1 not in selected
        after = site_data(a)
        a.observe("site-data-after-exit", after)
        expect(after["cookie"] == stored, "Сохранность контрольной cookie после выхода не соответствует настройке.")
        expect(after["storage"] == stored, "Сохранность контрольной записи localStorage после выхода не соответствует настройке.")
        preserved_home(a, background)
        native_new_tab(a)
        a.wait_web("location.href === 'chrome://argon/'")
        if len(selected) == len(DATA):
            raise Unavailable("Очистка истории, cookie, вкладок и сохранность оформления подтверждены. Нет отдельных фикстур паролей, автозаполнения, кэша и разрешений.")
        if close_tabs:
            raise Unavailable("Вкладки закрыты, история, cookie и настройки сохранены. Не проверено меню недавно закрытых и восстановление приватного сеанса.")
        raise Unavailable("Обычная сессия, история, cookie и оформление подтверждены. Требуется отдельное наблюдение приватного сеанса и невыбранных данных.")


def exit_selective(a):
    return exit_matrix(a, {0, 1}, False)


def exit_keep(a):
    return exit_matrix(a, set(), False)


def exit_close(a):
    return exit_matrix(a, set(), True)


def exit_all(a):
    return exit_matrix(a, set(range(len(DATA))), True)


def exit_active_home(a):
    with fixture(a) as url:
        a.step(1)
        for selected in (set(), {0, 1, 2}):
            if selected:
                a.prepare()
            exit_settings(a, selected, False)
            a.step(2)
            background = seed_state(a, url)
            active = a.target
            previous_home = next((tab for tab in a.tabs() if tab["id"] != active and
                                  tab["url"] in {"chrome://argon/", "chrome://newtab/"}), None)
            if previous_home is None:
                raise Unavailable("Не подтверждена отдельная обычная вкладка для контрольного сайта.")
            a.use_tab(previous_home["id"])
            if a.navigate(url + "another"):
                raise Unavailable("Не удалось оставить контрольный сайт в отдельной вкладке.")
            a.wait_web("document.title === 'Argon adapter exit fixture'")
            a.use_tab(active)
            a.home()
            a.wait_web("location.href === 'chrome://argon/' && document.visibilityState === 'visible'")
            a.observe("active-before-background-" + str(len(selected)), background)
            a.observe("active-before-exit-" + str(len(selected)), a.tabs())
            a.step(3)
            explicit_exit(a)
            tabs = after_launch(a)
            a.observe("active-restored-tabs-" + str(len(selected)), tabs)
            site = next((tab for tab in tabs if tab["url"].startswith(url)), None)
            expect(site is not None, "При восстановлении активной главной исчезла обычная вкладка.")
            expect_restored_home(a)
            a.wait_web("location.href === 'chrome://argon/' && document.visibilityState === 'visible'")
            a.capture("active-restored-home-" + str(len(selected)))
            a.step(4)
            preserved_home(a, background, f"restored-home-settings-{len(selected)}")
            a.wait_web("!!document.querySelector('#search-input:not(:disabled)')?.getClientRects().length")
            a.use_tab(site["id"])
            a.wait_web("document.title === 'Argon adapter exit fixture' && document.readyState === 'complete'")
            data = site_data(a)
            a.observe("active-restored-site-data-" + str(len(selected)), data)
            expected = not selected
            expect(data == {"cookie": expected, "storage": expected},
                   "Данные контрольного сайта после восстановления главной не соответствуют настройке.", 2)
    raise Unavailable("Активная домашняя вкладка восстановилась в обоих вариантах. Для вспышки между заставкой и WebUI сохранено видео.")


def exit_background_only(a):
    with fixture(a) as url:
        a.step(1)
        exit_settings(a, set(range(len(DATA))), True)
        background = seed_state(a, url)
        a.navigate(url)
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        a.web_click("#data")
        before = site_data(a)
        a.step(2)
        a.key("KEYCODE_HOME")
        a.key("KEYCODE_APP_SWITCH")
        a.launch()
        expect(site_data(a) == before, "Возврат после сворачивания изменил контрольные данные.")
        a.step(3)
        a.key("KEYCODE_SLEEP")
        time.sleep(2)
        a.key("KEYCODE_WAKEUP")
        a.shell("wm", "dismiss-keyguard")
        a.launch()
        expect(site_data(a) == before, "Выключение экрана удалило контрольные данные.")
        a.step(4)
        check_history(a, True, before_exit=True)
        explicit_exit(a)
        after_launch(a)
        expect(not any(tab["url"].startswith(url) for tab in a.tabs()),
               "Явный выход не закрыл вкладку.", 2)
        a.navigate(url)
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        expect(site_data(a) == {"cookie": False, "storage": False},
               "Контрольные данные сохранились после явного Выхода.", 2)
        preserved_home(a, background)
    return "Сворачивание и выключение экрана сохранили данные. Явный Выход закрыл вкладки и очистил контрольные данные."


def exit_interrupted(a):
    with fixture(a) as url:
        a.step(1)
        exit_settings(a, {0, 1}, False)
        seed_state(a, url)
        a.capture("ready-for-interrupted-exit")
        marker = a.shell("run-as", APP, "ls", "shared_prefs")
        if not re.search(r".*argon.*exit.*", marker, re.IGNORECASE):
            raise Unavailable("На подписанном APK недоступна наблюдаемая точка записи журнала прерванной очистки.")
        a.observe("exit-journal-availability", {"preference_files": marker.splitlines()})
        a.step(2)
        raise Unavailable("Файлы профиля видны, но не подтверждён сигнал между записью журнала и завершением очистки.")


def exit_windows(a):
    with fixture(a) as url:
        a.step(1)
        exit_settings(a, set(), False)
        background = seed_state(a, url)
        a.tap(resource="menu_button")
        if not a.tap(r"New window|Новое окно", scroll=True, required=False):
            raise Unavailable("На Android-воркере не доступно второе окно браузера.")
        a.navigate(url)
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        a.web_click("#download")
        a.capture("multiple-windows")
        a.step(2)
        explicit_exit(a)
        a.step(3)
        after_launch(a)
        preserved_home(a, background)
        raise Unavailable("Выход при нескольких окнах выполнен. Для активной загрузки и фонового аудио нужны управляемые длительные фикстуры.")


def verify_clear_cancel(a):
    with fixture(a) as url:
        a.navigate(url)
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        a.web_click("#data")
        before = site_data(a)
        clear_period(a)
        a.launch()
        a.navigate(url)
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        expect(before == site_data(a) == {"cookie": True, "storage": True}, "Отмена очистки удалила контрольные данные.")
    return "Период меняется в обоих окнах и сохраняется. Отмена сохранила контрольные cookie и данные сайта."


CASES = {
    "CLEAR-001": verify_clear_cancel,
    "EXIT-001": exit_selective, "EXIT-002": exit_keep, "EXIT-003": exit_close, "EXIT-004": exit_all,
    "EXIT-005": exit_active_home, "EXIT-006": exit_background_only,
    "EXIT-007": exit_interrupted, "EXIT-008": exit_windows,
}
