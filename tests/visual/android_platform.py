"""Adapters for APK behavior across Android, network and WebContents."""

import json
import os
import re
import subprocess
import time
from urllib.parse import urlsplit

from android_adapter import APP, ROOT, Unavailable, expect
from android_home import native_new_tab, restart
from android_settings import (NAMES, add_ca, add_media, add_nav, locale, remove_ca,
                              search_result, settings_page, start_search, switch, zone)
from ua_fixture import Fixture


MINISTRY_SITES = ("https://rosreestr.gov.ru/", "https://xn--b1afabzvcegckfhg.xn--p1ai/lkrp/landing_fl.html")
PUBLIC_SITE = "https://example.org/"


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


def theme_native(a):
    a.step(1)
    modes = [
        (r"Light|Светлая", "light"),
        (r"Dark|Тёмная", "dark"),
        (r"Dark AMOLED|AMOLED|Тёмная AMOLED", "amoled"),
        (r"System default|Системная|Как в системе", "system"),
    ]
    for label, name in modes:
        a.settings(r"Appearance|Внешний вид", r"Theme|Тема")
        a.tap(label)
        a.capture(f"{name}-settings")
        a.key("KEYCODE_BACK")
        a.launch()
        a.tap(resource="menu_button")
        a.capture(f"{name}-menu")
        a.key("KEYCODE_BACK")
        security = verify_https(a, PUBLIC_SITE)
        color = a.evaluate("getComputedStyle(document.body).backgroundColor")
        a.observe(f"{name}-site", {**security, "background": color})
        a.capture(f"{name}-site")
    a.step(2)
    restart(a)
    a.settings(r"Appearance|Внешний вид", r"Theme|Тема")
    a.find(r"System default|Системная|Как в системе")
    a.capture("system-theme-after-restart")
    a.step(3)
    a.launch()
    verify_https(a, PUBLIC_SITE)
    raise Unavailable("Настройки, меню и обычный сайт сняты для четырёх режимов. Для первого кадра нужно сопоставить видео с переключением режима ОС.")


def network_history(a):
    a.step(1)
    first, second = "https://example.org/", "https://example.com/"
    check = verify_https(a, first)
    expect(check.get("title") == "Example Domain", "Загрузился другой контрольный документ.")
    a.evaluate("""(() => {
        const link = document.createElement('a');
        link.id = 'argon-adapter-next';
        link.href = 'https://example.com/';
        link.textContent = 'Controlled test link';
        document.body.append(link);
    })()""")
    a.web_click("#argon-adapter-next")
    a.wait_web("location.hostname === 'example.com' && document.title === 'Example Domain'")
    a.cdp("Page.reload")
    a.wait_web("location.hostname === 'example.com' && document.title === 'Example Domain'")
    a.key("KEYCODE_BACK")
    a.wait_web("location.hostname === 'example.org'")
    a.evaluate("history.forward(); true")
    a.wait_web("location.hostname === 'example.com'")
    a.step(2)
    prior = {tab["id"] for tab in a.tabs()}
    new_tab = native_new_tab(a)
    verify_https(a, first)
    a.step(3)
    interrupted = second + "?argon-adapter-offline=1"
    unavailable = a.cdp("navigateOffline", {"url": interrupted})
    a.observe("network-disabled", unavailable)
    if unavailable.get("errorText") != "net::ERR_INTERNET_DISCONNECTED":
        raise Unavailable("Не подтверждена потеря сети в проверяемой вкладке.")
    a.find(resource="menu_button")
    a.capture("network-disabled")
    a.step(4)
    verify_https(a, interrupted)
    tabs = a.tabs()
    expect(any(tab["id"] == new_tab and tab["url"] == interrupted for tab in tabs),
           "Не подтверждена повторная загрузка в той же вкладке.")
    expect(any(tab["id"] in prior and "example.com" in tab["url"] for tab in tabs),
           "Проверка сети потеряла независимую вкладку.", 2)
    return "Переход по ссылке, назад и вперёд и обновление проверены. После ошибки сети повторная загрузка работает в той же вкладке."


def desktop(a, enabled):
    a.open_menu()
    item = a.find(r"Desktop site|Версия для ПК", scroll=True)
    description = item.get("content-desc", "").lower()
    if description.startswith(("turn on ", "включить ")):
        previous = False
    elif description.startswith(("turn off ", "выключить ", "отключить ")):
        previous = True
    else:
        raise Unavailable("Android не сообщил состояние пункта «Версия для ПК».")
    if enabled == previous:
        a.key("KEYCODE_BACK")
        return False
    a.tap_node(item)
    return True


