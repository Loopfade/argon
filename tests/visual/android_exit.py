"""Exit and cleanup scenarios using disposable Android browser data."""

from contextlib import ExitStack, contextmanager, nullcontext, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import PurePosixPath
from queue import Empty, Queue
import re
import subprocess
from threading import Event, Lock, Thread
import time
from uuid import uuid4
from xml.etree import ElementTree

from android_adapter import APP, ExpectationFailed, Unavailable, bounds, expect, preserving_cleanup
from android_extension_toolbar import install_action_fixture, set_pin
from android_exit_profile import LOGIN_FORM, check_exit_profile, seed_exit_profile
from android_fixture import secure_fixture
from android_home import (HOME_READY, background_panel, close_dialog, custom_background,
                          downloaded, fixture_file, native_add, native_new_tab, home_toolbar_reference,
                          record_home_toolbar, record_toolbar_position, open_panel, set_scale, theme,
                          wait_bookmark, wait_foreground_document, wait_new_tab)
from android_navigation import tap_link
from android_media import browser_media_session_states, media_state, moves, open_media
from android_platform import tablet_tabs
from android_settings import (TIME_RANGES, add_media, checked_switch, clear_period, quick_clear,
                              settings_page, switch, switch_control)
from https_fixture import FIRST_HOST


DATA = (
    r"Browsing history|История браузера|История просмотров",
    r"Cookies and site data|Cookies and other site data|Файлы cookie и данные сайтов",
    r"Cached images and files|Изображения и другие файлы, сохранённые в кеше",
    r"Site settings|Настройки сайтов",
    r"Autofill form data|Данные для автозаполнения",
    r"Saved passwords|Passwords|Сохранённые пароли",
)
CONTROL_DATA = {"cookie": True, "storage": True}
DOWNLOAD_BODY = b"Argon exit fixture\n" * 100
DOWNLOAD_DIR = PurePosixPath("/sdcard/Download")
FIXTURE_TITLE = "Argon adapter exit fixture"
PRIVATE_TAB_LABEL = r".*incognito.*|.*инкогнито.*"
HOME_TAB_URLS = {"chrome://argon/", "chrome://newtab/"}
LAUNCHER_PACKAGE = "com.android.launcher3"
EXIT_MANUAL_PERIOD = "last_fifteen_minutes"
EXIT_MANUAL_PERIOD_SECONDS = 15 * 60
EXIT_FIXTURE_AGE_SECONDS = EXIT_MANUAL_PERIOD_SECONDS + 10
EXIT_EXTENSION_NAME = "Argon exit retention fixture"
EXIT_MEDIA_ENABLED = r"Enable feature|Включить функцию"
EXIT_MEDIA_ALLOWED = r"Allow in background|Разрешить в фоне"
EXIT_JOURNAL_PATH = f"/data/user/0/{APP}/shared_prefs/argon_exit.xml"
EXIT_INTERRUPTED_TYPES = 3  # bits 0 (history) and 1 (cookies)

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


class ExitTransfer:
    """Track a real, resumable transfer independently of the browser process."""

    size = 32 * 1024 * 1024

    def __init__(self):
        self.name = f"exit-{uuid4().hex[:12]}.txt"
        self.stop = Event()
        self.disconnected = Event()
        self._lock = Lock()
        self._offsets = []
        self._sent = 0

    def snapshot(self):
        with self._lock:
            return {"sent": self._sent, "offsets": self._offsets.copy()}

    def serve(self, handler):
        requested = handler.headers.get("Range", "bytes=0-")
        match = re.fullmatch(r"bytes=(\d+)-", requested)
        if not match or int(match[1]) >= self.size:
            handler.send_error(416)
            return
        offset = int(match[1])
        with self._lock:
            self._offsets.append(offset)
        handler.connection.settimeout(4)
        handler.send_response(206 if "Range" in handler.headers else 200)
        handler.send_header("Content-Disposition", f'attachment; filename="{self.name}"')
        handler.send_header("Content-Type", "application/octet-stream")
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("ETag", f'"{self.name}"')
        handler.send_header("Content-Length", str(self.size - offset))
        if "Range" in handler.headers:
            handler.send_header("Content-Range", f"bytes {offset}-{self.size - 1}/{self.size}")
        handler.end_headers()
        chunk = b"x" * 16384
        try:
            while offset < self.size and not self.stop.wait(0.25):
                block = chunk[:self.size - offset]
                handler.wfile.write(block)
                offset += len(block)
                with self._lock:
                    self._sent += len(block)
        except ConnectionError:
            self.disconnected.set()
        except TimeoutError:
            # A stalled reader is not evidence that the browser paused the file.
            return

    def start(self, a):
        tap_link(a, "slow-download")
        until = time.monotonic() + 40
        while time.monotonic() < until:
            buttons = a.matches(a.tree(), r"Download|Скачать", resource="positive_button")
            if buttons:
                a.tap_node(buttons[-1])
            elif self.snapshot()["sent"] >= 512 * 1024:
                return True
            time.sleep(0.3)
        a.capture("exit-transfer-not-started")
        return False

    def active(self):
        before = self.snapshot()["sent"]
        time.sleep(1)
        after = self.snapshot()
        return (after["offsets"] == [0] and 0 < before < after["sent"] < self.size
                and not self.disconnected.is_set())

    def check_before_launch(self, a):
        stopped = self.disconnected.wait(6)
        pid = a.process_id()
        state = self.snapshot()
        a.observe("exit-transfer-before-launch", {**state, "disconnected": stopped})
        expect(not pid, "До видимого запуска процесс Argon запустился сам.", 2)
        expect(state["offsets"] == [0], "До видимого запуска возобновилась контрольная загрузка.", 2)
        expect(state["sent"] < self.size, "Контрольная загрузка завершилась после выхода.")
        return stopped

    def paused_after_launch(self, a):
        a.open_menu()
        a.tap(r"Downloads|Загрузки", scroll=True)
        try:
            # The native list is populated asynchronously after launch.
            deadline = time.monotonic() + 8
            while True:
                paused = paused_download_row(a, a.tree(), self.name)
                if paused or time.monotonic() >= deadline:
                    a.capture("exit-windows-download-list")
                    return paused and self.snapshot()["offsets"] == [0]
                time.sleep(.4)
        finally:
            a.key("KEYCODE_BACK")
            a.browser_toolbar()


def paused_download_row(a, tree, name):
    parents = {child: parent for parent in tree.iter() for child in parent}
    for title in a.matches(tree, re.escape(name), resource="title"):
        row = parents.get(title)
        if row is None or len(a.matches(row, resource="title")) != 1:
            continue
        for caption in a.matches(row, resource="caption"):
            if parents.get(caption) is not row:
                continue
            value = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", caption.get("text", ""))
            if re.fullmatch(r"(?:.*[·•]\s*)?(?:Paused|Приостановлено|На паузе)", value.strip(), re.I):
                return True
    return False


class FixturePage(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/slow-download" and self.server.transfer is not None:
            self.server.transfer.serve(self)
            return
        if self.path == "/cache":
            body = f"cache-response-{next(self.server.cache_requests)}".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/download":
            self.send_response(200)
            self.send_header("Content-Disposition", f'attachment; filename="{self.server.download_name}"')
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(DOWNLOAD_BODY)))
            self.end_headers()
            self.wfile.write(DOWNLOAD_BODY)
            return
        body = b"""<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Argon adapter exit fixture</title><h1>Argon adapter exit fixture</h1>
        <a id="visit" href="/another">Another fixture page</a>
        <a id="download" href="/download">Download test file</a>
        <a id="notification-permission" href="#notifications" onclick="event.preventDefault(); window.argonExitNotification = null; Notification.requestPermission().then(value => window.argonExitNotification = value)">Request test notifications</a>
        <button id="data" onclick="document.cookie='argon_adapter=present; Max-Age=3600; Path=/';localStorage.setItem('argon_adapter','present')">Create test data</button>"""
        if self.path == "/login":
            # Let the password manager parse a real form on initial navigation.
            # Named controls submit via POST; the handler discards credentials without logging.
            body = LOGIN_FORM
        elif self.server.transfer is not None:
            body += b'<a id="slow-download" href="/slow-download">Start slow transfer</a>'
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/login-complete":
            self.send_error(405)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400)
            return
        if not 0 < size <= 8192:
            self.send_error(400)
            return
        if len(self.rfile.read(size)) != size:
            self.send_error(400)
            return
        body = b"<!doctype html><title>Signed in</title><h1>Signed in</h1>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def fixture(a, *, download_name="argon-exit-fixture.txt", transfer=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), FixturePage) as server:
        server.cache_requests = count(1)
        server.download_name = download_name
        server.transfer = transfer
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with a.reverse(server.server_port):
                yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            if transfer is not None:
                transfer.stop.set()
            server.shutdown()
            thread.join()


def exit_settings(a, selected, close_tabs):
    settings_page(a, "exit")
    categories = [checked_switch(a, label, i in selected) for i, label in enumerate(DATA)]
    a.capture("selected-exit-data")
    a.key("KEYCODE_BACK")
    a.launch()
    a.settings(r"Privacy and security|Конфиденциальность и безопасность")
    close_tabs = checked_switch(a, r"Close tabs on exit|Закрывать вкладки при выходе", close_tabs)
    a.capture("close-tabs-on-exit")
    a.observe("exit-policy", {"selected": [i for i, value in enumerate(categories) if value],
                              "close_tabs": close_tabs})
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
    home_tab = a.tabs()[0]["id"]
    a.use_tab(home_tab)
    if a.navigate(url):
        raise Unavailable("Не удалось открыть обычную страницу перед созданием приватной вкладки.")
    a.wait_web("document.title === 'Argon adapter exit fixture' && document.visibilityState === 'visible'")
    native_new_tab(a, private=True)
    private = a.find(PRIVATE_TAB_LABEL, resource="ntp_content", required=False)
    if private is None:
        raise Unavailable("Не подтверждена приватная вкладка до выхода.")
    a.capture("private-tab-before-exit")
    # An external VIEW intent opens the regular profile and lets us address the
    # control tab directly even when DevTools lists the private tab first.
    before = {tab["id"] for tab in a.tabs()}
    a.open(url)
    control_tab = wait_new_tab(a, before)
    a.use_tab(home_tab)
    a.home()
    a.use_tab(control_tab)
    a.wait_web("document.title === 'Argon adapter exit fixture' && document.visibilityState === 'visible'")
    a.web_click("#data")
    if site_data(a) != CONTROL_DATA:
        raise Unavailable("Контрольные cookie и хранилище не созданы.")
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


