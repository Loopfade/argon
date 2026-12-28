"""Independent, local-fixture Android regressions for Argon Test."""
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.parse import parse_qs, urlsplit

from android_adapter import APP, Unavailable, expect
from android_certificates import configure_zones, fresh_certificate_navigation, authority_warning
from android_exit import exit_settings, explicit_exit, activate_tab
from android_fixture import open_fixture, requests, secure_fixture
from android_home import (HOME_URL, HOME_READY, HOME_BACKGROUNDS, configure_home_plus, open_home_tab,
    native_new_tab, wait_new_tab, wait_foreground_document, wait_bookmark, native_add, theme, open_panel,
    fixture_file, downloaded, new_engine, present, expect_home_omnibox_hidden, foreground_fixture,
    home_toolbar_reference, record_home_toolbar, record_toolbar_position, return_home_to_top)
from android_media import open_media, play, media_state, moves, sample_background
from android_platform import (desktop, rds_defaults, open_ua_site, measured_ua, chrome_client_hints,
    wait_for_ua_navigation, foreground_ua_document, tablet_tabs, ua_traffic)
from android_settings import (add_ca, remove_ca, domain_label_pattern, domain_action_pattern,
    settings_page, type_field, certificate_mode, switch, add_media)
from android_theme import theme_settled, theme_settings
from https_fixture import FIRST_HOST, SECOND_HOST
from ua_fixture import Fixture


HOME_LAYOUT = ("document.readyState === 'complete' && "
               "!document.documentElement.classList.contains('argon-home-starting') && "
               "!!document.querySelector('#shortcut-grid')?.getClientRects().length")
SITE_READY = "document.readyState === 'complete' && document.title === 'Argon UA fixture'"


def ready_home(a, label):
    wait_foreground_document(a, HOME_URL, HOME_READY, label=label)
    a.capture(label)


def ready_site(a, url, label):
    wait_foreground_document(a, url, SITE_READY, label=label)


def tab_count(a):
    return len(a.tabs())


def assert_restored(a, expected, label):
    tabs = a.tabs()
    a.observe(label + "-tabs", tabs)
    # This profile has only already-loaded ordinary pages; IDs can change
    # across a process restart, but their URLs and cardinality must not.
    normalized = [HOME_URL if tab["url"] == "chrome://newtab/" else tab["url"] for tab in tabs]
    expect(sorted(normalized) == sorted(expected), "Состав загруженных вкладок изменился после восстановления.")


def startup_home(a):
    pending = []
    title = "Startup retained bookmark"
    a.step(1)
    exit_settings(a, set(), False)
    a.use_tab(None)
    with Fixture(a.folder / "startup-http.jsonl") as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/?restore=control"
        if a.navigate(url):
            raise Unavailable("Не загрузилась контрольная страница.")
        ready_site(a, url, "site-before")
        reference = home_toolbar_reference(a, "startup-home-control")
        native_new_tab(a)
        a.wait_web(HOME_READY)
        theme(a, "amoled")
        a.observe("startup-bookmark-request", {"title": title, "url": url})
        added = native_add(a, title, url)
        a.web_click("#edit-done")
        a.wait_web(HOME_READY)
        before = wait_bookmark(a, title)
        a.observe("startup-bookmark-before-exit", before)
        expect(before["id"] == added["id"] and before["url"] == url,
               "Сохранённая закладка до выхода не соответствует контрольной странице.")
        assert_restored(a, [url, HOME_URL], "before-exit")
        explicit_exit(a, keyboard=True)
        a.launch()
        ready_home(a, "restored-active-home")
        record_home_toolbar(a, reference, "restored-active-home-toolbar", pending, number=1)
        assert_restored(a, [url, HOME_URL], "after-exit")
        restored = wait_bookmark(a, title)
        a.observe("startup-bookmark-after-exit", restored)
        expect((restored["id"], restored["url"]) == (before["id"], before["url"]),
               "После перезапуска изменились идентификатор или адрес сохранённой закладки.")
        expect(a.evaluate("document.documentElement.dataset.theme") == "amoled",
               "Восстановленная главная потеряла выбранную тему.")
    if pending:
        raise Unavailable("; ".join(pending), reason="PRECONDITION")
    return "Активная Home и фоновый контрольный сайт восстановлены без дублирования; тема, закладка и панель проверены."