def ua_measurement(a):
    return a.evaluate("""({ua:navigator.userAgent, width:innerWidth, height:innerHeight,
                          scale:visualViewport?.scale, scroll:scrollY,
                          form:document.querySelector('input')?.value ?? null})""")


def confirm_ua_restart(a):
    previous = a.process_id()
    a.tap(r"Restart|Перезапустить", resource="button1")
    a.disconnect_devtools()
    a.wait_process_replaced(previous)
    a.browser_toolbar()


def user_agent_families(a):
    readings = []
    log = a.folder / "ua-traffic.jsonl"
    with Fixture(log) as port, a.reverse(port):
        url = f"http://127.0.0.1:{port}/"

        def measure(family, enabled, phase):
            a.browser_toolbar()
            a.navigate(url)
            loaded = (f"location.href === {json.dumps(url)} && document.title === 'Argon UA fixture'"
                      " && document.readyState === 'complete'")
            document_started = a.wait_web(f"({loaded}) && performance.timeOrigin")
            if desktop(a, enabled):
                # The native desktop command reloads the document. Its navigation must
                # finish before requesting the unique URL used to measure HTTP headers.
                a.wait_web(f"({loaded}) && performance.timeOrigin > {document_started}")
            unique_url = url + f"?measurement={len(readings)}"
            a.navigate(unique_url)
            a.wait_web(f"location.href === {json.dumps(unique_url)} && document.readyState === 'complete'")
            reading = {"family": family, "desktop": enabled, "phase": phase, **ua_measurement(a)}
            path = f"/?measurement={len(readings)}"
            requests = [json.loads(row) for row in log.read_text().splitlines() if row.endswith("}")]
            matches = [r for r in requests if r["path"] == path]
            if not matches:
                raise Unavailable("HTTP-фикстура не записала навигацию для измерения User-Agent.")
            navigation = matches[-1]
            expect(reading["ua"] == navigation["ua"], "User-Agent навигации и WebContents различаются.", 2)
            reading["client_hints"] = navigation["client_hints"]
            readings.append(reading)
            a.observe("user-agent-matrix", readings)
            return reading["ua"]

        a.step(1)
        original = {enabled: measure("Chrome", enabled, "initial") for enabled in (False, True)}
        a.step(2)
        active_family = "Chrome"
        expected_before = original[False]
        for label in ("Firefox", "Yandex Browser", "Custom User-Agent"):
            settings_page(a, "ua")
            a.tap(re.escape(label))
            if label == "Custom User-Agent":
                a.replace_text(a.find(kind="EditText"), "ArgonVisualTest/1.0")
                a.tap(r"Save|OK|Сохранить|ОК")
            a.tap(r"Later|Позже")
            a.capture("ua-pending-" + label.replace(" ", "-"))
            pending = measure(active_family, False, "pending-" + label)
            expect(pending == expected_before, "Отложенное семейство User-Agent применилось преждевременно.", 3)
            a.settings(r"Privacy and security|Конфиденциальность и безопасность")
            a.tap(r"Apply User-Agent|Применить User-Agent", scroll=True)
            confirm_ua_restart(a)
            a.step(3)
            mobile, desktop_ua = (measure(label, enabled, "active") for enabled in (False, True))
            if label == "Custom User-Agent":
                expect(mobile == desktop_ua == "ArgonVisualTest/1.0", "Пользовательская строка UA изменилась.", 2)
            else:
                token = "Firefox/" if label == "Firefox" else "YaBrowser/"
                expect(token in mobile and "Android" in mobile and token in desktop_ua and "Windows" in desktop_ua,
                       f"Мобильный или настольный User-Agent {label} не соответствует выбранному семейству.", 2)
            expected_before, active_family = mobile, label
        a.step(4)
        settings_page(a, "ua")
        a.tap(r"Default \(Chrome\)|По умолчанию \(Chrome\)")
        confirm_ua_restart(a)
        for enabled in (False, True):
            expect(measure("Chrome", enabled, "restored") == original[enabled],
                   "При возврате штатное семейство Chrome не восстановилось.")
    raise Unavailable("Матрица HTTP и восстановление Chrome подтверждены. Остались HTTPS, отмена ожидающего изменения и проверка сохранённых исключений сайтов.")