def cache_token(a):
    token = a.evaluate("fetch('/cache', {cache: 'force-cache'}).then(response => response.text())")
    if not isinstance(token, str) or not re.fullmatch(r"cache-response-[1-9][0-9]*", token):
        raise Unavailable("Контрольный HTTP-ресурс не вернул идентификатор ответа.")
    return token


def seed_http_cache(a):
    token = cache_token(a)
    if cache_token(a) != token:
        raise Unavailable("Контрольный ответ HTTP не кэшируется до выполнения выхода.")
    a.observe("cache-before-exit", token)
    return token


def tab_navigation(a):
    history = a.cdp("Page.getNavigationHistory")
    index = history.get("currentIndex", -1)
    entries = [item["url"] for item in history.get("entries", [])]
    if not 0 <= index < len(entries):
        raise Unavailable("Android DevTools не сообщил текущую позицию истории вкладки.")
    return {"current": entries[index], "previous": entries[index - 1] if index else None}


def check_private_session(a, expected, *, number=1):
    tabs = a.tabs()
    if not tabs:
        raise Unavailable("Android DevTools не сообщил вкладки для проверки приватного сеанса.")
    private_targets = [tab for tab in tabs if tab["url"] == "chrome-native://newtab/"
                       and re.fullmatch(PRIVATE_TAB_LABEL, tab["title"], re.IGNORECASE)]
    a.tap(resource="tab_switcher_button")
    a.find(resource="hub_toolbar")
    a.find(resource="tab_list_recycler_view")
    overview = a.tree()
    panes = a.matches(overview, resource="pane_switcher")
    private_pane = any(a.matches(pane, PRIVATE_TAB_LABEL) for pane in panes)
    # The regular Android view can omit the private pane after a VIEW intent.
    # DevTools still identifies the native incognito tab prepared by seed_state.
    present = bool(private_targets or private_pane)
    if not expected:
        expect(not a.matches(overview, r"Undo|Отменить", resource="snackbar_action_button"),
               "После выхода доступна отмена закрытия вкладок.", number)
    titles = [node.get("text") for node in a.matches(overview, resource="tab_title")]
    if not titles:
        raise Unavailable("В обзоре вкладок не удалось прочитать обычную сессию.")
    phase = "before" if expected else "after"
    a.observe(f"private-session-{phase}-exit", {"targets": private_targets, "pane_visible": private_pane})
    a.capture("private-overview-before-exit" if expected else "private-overview-after-exit")
    if expected and not present:
        raise Unavailable("DevTools и обзор вкладок не подтвердили подготовленный приватный сеанс.")
    expect(present == expected, "Приватная сессия восстановилась после явного выхода.", number)
    a.key("KEYCODE_BACK")
    return titles


def explicit_exit(a, *, keyboard=False):
    if keyboard:
        # The pinned Chromium accepts the same Exit command after a 1500 ms Ctrl+Q hold.
        # Use it on the active WebUI so the menu action does not need to activate another tab.
        previous = a.process_id()
        a.shell("input", "keycombination", "-t", 1800, "KEYCODE_CTRL_LEFT", "KEYCODE_Q")
        a.disconnect_devtools()
        a.wait_process_replaced(previous)
    else:
        a.exit_app()
    # A replaced PID alone also accepts unintended automatic restarts.
    activities = a.shell("dumpsys", "activity", "activities")
    foreground = [line for line in activities.splitlines() if "ResumedActivity:" in line]
    expect(not any(APP + "/" in line for line in foreground),
           "После явного выхода окно Argon осталось активным или открылось само.")


def after_launch(a, *, require_toolbar=True):
    if a.case in {"EXIT-004", "EXIT-005"}:
        a.run.capture.wait_for_transition()
        a.run.capture.mark_transition("after-exit", time.time_ns())
    a.launch()
    if require_toolbar:
        a.browser_toolbar()
    return a.tabs()


def expect_restored_home(a, number=1):
    if a.target is None:
        tabs = a.tabs()
        candidates = tabs if len(tabs) == 1 else [tab for tab in tabs if tab["url"] in HOME_TAB_URLS]
        if len(candidates) != 1:
            raise Unavailable("Не удалось определить целевую домашнюю вкладку после запуска.")
        a.use_tab(candidates[0]["id"])
    try:
        a.wait_web(HOME_READY, timeout=20)
    except Unavailable as error:
        state = a.evaluate(f"""({{
            url: location.href,
            visible: document.visibilityState === 'visible',
            loaded: document.readyState === 'complete',
            homeReady: {HOME_READY}
        }})""")
        a.observe("restored-home-timeout", {"target": a.target, "document": state})
        if not state or not (state.get("url") and state.get("visible") and state.get("loaded")):
            raise Unavailable(f"После запуска не подтверждён видимый загруженный документ вкладки {a.target}.") from error
        expect(state["url"] == "chrome://argon/", "После явного выхода восстановилась другая страница.", number)
        expect(state.get("homeReady"), "Видимая домашняя страница не завершила подготовку поиска и ярлыков.", number)


def preserved_home(a, background, label="restored-home-settings", *, number=2):
    expect_restored_home(a, number)
    wait_bookmark(a, "Argon adapter retained bookmark")
    expect(a.evaluate("document.documentElement.dataset.theme") == "amoled", "Сохранённая тема изменилась.", number)
    has_background = a.evaluate("document.body.classList.contains('has-background')")
    actual = a.wait_web(BACKGROUND_SIGNATURE) if has_background else None
    a.observe(label + "-background", actual)
    expect(actual == background, "Фоновое изображение отличается от исходного.", number)
    open_panel(a, "#shortcut-settings")
    expect(a.evaluate("document.querySelector('#shortcut-scale')?.value") == "125", "Масштаб ярлыков не сохранился.", number)
    a.capture(label)
    close_dialog(a)


def check_history(a, expected, *, before_exit=False, number=1):
    a.launch()
    a.open_menu()
    a.tap(r"History|История", scroll=True)
    if a.find(resource="submenu_header_menu_id", required=False) is not None:
        a.tap(r"Open history|Открыть историю", resource="menu_item_text")
    a.find(r"History|История|История просмотров")
    if a.find(resource="submenu_header_menu_id", required=False) is not None:
        raise Unavailable("Android остался в подменю и не открыл саму историю.")
    actual = a.find(rf".*{re.escape(FIXTURE_TITLE)}.*", scroll=True, required=False) is not None
    a.capture("history-before-exit" if before_exit else "history-after-exit")
    if before_exit and not actual:
        raise Unavailable("Контрольный визит отсутствовал в истории до выхода.")
    expect(actual == expected, "История контрольной страницы после выхода не соответствует выбранной очистке.", number)
    a.key("KEYCODE_BACK")


def activate_tab(a, tab):
    deadline = time.monotonic() + 40
    card_positions = None
    last_error = None
    for index in range(2):
        if time.monotonic() >= deadline:
            break
        a.tap(resource="tab_switcher_button")
        grid = a.find(resource="tab_list_recycler_view")
        cards = a.matches(grid, resource="tab_title")
        positions = [bounds(card) for card in cards]
        if len(cards) != 2 or (card_positions is not None and positions != card_positions):
            raise Unavailable("В обзоре не подтверждено стабильное расположение двух обычных вкладок.")
        card_positions = positions
        if time.monotonic() >= deadline:
            break
        a.tap_node(cards[index])
        a.find(resource="menu_button")
        a.use_tab(tab["id"])
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            # Android can retain the same title on both cards after a WebUI navigation.
            a.wait_web("document.visibilityState === 'visible'", timeout=min(3, remaining))
            return
        except Unavailable as error:
            last_error = error
    raise Unavailable(f"После выбора карточек не подтверждена активная вкладка DevTools {tab['id']}.") from last_error


def system_overview(a):
    a.key("KEYCODE_HOME")
    hotseat = a.find(resource="hotseat")
    if hotseat.get("package") != LAUNCHER_PACKAGE:
        raise Unavailable("Android не подтвердил возврат на домашний экран Launcher3.")
    # A UI Automator dump waits for an idle accessibility window. Sending both
    # key events during the Home animation can cancel the Overview transition.
    a.capture("launcher-home-after-minimize")
    for _ in range(2):
        a.key("KEYCODE_APP_SWITCH")
        overview = a.find(resource="overview_panel", required=False)
        if overview is not None and overview.get("package") == LAUNCHER_PACKAGE:
            a.capture("system-overview")
            return overview
        screen = a.tree()
        panels = a.matches(screen, resource="overview_panel")
        if panels and panels[-1].get("package") == LAUNCHER_PACKAGE:
            a.capture("system-overview")
            return panels[-1]
        if not any(node.get("package") == LAUNCHER_PACKAGE for node in a.matches(screen, resource="hotseat")):
            break
    raise Unavailable("Android не открыл системный обзор недавних приложений после сворачивания.")


def central_argon_task(a, overview):
    panel = bounds(overview)
    if panel is None:
        raise Unavailable("Android не подтвердил видимые границы системного обзора.")
    left, _, right, _ = panel
    center = (left + right) / 2
    # Launcher3 can show two Argon tasks. The centered task is the regular
    # fixture we just minimized; a partially visible task can be incognito.
    tasks = []
    for task in a.matches(overview, resource="task_view_single"):
        card = bounds(task)
        if card and card[0] < center < card[2] and a.matches(task, r"Argon Test|Argon", resource="snapshot"):
            tasks.append(task)
    if len(tasks) != 1:
        raise Unavailable("В системном обзоре не подтверждена одна центральная карточка Argon с видимыми границами.")
    return tasks[0]


def recent_closed_group(a, list_view):
    header = None
    entries = []
    end = False
    for row in list_view:
        if a.matches(row, resource="recent_tabs_group_view"):
            if header is not None:
                break
            if a.matches(row, r"Recently closed|Недавно закрытые(?: вкладки)?", resource="device_label"):
                header = row
        elif header is not None and a.matches(row, resource="recent_tabs_list_item_layout"):
            if a.matches(row, r"Show full history|Показать всю историю|Вся история"):
                end = True
                break
            entries.append([node.get("text") for node in row.iter("node") if node.get("text")])
    return header, entries, end