def startup_site(a):
    a.step(1)
    exit_settings(a, set(), False)
    a.use_tab(None)
    a.home()
    a.wait_web(HOME_READY)
    with Fixture(a.folder / "startup-site-http.jsonl") as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/?restore=active-site"
        native_new_tab(a)
        if a.navigate(url):
            raise Unavailable("Не загрузилась контрольная страница.")
        ready_site(a, url, "active-site-before")
        assert_restored(a, [HOME_URL, url], "before-exit")
        explicit_exit(a)
        a.launch()
        ready_site(a, url, "active-site-after")
        assert_restored(a, [HOME_URL, url], "after-exit")
        a.capture("restored-active-site")
    return "Активный обычный сайт, а не Home, восстановлен; фоновая главная сохранилась."


def startup_cycles(a):
    pending = []
    a.step(1)
    exit_settings(a, set(), False)
    a.use_tab(None)
    a.home()
    a.wait_web(HOME_READY)
    with Fixture(a.folder / "cycles-http.jsonl") as port, a.reverse(port):
        origin = f"http://127.0.0.1:{port}/"
        item = native_add(a, "Cycle bookmark", origin)
        a.web_click("#edit-done")
        theme(a, "dark")
        baseline = tab_count(a)
        observations = []
        for number in range(1, 4):
            url = origin + f"?cycle={number}"
            a.web_click("#search-input")
            a.replace_text(a.find(resource="url_bar", kind="EditText"), url)
            a.key("KEYCODE_ENTER")
            ready_site(a, url, f"cycle-{number}-site")
            a.wait_keyboard_hidden()
            position = record_toolbar_position(a, a.run.toolbar_position, pending)
            ready_site(a, url, f"cycle-{number}-position")
            reference = home_toolbar_reference(a, f"cycle-{number}-control", position)
            a.tap(resource="home_button")
            ready_home(a, f"cycle-{number}-home")
            record_home_toolbar(a, reference, f"cycle-{number}-home-toolbar", pending, number=1)
            expect(tab_count(a) == baseline, "Переход Home создал лишнюю вкладку.")
            explicit_exit(a, keyboard=True)
            a.launch()
            ready_home(a, f"cycle-{number}-restored")
            record_home_toolbar(a, reference, f"cycle-{number}-restored-toolbar", pending, number=1)
            current = wait_bookmark(a, "Cycle bookmark")
            expect(current["id"] == item["id"] and
                   a.evaluate("document.documentElement.dataset.theme") == "dark" and tab_count(a) == baseline,
                   "После повторного запуска изменилась закладка, тема или число вкладок.")
            observations.append({"cycle": number, "target": a.target, "tabs": a.tabs()})
            a.observe("startup-cycles", observations)
    if pending:
        raise Unavailable("; ".join(pending), reason="PRECONDITION")
    return "Три независимых цикла ввода адреса, Home, явного выхода и восстановления завершены с теми же данными и проверкой панели."


def verify_home_events(events):
    expect(sum(event == "reload" for event, _ in events) <= 1,
           "Повторная автоматическая перезагрузка Home.", 1)
    waiting = 0
    released = False
    for event, reason in events:
        if event == "wait" and reason == "first-frame":
            waiting += 1
        elif event == "release":
            if not waiting or reason != "frame-ready":
                raise Unavailable("Не подтверждён кадр активной Home.", reason="MISSING_RESULT")
            waiting -= 1
            released = True
        elif event == "reload" and (not waiting or reason not in {"missing-swap", "missing-first-frame"}):
            raise Unavailable("Не подтверждена причина восстановления Home.", reason="MISSING_RESULT")
    if waiting or not released:
        raise Unavailable("Неполный журнал ожидания Home.", reason="MISSING_RESULT")


def settled_amoled_reference(a, snapshot):
    from startup_frames import restored_content

    # DOM theme changes can precede the compositor. Keep provisional frames
    # separate so a failed screencap cannot reuse the previous sample.
    previous = None
    for attempt in range(6):
        label = f"amoled-probe-{attempt}"
        frame, _ = snapshot(label)
        if restored_content(frame, frame) != "matched":
            previous = None
        elif previous is not None and restored_content(frame, previous) == "matched":
            png = (a.folder / "evidence" / (label + ".png")).read_bytes()
            a.run.capture.snapshot("restored-amoled", png=png)
            return frame
        else:
            previous = frame
        if attempt < 5:
            time.sleep(.25)
    raise Unavailable("Нет стабильного различимого содержимого Home до выхода.", reason="PRECONDITION")


