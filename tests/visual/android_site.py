"""Exercise real browser controls and visible HTTPS content on the installed APK."""

from contextlib import contextmanager
import json
import re
import select
import subprocess
import time
from urllib.parse import urlsplit

from android_adapter import ROOT, Unavailable, expect
from android_home import native_new_tab, wait_bookmark, wait_foreground_document


SITE_A = "https://example.org/"
SITE_B = "https://example.com/"
SITE_TITLE = "Example Domain"


def visible_document(a, url, label, expectation=1, *, after=None):
    state = """(() => {
        const content = [...document.querySelectorAll('h1, p')].find(({textContent}) =>
            textContent.trim() === 'Example Domain' || textContent.includes('This domain is for use in'));
        const rect = content?.getBoundingClientRect();
        return {url: location.href, secure: isSecureContext, visible: document.visibilityState === 'visible',
            ready: document.readyState === 'complete', title: document.title,
            content: content?.textContent.trim(), hasLayout: !!rect?.height && rect.bottom > 0 && rect.top < innerHeight,
            timeOrigin: performance.timeOrigin, navigationType: performance.getEntriesByType('navigation')[0]?.type};
    })()"""
    try:
        ready = (f"location.href === {json.dumps(url)} && document.readyState === 'complete'"
                 " && document.visibilityState === 'visible'")
        if after is not None:
            ready += f" && performance.timeOrigin !== {json.dumps(after)}"
        a.wait_web(ready, timeout=15)
    except Unavailable:
        # Inspect the settled tab first. If DevTools itself is unavailable, the read will
        # keep the infrastructure error instead of blaming the entered address or action.
        pass
    result = a.evaluate(state)
    a.observe(label, result)
    expect(result["url"] == url and result["secure"] and result["visible"] and result["ready"]
           and result.get("content") and result["hasLayout"],
           f"Не открыт видимый контрольный HTTPS-документ {url}.", expectation)
    return result