def check_recent_tabs(a):
    a.open_menu()
    recent = r"Recent tabs|Недавние вкладки"
    if not a.tap(recent, resource="menu_item_text", required=False):
        a.tap(r"History|История", scroll=True)
        a.tap(recent, resource="menu_item_text", scroll=True)
    a.find(resource="recent_tabs_root")
    recent_list = a.find(resource="odp_listview")
    header, entries, end = recent_closed_group(a, recent_list)
    if header is not None and not entries and not end:
        a.tap_node(header)
        _, entries, end = recent_closed_group(a, a.find(resource="odp_listview"))
    a.capture("recent-tabs-after-exit")
    a.observe("recently-closed-after-exit", {"entries": entries, "history_link_visible": end})
    expect(not entries, "Закрытая сессия добавлена в недавно закрытые вкладки.")
    if not end:
        raise Unavailable("Не подтверждён конец списка недавно закрытых вкладок.")
    a.key("KEYCODE_BACK")


def set_short_manual_period(a, *, select=False):
    quick_clear(a)
    with preserving_cleanup(a, "exit-manual-period-dialog",
                            lambda: a.tap(r"Cancel|Отмена", resource="negative_button")):
        spinner = a.find(resource="quick_delete_spinner")
        period = TIME_RANGES[EXIT_MANUAL_PERIOD]
        if select and not a.matches(spinner, period):
            a.tap(resource="quick_delete_spinner_row")
            if not a.tap(period, required=False):
                a.key("KEYCODE_BACK")
                raise Unavailable("У ручной очистки нет 15-минутного периода.", reason="PRECONDITION")
            spinner = a.find(resource="quick_delete_spinner")
        choices = a.matches(spinner, period)
        if not choices:
            raise Unavailable("Не подтверждён сохранённый 15-минутный период ручной очистки.",
                              reason="PRECONDITION")
        if not select:
            a.observe("manual-period-before-explicit-exit", choices[0].get("text") or choices[0].get("content-desc"))
            a.capture("manual-period-before-explicit-exit")


def verify_exit_fixture_age(a, started, page_origin, device_started):
    page = a.evaluate("({origin: performance.timeOrigin, now: Date.now()})")
    age = time.monotonic() - started
    if (age < EXIT_FIXTURE_AGE_SECONDS or not isinstance(page, dict)
            or page.get("origin") != page_origin or not isinstance(page.get("now"), (int, float))
            or page["now"] - device_started <= EXIT_MANUAL_PERIOD_SECONDS * 1000):
        raise Unavailable("Не подтверждён возраст контрольных данных перед явным выходом.",
                          reason="PRECONDITION")
    a.observe("aged-exit-fixture", {"age_seconds": round(age, 1),
                                  "device_age_seconds": (page["now"] - device_started) / 1000})


def exit_download_matches(a, path):
    files = a.shell("ls", "-1", str(DOWNLOAD_DIR)).splitlines()
    return path.name in files and a.adb("exec-out", "cat", str(path)) == DOWNLOAD_BODY


def check_preserved_exit_download(a, path, expectation):
    try:
        preserved = exit_download_matches(a, path)
    except Unavailable as error:
        a.observe("exit-download-after-exit", {"preserved": None, "reason": str(error)})
        return False
    a.observe("exit-download-after-exit", {"preserved": preserved})
    expect(preserved, "Выход удалил или изменил скачанный контрольный файл.", expectation)
    return True


def exit_notification_permission(a, url):
    origin = json.dumps(url.rstrip("/"))
    permission = a.evaluate(
        f"location.origin === {origin} && document.visibilityState === 'visible' && "
        "window.isSecureContext && typeof Notification !== 'undefined' && Notification.permission")
    if permission not in ("default", "denied", "granted"):
        raise Unavailable("Не подтверждено разрешение уведомлений видимой контрольной страницы.")
    return permission


def wait_exit_notification_deny(a, url, *, timeout=8):
    deny = r"Block|Don[’']t allow|Запретить|Не разрешать"
    origin = re.escape(url.rstrip("/"))

    def owned(nodes):
        return [node for node in nodes if node.get("package") == APP and node.get("enabled", "true") == "true"]

    deadline = time.monotonic() + timeout
    opened_menu = False
    while True:
        tree = a.tree()
        if opened_menu:
            buttons = [item for menu in owned(a.matches(tree, resource="menu_list"))
                       for item in owned(a.matches(menu, deny))]
        else:
            buttons = owned(a.matches(tree, deny, kind="Button"))
        if len(buttons) == 1:
            return buttons[0]
        if not opened_menu:
            # M159 shows a notifications banner with a secondary menu.
            # Open it only when the banner identifies this fixture origin.
            gears = []
            for banner in owned(a.matches(tree, resource="message_banner")):
                title = owned(a.matches(banner, r"Get notifications\?|.*уведомлени.*", resource="message_title"))
                description = owned(a.matches(banner, rf".*{origin}/?", resource="message_description"))
                if title and description:
                    gears.extend(owned(a.matches(banner, resource="message_secondary_button")))
            if len(gears) == 1:
                a.tap_node(gears[0])
                opened_menu = True
        if time.monotonic() >= deadline:
            a.capture("exit-notification-prompt-unresolved")
            raise Unavailable("Не подтверждена штатная кнопка запрета уведомлений Argon.")
        time.sleep(0.35)


def seed_exit_notification(a, url):
    if exit_notification_permission(a, url) != "default":
        raise Unavailable("Запрос уведомлений на контрольном сайте изначально недоступен.")
    origin_time = a.evaluate("performance.timeOrigin")
    if type(origin_time) not in (int, float) or not 0 < origin_time < float("inf"):
        raise Unavailable("Не подтверждён исходный документ для запроса уведомлений.")

    def restore_document():
        # A new document establishes that the setting belongs to the site.
        a.cdp("Page.reload")
        a.wait_web(f"location.href === {json.dumps(url + 'another')} && document.readyState === 'complete' && "
                   f"performance.timeOrigin !== {json.dumps(origin_time)}")

    with preserving_cleanup(a, "exit-notification-reload", restore_document):
        tap_link(a, "notification-permission")
        a.tap_node(wait_exit_notification_deny(a, url))
        a.wait_web("window.argonExitNotification === 'denied'")
    if exit_notification_permission(a, url) != "denied":
        raise Unavailable("Запрет уведомлений контрольного сайта не сохранился.")
    a.observe("exit-notification-before-exit", {"permission": "denied"})


def check_exit_notification(a, url, expected, label, number):
    try:
        permission = exit_notification_permission(a, url)
    except Unavailable as error:
        a.observe(label, {"permission": None, "reason": str(error)})
        return False
    a.observe(label, {"permission": permission})
    expect(permission == expected, "Разрешение уведомлений не соответствует выбранной очистке.", number)
    return True


def seed_exit_extension(a, url, directory):
    item = install_action_fixture(a, name=EXIT_EXTENSION_NAME, marker="Argon exit popup",
                                  directory=directory)
    if a.navigate(url):
        raise Unavailable("Не открыт сайт для закрепления контрольного расширения.")
    a.wait_web("document.visibilityState === 'visible' && document.readyState === 'complete'")
    set_pin(a, EXIT_EXTENSION_NAME, True, expectation=2)
    a.observe("exit-extension-before-exit", {"id": item["id"], "pinned": True})
    return item


def check_exit_extension(a, item):
    # Read the profile loaded by the real extensions manager after cold restart.
    # An empty list is observable, unlike a missing or unresponsive manager.
    original = a.evaluate("location.href")
    if not isinstance(original, str) or a.navigate("chrome://extensions/"):
        raise Unavailable("Не открыт менеджер для проверки расширения после выхода.")
    a.wait_web("location.href === 'chrome://extensions/' && document.readyState === 'complete' && "
               "typeof chrome.developerPrivate?.getExtensionsInfo === 'function'")
    entries = a.evaluate("new Promise(resolve => chrome.developerPrivate.getExtensionsInfo("
                         "{includeDisabled: true, includeTerminated: true}, entries => "
                         "resolve(chrome.runtime.lastError ? null : entries.map(({id,state}) => ({id,state})))))")
    if not isinstance(entries, list):
        raise Unavailable("Менеджер расширений не сообщил состояние профиля после выхода.")
    state = next((entry["state"] for entry in entries if entry["id"] == item["id"]), None)
    a.observe("exit-extension-after-exit", {"id": item["id"], "state": state})
    expect(state == "ENABLED", "Выход удалил или отключил контрольное расширение.", 2)
    if a.navigate(original):
        raise Unavailable("Не удалось вернуться к контрольному сайту после проверки расширения.")
    a.wait_web("document.visibilityState === 'visible' && document.readyState === 'complete'")
    set_pin(a, EXIT_EXTENSION_NAME, True, change=False, expectation=2)
    a.capture("exit-extension-pin-preserved")