def user_agent_tab(a):
    traffic = a.folder / "tab-traffic.jsonl"
    with Fixture(traffic) as port, a.reverse(port):
        first, second = f"http://127.0.0.1:{port}/", f"http://localhost:{port}/b"

        def loaded(url, after=None):
            a.wait_web(f"location.href === {json.dumps(url)} && document.readyState === 'complete'"
                       " && document.title === 'Argon UA fixture'"
                       + (f" && performance.timeOrigin > {after}" if after is not None else ""))
            return {**ua_measurement(a), "document_started": a.evaluate("performance.timeOrigin")}

        a.step(1)
        original_tab = native_new_tab(a)
        a.navigate(first)
        baseline = loaded(first)
        native_new_tab(a)
        a.navigate(second)
        automatic = loaded(second)
        a.step(2)
        desktop(a, True)
        selected = loaded(second, automatic["document_started"])
        cross_host = first + "?manual=1"
        a.navigate(cross_host)
        arrived = loaded(cross_host)
        a.cdp("Page.reload")
        reloaded = loaded(cross_host, arrived["document_started"])
        a.use_tab(original_tab)
        independent = loaded(first)
        a.observe("user-agent-tab-state", {"original": baseline, "automatic": automatic,
                  "overridden": selected, "cross_host": arrived, "reloaded": reloaded,
                  "independent": independent})
        expect(automatic["ua"] != selected["ua"], "Ручной выбор версии ПК не изменил UA после загрузки.")
        expect(arrived["ua"] == selected["ua"] == reloaded["ua"],
               "Новый документ после перехода или обновления получил другой UA.")
        requests = [json.loads(row) for row in traffic.read_text().splitlines() if row.endswith("}")]
        navigation = [row for row in requests if row["method"] == "GET" and row["path"] == "/?manual=1"]
        if len(navigation) < 2:
            raise Unavailable("HTTP-фикстура не записала оба запроса новой навигации и обновления.")
        expect(all(row["ua"] == selected["ua"] for row in navigation), "HTTP UA сменился после перехода или обновления.")
        expect(independent["ua"] == baseline["ua"], "Ручной режим изменил независимую вкладку.")
        a.step(3)
        a.capture("independent-tab")
    raise Unavailable("Изоляция вкладок и обновление измерены по HTTP. Для полного сценария нужны исключения двух HTTPS-хостов, дублирование и снятие ручного режима.")


def user_agent_history(a):
    with Fixture(a.folder / "navigation-traffic.jsonl") as port, a.reverse(port):
        first = f"http://127.0.0.1:{port}/"
        a.step(1)
        a.open(first)
        baseline = ua_measurement(a)
        a.cdp("Input.synthesizePinchGesture", {"x": 150, "y": 260, "scaleFactor": 1.6,
                                                "relativeSpeed": 450, "gestureSourceType": "touch"})
        a.evaluate("scrollTo(0, 400)")
        first_scaled = ua_measurement(a)
        if first_scaled["scale"] == baseline["scale"]:
            raise Unavailable("Вкладка не подтвердила изменение масштаба жестом.")
        a.cdp("Page.reload")
        a.wait_web("document.readyState === 'complete'")
        after_reload = ua_measurement(a)
        a.navigate(first + "b")
        a.key("KEYCODE_BACK")
        a.wait_web("location.pathname === '/'")
        after_back = ua_measurement(a)
        a.step(2)
        desktop(a, True)
        final = ua_measurement(a)
        a.observe("navigation-metrics", [baseline, first_scaled, after_reload, after_back, final])
        a.capture("desktop-after-navigation")
    raise Unavailable("Измерения масштаба при обновлении, возврате и смене режима сохранены. Нужна управляемая HTTPS/POST-фикстура для гонки навигации.")