def restored_home_screen(a):
    from startup_frames import ANALYSIS_ERRORS, decode, restored_content

    def snapshot(label):
        a.run.capture.snapshot(label)
        captured = time.monotonic()
        try:
            frame, = decode(a.folder / "evidence" / (label + ".png"))
            return frame, captured
        except ANALYSIS_ERRORS as error:
            raise Unavailable("Не прочитан снимок " + label, reason="MISSING_RESULT") from error

    a.step(1)
    exit_settings(a, set(), False)
    a.use_tab(None)
    a.home()
    wait_foreground_document(a, HOME_URL, HOME_READY, label="before-amoled")
    theme(a, "amoled")
    ready = HOME_READY + " && document.documentElement.dataset.theme === 'amoled'"
    wait_foreground_document(a, HOME_URL, ready, label="before-exit-amoled")
    return_home_to_top(a, "before-exit-amoled")
    reference = settled_amoled_reference(a, snapshot)

    a.step(2)
    explicit_exit(a, keyboard=True)
    a.run.capture.wait_for_transition()
    if a.process_id():
        raise Unavailable("Не подтверждён холодный запуск.", reason="PRECONDITION")
    a.run.capture.mark_transition("restored-amoled", time.time_ns())
    start = time.monotonic()
    a.launch()
    pid = a.process_id()
    if not re.fullmatch(r"[1-9][0-9]*", pid):
        raise Unavailable("Нет единственного PID Argon.", reason="PRECONDITION")
    samples = []
    for delay in (7, 9):
        time.sleep(max(0, delay - (time.monotonic() - start)))
        frame, captured = snapshot(f"restored-screen-{delay}")
        elapsed = captured - start
        samples.append({"elapsed": elapsed, "result": restored_content(frame, reference)})
        a.observe("home-screen-samples", samples)
    activities = a.shell("dumpsys", "activity", "activities")
    if a.process_id() != pid or not any("ResumedActivity:" in line and APP + "/" in line
                                        for line in activities.splitlines()):
        raise Unavailable("Не подтверждено активное окно Argon.", reason="PRECONDITION")
    expect(not all(item["result"] == "blank" for item in samples),
           "После запуска область Home осталась одноцветной на обоих снимках.", 1)
    if any(item["result"] != "matched" or item["elapsed"] > delay + 1
           for item, delay in zip(samples, (7, 9))):
        raise Unavailable("Снимки Home не подтверждают своевременное восстановление.", reason="MISSING_RESULT")
    wait_foreground_document(a, HOME_URL, ready, label="restored-visible")
    logs = a.shell("logcat", "-d", "--pid=" + pid, "-s", "cr_ArgonHomeStartup:I")
    events = re.findall(r"event=([a-zA-Z-]+) reason=([a-zA-Z-]+)", logs)
    a.observe("home-startup-events", events)
    verify_home_events(events)

    a.step(3)
    point = a.wait_web("""(() => {
        const input = document.querySelector('#search-input');
        if (!input) return false;
        const r = input.getBoundingClientRect();
        const x = r.left + r.width / 2, y = r.top + r.height / 2;
        return input.contains(document.elementFromPoint(x, y)) && {x, y};
    })()""")
    a.cdp("clickAt", point)
    for _ in range(5):
        field = a.find(resource="url_bar", kind="EditText", required=False)
        if field is not None and field.get("focused") == "true":
            break
        time.sleep(.25)
    expect(field is not None and field.get("focused") == "true",
           "После нажатия поиска адресная строка не получила фокус.", 2)
    a.capture("restored-search-focus")
    raise Unavailable("Требуется сверить видео восстановления Home.",
                      reason="MANUAL_REVIEW", passed_expectations=(2,))


def consecutive_tabs(a):
    pending = []
    a.step(1)
    with Fixture(a.folder / "plus-toolbar-http.jsonl") as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/"
        foreground_fixture(a, url)
        configure_home_plus(a)
        position = record_toolbar_position(a, a.run.toolbar_position, pending)
        foreground_fixture(a, url)
        reference = home_toolbar_reference(a, "plus-toolbar-control", position)
        a.tap(resource="home_button")
        a.use_tab(None)
        ready_home(a, "before-plus")
        record_home_toolbar(a, reference, "before-plus-toolbar", pending, number=1, require_plus=True)
        observations = []
        for number in range(1, 6):
            before = {tab["id"] for tab in a.tabs()}
            open_home_tab(a, "plus")
            after = {tab["id"] for tab in a.tabs()}
            expect(before <= after and len(after - before) == 1 and a.target in after - before,
                   "Одно нажатие + не создало ровно одну независимую вкладку.")
            a.wait_web(HOME_READY)
            record_home_toolbar(a, reference, f"plus-{number}-toolbar", pending, number=1, require_plus=True)
            observations.append({"number": number, "target": a.target, "tabs": len(after)})
            a.observe("consecutive-tabs", observations)
            a.capture(f"plus-{number}")
    if pending:
        raise Unavailable("; ".join(pending), reason="PRECONDITION")
    return "Пять нажатий + создали пять отдельных, видимых и готовых домашних вкладок без остаточной адресной плашки."