def exit_matrix(a, selected, close_tabs, *, verify_cleanup_age=False):
    verify_download = len(selected) == len(DATA)
    verify_cleanup_age = verify_cleanup_age or verify_download
    if verify_download:
        path = DOWNLOAD_DIR / f"argon-exit-{uuid4().hex}.txt"
        extension_directory = f"argon-exit-extension-{uuid4().hex}"
        fixture_context = fixture(a, download_name=path.name)
        cleanup = preserving_cleanup(a, "exit-fixture-download",
                                     lambda: a.shell("rm", "-f", str(path)))
        extension_cleanup = preserving_cleanup(a, "exit-fixture-extension",
                                               lambda: a.shell("rm", "-rf", str(DOWNLOAD_DIR / extension_directory)))
    else:
        fixture_context, cleanup, extension_cleanup = fixture(a), nullcontext(), nullcontext()
    download_ready = False
    notification_ready = False
    extension_item = None
    age_qualified = False
    age_started = None
    age_verified = False
    with fixture_context as url, cleanup, extension_cleanup:
        a.step(1)
        exit_settings(a, selected, close_tabs)
        a.step(2)
        if verify_cleanup_age:
            a.browser_toolbar()
            seeded = seed_exit_profile(a, url, full=verify_download)
            a.use_tab(None)
        if verify_download:
            try:
                extension_item = seed_exit_extension(a, url, extension_directory)
            except (Unavailable, ExpectationFailed) as error:
                a.observe("exit-extension-setup-error", {"reason": str(error)})
                a.browser_toolbar()
                a.use_tab(None)
        background = seed_state(a, url)
        if verify_cleanup_age:
            try:
                set_short_manual_period(a, select=True)
                age_qualified = True
            except Unavailable as error:
                a.observe("exit-fixture-age-setup-error", {"reason": str(error)})
        history_before = tab_navigation(a)
        if history_before != {"current": url + "another", "previous": url}:
            raise Unavailable("Для контрольной вкладки не создан переход между двумя страницами.")
        initial_cache = seed_http_cache(a)
        if verify_cleanup_age:
            try:
                seed_exit_notification(a, url)
                notification_ready = True
            except Unavailable as error:
                a.observe("exit-notification-setup-error", {"reason": str(error)})
        if verify_download:
            try:
                saved = downloaded(a, lambda: a.web_click("#download"), path.name)
                download_ready = saved == str(path) and exit_download_matches(a, path)
            except Unavailable as error:
                a.observe("exit-download-setup-error", {"reason": str(error)})
            a.observe("exit-download-before-exit", {"verified": download_ready})
        check_private_session(a, True)
        if age_qualified:
            try:
                page = a.evaluate("({origin: performance.timeOrigin, now: Date.now()})")
                if not isinstance(page, dict) or not all(isinstance(page.get(key), (int, float))
                                                         for key in ("origin", "now")):
                    raise Unavailable("Не получено время синтетической вкладки.", reason="PRECONDITION")
                age_started = time.monotonic()
            except Unavailable as error:
                a.observe("exit-fixture-age-setup-error", {"reason": str(error)})
        a.key("KEYCODE_HOME")
        if age_started is not None:
            # Keep the original document while real time passes. Recreating the
            # page or changing the guest clock would invalidate the age check.
            remaining = EXIT_FIXTURE_AGE_SECONDS - (time.monotonic() - age_started)
            if remaining > 0:
                print(f"Ожидание возраста контрольных данных выхода: {remaining:.0f} с", flush=True)
                time.sleep(remaining)
                a.key("KEYCODE_WAKEUP")
                a.shell("wm", "dismiss-keyguard")
        a.launch()
        before = site_data(a)
        a.observe("site-data-before-exit", before)
        expect(before == CONTROL_DATA, "Сворачивание удалило контрольные данные.")
        if notification_ready:
            check_exit_notification(a, url, "denied", "exit-notification-after-background",
                                    2 if close_tabs else 1)
        check_history(a, True, before_exit=True)
        if age_started is not None:
            try:
                verify_exit_fixture_age(a, age_started, page["origin"], page["now"])
                set_short_manual_period(a)
                age_verified = True
            except Unavailable as error:
                a.observe("exit-fixture-age-unqualified", {"reason": str(error)})
        a.step(3)
        explicit_exit(a)
        tabs = after_launch(a)
        a.observe("restored-tabs", tabs)
        if close_tabs:
            expect_restored_home(a)
            a.capture("closed-session-start")
        titles = check_private_session(a, False)
        a.observe("regular-overview-after-exit", titles)
        restored = [tab for tab in tabs if tab["url"] == history_before["current"]]
        if close_tabs:
            expect(len(titles) == 1 and not restored, "Завершённая обычная сессия восстановила старые вкладки.")
        else:
            homes = [tab for tab in tabs if tab["url"] in HOME_TAB_URLS]
            expect(len(titles) == 2 and titles.count(FIXTURE_TITLE) == 1 and len(restored) == 1 and len(homes) == 1,
                   "Сеанс не восстановил две обычные вкладки и прежний адрес контрольной вкладки.")
            a.use_tab(restored[0]["id"])
            a.wait_web("document.readyState === 'complete' && document.visibilityState === 'visible'")
            history_after = tab_navigation(a)
            a.observe("restored-navigation-history", history_after)
            expect(history_after["current"] == history_before["current"],
                   "Изменился текущий адрес восстановленной контрольной вкладки.")
            previous = None if 0 in selected else history_before["previous"]
            expect(history_after["previous"] == previous,
                   "Сохранность предыдущего адреса не соответствует настройке очистки истории.")
        a.step(4)
        data_expectation = 2 if close_tabs else 1
        download_preserved = download_ready and check_preserved_exit_download(a, path, data_expectation)
        check_history(a, 0 not in selected, number=data_expectation)
        if restored:
            a.use_tab(restored[0]["id"])
        elif a.navigate(url):
            raise Unavailable("Не удалось открыть контрольный сайт после закрытия вкладок.")
        a.wait_web("document.title === 'Argon adapter exit fixture' && document.readyState === 'complete'")
        stored = 1 not in selected
        after = site_data(a)
        a.observe("site-data-after-exit", after)
        expect(after["cookie"] == stored, "Сохранность контрольной cookie после выхода не соответствует настройке.",
               data_expectation)
        expect(after["storage"] == stored, "Сохранность контрольной записи localStorage после выхода не соответствует настройке.",
               data_expectation)
        final_cache = cache_token(a)
        a.observe("cache-after-exit", final_cache)
        expect((final_cache != initial_cache) == (2 in selected),
               "Сохранность контрольного ответа HTTP не соответствует настройке очистки кэша.", data_expectation)
        notification_verified = notification_ready and check_exit_notification(
            a, url, "default" if verify_download else "denied", "exit-notification-after-exit", data_expectation)
        extension_verified = False
        if extension_item is not None:
            try:
                check_exit_extension(a, extension_item)
                extension_verified = True
            except Unavailable as error:
                a.observe("exit-extension-after-exit-error", {"reason": str(error)})
                a.browser_toolbar()
        if close_tabs:
            check_recent_tabs(a)
        native_new_tab(a)
        preserved_home(a, background)
        if verify_cleanup_age:
            verified = check_exit_profile(a, seeded, full=verify_download)
            checks = {
                "данные старше ручного периода": age_verified,
                "разрешение уведомлений": notification_verified,
                "тестовый пароль": "password" in verified,
            }
            if verify_download:
                checks.update({"автозаполнение": "autofill" in verified,
                               "сохранность файла": download_preserved,
                               "расширение и закрепление": extension_verified})
            a.observe("exit-data-checks", checks)
            missing = [label for label, done in checks.items() if not done]
            summary = "Проверены сеанс, оформление, история, cookie, localStorage и HTTP-кэш."
            if any(checks.values()):
                summary += " Подтверждены — " + ", ".join(label for label, done in checks.items() if done) + "."
            a.finish_step()
            if missing:
                raise Unavailable(summary + " Не подтверждены — " + ", ".join(missing) + ".",
                                  reason="PRECONDITION", passed_expectations=(1,) if verify_download else (2,))
            if verify_download:
                raise Unavailable(summary + " Нужен просмотр первых кадров Home.",
                                  reason="MANUAL_REVIEW", passed_expectations=(1, 2))
            return summary
        if close_tabs:
            return "Обычные и приватные вкладки закрыты, отмены и недавно закрытого сеанса нет. История, cookie и оформление сохранены."
        return "Обычная вкладка и её навигация восстановлены, приватный сеанс закрыт. История, cookie и кэш соответствуют выбору, новая вкладка сохранила оформление."


def exit_selective(a):
    return exit_matrix(a, {0, 1}, False, verify_cleanup_age=True)


def exit_keep(a):
    return exit_matrix(a, set(), False)


def exit_close(a):
    return exit_matrix(a, set(), True)


def exit_all(a):
    return exit_matrix(a, set(range(len(DATA))), True)


def exit_active_home(a):
    pending = []
    with fixture(a) as url:
        a.step(1)
        for selected in (set(), {0, 1, 2}):
            if selected:
                a.prepare()
            exit_settings(a, selected, False)
            a.browser_toolbar()
            position = record_toolbar_position(a, a.run.toolbar_position, pending)
            a.step(2)
            background = seed_state(a, url)
            before_cache = seed_http_cache(a)
            check_history(a, True, before_exit=True)
            before_tabs = a.tabs()
            active = next((tab for tab in before_tabs if tab["id"] == a.target), None)
            previous_home = next((tab for tab in before_tabs if tab["url"] in HOME_TAB_URLS), None)
            if active is None or active["url"] != url + "another" or previous_home is None:
                raise Unavailable("До выхода не подтверждены обе обычные вкладки.")
            activate_tab(a, previous_home)
            if a.navigate(url + "another"):
                raise Unavailable("Не удалось оставить контрольный сайт в отдельной вкладке.")
            a.wait_web("location.pathname === '/another' && document.title === 'Argon adapter exit fixture'")
            activate_tab(a, active)
            reference = home_toolbar_reference(a, f"exit-active-{len(selected)}-control", position)
            a.tap(resource="home_button")
            a.wait_web(HOME_READY)
            record_home_toolbar(a, reference, f"exit-active-{len(selected)}-before-toolbar", pending)
            a.observe("active-before-background-" + str(len(selected)), background)
            a.observe("active-before-exit-" + str(len(selected)), a.tabs())
            a.step(3)
            explicit_exit(a, keyboard=True)
            # Inspect the original visible restored document before requiring
            # a native toolbar; its startup is the subject of this case.
            tabs = after_launch(a, require_toolbar=False)
            a.observe("active-restored-tabs-" + str(len(selected)), tabs)
            # DevTools can list the background site first after restarting the app.
            # Inspect the original active CDP ID even if its reported URL changed.
            a.use_tab(active["id"])
            expect_restored_home(a)
            a.capture("active-restored-home-" + str(len(selected)))
            tabs = a.tabs()
            if not any(tab["id"] == active["id"] for tab in tabs):
                raise Unavailable("Android DevTools не подтвердил список вкладок после готовности главной.")
            sites = [tab for tab in tabs if tab["url"] == url + "another"]
            duplicate_home = any(tab["id"] != active["id"] and tab["url"] in HOME_TAB_URLS for tab in tabs)
            expect(len(tabs) == 2 and not duplicate_home,
                   "При восстановлении сеанса не сохранились две обычные вкладки с одной главной.")
            expect(len(sites) == 1 and sites[0]["id"] == previous_home["id"],
                   "При восстановлении активной главной изменилась вкладка контрольного сайта.", 3)
            a.step(4)
            record_home_toolbar(a, reference, f"exit-active-{len(selected)}-restored-toolbar", pending)
            preserved_home(a, background, f"restored-home-settings-{len(selected)}")
            a.wait_web("!!document.querySelector('#search-input:not(:disabled)')?.getClientRects().length")
            check_history(a, not selected, number=3)
            activate_tab(a, sites[0])
            a.wait_web("location.pathname === '/another' && document.title === 'Argon adapter exit fixture' && "
                       "document.readyState === 'complete' && document.visibilityState === 'visible'")
            data = site_data(a)
            a.observe("active-restored-site-data-" + str(len(selected)), data)
            expected = not selected
            expect(data == {"cookie": expected, "storage": expected},
                   "Данные контрольного сайта после восстановления главной не соответствуют настройке.", 3)
            final_cache = cache_token(a)
            a.observe("active-restored-site-cache-" + str(len(selected)), {"before": before_cache, "after": final_cache})
            expect((final_cache == before_cache) == expected,
                   "Сохранность кэша после восстановления главной не соответствует настройке.", 3)
            reference = home_toolbar_reference(a, f"exit-active-{len(selected)}-site-control", position)
            activate_tab(a, {"id": active["id"]})
            a.wait_web(HOME_READY)
            record_home_toolbar(a, reference, f"exit-active-{len(selected)}-switched-toolbar", pending)
            native_new_tab(a)
            a.wait_web(HOME_READY)
            record_home_toolbar(a, reference, f"exit-active-{len(selected)}-new-toolbar", pending)
    a.finish_step()
    if pending:
        raise Unavailable("; ".join(pending) + " Первые кадры требуют сверки видео.", reason="PRECONDITION")
    raise Unavailable("В обоих вариантах проверены активная и новая домашние вкладки, история, cookie, "
                      "localStorage и кэш. Переход от заставки к WebUI и отсутствие вспышки требуют сверки видео.",
                      reason="MANUAL_REVIEW")