def find_foreground_site(a, url, *, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for tab in a.tabs():
            if tab["url"] == url:
                a.use_tab(tab["id"])
                if a.evaluate("document.visibilityState === 'visible'"):
                    return True
        time.sleep(0.3)
    a.use_tab(None)
    return False


def browser_context(a):
    target_info = a.cdp("Target.getTargetInfo").get("targetInfo", {})
    context = target_info.get("browserContextId")
    if not isinstance(context, str) or not context:
        raise Unavailable("DevTools не показал контекст активной вкладки.")
    return context


def native_site(a, url, label, *, regular_context=None):
    host = urlsplit(url).hostname
    private = regular_context is not None
    if private:
        wait_foreground_document(a, url, "document.readyState === 'complete'", label=label)
    visible_document(a, url, label, 2 if private else 1)
    if private:
        observed_context = browser_context(a)
        a.observe(label + "-browser-context", {"regular": regular_context, "observed": observed_context})
        expect(observed_context != regular_context, "HTTPS-страница открылась в обычном контексте браузера.", 2)
    bar = a.find(resource="url_bar", required=False)
    expect(bar is not None and host in bar.get("text", ""),
           f"Штатная адресная строка не показывает {host}.")
    a.capture(label)
    a.tap(resource="location_bar_status_icon")
    details = a.find(resource="page_info_row_wrapper")
    secure = a.matches(details, r"(?:Your )?Connection is secure\.?|(?:Ваше )?Подключение защищено\.?|Соединение защищено\.?")
    expect(bool(secure), f"Сведения о {host} не подтвердили защищённое соединение.")
    a.capture(label + "-connection")
    a.key("KEYCODE_BACK")


def type_address(a, url):
    a.replace_text(a.find(resource="url_bar"), url)
    # Enter commits navigation and dismisses the IME. Back during its exit
    # animation can already be delivered to Chrome as browser navigation.
    a.key("KEYCODE_ENTER")


def site_link(a, url):
    a.evaluate(f"""(() => {{
        const link = document.createElement('a');
        link.id = 'argon-regression-link';
        link.href = {json.dumps(url)};
        link.textContent = 'Argon HTTPS test link';
        document.body.prepend(link);
    }})()""")
    a.web_click("#argon-regression-link")


def https_entry_points(a):
    a.step(1)
    native_new_tab(a)
    a.home()
    a.web_click("#search-input")
    type_address(a, SITE_B)
    native_site(a, SITE_B, "from-home-address")

    a.step(2)
    a.open_menu()
    if not a.tap(resource="bookmark_this_page_id", required=False):
        a.tap(r"Bookmark|Bookmark this page|Add bookmark|Добавить закладку", resource="button_three")
    a.browser_toolbar()
    for label in ("from-favorites", "from-favorites-new-tab"):
        if label == "from-favorites-new-tab":
            native_new_tab(a)
        a.home()
        item = wait_bookmark(a, SITE_TITLE)
        expect(item["url"] == SITE_B, "Избранное сохранило другой HTTPS-адрес.")
        a.web_click("[data-browser-bookmark=" + json.dumps(item["id"]) + "]")
        # The favorite may open in a new tab according to the test profile's defaults.
        expect(find_foreground_site(a, SITE_B), "Избранное не открыло ожидаемую страницу в активной вкладке.")
        native_site(a, SITE_B, label)

    a.step(3)
    expect(a.navigate(SITE_A) is None, "Не открылась HTTPS-страница с контрольной ссылкой.")
    visible_document(a, SITE_A, "link-source")
    site_link(a, SITE_B)
    native_site(a, SITE_B, "from-https-link")

    a.step(4)
    regular_context = browser_context(a)
    native_new_tab(a, private=True)
    a.find(resource="new_tab_incognito_title")
    a.capture("private-tab-opened")
    type_address(a, SITE_B)
    native_site(a, SITE_B, "private-address", regular_context=regular_context)
    return "HTTPS, видимое содержимое, адресная строка и сведения о соединении проверены во всех точках входа, включая приватную вкладку."


def switch_tab(a, target, title):
    a.tap(resource="tab_switcher_button")
    a.tap(re.escape(title))
    a.use_tab(target)


def reload_site(a, url, label, expectation=1, *, after=None):
    a.open_menu()
    if not a.tap(resource="reload_menu_id", required=False):
        a.tap(r"Reload|Refresh|Обновить|Перезагрузить")
    return visible_document(a, url, label, expectation, after=after)


@contextmanager
def offline_navigation(a, url):
    request = {"port": a.devtools_port(), "target": a.target,
               "method": "navigateOffline", "params": {"url": url}}
    log = a.folder / "offline-devtools.log"
    with log.open("w") as errors, subprocess.Popen(
        ["node", str(ROOT / "tests/visual/android_cdp.mjs"), "--hold-offline"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True,
    ) as session:
        try:
            session.stdin.write(json.dumps(request) + "\n")
            session.stdin.flush()
            ready, _, _ = select.select([session.stdout], [], [], 20)
            line = session.stdout.readline() if ready else ""
            if not line:
                raise Unavailable("DevTools не ответил при отключении сети тестовой вкладки.")
            yield json.loads(line)
        finally:
            session.stdin.close()
            try:
                session.wait(timeout=12)
            except subprocess.TimeoutExpired:
                session.kill()
                session.wait()
        if session.returncode:
            raise Unavailable("DevTools не подтвердил восстановление сети тестовой вкладки.")


def network_history(a):
    a.step(1)
    history_tab = native_new_tab(a)
    expect(a.navigate(SITE_A) is None, "Не открылась первая контрольная HTTPS-страница.")
    visible_document(a, SITE_A, "history-a")
    site_link(a, SITE_B)
    linked = visible_document(a, SITE_B, "history-b-from-link")
    reloaded = reload_site(a, SITE_B, "history-b-reloaded", after=linked["timeOrigin"])
    expect(reloaded["timeOrigin"] != linked["timeOrigin"] and reloaded["navigationType"] == "reload",
           "После обновления не появился новый документ B.")
    a.key("KEYCODE_BACK")
    visible_document(a, SITE_A, "history-back")
    a.open_menu()
    if not a.tap(resource="forward_menu_id", required=False):
        a.tap(r"Forward|Вперёд|Вперед")
    visible_document(a, SITE_B, "history-forward")

    a.step(2)
    title_a, title_b = "Argon regression tab A", "Argon regression tab B"
    a.evaluate(f"document.title = {json.dumps(title_b)}")
    network_tab = native_new_tab(a)
    expect(network_tab != history_tab, "Новая вкладка подменила вкладку истории.")
    expect(a.navigate(SITE_A) is None, "Не открылась независимая HTTPS-вкладка.")
    visible_document(a, SITE_A, "independent-tab")
    a.evaluate(f"document.title = {json.dumps(title_a)}")
    switch_tab(a, history_tab, title_b)
    visible_document(a, SITE_B, "tab-switch-b")
    switch_tab(a, network_tab, title_a)
    visible_document(a, SITE_A, "tab-switch-a")

    a.step(3)
    interrupted = SITE_B + "?argon-adapter-offline=1"
    with offline_navigation(a, interrupted) as outage:
        a.observe("network-disabled", {"scope": "active DevTools target", **outage})
        if outage.get("errorText") != "net::ERR_INTERNET_DISCONNECTED":
            raise Unavailable("DevTools не подтвердил отключение сети в проверяемой вкладке.")
        error = a.wait_web("""document.visibilityState === 'visible' && document.querySelector('#main-frame-error') &&
                             document.querySelector('.error-code')?.textContent.trim()""")
        expect(error == "ERR_INTERNET_DISCONNECTED", "Вкладка не показала штатную ошибку отсутствия сети.")
        a.capture("network-error-page")
        a.open_menu()
        a.capture("network-error-browser-menu")
        a.key("KEYCODE_BACK")

    a.step(4)
    reload_site(a, interrupted, "network-restored", 2)
    expect(any(tab["id"] == network_tab and tab["url"] == interrupted for tab in a.tabs()),
           "После восстановления открылся другой экземпляр вкладки.", 2)
    switch_tab(a, history_tab, title_b)
    visible_document(a, SITE_B, "history-tab-after-network-error", 2)
    return "Подтверждены переход по ссылке, обновление, история и переключение двух вкладок. После ошибки сети повторная загрузка работает в той же вкладке."


CASES = {"SITE-001": https_entry_points, "SITE-002": network_history}