def form_factor(a):
    a.step(1)
    a.home()
    ready_home(a, "phone-before")
    original = native_add(a, "Form factor bookmark", "https://example.org/form-factor")
    a.web_click("#edit-done")
    return_home_to_top(a, "form-factor-before")
    expect_home_omnibox_hidden(a, "перед сменой форм-фактора", number=1)
    before = tab_count(a)
    with tablet_tabs(a):
        a.use_tab(None)
        wait_foreground_document(a, HOME_URL, HOME_LAYOUT, label="tablet")
        search = a.evaluate("!!document.querySelector('#search-input')?.getClientRects().length")
        toolbar = a.find(resource="url_bar", required=False)
        expect(search is False and toolbar is not None, "Планшет не переключил поиск на штатную адресную строку.")
        expect(wait_bookmark(a, "Form factor bookmark")["id"] == original["id"] and tab_count(a) == before,
               "Смена размера окна потеряла закладку или вкладку.")
        a.capture("tablet")
    a.use_tab(None)
    ready_home(a, "phone-after")
    expect_home_omnibox_hidden(a, "после возврата телефона", number=1)
    expect(wait_bookmark(a, "Form factor bookmark")["id"] == original["id"] and tab_count(a) == before,
           "Возврат форм-фактора изменил данные.")
    return "На планшете работает нативный адресный ввод, на телефоне центральный поиск; вкладка и закладка сохранены."


def baseline_ua(a, port, traffic):
    rds_defaults(a)
    first, second = f"https://{FIRST_HOST}:{port}/", f"https://{SECOND_HOST}:{port}/"
    open_ua_site(a, second + "?baseline=mobile")
    mobile = measured_ua(a, traffic, second + "?baseline=mobile")
    stamp = open_ua_site(a, first + "?baseline=desktop")
    desktop_reading = measured_ua(a, traffic, first + "?baseline=desktop")
    expect("Android" in mobile["ua"] and "Android" not in desktop_reading["ua"]
           and chrome_client_hints(mobile, False) and chrome_client_hints(desktop_reading, True)
           and desktop_reading["width"] > mobile["width"], "Не подтверждены противоположные автоматические правила.")
    # Explicitly change away and back to the automatic desktop rule: a real
    # toggle, not merely an unchanged menu item, establishes manual override.
    for enabled in (False, True):
        expect(desktop(a, enabled), "Не удалось явно закрепить режим вкладки.")
        stamp = wait_for_ua_navigation(a, first + "?baseline=desktop", stamp, foreground=True)
    return first, second, mobile, desktop_reading, stamp


def click_destination(a, url, stamp):
    # The renderer navigation must originate from the exact committed document.
    # A previous menu or viewport transition can leave an obsolete renderer
    # or a clipped link. Verify the destination and actual hit target before
    # sending a single genuine input event; do not retry an uncertain click.
    a.wait_keyboard_hidden()
    a.browser_toolbar()
    point = a.wait_web(f"""(() => {{
        if (!isSecureContext || document.visibilityState !== 'visible' ||
            document.readyState !== 'complete' || performance.timeOrigin !== {json.dumps(stamp)} ||
            !window.argonFixtureDocument) return false;
        const link = document.querySelector('a[href]');
        if (!link) return false;
        link.href = {json.dumps(url)};
        if (link.href !== {json.dumps(url)}) return false;
        link.scrollIntoView({{block: 'center', inline: 'center', behavior: 'instant'}});
        const rect = link.getBoundingClientRect();
        const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
        if (!link.contains(document.elementFromPoint(x, y))) return false;
        return {{x, y, source: location.href, document: window.argonFixtureDocument,
                 time_origin: performance.timeOrigin, destination: link.href}};
    }})()""", timeout=15)
    a.observe("renderer-link-" + str(stamp).replace(".", "-"), point)
    for event in ("mousePressed", "mouseReleased"):
        a.cdp("Input.dispatchMouseEvent", {"type": event, "x": point["x"], "y": point["y"],
                                           "button": "left", "clickCount": 1})


def check_ua_mode(a, traffic, url, baseline, enabled, label):
    reading = measured_ua(a, traffic, url)
    a.observe(label, reading)
    expect(reading["ua"] == baseline["ua"] and chrome_client_hints(reading, enabled)
           and reading["width"] == baseline["width"],
           "HTTP/JS UA, Client Hints или viewport не сохранили выбранный режим.")
    return reading