def exit_background_only(a):
    with fixture(a) as url:
        a.step(1)
        exit_settings(a, set(range(len(DATA))), True)
        background = seed_state(a, url)
        before = site_data(a)
        if before != CONTROL_DATA:
            raise Unavailable("Перед сворачиванием не подтверждены контрольные данные.")
        initial_cache = seed_http_cache(a)
        control_tab = a.target
        initial_tabs = a.tabs()
        control = next((tab for tab in initial_tabs if tab["id"] == control_tab), None)
        home = next((tab for tab in initial_tabs if tab["url"] in HOME_TAB_URLS), None)
        private = next((tab for tab in initial_tabs if tab["url"] == "chrome-native://newtab/"
                        and re.fullmatch(PRIVATE_TAB_LABEL, tab["title"], re.IGNORECASE)), None)
        if control is None or home is None or private is None:
            raise Unavailable("Перед сворачиванием не подтверждены обе обычные и приватная вкладки.")
        initial_ids = {control_tab, home["id"], private["id"]}
        navigation = tab_navigation(a)
        if navigation != {"current": url + "another", "previous": url}:
            raise Unavailable("Перед сворачиванием не подтверждён переход между контрольными страницами.")

        def verify_background_state(action):
            ids = {tab["id"] for tab in a.tabs()}
            expect(initial_ids <= ids, f"{action} закрыло одну из контрольных вкладок.")
            a.use_tab(control_tab)
            a.wait_web("location.pathname === '/another' && document.visibilityState === 'visible'")
            expect(tab_navigation(a) == navigation, f"{action} изменило историю переходов контрольной вкладки.")
            expect(site_data(a) == before, f"{action} удалило контрольные данные.")
            expect(cache_token(a) == initial_cache, f"{action} очистило контрольный HTTP-кэш.")

        a.step(2)
        a.tap_node(central_argon_task(a, system_overview(a)))
        a.find(r"Customize and control .*|Настройка и управление .*", resource="menu_button")
        verify_background_state("Сворачивание")
        a.step(3)
        a.key("KEYCODE_SLEEP")
        time.sleep(2)
        power_state = a.shell("dumpsys", "power")
        slept = re.search(r"mWakefulness=(?:Asleep|Dozing)\b", power_state) is not None
        a.observe("screen-off-confirmed", slept)
        a.key("KEYCODE_WAKEUP")
        a.shell("wm", "dismiss-keyguard")
        a.find(resource="menu_button")
        verify_background_state("Выключение экрана")
        a.step(4)
        check_history(a, True, before_exit=True)
        activate_tab(a, home)
        preserved_home(a, background, "home-after-background", number=1)
        activate_tab(a, control)
        explicit_exit(a)
        tabs = after_launch(a)
        titles = check_private_session(a, False, number=2)
        expect(len(titles) == 1 and not any(tab["url"].startswith(url) for tab in tabs),
               "Явный выход не закрыл обычный сеанс.", 2)
        expect_restored_home(a, 2)
        check_history(a, False, number=2)
        if a.navigate(url):
            raise Unavailable("Не удалось открыть контрольный сайт после явного выхода.")
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        expect(site_data(a) == {"cookie": False, "storage": False},
               "Контрольные данные сохранились после явного Выхода.", 2)
        expect(cache_token(a) != initial_cache, "Контрольный HTTP-кэш сохранился после явного Выхода.", 2)
        native_new_tab(a)
        preserved_home(a, background)
        if not slept:
            raise Unavailable("Сворачивание и явный выход проверены. Устройство не подтвердило выключение экрана.",
                              reason="PRECONDITION")
    return "Сворачивание и выключение экрана сохранили данные. Явный Выход закрыл вкладки и очистил контрольные данные."


def exit_journal_container():
    container = os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER", "")
    return container if re.fullmatch(r"[a-f0-9]{64}", container) else ""


def parse_exit_journal(raw):
    """Parse strictly typed ArgonExitStore fields without exposing unrelated prefs."""
    if not raw or not raw.strip():
        return None
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        return None
    if root.tag != "map":
        return None
    tracked_bools = {"pending", "explicit_exit", "snapshot_close_tabs"}
    tracked_ints = {"journal_version", "snapshot_types"}
    tracked = tracked_bools | tracked_ints
    seen = set()
    values = {key: None for key in tracked}
    for node in root:
        name = node.attrib.get("name")
        if name not in tracked:
            continue
        if name in seen:
            return None
        seen.add(name)
        if node.tag == "boolean" and name in tracked_bools:
            raw_val = node.attrib.get("value")
            if raw_val not in {"true", "false"}:
                return None
            values[name] = raw_val == "true"
        elif node.tag == "int" and name in tracked_ints:
            try:
                values[name] = int(node.attrib.get("value", ""))
            except ValueError:
                return None
        else:
            return None
    return values


def is_clean_initial_exit_journal(state):
    """Accept an idle ArgonExitStore, including manualOpen() before the first exit."""
    if state is None:
        return False
    # pending() defaults to false. manualOpen() writes explicit_exit=false
    # even before begin() has ever written a journal (observed on both toolbars).
    # complete() clears the snapshot but retains journal_version=1.
    if state["snapshot_types"] is not None or state["snapshot_close_tabs"] is not None:
        return False
    if state["pending"] is None:
        return state["explicit_exit"] in (None, False) and state["journal_version"] is None
    return (state["pending"] is False
            and state["explicit_exit"] is False
            and state["journal_version"] == 1)


def read_exit_journal(container):
    try:
        result = subprocess.run(
            ["docker", "exec", container, "/system/bin/cat", EXIT_JOURNAL_PATH],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return parse_exit_journal(result.stdout)


def stop_remote_watcher(container, remote_pid, watcher, token=None):
    killed_remote = False
    if remote_pid is not None and watcher.poll() is None:
        try:
            if token:
                verify_and_kill = (
                    'pid="$1"; tok="$2"; '
                    r'if tr "\000" " " < "/proc/$pid/cmdline" 2>/dev/null | grep -Fq -- "$tok"; then '
                    'kill -KILL "$pid"; else exit 3; fi'
                )
                result = subprocess.run(
                    ["docker", "exec", container, "/system/bin/sh", "-c",
                     verify_and_kill, "argon-exit-stop", str(remote_pid), token],
                    capture_output=True, timeout=5, check=False,
                )
            else:
                result = subprocess.run(
                    ["docker", "exec", container, "/system/bin/kill", "-KILL", str(remote_pid)],
                    capture_output=True, timeout=5, check=False,
                )
            killed_remote = result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            killed_remote = False
    if watcher.poll() is None:
        watcher.kill()
        with suppress(subprocess.TimeoutExpired):
            watcher.wait(timeout=5)
    return killed_remote


class ExitInterruptWatcher:
    """Single-consumer stdout reader for the entire watcher lifecycle."""

    def __init__(self, process, token):
        self.process = process
        self.token = token
        self.remote_pid = None
        self.ready = False
        self._lines = Queue()
        self._reader = Thread(target=self._pump_stdout, daemon=True)
        self._reader.start()

    def _pump_stdout(self):
        try:
            for line in self.process.stdout:
                self._lines.put(line)
        finally:
            self._lines.put(None)

    def wait_ready(self, timeout=5.0):
        saw_ready = False
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                line = self._lines.get(timeout=remaining)
            except Empty:
                break
            if line is None:
                break
            text = line.strip()
            if text.startswith("PID="):
                try:
                    candidate = int(text.removeprefix("PID="))
                    if candidate > 0:
                        self.remote_pid = candidate
                except ValueError:
                    break
            elif text == "READY":
                saw_ready = True
                break
        self.ready = saw_ready and self.remote_pid is not None and self.remote_pid > 0
        return self.ready

    def wait_result(self, timeout=20.0):
        last = None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "TIMEOUT"
            try:
                line = self._lines.get(timeout=remaining)
            except Empty:
                return "TIMEOUT"
            if line is None:
                break
            text = line.strip()
            if text:
                last = text
        with suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=5)
        return last or "EMPTY"


def start_exit_interrupt_watcher(container, app_pid, ready_timeout=5.0):
    token = uuid4().hex
    script = (
        'path="$1"; pid="$2"; _tok="$3"; '
        'echo "PID=$$"; echo READY; '
        'i=0; while [ "$i" -lt 750 ]; do '
        'if grep -q \'name="pending" value="true"\' "$path" 2>/dev/null; then '
        'kill -9 "$pid" 2>/dev/null && echo KILLED || echo MISS; exit 0; '
        'fi; i=$((i + 1)); sleep 0.02; done; echo TIMEOUT'
    )
    process = subprocess.Popen(
        ["docker", "exec", container, "/system/bin/sh", "-c", script,
         "argon-exit-watch", EXIT_JOURNAL_PATH, str(app_pid), token],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
    )
    watcher = ExitInterruptWatcher(process, token)
    if not watcher.wait_ready(timeout=ready_timeout):
        stop_remote_watcher(container, watcher.remote_pid, watcher.process, watcher.token)
    return watcher


def wait_exit_journal_settled(container, timeout=30):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        state = read_exit_journal(container)
        last = state
        if state is not None and state["pending"] is False:
            return state
        time.sleep(0.25)
    return last


