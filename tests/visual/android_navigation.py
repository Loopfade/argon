"""Exercise external link policy using loopback pages and Android's resolved dialer."""

from contextlib import contextmanager, ExitStack
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
from threading import Thread
import time
from urllib.parse import quote

from android_adapter import APP, Unavailable, expect
from android_settings import add_nav, exact, settings_page
from android_fixture import secure_fixture
from https_fixture import NAVIGATION_HOST


TITLE = "Argon external navigation fixture"
PHONE = "tel:+12025550123"
INTENT_HOST = "argon-navigation.example.org"
MISSING_APP = "org.argon.regression.no_external_handler"
HANDLER_APP = "org.argon.regression.linkhandler"
# Android App Links needs MATCH_DEFAULT_ONLY for a BROWSABLE-only intent.
# A generic package-manager query skips domain approval without this flag.
APP_LINK_QUERY = ("--user", "0", "--brief", "--query-flags", "0x10000", "-a",
                  "android.intent.action.VIEW", "-c", "android.intent.category.BROWSABLE")


class FixturePage(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        fallback = quote(f"http://127.0.0.1:{self.server.server_port}/fallback", safe="")
        intent = (f"intent://{INTENT_HOST}/test#Intent;scheme=https;package={MISSING_APP};"
                  f"S.browser_fallback_url={fallback};end")
        handler = (f'<p><a id="https-handler" href="{escape(self.server.handler_url, quote=True)}">'
                   'Open controlled HTTPS app link</a></p>' if self.server.handler_url else "")
        body = f"""<!doctype html>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>{TITLE}</title><h1>{TITLE}</h1>
        <p><a id="ordinary" href="/ordinary">Open ordinary HTTP link</a></p>
        <p><a id="intent-fallback" href="{escape(intent)}">Open intent with fallback</a></p>
        <p><a id="telephone" href="{PHONE}">Open test telephone link</a></p>
        {handler}
        """.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def fixture(a, handler_url=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), FixturePage) as server:
        server.handler_url = handler_url
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with a.reverse(server.server_port):
                yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()


def foreground_packages(a):
    state = a.shell("dumpsys", "activity", "activities")
    activity = r"(?:topResumedActivity=|mResumedActivity:)\s*ActivityRecord\{[^\n]*?\su\d+\s+([\w.]+)/"
    return set(re.findall(activity, state))


def open_fixture(a, url):
    if a.navigate(url):
        raise Unavailable("Не удалось открыть локальную фикстуру переходов.")
    a.wait_web(f"location.href === {json.dumps(url)} && document.readyState === 'complete' && "
               f"document.title === {json.dumps(TITLE)} && document.visibilityState === 'visible'")


def tap_link(a, name):
    point = a.wait_web(f"""(() => {{
        const link = document.getElementById({json.dumps(name)});
        if (!link || !link.matches('a[href]')) return false;
        link.scrollIntoView({{block: 'center'}});
        const rect = link.getBoundingClientRect();
        const x = rect.x + rect.width / 2;
        const y = rect.y + rect.height / 2;
        if (!link.contains(document.elementFromPoint(x, y))) return false;
        return {{x, y}};
    }})()""")
    # A real input event is required for Chromium's external-navigation policy.
    for kind in ("mousePressed", "mouseReleased"):
        a.cdp("Input.dispatchMouseEvent", {"type": kind, **point, "button": "left", "clickCount": 1})


def check_link(a, url, name, expected):
    open_fixture(a, url)
    tap_link(a, name)
    try:
        a.wait_web(f"location.href === {json.dumps(expected)} && document.readyState === 'complete'")
    except Unavailable:
        actual = a.evaluate("document.readyState === 'complete' && location.href")
        if not actual:
            raise
        expect(actual == expected, f"После нажатия ожидался адрес {expected}, открыт {actual}.")


def check_phone(a, url, allowed, handler):
    open_fixture(a, url)
    tap_link(a, "telephone")
    deadline = time.monotonic() + (10 if allowed else 2)
    handler_seen = False
    while time.monotonic() < deadline:
        active = foreground_packages(a)
        if handler and handler in active:
            expect(allowed, "Ограничительный режим запустил приложение телефона.")
            handler_seen = True
            # A resumed translucent activity can still be starting. Back sent
            # before its window is visible leaves Contacts over the web page.
            if not any(node.get("package") == handler for node in a.tree().iter("node")):
                time.sleep(.25)
                continue
            a.key("KEYCODE_BACK")
            a.browser_toolbar()
            if foreground_packages(a) != {APP}:
                raise Unavailable("После ссылки tel браузер не вернулся на передний план.")
            return True
        if not allowed and active:
            expect(APP in active, "Ограничительный режим вывел браузер из переднего плана.")
        time.sleep(0.25)
    if handler_seen:
        raise Unavailable("Не подтверждено окно обработчика tel.")
    if not allowed:
        expect(a.evaluate("location.href") == url, "Заблокированная ссылка tel изменила адрес страницы.")
    return False


def resolved_package(a, url):
    answer = a.shell("cmd", "package", "resolve-activity", *APP_LINK_QUERY, "-d", url)
    component = re.search(r"^([\w.]+)/\S+\s*$", answer, re.MULTILINE)
    return component[1] if component else None