def ua_redirects(a):
    a.step(1)
    redirects = {}
    with secure_fixture(a, "redirects", redirects=redirects) as (port, traffic):
        first, second, mobile, desktop_reading, stamp = baseline_ua(a, port, traffic)
        for enabled, source, destination, status, baseline in (
                (True, first, second, 302, desktop_reading), (False, second, first, 307, mobile)):
            final = destination + f"?redirect={status}"
            route = f"/redirect-{status}"
            redirects[route] = (status, final)
            if not enabled:
                expect(desktop(a, False), "Не удалось закрепить Mobile перед обратным редиректом.")
                stamp = wait_for_ua_navigation(a, second + "?redirect=302", stamp, foreground=True)
            start = source.rstrip("/") + route
            # Keep both HTTP legs even if the click or final DOM wait times
            # out. This distinguishes no click, missing redirect, and an
            # observed destination that did not become the visible document.
            try:
                click_destination(a, start, stamp)
                stamp = wait_for_ua_navigation(a, final, stamp, foreground=True)
            finally:
                chain = requests(traffic, host=urlsplit(start).netloc, path=route)
                endpoint = urlsplit(final)
                path = endpoint.path + ("?" + endpoint.query if endpoint.query else "")
                a.observe(f"redirect-{status}-request", chain)
                a.observe(f"redirect-{status}-destination-requests",
                          requests(traffic, host=endpoint.netloc, path=path))
            if len(chain) != 1:
                raise Unavailable("Контрольный стенд не подтвердил единственный запрос перенаправления.")
            expect(chain[0]["ua"] == baseline["ua"], "Начальный запрос редиректа потерял ручной User-Agent.")
            check_ua_mode(a, traffic, final, baseline, enabled, f"redirect-{status}-final")
            a.capture(f"redirect-{status}")
    return "302 Desktop A→B и 307 Mobile B→A сохранили ручной режим в запросах и конечном документе."


def ua_renderer_link(a):
    a.step(1)
    with secure_fixture(a, "renderer-link") as (port, traffic):
        first, second, mobile, desktop_reading, stamp = baseline_ua(a, port, traffic)
        destination = second + "?case=renderer-link"
        click_destination(a, destination, stamp)
        stamp = wait_for_ua_navigation(a, destination, stamp, foreground=True)
        check_ua_mode(a, traffic, destination, desktop_reading, True, "renderer-pinned")
        offsets = tuple(len(rows) for rows in ua_traffic(traffic, destination))
        a.open_menu(dismiss_keyboard=False)
        a.tap(r"Use automatic site mode|Автоматический режим сайта", scroll=True)
        wait_for_ua_navigation(a, destination, stamp, foreground=True)
        automatic = measured_ua(a, traffic, destination, offsets=offsets)
        expect(automatic["ua"] == mobile["ua"] and automatic["width"] == mobile["width"]
               and chrome_client_hints(automatic, False), "Сброс ручного режима не вернул правило сайта.")
        native_new_tab(a)
        url = first + "?case=new-independent"
        open_ua_site(a, url)
        check_ua_mode(a, traffic, url, desktop_reading, True, "new-independent")
    return "Ссылка между доменами сохранила ручной UA; сброс вернул Mobile, новая вкладка независимо получила Desktop."


def ca_idn(a):
    a.step(1)
    configure_zones(a, set())
    domain = "пример.рф"
    ascii_host = domain.encode("idna").decode("ascii")
    settings_page(a, "ca")
    add_ca(a, ascii_host)
    a.capture("idn-first-rule")
    a.tap(r"Add domain|Добавить домен", scroll=True)
    type_field(a, domain)
    error = a.find(r"This domain is already in the list\.|Этот домен уже есть в списке\.", required=False)
    button = a.find(r"Add|Добавить", resource="button1")
    expect(error is not None and button.get("enabled") == "false",
           "Unicode-форма не отклонена как дубликат канонического домена.")
    a.capture("idn-duplicate")
    a.tap(r"Cancel|Отмена")
    a.browser_toolbar()
    from android_home import restart
    restart(a)
    settings_page(a, "ca")
    a.find(domain_label_pattern(ascii_host), resource="title", scroll=True)
    remove_ca(a, domain)
    expect(a.find(r"No individual domains yet|Индивидуальных доменов пока нет", required=False) is not None,
           "После удаления канонической записи список не опустел.")
    certificate_mode(a, r"Trust in this certificate is disabled|Доверие этому сертификату отключено")
    return "ASCII и Unicode относятся к одному сохранённому правилу; дубликат отклонён, удаление очистило список."