def exit_process_state(container, app_pid):
    """Distinguish ALIVE, GONE and UNKNOWN; docker errors never count as GONE."""
    script = (
        # SIGKILL can race process teardown. Require a working procfs and
        # two absent samples in the same container before reporting GONE.
        'i=0; absent=0; state=UNKNOWN; while [ "$i" -lt 20 ]; do '
        '[ -r /proc/self/stat ] && [ -r /proc/1/stat ] || exit 1; '
        'if [ ! -e "/proc/$1" ]; then '
        '  [ "$absent" = 1 ] && { echo GONE; exit 0; }; absent=1; state=UNKNOWN; '
        'else absent=0; if kill -0 "$1" 2>/dev/null; then state=ALIVE; else state=UNKNOWN; fi; fi; '
        'i=$((i + 1)); sleep 0.1 || exit 1; done; echo "$state"'
    )
    try:
        result = subprocess.run(
            ["docker", "exec", container, "/system/bin/sh", "-c", script,
             "argon-exit-pid", str(app_pid)],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "UNKNOWN"
    if result.returncode != 0:
        return "UNKNOWN"
    state = result.stdout.strip()
    return state if state in {"ALIVE", "GONE", "UNKNOWN"} else "UNKNOWN"


def write_exit_journal_report(a, report):
    (a.folder / "exit-interrupted-journal.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )


def valid_exit_action(node):
    return node is not None and node.get("package") == APP and node.get("enabled") == "true" and bool(bounds(node))


def fresh_exit_action(a):
    """Read one bounded, current app-menu dump after the watcher is armed."""
    try:
        # The watcher's window is short. Do not retry UIAutomator or scroll
        # while it is active, and never fall back to the pre-READY coordinates.
        a.shell("rm", "-f", a.remote, timeout=2)
        a.shell("uiautomator", "dump", a.remote, timeout=5)
        raw = a.adb("exec-out", "cat", a.remote, timeout=2)
        tree = ElementTree.fromstring(raw)
    except (Unavailable, ElementTree.ParseError, ValueError) as error:
        raise Unavailable("Не подтверждено свежее меню выхода после READY.", reason="PRECONDITION") from error
    if tree.tag != "hierarchy":
        raise Unavailable("Не подтверждено свежее меню выхода после READY.", reason="PRECONDITION")
    (a.folder / "screen.xml").write_bytes(raw)
    menus = [node for node in a.matches(tree, resource="app_menu_list") if node.get("package") == APP]
    actions = [node for menu in menus for node in a.matches(menu, r"Exit|Выход")
               if valid_exit_action(node)]
    if len(menus) != 1 or len(actions) != 1:
        raise Unavailable("После READY не подтверждён единственный видимый пункт выхода.", reason="PRECONDITION")
    return actions[0]


def connect_recovered_home(a):
    # Android can recreate the killed task before am start. Completing the
    # pending exit then finishes that Activity and leaves the launcher visible.
    try:
        a.tabs()
    except Unavailable:
        if exit_window_tasks(a) or not a.process_id():
            raise
        activities = a.shell("dumpsys", "activity", "activities")
        if not any("ResumedActivity:" in line and "com.android.launcher3/" in line
                   for line in activities.splitlines()):
            raise
        a.disconnect_devtools()
        after_launch(a, require_toolbar=False)


def verify_recovered_home(a, url):
    # With close-tabs disabled the seeded control page may remain foreground.
    # A suspended Home renderer cannot answer Runtime.evaluate until selected.
    try:
        tabs = a.tabs()
        a.observe("interrupted-recovered-tabs", tabs)
        homes = [tab for tab in tabs if tab["url"] in HOME_TAB_URLS]
        if len(tabs) == 2 and len(homes) == 1 and any(tab["url"] == url + "another" for tab in tabs):
            activate_tab(a, homes[0])
        expect_restored_home(a)
    except Unavailable:
        # Recovery can replace the initial DevTools target after listing it.
        wait_foreground_document(a, "chrome://argon/", HOME_READY,
                                 label="interrupted-restored-home")


@contextmanager
def blocked_journal_write(container):
    # SharedPreferences replaces the XML via rename. Restrict its parent only
    # during the second Exit in the disposable worker, never edit the journal.
    if not container or container != exit_journal_container():
        raise Unavailable("Не подтверждён изолированный контейнер для проверки отказа записи.")
    directory = str(PurePosixPath(EXIT_JOURNAL_PATH).parent)

    def invoke(tool, *args):
        try:
            return subprocess.run(
                ["docker", "exec", container, "/system/bin/" + tool, *args, directory],
                capture_output=True, text=True, timeout=8, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError) as error:
            raise Unavailable("Не удалось проверить или изменить режим каталога журнала.") from error

    if invoke("stat", "-c", "%F") != "directory":
        raise Unavailable("Не подтверждён каталог настроек Argon Test.")
    mode = invoke("stat", "-c", "%a")
    if not re.fullmatch(r"[0-7]{3,4}", mode) or not int(mode, 8) & 0o200:
        raise Unavailable("Не подтверждён исходный режим каталога журнала.")
    try:
        invoke("chmod", "a-w")
        if invoke("stat", "-c", "%a") != format(int(mode, 8) & ~0o222, "o"):
            raise Unavailable("Не подтверждена блокировка записи журнала.")
        yield
    finally:
        invoke("chmod", mode)
        if invoke("stat", "-c", "%a") != mode:
            raise Unavailable("Не восстановлены права каталога журнала.")


def verify_exit_retry(a, container, url):
    ready = f"document.title === '{FIXTURE_TITLE}'"
    if a.navigate(url):
        raise Unavailable("Не открылась контрольная страница перед проверкой повтора.")
    a.wait_web(ready)
    a.web_click("#data")
    if site_data(a) != CONTROL_DATA:
        raise Unavailable("Не подготовлены данные для повторной очистки.")
    before = read_exit_journal(container)
    if not before or before["pending"] is not False or before["explicit_exit"] is not False:
        raise Unavailable("Не подтверждено завершение предыдущей очистки.")
    a.open_menu()
    action = a.find(r"Exit|Выход", scroll=True)
    pid = a.process_id()
    if not valid_exit_action(action) or not re.fullmatch(r"[1-9][0-9]*", pid):
        raise Unavailable("Не подтверждены процесс и действие выхода перед отказом записи.")
    with blocked_journal_write(container):
        a.tap_node(action)
        message = a.find(r"The cleanup journal could not be saved or read\..*|"
                         r"Не удалось сохранить или прочитать журнал очистки\..*")
        if message.get("package") != APP:
            raise Unavailable("Не подтверждено сообщение Argon об ошибке записи.")
    a.capture("exit-journal-save-failed")
    unchanged = read_exit_journal(container)
    if unchanged is None:
        raise Unavailable("После ошибки журнал недоступен.")
    expect(unchanged == before and a.process_id() == pid,
           "Отказ записи изменил журнал или завершил браузер.", 2)
    expect(site_data(a) == CONTROL_DATA, "Данные удалены до успешной записи журнала.", 2)
    retry = a.find(r"Retry|Повторить", kind="Button")
    if not valid_exit_action(retry):
        raise Unavailable("Не подтверждена доступная кнопка повтора Argon.")
    a.tap_node(retry)
    a.disconnect_devtools()
    a.wait_process_replaced(pid)
    done = read_exit_journal(container)
    if not done:
        raise Unavailable("Не удалось прочитать журнал после повтора.")
    expect(done["pending"] is False and done["explicit_exit"] is True
           and done["snapshot_types"] is None and done["snapshot_close_tabs"] is None,
           "Повтор не завершил явную очистку.", 2)
    a.launch()
    a.open(url)
    wait_foreground_document(a, url, ready, label="exit-retry-control")
    expect(site_data(a) == {"cookie": False, "storage": False},
           "Повтор не удалил контрольные данные.", 2)
    a.capture("exit-retry-complete")


def exit_interrupted(a):
    with fixture(a) as url:
        a.step(1)
        exit_settings(a, {0, 1}, False)
        background = seed_state(a, url)
        a.capture("ready-for-interrupted-exit")
        container = exit_journal_container()
        before = read_exit_journal(container) if container else None
        if container and before is not None:
            report = {
                "before_exit": before,
                "after_kill": None,
                "after_recovery": None,
                "ready_confirmed": False,
                "app_pid_state": None,
                "watcher_result": None,
                "exit_action_error": None,
                "tap_error_pid_state": None,
                "cleanup_killed_remote": False,
            }
            try:
                if not is_clean_initial_exit_journal(before):
                    raise Unavailable("Не подтверждено исходное состояние журнала очистки.",
                                      reason="PRECONDITION")
                if site_data(a) != CONTROL_DATA:
                    raise Unavailable("Перед прерванной очисткой не подтверждены контрольные данные.")
                # Resolve the menu action before arming the time-limited watcher.
                # Android.process_id() returns the stripped pidof output, not int;
                # refuse zero/multiple PIDs rather than selecting one arbitrarily.
                try:
                    a.open_menu()
                    exit_action = a.find(r"Exit|Выход", scroll=True, required=False)
                    if not valid_exit_action(exit_action):
                        raise Unavailable("Не подтверждён штатный пункт явного выхода Argon.",
                                          reason="PRECONDITION")
                except Unavailable as error:
                    report["exit_action_error"] = str(error)
                    raise Unavailable("Не подтверждён штатный пункт явного выхода Argon.",
                                      reason="PRECONDITION") from error
                pid_text = a.process_id()
                if not isinstance(pid_text, str) or not re.fullmatch(r"[1-9][0-9]*", pid_text):
                    raise Unavailable("Не удалось определить единственный PID процесса Argon перед прерыванием очистки.",
                                      reason="PRECONDITION")
                app_pid = int(pid_text)
                a.step(2)
                watcher = start_exit_interrupt_watcher(container, app_pid)
                report["ready_confirmed"] = watcher.ready
                if not watcher.ready:
                    a.observe("exit-journal-availability", {
                        "profile_readable": True, "candidate_found": True,
                        "watcher_ready": False, "interrupt_signal": False,
                    })
                    raise Unavailable("Наблюдатель журнала очистки не подтвердил готовность (READY и PID).",
                                      reason="PRECONDITION")
                try:
                    try:
                        exit_action = fresh_exit_action(a)
                        if a.shell("pidof", APP, timeout=2).strip() != pid_text:
                            raise Unavailable("Процесс Argon сменился до нажатия выхода.",
                                              reason="PRECONDITION")
                        if watcher.process.poll() is not None:
                            raise Unavailable("Наблюдатель завершился до нажатия выхода.",
                                              reason="PRECONDITION")
                    except Unavailable as error:
                        report["exit_action_error"] = str(error)
                        raise Unavailable("Не подтверждён актуальный пункт выхода после READY.",
                                          reason="PRECONDITION") from error
                    try:
                        a.tap_node(exit_action)
                    except Unavailable as error:
                        report["exit_action_error"] = str(error)
                        state = exit_process_state(container, app_pid)
                        report["tap_error_pid_state"] = state
                        if state != "GONE":
                            raise Unavailable("Не подтверждено нажатие выхода; процесс не подтверждён как завершённый.",
                                              reason="PRECONDITION") from error
                    # Even a GONE result may be unrelated to the requested
                    # exit; KILLED + pending journal are still mandatory.
                    watcher_result = watcher.wait_result(timeout=20)
                finally:
                    report["cleanup_killed_remote"] = stop_remote_watcher(
                        container, watcher.remote_pid, watcher.process, watcher.token
                    )
                report["watcher_result"] = watcher_result
                killed = watcher_result == "KILLED"
                pid_state = exit_process_state(container, app_pid) if killed else "UNKNOWN"
                report["app_pid_state"] = pid_state
                app_terminated = pid_state == "GONE"
                after_kill = read_exit_journal(container)
                report["after_kill"] = after_kill
                pending_after_kill = after_kill is not None and after_kill["pending"] is True
                a.observe("exit-journal-availability", {
                    "profile_readable": True,
                    "candidate_found": True,
                    "watcher_ready": True,
                    "interrupt_signal": killed,
                    "app_pid_state": pid_state,
                    "pending_after_kill": pending_after_kill,
                })
                if not killed or not app_terminated or not pending_after_kill:
                    raise Unavailable(
                        "Не подтверждено прерывание основного процесса после записи pending=true в журнале очистки.",
                        reason="PRECONDITION",
                    )
                expect(after_kill["journal_version"] == 1
                       and after_kill["explicit_exit"] is True
                       and after_kill["snapshot_types"] == EXIT_INTERRUPTED_TYPES
                       and after_kill["snapshot_close_tabs"] is False,
                       "Снимок журнала прерванной очистки не соответствует выбранным настройкам.", 1)
                a.step(3)
                a.disconnect_devtools()
                a.launch()
                settled = wait_exit_journal_settled(container, timeout=30)
                report["after_recovery"] = settled
                expect(settled is not None and settled["pending"] is False,
                       "Незавершённая очистка не завершилась после повторного запуска.", 1)
                connect_recovered_home(a)
                verify_recovered_home(a, url)
                preserved_home(a, background, "interrupted-restored-home")
                check_history(a, False)
                if a.navigate(url):
                    raise Unavailable("Не удалось открыть контрольный сайт после восстановления очистки.")
                a.wait_web(f"document.title === '{FIXTURE_TITLE}'")
                expect(site_data(a) == {"cookie": False, "storage": False},
                       "Контрольные cookie или данные сайта сохранились после восстановления очистки.", 2)
                native_new_tab(a)
                a.wait_web(HOME_READY)
                a.capture("interrupted-recovery-complete")
                a.step(4)
                verify_exit_retry(a, container, url)
                return "Подтверждены прерывание, снимок, восстановление, отказ записи и повтор очистки."
            finally:
                write_exit_journal_report(a, report)
        try:
            marker = a.shell("run-as", APP, "ls", "shared_prefs")
        except Unavailable as error:
            a.observe("exit-journal-availability", {"profile_readable": False, "interrupt_signal": False})
            raise Unavailable("Подписанный APK не позволяет наблюдать запись журнала прерванной очистки.",
                              reason="PRECONDITION") from error
        candidate = bool(re.search(r"argon.*exit", marker, re.IGNORECASE))
        a.observe("exit-journal-availability", {"profile_readable": True, "candidate_found": candidate,
                                                 "interrupt_signal": False})
        if not candidate:
            raise Unavailable("На подписанном APK недоступна наблюдаемая точка записи журнала прерванной очистки.",
                              reason="PRECONDITION")
        a.step(2)
        raise Unavailable("Файлы профиля видны, но не подтверждён сигнал между записью журнала и завершением очистки.",
                          reason="PRECONDITION")


def exit_window_tasks(a):
    """Read native tabbed tasks and their attached ActivityRecords on Android 15."""
    activity_dump = a.shell("dumpsys", "activity", "-a", "activities")
    task_pattern = re.compile(
        r"^\s*(?:\*\s*)?Task\{\S+ #(\d+) [^\n]*?\bvisible=(true|false) "
        r"visibleRequested=(true|false) mode=([^\s}]+)",
        re.MULTILINE,
    )
    tasks = {
        int(task): {"visible": visible == "true", "visible_requested": requested == "true", "mode": mode}
        for task, visible, requested, mode in task_pattern.findall(activity_dump)
    }
    if not tasks:
        raise Unavailable("Android не сообщил идентификаторы и видимость активных задач.", reason="PRECONDITION")
    history = re.split(r"^\s*(?:\*\s*)?Hist\s+#\d+:\s*", activity_dump, flags=re.MULTILINE)
    # Android retains the Main launcher alias in ActivityRecord, even when
    # the instance is ChromeTabbedActivity. Ignore dispatcher and settings.
    tabbed_activity = r"((?:[\w.]*\.)?ChromeTabbedActivity2?|com\.google\.android\.apps\.chrome\.Main)"
    activity_pattern = re.compile(
        rf"ActivityRecord\{{\S+ u\d+ {re.escape(APP)}/{tabbed_activity} t(\d+)\}}"
    )
    browser_tasks = {}
    for record in history[1:]:
        header, _, details = record.partition("\n")
        activity = activity_pattern.fullmatch(header.strip())
        if activity is None:
            continue
        component, task_id = activity.groups()
        task = int(task_id)
        if task not in tasks:
            raise Unavailable("Не подтверждена видимость штатной задачи Argon.", reason="PRECONDITION")
        state = re.search(r"^\s*state=([A-Z_]+)\b[^\n]*\bfinishing=false\b", details, re.MULTILINE)
        lifecycle = state[1] if state is not None else None
        attached = bool(re.search(r"^\s*app=ProcessRecord\{", details, re.MULTILINE))
        live = attached and lifecycle in {"RESUMED", "PAUSING", "PAUSED", "STOPPING", "STOPPED"}
        # A task can contain several activity records. Prefer a resumed
        # record, then a live background record, over detached history.
        current = browser_tasks.get(task)
        if current is None or (live and not current["live"]) or (live and lifecycle == "RESUMED"):
            browser_tasks[task] = {**tasks[task], "activity": component, "state": lifecycle, "live": live}
    return browser_tasks


def exit_window_foreground(state):
    return state["live"] and state["state"] == "RESUMED" and state["visible"] and state["visible_requested"]


def wait_original_exit_window(a, label, *, expected=None):
    deadline = time.monotonic() + 12
    samples = []
    while True:
        tasks = exit_window_tasks(a)
        foreground = [task for task, state in tasks.items() if exit_window_foreground(state)]
        samples.append(tasks)
        if len(foreground) == 1 and (expected is None or foreground[0] == expected):
            a.observe(label, {"task": foreground[0], "samples": samples})
            return foreground[0], tasks
        if time.monotonic() >= deadline:
            a.observe(label, {"expected": expected, "samples": samples})
            a.capture(label + "-unqualified")
            raise Unavailable("Не подтверждено исходное видимое и активное окно Argon.",
                              reason="PRECONDITION")
        time.sleep(0.35)


def wait_second_exit_window(a, original, before):
    deadline = time.monotonic() + 12
    while True:
        tasks = exit_window_tasks(a)
        candidates = [task for task in tasks.keys() - before.keys() if exit_window_foreground(tasks[task])]
        if tasks.get(original, {}).get("live") and len(candidates) == 1:
            a.observe("exit-windows-opened", tasks)
            return candidates[0]
        if time.monotonic() >= deadline:
            a.observe("exit-windows-unqualified", tasks)
            a.capture("exit-windows-unqualified")
            raise Unavailable("Android не подтвердил два живых штатных окна и видимость второго окна Argon.",
                              reason="PRECONDITION")
        time.sleep(0.35)


def restart_evidence(a, pid):
    """Keep only the matching process launch reason and Chromium task IDs."""
    result = {"pid": pid}
    if not pid.isdecimal():
        return result
    with suppress(Unavailable, OSError):
        starts = a.shell("logcat", "-b", "events", "-d", "-t", "100", "-s", "am_proc_start:I",
                         timeout=5)
        entry = re.search(r"\[\d+," + pid + "," + r"\d+," + re.escape(APP)
                          + r",([a-zA-Z_-]+),([^\]]*)\]", starts)
        if entry:
            result["launch_reason"] = entry[1]
            result["background_job_service"] = "BackgroundTaskJobService" in entry[2]
        messages = a.shell("logcat", "-d", "-t", "100", "--pid=" + pid, "-s", "cr_BkgrdTaskJS:W",
                           timeout=5)
        result["job_ids"] = re.findall(r"Starting background task \(jobId=(\d+)\)", messages)
    return result


def verify_exit_windows_closed(a, original, second):
    # Explicit Exit may replace the old PID. A replacement still violates the
    # no-autostart expectation, even before a window becomes visible.
    started = time.monotonic()
    samples = []
    observation = {"expected_closed_tasks": [original, second], "samples": samples}
    try:
        while True:
            tasks = exit_window_tasks(a)
            pid = a.process_id()
            elapsed = time.monotonic() - started
            samples.append({"elapsed_seconds": elapsed, "tasks": tasks, "process_present": bool(pid)})
            active = any(state["live"] or state["visible"] or state["visible_requested"] for state in tasks.values())
            if pid:
                observation["process"] = restart_evidence(a, pid)
            expect(not active, "После явного выхода окно Argon осталось активным.")
            expect(not pid, "После явного выхода процесс запустился сам до открытия браузера.", 2)
            if elapsed >= 2:
                break
            time.sleep(0.35)
    except Exception:
        # A diagnostic write failure cannot replace the original observation.
        with suppress(OSError):
            a.observe("exit-windows-after-exit", observation)
        raise
    a.observe("exit-windows-after-exit", observation)


def exit_window_display(a):
    return {name: a.shell("wm", name).strip() for name in ("size", "density")}


def verify_exit_window_display_restored(a, before):
    after = exit_window_display(a)
    a.observe("exit-windows-display-restoration", {"before": before, "after": after})
    if after != before:
        raise Unavailable("Не восстановлены размер и плотность экрана после проверки окон.")


def open_transfer_page(a, url):
    if a.navigate(url):
        raise Unavailable("Не открылась страница контрольной загрузки.")
    a.wait_web(f"location.href === {json.dumps(url)} && document.visibilityState === 'visible' && "
               "document.readyState === 'complete' && !!document.querySelector('#slow-download')")


def start_exit_background_audio(a, port, target, url):
    a.use_tab(target)
    open_media(a, port, FIRST_HOST)
    media_url = json.dumps(f"https://{FIRST_HOST}:{port}/media")
    a.wait_web(f"location.href === {media_url} && document.hasFocus()")
    foreground = native_new_tab(a)
    try:
        # Commit a regular web document instead of leaving native Home on top.
        open_transfer_page(a, url)
        # Argon intentionally keeps a permitted player's WebContents VISIBLE.
        # Verify focus transfer between the two native tabs instead.
        if foreground == target:
            raise Unavailable("Не подтверждена отдельная вкладка загрузки.")
        a.wait_web("document.hasFocus()")
        a.use_tab(target)
        background = f"location.href === {media_url} && !document.hasFocus()"
        a.wait_web(background)
        before = media_state(a)
        time.sleep(2)
        after = media_state(a)
        sessions = browser_media_session_states(a.shell("dumpsys", "media_session"))
        unfocused = a.evaluate(background)
        a.use_tab(foreground)
        focused = a.evaluate(f"location.href === {json.dumps(url)} && document.hasFocus()")
        a.observe("exit-windows-media-before-exit", {"before": before, "after": after, "sessions": sessions,
                                                     "media_unfocused": unfocused, "download_focused": focused})
        if (not unfocused or not focused or not before or not after or before["paused"] or after["paused"]
                or before["muted"] or after["muted"] or not moves(before, after) or 3 not in sessions):
            raise Unavailable("Не подтверждено активное фоновое аудио перед выходом.", reason="PRECONDITION")
    finally:
        a.use_tab(foreground)


def verify_exit_audio_stopped(a):
    sessions = browser_media_session_states(a.shell("dumpsys", "media_session"))
    a.observe("exit-windows-media-after-exit", {"sessions": sessions})
    expect(3 not in sessions, "После выхода системная медиасессия Argon продолжила воспроизведение.")


def verify_exit_media_rule(a):
    settings_page(a, "media")
    enabled = switch_control(a, EXIT_MEDIA_ENABLED)[1].get("checked")
    rule = a.find(re.escape(FIRST_HOST), scroll=True, required=False)
    expect(enabled == "true" and rule is not None, "Выход изменил настройки фонового воспроизведения.")
    a.tap_node(rule)
    allowed = switch_control(a, EXIT_MEDIA_ALLOWED)[1].get("checked")
    a.observe("exit-windows-media-rule-after-launch", {"enabled": enabled, "allowed": allowed})
    expect(allowed == "true", "Выход снял разрешение фонового аудио контрольного сайта.")
    a.browser_toolbar()


def exit_windows(a):
    path = DOWNLOAD_DIR / f"argon-exit-windows-{uuid4().hex}.txt"
    transfer = ExitTransfer()
    slow_path = str(DOWNLOAD_DIR / transfer.name)
    with preserving_cleanup(
        a, "exit-windows-fixture-download", lambda: a.shell("rm", "-f", str(path), slow_path,
                                                         slow_path + ".crdownload"),
    ), fixture(a, download_name=path.name, transfer=transfer) as url, ExitStack() as media:
        a.step(1)
        exit_settings(a, set(), False)
        media_port = None
        try:
            port, _ = media.enter_context(secure_fixture(a, "exit-windows-media"))
            settings_page(a, "media")
            switch(a, EXIT_MEDIA_ENABLED, True)
            add_media(a, FIRST_HOST)
            a.browser_toolbar()
            media_port = port
        except Unavailable as error:
            a.observe("exit-windows-media-setup-error", {"reason": str(error)})
            a.browser_toolbar()
        background = seed_state(a, url)
        original, _ = wait_original_exit_window(a, "exit-original-window-before-resize")
        display = exit_window_display(a)
        with preserving_cleanup(a, "exit-windows-display",
                                lambda: verify_exit_window_display_restored(a, display)), tablet_tabs(a):
            _, before = wait_original_exit_window(a, "exit-original-window-after-resize", expected=original)
            a.observe("exit-windows-before-open", {"tasks": before, "display": exit_window_display(a)})
            tabs_before = {tab["id"] for tab in a.tabs()}
            a.open_menu()
            menu_item = a.find(r"New window|Новое окно", scroll=True, required=False)
            if menu_item is None or menu_item.get("enabled") != "true":
                a.capture("exit-new-window-menu-unavailable")
                raise Unavailable("В штатном меню Argon на планшетном профиле недоступно «Новое окно».",
                                  reason="PRECONDITION")
            a.tap_node(menu_item)
            second = wait_second_exit_window(a, original, before)
            tab = wait_new_tab(a, tabs_before)
            if a.navigate(url):
                raise Unavailable("Во втором окне не открылась контрольная страница.")
            a.wait_web(f"location.href === '{url}' && document.title === '{FIXTURE_TITLE}' && "
                       "document.readyState === 'complete' && document.visibilityState === 'visible'")
            download_complete = False
            try:
                saved = downloaded(a, lambda: a.web_click("#download"), path.name)
                download_complete = saved == str(path) and exit_download_matches(a, path)
            except Unavailable as error:
                a.observe("exit-windows-download-unqualified", {"reason": str(error)})
            audio_active = False
            if media_port is not None:
                try:
                    start_exit_background_audio(a, media_port, tab, url)
                    audio_active = True
                except Unavailable as error:
                    a.observe("exit-windows-audio-unqualified", {"reason": str(error)})
                    a.browser_toolbar()
            transfer_started = False
            try:
                if media_port is not None and not audio_active:
                    open_transfer_page(a, url)
                transfer_started = transfer.start(a)
            except Unavailable as error:
                a.observe("exit-transfer-setup-error", {"reason": str(error)})
                a.browser_toolbar()
            if audio_active:
                sessions = browser_media_session_states(a.shell("dumpsys", "media_session"))
                a.observe("exit-audio-after-download-start", {"sessions": sessions})
                audio_active = 3 in sessions
            tasks = exit_window_tasks(a)
            a.observe("exit-windows-before-exit", {"tasks": tasks, "target": tab,
                                                  "download_complete": download_complete,
                                                  "background_audio_active": audio_active})
            if (not tasks.get(original, {}).get("live") or second not in tasks
                    or not exit_window_foreground(tasks[second])):
                raise Unavailable("Перед выходом не подтверждены два исходных окна и активное второе окно.",
                                  reason="PRECONDITION")
            a.capture("multiple-windows")
            transferring = transfer_started and transfer.active()
            a.observe("exit-transfer-at-exit", {"active": transferring, **transfer.snapshot()})
            a.step(2)
            explicit_exit(a)
            verify_exit_windows_closed(a, original, second)
            if audio_active:
                verify_exit_audio_stopped(a)
        a.step(3)
        disconnected = transferring and transfer.check_before_launch(a)
        after_launch(a)
        pending = []
        position = getattr(a.run, "toolbar_position", None)
        if position is not None:
            record_toolbar_position(a, position, pending)
        file_preserved = download_complete and check_preserved_exit_download(a, path, 1)
        check_private_session(a, False)
        if media_port is not None:
            verify_exit_media_rule(a)
        a.use_tab(None)
        a.home()
        # A second restored tab can also advertise the Home URL. Observe the
        # visible document rather than requiring a unique URL across the session.
        wait_foreground_document(a, "chrome://argon/", HOME_READY, label="exit-windows-restored-home")
        preserved_home(a, background)
        native_new_tab(a)
        expect_restored_home(a)
        paused = False
        if disconnected:
            try:
                paused = transfer.paused_after_launch(a)
            except Unavailable as error:
                a.observe("exit-transfer-state-error", {"reason": str(error)})
        a.observe("exit-transfer-after-launch", {"paused": paused, **transfer.snapshot()})
        if paused and audio_active and file_preserved and not pending:
            return ("Оба окна закрыты, приватный сеанс завершён, аудио остановлено и загрузка приостановлена. "
                    "До запуска нет самозапуска и повторной загрузки. Файл, правило фонового аудио и Home сохранены.")
        remaining = (" Приостановка активной загрузки подтверждена." if paused
                     else " Не подтверждена приостановка активной загрузки.")
        if audio_active:
            remaining += " Активное фоновое аудио остановлено, правило сохранено."
        else:
            remaining += " Не подтверждена остановка заранее запущенного фонового аудио."
        if not file_preserved:
            remaining += " Не подтверждена сохранность скачанного файла после запуска."
        if pending:
            remaining += " " + "; ".join(pending)
        raise Unavailable("После выхода из двух окон подтверждены закрытие и доступность Home после запуска." + remaining,
                          reason="PRECONDITION")


def verify_clear_cancel(a):
    with fixture(a) as url:
        if a.navigate(url):
            raise Unavailable("Не удалось открыть контрольный сайт для проверки отмены очистки.")
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        a.web_click("#data")
        before = site_data(a)
        if before != CONTROL_DATA:
            raise Unavailable("Контрольные cookie и хранилище не созданы до ручной очистки.")
        a.observe("site-data-before-cancel", before)
        clear_period(a)
        a.launch()
        if a.navigate(url):
            raise Unavailable("Не удалось повторно открыть контрольный сайт после отмены очистки.")
        a.wait_web("document.title === 'Argon adapter exit fixture'")
        after = site_data(a)
        a.observe("site-data-after-cancel", after)
        expect(before == after, "Отмена очистки удалила контрольные данные.")
    return "Период меняется в обоих окнах и сохраняется. Отмена сохранила контрольные cookie и данные сайта."


CASES = {
    "CLEAR-001": verify_clear_cancel,
    "EXIT-001": exit_selective, "EXIT-002": exit_keep, "EXIT-003": exit_close, "EXIT-004": exit_all,
    "EXIT-005": exit_active_home, "EXIT-006": exit_background_only,
    "EXIT-007": exit_interrupted, "EXIT-008": exit_windows,
}
