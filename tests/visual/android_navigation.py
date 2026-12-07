"""Exercise external link policy using loopback pages and Android's resolved dialer."""

from contextlib import contextmanager
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from threading import Thread
import time
from urllib.parse import quote

from android_adapter import APP, Unavailable, expect
from android_settings import add_nav, exact, settings_page


TITLE = "Argon external navigation fixture"
PHONE = "tel:+12025550123"
INTENT_HOST = "argon-navigation.example.org"
MISSING_APP = "org.argon.regression.no_external_handler"


class FixturePage(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        fallback = quote(f"http://127.0.0.1:{self.server.server_port}/fallback", safe="")
        intent = (f"intent://{INTENT_HOST}/test#Intent;scheme=https;package={MISSING_APP};"
                  f"S.browser_fallback_url={fallback};end")
        body = f"""<!doctype html>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>{TITLE}</title><h1>{TITLE}</h1>
        <p><a id="ordinary" href="/ordinary">Open ordinary HTTP link</a></p>
        <p><a id="intent-fallback" href="{escape(intent)}">Open intent with fallback</a></p>
        <p><a id="telephone" href="{PHONE}">Open test telephone link</a></p>
        """.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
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
    while time.monotonic() < deadline:
        active = foreground_packages(a)
        if handler and handler in active:
            expect(allowed, "Ограничительный режим запустил приложение телефона.")
            a.key("KEYCODE_BACK")
            return True
        if not allowed and active:
            expect(APP in active, "Ограничительный режим вывел браузер из переднего плана.")
        time.sleep(0.25)
    if not allowed:
        expect(a.evaluate("location.href") == url, "Заблокированная ссылка tel изменила адрес страницы.")
    return False


def nav_modes(a):
    if a.shell("pm", "list", "packages", MISSING_APP).strip():
        raise Unavailable("Для проверки запасного адреса требуется отсутствие обработчика тестового Intent.")
    resolved = a.shell("cmd", "package", "resolve-activity", "--brief", "-a",
                       "android.intent.action.VIEW", "-d", PHONE)
    component = re.search(r"^([\w.]+)/\S+\s*$", resolved, re.MULTILINE)
    dialer = component[1] if component and component[1] != "android" else None
    records = []
    with fixture(a) as url:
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
                    a.capture("navigation-allowed-host")
                a.launch()
                a.browser_toolbar()
                check_link(a, url, "ordinary", url + "ordinary")
                check_link(a, url, "intent-fallback", url + "fallback")
                phone_opened = check_phone(a, url, number == 1, dialer)
                records.append({"mode": mode, "listed_host": added, "dialer_opened": phone_opened})
                a.observe("navigation-links", records)
    phone = "В режиме разрешения открыт телефон." if records[0]["dialer_opened"] else "Открытие телефона не подтверждено."
    raise Unavailable(f"Проверены обычные HTTP-ссылки и fallback во всех режимах. {phone} "
                      "Для положительной проверки разрешённого HTTPS-домена требуется тестовый обработчик.",
                      reason="PRECONDITION")