def qualify_https_handler(a, candidate):
    """Do not substitute install success or a generic ResolverActivity for a handler."""
    resolved = resolved_package(a, candidate)
    a.observe("https-handler-resolution", {"url": candidate, "resolved": resolved})
    if resolved == HANDLER_APP:
        return candidate
    # Keep useful evidence for a failed runtime qualification. These commands
    # are read-only and cannot choose a handler or alter browser policy.
    diagnostics = {}
    for key, command in (
        ("app_links", ("pm", "get-app-links", "--user", "0", HANDLER_APP)),
        ("activities", ("cmd", "package", "query-activities", *APP_LINK_QUERY, "-d", candidate)),
    ):
        try:
            diagnostics[key] = a.shell(*command)
        except Unavailable as error:
            diagnostics[key] = str(error)
    a.observe("https-handler-unqualified", diagnostics)
    return None


def check_https_handler(a, source, destination, allowed):
    open_fixture(a, source)
    tap_link(a, "https-handler")
    deadline = time.monotonic() + 12
    committed = False
    committed_since = None
    while time.monotonic() < deadline:
        active = foreground_packages(a)
        if HANDLER_APP in active:
            expect(allowed, "Ограничительный режим запустил тестовый HTTPS-обработчик.")
            a.capture("https-handler-allowed")
            a.key("KEYCODE_BACK")
            a.browser_toolbar()
            return "external"
        if APP in active:
            try:
                committed = a.evaluate(f"location.href === {json.dumps(destination)} && "
                                       "isSecureContext && document.readyState === 'complete' && "
                                       "document.visibilityState === 'visible'")
            except Unavailable:
                committed = False
            if committed and not allowed:
                if committed_since is None:
                    committed_since = time.monotonic()
                elif time.monotonic() - committed_since >= 2:
                    a.capture("https-handler-blocked")
                    return "browser"
            else:
                committed_since = None
        else:
            committed = False
            committed_since = None
        time.sleep(.25)
    if committed and allowed:
        expect(False, "Разрешённый HTTPS-домен остался в браузере при подтверждённом внешнем обработчике.")
    raise Unavailable("Не подтверждён исход перехода по тестовой HTTPS-ссылке.")


def nav_modes(a):
    if a.shell("pm", "list", "packages", MISSING_APP).strip():
        raise Unavailable("Для проверки запасного адреса требуется отсутствие обработчика тестового Intent.")
    resolved = a.shell("cmd", "package", "resolve-activity", "--brief", "-a",
                       "android.intent.action.VIEW", "-d", PHONE)
    component = re.search(r"^([\w.]+)/\S+\s*$", resolved, re.MULTILINE)
    dialer = component[1] if component and component[1] != "android" else None
    records = []
    handler_url = None
    with ExitStack() as stack:
        if os.environ.get("ARGON_VISUAL_NAV_HANDLER") == HANDLER_APP:
            try:
                port, _ = stack.enter_context(secure_fixture(a, "navigation-handler"))
                candidate = f"https://{NAVIGATION_HOST}:{port}/?case=external-handler"
                handler_url = qualify_https_handler(a, candidate)
            except Unavailable as error:
                a.observe("https-handler-unavailable", {"reason": str(error)})
        url = stack.enter_context(fixture(a, handler_url))
        for number, mode in enumerate(("Allow", "Only for listed sites", "Block"), 1):
            a.step(number)
            settings_page(a, "navigation")
            a.tap(r"Link navigation mode|Режим переходов")
            a.tap(exact(mode))
            summary = rf"(?s){exact(mode)}\n.+"
            expect(a.find(summary, resource="summary", required=False) is not None,
                   f"Экран переходов не подтверждает выбор «{mode}».")
            a.capture("navigation-mode-" + str(number))
            scenarios = (False, True) if number == 2 else (False,)
            for added in scenarios:
                if added:
                    settings_page(a, "navigation")
                    add_nav(a, INTENT_HOST)
                    if handler_url:
                        add_nav(a, NAVIGATION_HOST)
                    a.capture("navigation-allowed-host")
                a.launch()
                a.browser_toolbar()
                check_link(a, url, "ordinary", url + "ordinary")
                check_link(a, url, "intent-fallback", url + "fallback")
                phone_opened = check_phone(a, url, number == 1, dialer)
                outcome = (check_https_handler(a, url, handler_url, number == 1 or (number == 2 and added))
                           if handler_url else None)
                records.append({"mode": mode, "listed_host": added, "dialer_opened": phone_opened,
                                "https_handler": outcome})
                a.observe("navigation-links", records)
    if handler_url:
        return "Проверены штатный HTTPS-обработчик, пустой список, разрешённый домен, запрет, HTTP, fallback и tel."
    phone = "В режиме разрешения открыт телефон." if records[0]["dialer_opened"] else "Открытие телефона не подтверждено."
    raise Unavailable(f"Проверены обычные HTTP-ссылки и fallback во всех режимах. {phone} "
                      "Для положительной проверки разрешённого HTTPS-домена требуется тестовый обработчик.",
                      reason="PRECONDITION")