def peer_fingerprints(url):
    host = urlsplit(url).hostname
    command = ["openssl", "s_client", "-connect", f"{host}:443", "-servername", host, "-showcerts"]
    try:
        result = subprocess.run(command, input=b"", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=12, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable(f"TLS-хост {host} не вернул цепочку для проверки.") from error
    pem = re.findall(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", result.stdout, re.DOTALL)
    if not pem:
        raise Unavailable(f"TLS-хост {host} не вернул доступные сертификаты.")
    fingerprints = []
    for cert in pem:
        digest = subprocess.run(["openssl", "x509", "-noout", "-fingerprint", "-sha256"],
                                input=cert, capture_output=True, timeout=4, check=True).stdout
        fingerprints.append(digest.decode().split("=")[-1].strip().replace(":", "").lower())
    return fingerprints


def ca_sites(a):
    a.step(1)
    pinned_file = ROOT / "certificates/ministry-ca-lock.json"
    protected = set(re.findall(r"(?i)\b[0-9a-f]{64}\b", pinned_file.read_text().lower()))
    chains = {url: peer_fingerprints(url) for url in MINISTRY_SITES}
    a.observe("tls-fingerprints", chains)
    eligible = [url for url, chain in chains.items() if protected.intersection(chain[1:])]
    if len(eligible) != 2:
        raise Unavailable("Для обоих живых сайтов не подтверждены действительные цепочки закреплённого УЦ Минцифры.")
    settings_page(a, "ca")
    for suffix in ("ru", "рф"):
        zone(a, suffix, True)
    a.launch()
    for url in MINISTRY_SITES:
        verify_https(a, url)
    a.step(2)
    settings_page(a, "ca")
    for suffix in ("ru", "рф", "su"):
        zone(a, suffix, False)
    restart(a)
    for url in MINISTRY_SITES:
        expect("CERT_" in document(a, url).get("error", ""), "Отключённые правила не вызвали ожидаемой TLS-ошибки.")
    a.step(3)
    for index, url in enumerate(MINISTRY_SITES):
        a.launch()
        settings_page(a, "ca")
        add_ca(a, urlsplit(url).hostname)
        restart(a)
        verify_https(a, url)
        if index == 0:
            expect("CERT_" in document(a, MINISTRY_SITES[1]).get("error", ""),
                   "Точечное разрешение распространилось на второй сайт.", 2)
        a.step(4)
    for url in MINISTRY_SITES:
        verify_https(a, url)
    a.launch()
    settings_page(a, "ca")
    remove_ca(a, urlsplit(MINISTRY_SITES[0]).hostname)
    restart(a)
    expect("CERT_" in document(a, MINISTRY_SITES[0]).get("error", ""), "Удалённое правило продолжает действовать.", 2)
    verify_https(a, MINISTRY_SITES[1])
    a.step(5)
    verify_https(a, PUBLIC_SITE)
    return "Подтверждена проверяемая цепочка каждого сайта. Отключение зон, независимые точечные правила и отзыв первого правила проверены."


def ca_public(a):
    a.step(1)
    states = []
    for enabled in (True, False):
        a.launch()
        settings_page(a, "ca")
        for suffix in ("ru", "рф", "su"):
            zone(a, suffix, enabled)
        restart(a)
        states.append({"zones": enabled, **verify_https(a, PUBLIC_SITE)})
        a.capture("public-https-" + ("on" if enabled else "off"))
    a.observe("public-https", states)
    a.step(2)
    raise Unavailable("Публичный HTTPS проверен при обоих состояниях зон. Для отрицательной матрицы недоступна закреплённая тестовая PKI Минцифры.")


def nav_modes(a):
    for number, mode in enumerate(("Allow", "Only for listed sites", "Block"), 1):
        a.step(number)
        settings_page(a, "navigation")
        a.tap(r"Link navigation mode|Режим перехода по ссылкам")
        a.tap(re.escape(mode))
        a.capture("navigation-mode-" + str(number))
        if number == 2:
            add_nav(a, "example.org")
            a.capture("navigation-allowed-host")
        a.key("KEYCODE_BACK")
        a.launch()
        verify_https(a, PUBLIC_SITE)
    raise Unavailable("Три режима и сохранение домена проверены. Для переходов intent и tel нужен контролируемый тестовый обработчик Android.")


def video_state(a):
    return a.evaluate("""(() => {
        const media = document.querySelector('video,audio');
        return media ? {time:media.currentTime,duration:media.duration,paused:media.paused,muted:media.muted} : null;
    })()""")


def start_media(a):
    a.wait_web("!!document.querySelector('video,audio')")
    a.evaluate("""(() => {
        document.querySelector('video,audio').play().catch(() => {});
        return true;
    })()""")
    try:
        a.wait_web("""(() => {
            const media = document.querySelector('video,audio');
            return media && !media.paused && media.currentTime > 0;
        })()""", timeout=30)
    except Unavailable as error:
        raise Unavailable("Медиастраница загрузилась, но запуск воспроизведения на переднем плане не подтверждён.") from error
    state = video_state(a)
    if state is None or state["paused"]:
        raise Unavailable("Медиастраница остановила воспроизведение до замера.")
    return state


def background_sample(a, *, seconds=16, screen_off=False):
    before = video_state(a)
    started = time.monotonic()
    a.key("KEYCODE_SLEEP" if screen_off else "KEYCODE_HOME")
    try:
        time.sleep(seconds)
        during = video_state(a)
        sessions = a.shell("dumpsys", "media_session")
        (a.folder / ("screen-off-session.log" if screen_off else "background-session.log")).write_text(sessions)
    finally:
        if screen_off:
            a.key("KEYCODE_WAKEUP")
            a.shell("wm", "dismiss-keyguard")
        a.launch()
    return {"elapsed": time.monotonic() - started, "before": before, "during": during, "after": video_state(a)}


def media_fixture_pages(a):
    a.step(1)
    urls = [os.environ.get(name, "") for name in ("ARGON_MEDIA_FIXTURE_A", "ARGON_MEDIA_FIXTURE_B")]
    settings_page(a, "media")
    switch(a, r"Enable feature|Включить функцию", True)
    good = all(urlsplit(url).scheme == "https" and urlsplit(url).hostname for url in urls)
    allowed = urlsplit(urls[0]).hostname if good else "example.org"
    add_media(a, allowed)
    a.capture("allow-first-site")
    if not good:
        raise Unavailable("Правило создано. Не заданы две независимые HTTPS-страницы с измеряемым аудио или видео.")
    expect(urlsplit(urls[1]).hostname != allowed, "Фикстуры воспроизведения должны иметь разные хосты.")
    a.step(2)
    samples = []
    for url in urls:
        a.launch()
        verify_https(a, url)
        start_media(a)
        samples.append(background_sample(a))
    a.observe("allowed-and-blocked-background", samples)
    expect(not samples[0]["during"]["paused"] and samples[0]["during"]["time"] > samples[0]["before"]["time"]
           and samples[1]["during"]["paused"], "Фоновый сеанс не соответствует правилу сайта.")
    a.step(3)
    raise Unavailable("Разрешённый и запрещённый сеансы измерены. Остановка при выключении общей функции во время сеанса требует управления из второго окна.")


def youtube(a):
    a.step(1)
    settings_page(a, "media")
    switch(a, r"Enable feature|Включить функцию", True)
    add_media(a, "youtube.com", minutes=3)
    a.capture("youtube-three-minute-rule")
    a.launch()
    a.step(2)
    verify_https(a, "https://m.youtube.com/watch?v=aqz-KE-bpKQ")
    state = start_media(a)
    if not state["duration"] or state["duration"] < 480 or state["muted"]:
        raise Unavailable("На YouTube недоступно подходящее измеряемое видео со звуком длительностью от 8 минут.")
    a.step(3)
    foreground = background_sample(a, seconds=17)
    expect(foreground["during"]["time"] > foreground["before"]["time"],
           "Позиция видео не увеличилась в фоне.", 3)
    a.step(4)
    locked = background_sample(a, seconds=22, screen_off=True)
    expect(locked["during"]["time"] > locked["before"]["time"],
           "Позиция видео не увеличилась при выключенном экране.", 3)
    a.observe("youtube-playback", {"background": foreground, "screen_off": locked})
    a.step(5)
    limit = background_sample(a, seconds=190)
    a.observe("youtube-session-limit", limit)
    expect(limit["during"]["paused"], "Воспроизведение не остановилось после лимита.", 4)
    raise Unavailable("Позиции и остановка по лимиту измерены. Пауза/Play из уведомления и повторный бюджет требуют отдельной сверки.")


def pwa_choices(a):
    a.step(1)
    settings_page(a, "pwa")
    a.tap(r"Theme|Тема")
    a.tap(r"Dark|Тёмная")
    a.tap(r"Site version|Версия сайта")
    a.tap(r"Desktop site|Desktop|Версия для ПК")
    a.capture("pwa-defaults-set")
    a.step(2)
    a.launch()
    before = a.shell("pm", "list", "packages", "org.chromium.webapk").splitlines()
    for label, url in (("airhorner", "https://airhorner.com/"), ("pwa-today", "https://whatpwacando.today/")):
        a.open(url)
        if a.run.flow(a.case, label, "install-pwa"):
            raise Unavailable(f"Maestro не завершил установку PWA для {url}.")
        deadline = time.monotonic() + 55
        while time.monotonic() < deadline:
            current = a.shell("pm", "list", "packages", "org.chromium.webapk").splitlines()
            if len(set(current) - set(before)) == 1:
                before = current
                break
            time.sleep(2)
        else:
            raise Unavailable(f"Android не подтвердил установку WebAPK для {url}.")
    a.observe("installed-webapks", before)
    settings_page(a, "pwa")
    a.tap(r"Air ?[Hh]orner", scroll=True)
    a.tap(r"Theme|Тема")
    a.tap(r"Light|Светлая")
    a.tap(r"Site version|Версия сайта")
    a.tap(r"Mobile|Мобильная")
    a.capture("pwa-individual-values")
    a.step(3)
    raise Unavailable("Общие и индивидуальные настройки заданы. Требуется подтвердить фактическую тему и UA в обоих отдельных окнах.")


def pwa_permissions(a):
    a.step(1)
    settings_page(a, "pwa")
    a.tap(r"Theme|Тема")
    a.tap(r"AMOLED|Dark AMOLED|Тёмная AMOLED")
    a.capture("pwa-amoled")
    a.step(2)
    source = os.environ.get("ARGON_PWA_PERMISSIONS_FIXTURE", "")
    if urlsplit(source).scheme != "https" or not urlsplit(source).hostname:
        raise Unavailable("AMOLED выбран. Отсутствует HTTPS PWA с измеряемыми запросами камеры, микрофона и геолокации.")
    a.launch()
    a.open(source)
    if a.run.flow(a.case, "permission-fixture", "install-pwa"):
        raise Unavailable("Android не подтвердил установку PWA фикстуры разрешений.")
    a.capture("pwa-permission-fixture-install")
    raise Unavailable("Фикстура открыта. Запреты отдельных разрешений и независимость обычной вкладки требуют подтверждения пакета и запросов.")


def search_upgrade(a):
    b = a.run.root / "baseline/test.apk"
    c = a.run.root / "candidate/test.apk"
    baseline = a.run.identity.get("baseline")
    if not baseline or not b.is_file() or not c.is_file():
        raise Unavailable("Не выбрана проверенная пара baseline и candidate APK.")
    selection = json.loads((a.run.root / "selection.json").read_text())
    paths = selection.get("search_upgrade_paths")
    if paths is None or "__full_diff_required__" in paths:
        raise Unavailable("Не получено полное сравнение исходников двух подтверждённых APK.")
    a.observe("upgrade-source-diff", {"baseline": baseline["source_sha"],
                                     "candidate": a.run.identity["candidate"]["source_sha"], "paths": paths})
    if not any(path.endswith("_strings.xml") or "/settings/search/" in path for path in paths):
        raise Unavailable("Diff двух APK не выявил новый или переименованный пункт глобального поиска.")
    a.step(1)
    a.adb("uninstall", APP, timeout=90)
    try:
        a.run.verify_install(b, baseline)
        a.prepare()
        start_search(a)
        search_result(a, "Switching to apps", "Switching to apps")
        a.step(2)
        a.adb("install", "-r", str(c), timeout=180)
        a.launch()
        a.step(3)
        start_search(a)
        search_result(a, "Switching to apps", "Switching to apps", enter=True)
        a.step(4)
        locale(a, "ru-RU")
        start_search(a)
        search_result(a, NAMES["navigation"][1], NAMES["navigation"][1], enter=True)
        raise Unavailable("Штатный индекс проверен на обоих APK и языках. Переименованный пункт нужно подтвердить по точному diff и карте названий.")
    finally:
        a.adb("install", "-r", str(c), timeout=180)
        locale(a, "en-US")


CASES = {
    "THEME-001": theme_native, "SITE-002": network_history,
    "UA-001": user_agent_families, "UA-002": user_agent_tab, "UA-004": user_agent_history,
    "CA-004": ca_sites, "CA-005": ca_public, "NAV-001": nav_modes,
    "MEDIA-001": media_fixture_pages, "MEDIA-003": youtube,
    "PWA-004": pwa_choices, "PWA-005": pwa_permissions, "SEARCH-003": search_upgrade,
}