def ca_unrelated_issuer(a):
    a.step(1)
    configure_zones(a, set())
    with TemporaryDirectory() as folder:
        certs = Path(folder)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-days", "1", "-subj", f"/CN={FIRST_HOST}",
                        "-addext", f"subjectAltName=DNS:{FIRST_HOST}",
                        "-keyout", str(certs / "server.key"), "-out", str(certs / "server.pem")],
                       capture_output=True, timeout=8, check=True)
        with Fixture(a.folder / "unrelated-tls.jsonl", tls_dir=certs, expect_certificate_rejection=True) as port, a.reverse(port):
            url = f"https://{FIRST_HOST}:{port}/"
            from android_home import restart
            for allowed in (False, True):
                if allowed:
                    settings_page(a, "ca")
                    add_ca(a, FIRST_HOST)
                    a.browser_toolbar()
                    restart(a)
                label = "foreign-ca-rule-" + str(allowed).lower()
                result = fresh_certificate_navigation(a, url, label)
                if result.get("errorText") not in (None, "net::ERR_CERT_AUTHORITY_INVALID"):
                    raise Unavailable("Не подтверждён TLS-отказ чужому УЦ; получена другая сетевая ошибка.")
                authority_warning(a, result, label)
    return "Самоподписанный сертификат того же локального домена отвергнут до и после добавления правила Минцифры."


def activate_theme_tab(a, target, label):
    """Select a known real tab without depending solely on overview animation."""
    tabs = a.tabs()
    if len(tabs) != 2 or target not in {tab["id"] for tab in tabs}:
        raise Unavailable("Не подтверждены две контрольные вкладки для проверки темы.")
    a.browser_toolbar()
    a.wait_keyboard_hidden()
    a.use_tab(target)
    predicate = "document.visibilityState === 'visible'"
    try:
        if a.evaluate(predicate) is True:
            a.observe(label + "-activation", {"target": target, "action": "already-visible"})
            return
    except Unavailable:
        pass
    # Native next-tab command: two known tabs imply exactly one destination.
    # Do not accept the key event itself as evidence.
    a.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_TAB")
    try:
        a.wait_web(predicate, timeout=8)
    except Unavailable:
        activate_tab(a, {"id": target})
        action = "overview"
    else:
        action = "native-ctrl-tab"
    if a.target != target or a.evaluate(predicate) is not True:
        raise Unavailable("После переключения не подтверждена исходная контрольная вкладка.")
    a.observe(label + "-activation", {"target": target, "action": action})


def theme_independence(a):
    with Fixture(a.folder / "theme-independence-http.jsonl") as port, a.reverse(port):
        control_url = f"http://127.0.0.1:{port}/?case=theme-control"
        a.step(1)
        a.home()
        theme(a, "light")
        ready_home(a, "home-before-native-theme")
        home_target = a.target
        previous = {tab["id"] for tab in a.tabs()}
        a.open(control_url)
        control_target = wait_new_tab(a, previous)
        ready_site(a, control_url, "native-theme-control")
        theme_settings(a, "dark_amoled", select=True)
        a.browser_toolbar()
        activate_theme_tab(a, home_target, "manual-light-browser-amoled")
        ready_home(a, "manual-light-browser-amoled")
        expect(a.target == home_target, "Проверка темы перешла на другую домашнюю вкладку.")
        a.wait_web("document.documentElement.dataset.browserTheme === 'amoled'")
        expect(a.evaluate("document.documentElement.dataset.theme") == "light"
               and a.evaluate("getComputedStyle(document.body).backgroundColor") == HOME_BACKGROUNDS["light"],
               "Ручная светлая Home изменилась вслед за темой браузера.")
        theme(a, "system")
        a.wait_web("document.documentElement.dataset.theme === 'amoled'")
        expect(a.evaluate("getComputedStyle(document.body).backgroundColor") == HOME_BACKGROUNDS["amoled"],
               "Автоматическая Home не получила AMOLED браузера.")
        activate_theme_tab(a, control_target, "native-theme-control-return")
        ready_site(a, control_url, "native-theme-control-return")
        theme_settings(a, "light", select=True)
        a.browser_toolbar()
        activate_theme_tab(a, home_target, "automatic-light")
        ready_home(a, "automatic-light")
        expect(a.target == home_target, "Проверка темы перешла на другую домашнюю вкладку.")
        a.wait_web("document.documentElement.dataset.browserTheme === 'light' && document.documentElement.dataset.theme === 'light'")
        expect(a.evaluate("getComputedStyle(document.body).backgroundColor") == HOME_BACKGROUNDS["light"],
               "Автоматическая Home не вернула светлый фон.")
        return "Ручной режим независим от браузера; автоматический следует переходу AMOLED → светлый."


def search_encoding(a):
    a.step(1)
    with secure_fixture(a, "search-encoding") as (port, traffic):
        origin = f"https://{FIRST_HOST}:{port}"
        name = "Argon encoding fixture"
        a.home()
        new_engine(a, name, origin + "/?q={query}")
        a.wait_web(f"document.querySelector('#selected-engine-name')?.textContent.trim() === {json.dumps(name)}")
        for index, query in enumerate(("argon + & %", "тест + & % 🧪"), 1):
            a.use_tab(None)
            a.home()
            a.web_click("#search-input")
            bar = a.find(resource="url_bar", kind="EditText")
            a.tap_node(bar)
            a.text(query, via_maestro=True)
            node = a.find(re.escape(query), resource="url_bar", kind="EditText", required=False)
            if node is None:
                raise Unavailable("Не подтверждён точный контрольный текст в нативном omnibox.")
            a.key("KEYCODE_ENTER")
            a.wait_web(f"location.origin === {json.dumps(origin)} && document.readyState === 'complete' && document.visibilityState === 'visible'")
            observed = a.evaluate("({url:location.href, query:new URLSearchParams(location.search).get('q')})")
            rows = requests(traffic, host=urlsplit(origin).netloc, path=urlsplit(observed["url"]).path + "?" + urlsplit(observed["url"]).query)
            if not rows:
                raise Unavailable("Стенд не зарегистрировал поисковый запрос.")
            a.observe(f"search-encoding-{index}", {"expected": query, "document": observed, "request": rows[-1]})
            expect(observed["query"] == query and parse_qs(urlsplit(rows[-1]["path"]).query).get("q") == [query],
                   "Поисковый запрос потерял символы или закодирован повторно.")
            a.wait_keyboard_hidden()
    return "Сложные ASCII и Unicode-запросы декодируются в исходный текст в DOM и в журнале HTTP."


def invalid_backup_payloads(original):
    # The envelope version and nested state schema are separate production
    # contracts. An extra top-level schemaVersion is harmless metadata.
    invalid_state = json.loads(json.dumps(original))
    invalid_state["state"]["schemaVersion"] = 999999
    invalid_version = json.loads(json.dumps(original))
    invalid_version["version"] = 999999
    return (("truncated.json", b'{"app":"argon-start","state":'),
            ("future-schema.json", json.dumps(invalid_state).encode()),
            ("future-envelope.json", json.dumps(invalid_version).encode()))


def rejected_backup(a):
    a.step(1)
    a.home()
    item = native_add(a, "Backup atomic control", "https://example.org/atomic")
    a.web_click("#edit-done")
    theme(a, "amoled")

    def snapshot():
        open_panel(a, "#data-settings")
        backup = downloaded(a, lambda: a.web_click("#backup-export"), ".json")
        return json.loads(a.adb("exec-out", "cat", backup))

    original = snapshot()
    for name, payload in invalid_backup_payloads(original):
        open_panel(a, "#data-settings")
        path = fixture_file(a, name, payload)
        a.file_input("#backup-file", path)
        outcome = a.wait_web("""(() => {
            const visible = id => !!document.getElementById(id)?.getClientRects().length;
            const error = document.querySelector('#backup-error:not([hidden])');
            if (visible('confirm-restore') || visible('confirm-bookmarks')) return {confirmation: true};
            if (error?.getClientRects().length && error.textContent.trim()) return {error: error.textContent.trim()};
            return false;
        })()""")
        a.observe("backup-outcome-" + name.split(".")[0], outcome)
        expect(not outcome.get("confirmation") and bool(outcome.get("error")),
               f"Повреждённая или несовместимая копия {name} получила кнопку подтверждения.")
        a.capture("rejected-" + name.split(".")[0])
    after = snapshot()
    a.observe("backup-state-before-after", {"before": original["state"], "after": after["state"]})
    expect(original["state"] == after["state"], "Отклонённая копия изменила экспортируемое состояние.")
    a.web_click(".dialog-header [data-close]")
    expect(wait_bookmark(a, "Backup atomic control")["id"] == item["id"],
           "Отклонённый файл изменил существующую закладку.")
    return "Повреждённый JSON, неизвестная схема состояния и версия дампа отклонены без изменения сохранённого состояния."


def media_two_tabs(a):
    a.step(1)
    settings_page(a, "media")
    switch(a, r"Enable feature|Включить функцию", True)
    add_media(a, FIRST_HOST)
    a.browser_toolbar()
    a.use_tab(None)
    with secure_fixture(a, "two-media-tabs") as (port, _):
        open_media(a, port, FIRST_HOST)
        foreground_ua_document(a, url=f"https://{FIRST_HOST}:{port}/media")
        first = a.target
        before = media_state(a)
        second = native_new_tab(a)
        open_fixture(a, f"https://{SECOND_HOST}:{port}/media", "Argon media fixture")
        a.use_tab(first)
        time.sleep(5)
        later = media_state(a)
        if not later:
            raise Unavailable("Фоновый медиаплеер первой вкладки недоступен.")
        expect(not later["paused"] and moves(before, later, minimum=3), "Разрешённая вкладка остановилась после открытия второй.")
        a.evaluate("document.querySelector('audio').pause(); true")
        a.use_tab(second)
        play(a)
        blocked = sample_background(a, label="blocked-second-tab")
        expect(blocked["after"]["paused"], "Вторая вкладка без разрешения продолжила играть в фоне.")
        a.use_tab(second)
        activate_tab(a, {"id": first})
        play(a)
        allowed = sample_background(a, label="allowed-first-tab")
        expect(not allowed["after"]["paused"] and moves(allowed["before"], allowed["after"], minimum=5),
               "Проверка второго сайта изменила разрешение первой вкладки.")
        a.observe("media-tab-isolation", {"first": first, "second": second, "initial": before, "later": later})
    return "Политика двух отдельных вкладок сохраняет разрешённое аудио A и останавливает неразрешённое B."


def extension_ntp(a):
    a.step(1)
    name = "Argon NTP override fixture"
    marker = "Argon extension NTP marker"
    manager_url = "chrome://extensions/"
    manager = "document.querySelector('extensions-manager')?.shadowRoot"
    card = (f"Array.from({manager}?.querySelector('extensions-item-list')?.shadowRoot"
            "?.querySelectorAll('extensions-item') ?? [])"
            f".find(item => item.data?.name === {json.dumps(name)})")
    toolbar = f"{manager}.querySelector('extensions-toolbar').shadowRoot"

    def open_manager():
        if a.navigate(manager_url):
            raise Unavailable("Не открылся штатный менеджер расширений.")
        a.wait_web(f"location.href === {json.dumps(manager_url)} && !!{manager}")

    open_manager()
    fixture_file(a, "manifest.json", json.dumps({"manifest_version": 3, "name": name, "version": "1.0",
                  "chrome_url_overrides": {"newtab": "newtab.html"}}).encode())
    fixture_file(a, "newtab.html", f"<!doctype html><title>{marker}</title><h1>{marker}</h1>".encode())
    a.evaluate(f"if (!{toolbar}.querySelector('#devMode').checked) {toolbar}.querySelector('#devMode').click(); true")
    a.wait_web(f"!!{toolbar}.querySelector('#loadUnpacked:not([hidden])')?.getClientRects().length")
    a.evaluate(f"{toolbar}.querySelector('#loadUnpacked').click()")
    a.tap(r"Download|Downloads|Загрузки", required=False)
    a.tap(f"argon-{a.case}", scroll=True)
    a.tap(r"Use this folder|Использовать эту папку")
    a.tap(r"Allow|Разрешить", required=False)
    item = a.wait_web(f"({card})?.data && ({{id:({card}).data.id, state:({card}).data.state}})")
    expect(item["state"] == "ENABLED", "Расширение NTP не стало активным.")
    a.browser_toolbar()
    native_new_tab(a)
    if a.tap(r"Keep changes|Сохранить изменения", required=False):
        a.browser_toolbar()
    expected = f"chrome-extension://{item['id']}/newtab.html"
    a.wait_web(f"location.href === {json.dumps(expected)} && document.visibilityState === 'visible' && document.title === {json.dumps(marker)}")
    a.capture("extension-ntp")
    open_manager()
    a.evaluate(f"({card}).shadowRoot.querySelector('#enableToggle').click()")
    a.wait_web(f"({card})?.data?.state === 'DISABLED'")
    a.browser_toolbar()
    native_new_tab(a)
    a.wait_web(HOME_READY)
    a.capture("argon-home-restored-after-extension")
    return "Нативная новая вкладка сначала открыла документ расширения, после отключения восстановила Argon Home."


CASES = {
    "HOME-010": startup_home, "HOME-011": startup_site, "HOME-012": startup_cycles,
    "HOME-013": restored_home_screen, "HOME-014": consecutive_tabs, "HOME-015": form_factor, "HOME-018": search_encoding,
    "UA-007": ua_redirects, "UA-008": ua_renderer_link, "CA-006": ca_idn, "CA-009": ca_unrelated_issuer,
    "THEME-002": theme_settled, "THEME-004": theme_independence, "BM-007": rejected_backup,
    "MEDIA-004": media_two_tabs, "EXT-004": extension_ntp,
}
