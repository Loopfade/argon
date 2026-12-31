"""Native settings adapters for the Argon Test APK."""

import re
import time

from android_adapter import APP, Unavailable, bounds, expect


MEDIA_LIMIT_MINUTES = (1, 120)
TOOLBAR_PIN_TITLES = ("Toolbar always on screen", "Панель инструментов всегда на экране")
TOOLBAR_PIN_LABEL = "|".join(TOOLBAR_PIN_TITLES)


NAMES = {
    "pwa": ("Web app settings", "Настройки веб-приложений"),
    "navigation": ("Switching to apps", "Переходы в приложения"),
    "media": ("Background playback", "Фоновое воспроизведение"),
    "ua": ("User-Agent", "User-Agent"),
    "ca": ("Ministry certificates", "Сертификаты Минцифры"),
    "exit": ("Clear on exit", "Очистка при выходе"),
    "about": ("About Argon", "О браузере Argon"),
}
PATHS = {
    "pwa": (r"Appearance|Внешний вид",),
    "navigation": (r"Privacy and security|Конфиденциальность и безопасность", r"Security|Безопасность"),
    "ua": (r"Privacy and security|Конфиденциальность и безопасность",),
    "ca": (r"Privacy and security|Конфиденциальность и безопасность",),
    "exit": (r"Privacy and security|Конфиденциальность и безопасность",),
}
DESTINATIONS = {
    "pwa": r"Site version|Версия сайта",
    "navigation": r"Link navigation mode|Режим переходов",
    "media": r"Enable feature|Включить функцию",
    "ua": r"Custom User-Agent|Свой User-Agent",
    "ca": r"Domain zones|Доменные зоны",
    "exit": r"Browsing history|История браузера|История просмотров",
    "about": r"About the project|О проекте",
}


def exact(value):
    return re.escape(value)


def settings_page(a, key):
    path = PATHS.get(key, ())
    names = "|".join(exact(n) for n in NAMES[key])
    a.settings()
    for section in path:
        a.tap(section, scroll=True)
    a.tap(names, scroll=True)


def locale(a, value, *, relaunch=True):
    a.shell("cmd", "locale", "set-app-locales", APP, "--user", "current", "--locales", value)
    a.shell("am", "force-stop", APP)
    a.disconnect_devtools()
    if relaunch:
        a.launch()
        a.browser_toolbar()


def start_search(a):
    tree = a.tree()
    if a.matches(tree, resource="search_query"):
        return
    buttons = a.matches(tree, r"Search settings|Поиск настроек")
    if not buttons:
        a.settings()
        buttons = a.matches(a.tree(), r"Search settings|Поиск настроек")
    if buttons:
        a.tap_node(buttons[-1])
    else:
        a.tap(resource="search")
    a.find(resource="search_query", kind="EditText")


def confirm_query(a, value):
    for _ in range(3):
        tree = a.tree()
        fields = a.matches(tree, resource="search_query", kind="EditText")
        clear = a.matches(tree, resource="clear_text")
        if fields and bool(clear) == bool(value):
            field = fields[-1]
            # Chromium can expose the hint as accessibility text even with a
            # populated query. The clear button tracks the editable value.
            if field.get("text", "") in (value, field.get("hint")):
                return
        time.sleep(0.3)
    message = ("Android не подтвердил ввод нового запроса в поиске настроек." if value else
               "Android не подтвердил очистку поля поиска настроек.")
    raise Unavailable(message)


def search(a, value):
    clear = a.matches(a.tree(), resource="clear_text")
    if clear:
        a.tap_node(clear[-1])
    confirm_query(a, "")
    if value:
        a.tap(resource="search_query", kind="EditText")
        a.text(value)
    a.hide_keyboard()
    if value:
        confirm_query(a, value)


def search_results_view(a, tree, known_bounds=None):
    lists = a.matches(tree, resource="recycler_view")
    if len(lists) >= 2:
        return lists[-1]  # Legacy two-pane layout.
    if (len(lists) != 1 or not lists[0].get("class", "").endswith("RecyclerView")
            or not a.matches(tree, resource="clear_text")):
        return None
    detail = a.matches(tree, resource="preferences_detail")
    results = lists[0]
    if len(detail) != 1 or not any(n is results for n in detail[0].iter("node")):
        return None
    # M159 exposes only the active detail list on narrow screens. Require a
    # search result's direct, unlabelled category header before accepting it,
    # not a regular Preference row. After scrolling the header may leave view.
    grouped = any(n.get("class") == "android.widget.TextView"
                  and not n.get("resource-id") and n.get("text")
                  and n.get("clickable") == "false" and bounds(n) for n in results)
    if grouped or (known_bounds is not None and bounds(results) == known_bounds):
        return results
    return None


def result_list(a, pattern):
    """Read search results only, excluding the underlying list of preferences."""
    previous = None
    known_bounds = None
    for _ in range(9):
        tree = a.tree()
        if not a.matches(tree, resource="search_query"):
            raise Unavailable("Глобальное поле поиска настроек закрылось до проверки результата.")
        # The title also exists before a query returns. Chromium only shows
        # the help link after completing a search with no matching settings.
        if a.matches(tree, resource="empty_state_text_description"):
            return []
        results = search_results_view(a, tree, known_bounds)
        if results is None:
            time.sleep(0.3)
            continue
        known_bounds = bounds(results)
        matches = a.matches(results, pattern, resource="title")
        if matches:
            return matches
        position = [(n.get("text"), n.get("bounds")) for n in a.matches(results, resource="title")]
        if position and position == previous:
            return []
        previous = position
        if results.get("scrollable") == "true":
            a.swipe(results, down=True)
        else:
            time.sleep(0.35)
    if previous is None:
        raise Unavailable("Android не показал область результатов поиска.")
    return []


def open_search_destination(a, title, destination):
    pattern = exact(title)
    a.find(pattern)
    if a.matches(a.tree(), resource="search_query"):
        raise Unavailable(f"Android не подтвердил переход из поиска к «{title}».")
    nested = bool(destination and not a.matches(a.tree(), destination))
    if nested:
        # Some indexed preferences highlight their row in a parent settings
        # screen. Inspect the row's actual destination as in ordinary navigation.
        if not a.tap(pattern, resource="title", required=False):
            expect(False, f"Результат «{title}» открыл экран без целевой настройки.", 2)
    if destination:
        observed = a.find(destination, scroll=True, required=False)
        expect(observed is not None, f"Результат «{title}» не открыл ожидаемую настройку.", 2)
    return nested


def search_result(a, query, title, *, enter=False, destination=None, evidence=None):
    search(a, query)
    pattern = exact(title)
    results = result_list(a, pattern)
    expect(bool(results), f"По запросу «{query}» не найден пункт «{title}».")
    expect(len(results) == 1, f"В поиске показано несколько совпадающих пунктов «{title}».", 2)
    if enter:
        if evidence:
            a.capture(evidence + "-result")
        a.tap_node(results[0])
        nested = open_search_destination(a, title, destination)
        if evidence:
            a.capture(evidence + "-destination")
        if nested:
            a.key("KEYCODE_BACK")
        a.key("KEYCODE_BACK")
        start_search(a)


def search_all(a):
    a.step(1)
    actual = []
    for index, lang in enumerate(("en-US", "ru-RU")):
        locale(a, lang)
        for key, names in NAMES.items():
            settings_page(a, key)
            a.find(exact(names[index]))
            a.find(DESTINATIONS[key], scroll=True)
            if key == "ua":
                a.key("KEYCODE_BACK")  # User-Agent opens a dialog in Privacy settings.
            actual.append((lang, key, names[index]))
            a.browser_toolbar()
        a.settings(r"Appearance|Внешний вид")
        switch_control(a, exact(TOOLBAR_PIN_TITLES[index]))
        actual.append((lang, "toolbar-pin", TOOLBAR_PIN_TITLES[index]))
        a.browser_toolbar()
    a.observe("visible-settings", actual)
    a.step(2)
    results = []
    for index, lang in enumerate(("en-US", "ru-RU")):
        locale(a, lang)
        start_search(a)
        for key, names in NAMES.items():
            title = names[index]
            prefix = title.split()[0]
            for label, query in (("full", title), ("partial", prefix[:max(3, len(prefix) // 2)])):
                search_result(a, query, title, enter=(label == "full"), destination=DESTINATIONS[key],
                              evidence=f"search-{lang}-{key}" if label == "full" else None)
                results.append({"language": lang, "query": query, "result": title,
                                "destination": DESTINATIONS[key]})
        title = TOOLBAR_PIN_TITLES[index]
        for label, query in (("full", title), ("partial", title.split()[0])):
            search_result(a, query, title, enter=(label == "full"), destination=exact(title),
                          evidence=f"search-{lang}-toolbar-pin" if label == "full" else None)
            results.append({"language": lang, "query": query, "result": title,
                            "destination": title})
    a.step(3)
    a.observe("settings-search-results", results)
    a.step(4)
    return "Фактические названия и переходы восьми пунктов проверены по полным и частичным запросам на русском и английском."


def search_keywords(a):
    samples = (
        ("ru-RU", 1, ["Переходы в приложения", "ПЕРЕХОДЫ", "открытие ссылок", "ссылки", "приложения",
                   "внешние приложения", "телефон", "звонки"]),
        ("en-US", 0, ["Switching to apps", "SWITCHING", "LINKS", "apps", "external apps", "open links", "phone", "calls"]),
    )
    records = []
    active = None

    def open_language(language):
        nonlocal active
        if active != language:
            locale(a, language)
            active = language
        start_search(a)

    for number, (lang, index, words) in enumerate(samples, 1):
        a.step(number)
        open_language(lang)
        target = NAMES["navigation"][index]
        for word in words:
            search_result(a, word, target)
            records.append({"language": lang, "query": word, "result": target})

    a.step(3)
    for lang, index, words in reversed(samples):
        open_language(lang)
        for number, word in enumerate(words):
            evidence = f"keywords-{lang}" if not number else f"keywords-{lang}-{number}"
            search_result(a, word, NAMES["navigation"][index], enter=True,
                          destination=DESTINATIONS["navigation"], evidence=evidence)

    a.step(4)
    for lang, index, words in samples:
        open_language(lang)
        target = NAMES["navigation"][index]
        search(a, "argonadaptermissingzqx")
        a.find(resource="empty_state_text_description")
        expect(not result_list(a, exact(target)),
               "Поиск оставил результат от предыдущего запроса.", 3)
        a.capture(f"keywords-{lang}-empty")
        search_result(a, words[0], target)
    a.observe("search-keywords", records)
    return "Оба языка и регистр проверены. Переключение ссылки открывается, пустой результат и повторный поиск работают."


def switch_control(a, label):
    node = a.find(label, scroll=True)
    tree = a.tree()
    parents = {child: parent for parent in tree.iter() for child in parent}
    matches = a.matches(tree, label)
    row = matches[-1] if matches else node
    for _ in range(5):
        controls = [child for child in row.iter("node") if child.get("checkable") == "true"]
        if len(controls) == 1:
            return row, controls[0]
        if row not in parents:
            break
        row = parents[row]
    raise Unavailable(f"Не удалось прочитать состояние переключателя {label}.")


def switch(a, label, value):
    row, control = switch_control(a, label)
    if (control.get("checked") == "true") == value:
        return False
    a.tap_node(control if control.get("clickable") == "true" else row)
    return True


def checked_switch(a, label, value):
    switch(a, label, value)
    _, control = switch_control(a, label)
    actual = control.get("checked") == "true"
    expect(actual == value, f"Переключатель «{label}» не сохранил установленное значение.")
    return actual


def type_field(a, value):
    node = a.find(kind="EditText")
    a.replace_text(node, value)


def domain_labels(domain):
    labels = {domain}
    try:
        # Only alternative representations of the same host, not arbitrary
        # substring matches. Chromium's security display can retain punycode.
        ascii_host = domain.encode("idna").decode("ascii").lower()
        unicode_host = ascii_host.encode("ascii").decode("idna")
        if unicode_host.encode("idna").decode("ascii").lower() == ascii_host:
            labels.update((ascii_host, unicode_host))
    except UnicodeError:
        pass
    return tuple(sorted(labels))


def domain_label_pattern(domain):
    return "(?:" + "|".join(re.escape(label) for label in domain_labels(domain)) + ")"


def domain_action_pattern(domain):
    return rf"(?:Actions for |Действия с доменом ){domain_label_pattern(domain)}"


def add_ca(a, domain, *, rejected_by=None):
    a.tap(r"Add domain|Добавить домен", scroll=True)
    type_field(a, domain)
    if rejected_by:
        message = rf"(?:Trust is already provided through:|Доверие уже обеспечено:)\s+.*{domain_label_pattern(rejected_by)}.*"
        error = a.find(message, required=False)
        button = a.find(r"Add|Добавить", resource="button1")
        expect(error is not None and button.get("enabled") == "false",
               f"Редактор не отклонил правило {domain} из-за покрытия {rejected_by}.")
        a.tap(r"Cancel|Отмена")
        return
    button = a.find(r"Add|Добавить", resource="button1")
    if button.get("enabled") != "true":
        a.capture("ca-add-rejected-" + re.sub(r"[^a-zA-Z0-9_-]", "-", domain))
        expect(False, f"Редактор отклонил правило {domain}: кнопка добавления неактивна.")
    a.tap_node(button)
    row = a.find(domain_label_pattern(domain), resource="title", scroll=True, required=False)
    expect(row is not None, f"Домен {domain} не появился в списке ни в канонической, ни в отображаемой форме.")
    return row


def zone(a, zone, value):
    switch(a, rf"(?:.*\s)?\.{re.escape(zone)}(?:\s.*)?", value)


def certificate_mode(a, pattern):
    expect(a.find(pattern, resource="title", scroll=True, required=False) is not None,
           "Сводка сертификатов не соответствует состоянию зон и отдельных доменов.")


def certificate_domains(a):
    disabled = r"Trust in this certificate is disabled|Доверие этому сертификату отключено"
    individual = r"Selected domains only|Только для выбранных доменов"
    zone_ru = r"Enabled zones: \.ru|Разрешены зоны: \.ru"
    a.step(1)
    settings_page(a, "ca")
    for suffix in ("ru", "рф", "su"):
        checked_switch(a, exact("." + suffix), False)
    certificate_mode(a, disabled)
    a.step(2)
    add_ca(a, "example.org")
    certificate_mode(a, individual)
    add_ca(a, "www.example.org", rejected_by="example.org")
    a.capture("individual-domain-overlap")
    checked_switch(a, exact(".ru"), True)
    certificate_mode(a, zone_ru)
    add_ca(a, "example.ru", rejected_by=".ru")
    checked_switch(a, exact(".ru"), False)
    add_ca(a, "example.ru")
    a.capture("individual-domain-after-zone")
    a.step(3)
    checked_switch(a, exact(".ru"), True)
    certificate_mode(a, zone_ru)
    a.tap(exact("example.ru"), scroll=True)
    a.find(r"Overlapping rules for example\.ru|Перекрытие правил для example\.ru", resource="alertTitle")
    expect(a.find(r"(?s).*(?:Zone|Зона) \.ru.*", resource="message", required=False) is not None,
           "Сведения о пересечении не называют зону .ru.")
    a.capture("individual-domain-covered-by-zone")
    a.tap(r"Close|Закрыть", resource="button1")
    checked_switch(a, exact(".ru"), False)
    certificate_mode(a, individual)
    a.tap(exact("example.ru"), scroll=True)
    a.find(r"Rules for example\.ru|Правила для example\.ru", resource="alertTitle")
    expect(a.find(r"(?s).*(?:this domain and its subdomains|этого домена и его поддоменов).*",
                  resource="message", required=False) is not None, "Сведения не показывают охват домена и поддоменов.")
    a.tap(r"Close|Закрыть", resource="button1")
    remove_ca(a, "example.ru", cancel=True)
    a.find(exact("example.ru"), scroll=True)
    remove_ca(a, "example.ru")
    certificate_mode(a, individual)
    remove_ca(a, "example.org")
    expect(a.find(r"No individual domains yet|Индивидуальных доменов пока нет", required=False) is not None,
           "Пустое состояние индивидуальных доменов не восстановилось.")
    certificate_mode(a, disabled)
    return "Карточка отражает выключенное доверие, точечные правила и зону .ru. Пересечения объяснены, отмена сохраняет правило, удаление последнего отключает доверие."


def remove_ca(a, domain, *, cancel=False):
    a.tap(domain_action_pattern(domain), resource="argon_certificate_actions", scroll=True)
    a.tap(r"Remove|Удалить")
    if cancel:
        a.tap(r"Cancel|Отмена", resource="button2")
    else:
        a.tap(r"Remove|Удалить", resource="button1")


def add_nav(a, domain):
    a.tap(r"Add site|Добавить сайт", scroll=True)
    a.tap(r"Site or link|Сайт или ссылка", scroll=True)
    type_field(a, domain)
    a.tap(r"OK|Done|ОК|Готово")
    a.tap(r"Add to list|Добавить в список")
    a.find(exact(domain), scroll=True)


def remove_nav(a, domain):
    a.tap(exact(domain), scroll=True)
    a.tap(r"Remove|Remove site|Удалить|Удалить сайт")


def set_media_limit(a, minutes):
    bar = a.find(resource="seekbar", scroll=True)
    left, top, right, bottom = bounds(bar)
    low, high = 0, right - left - 1
    samples = []
    while low <= high:
        point = (low + high) // 2
        y = (top + bottom) // 2
        # A tap near the thumb leaves the old value in place. Move the thumb
        # from a distant point so Android handles the interaction as a drag.
        start = right - 1 if point < (right - left) // 2 else left
        a.shell("input", "swipe", start, y, left + point, y, 360)
        reading = a.find(resource="seekbar_value").get("text", "")
        samples.append({"offset": point, "value": reading})
        if not reading.isdigit():
            break
        if int(reading) == minutes:
            a.observe("media-limit", samples)
            return
        if int(reading) > minutes:
            high = point - 1
        else:
            low = point + 1
        left, top, right, bottom = bounds(a.find(resource="seekbar"))
    a.observe("media-limit", samples)
    raise Unavailable(f"Android не подтвердил точное значение лимита {minutes} мин.")


def open_media_editor(a, domain):
    a.tap(r"Add site|Добавить сайт", scroll=True)
    a.tap(r"Site domain|Домен сайта", scroll=True)
    type_field(a, domain)
    a.tap(r"OK|Done|ОК|Готово")


def check_media_limit_boundaries(a):
    actual = []
    for side in ("left", "right"):
        left, top, right, bottom = bounds(a.find(resource="seekbar", scroll=True))
        y = (top + bottom) // 2
        edge = max(0, left - 8) if side == "left" else right + 8
        a.shell("input", "swipe", (left + right) // 2, y, edge, y, 360)
        value = a.find(resource="seekbar_value").get("text", "")
        if not value.isdigit():
            raise Unavailable("Android не сообщил значение лимита на краю шкалы.")
        actual.append(int(value))
    a.observe("media-limit-boundaries", {"min": actual[0], "max": actual[1]})
    expect(tuple(actual) == MEDIA_LIMIT_MINUTES, "Границы лимита воспроизведения отличаются от 1 и 120 минут.")


def add_media(a, domain, *, minutes=None, enabled=True, verify_limits=False):
    open_media_editor(a, domain)
    switch(a, r"Allow in background|Разрешить в фоне", enabled)
    if verify_limits:
        check_media_limit_boundaries(a)
    if minutes is not None:
        set_media_limit(a, minutes)
    a.tap(r"Save|Сохранить", scroll=True)
    a.find(exact(domain), scroll=True)


def remove_media(a, domain):
    delete = r"Delete rule|Удалить правило"
    a.tap(exact(domain), scroll=True)
    a.tap(delete, scroll=True)
    a.tap(delete, resource="button1")


def first_rule_cards(a):
    from android_list_visual import capture_cards
    domains = ("one.example.org", "two.example.net")
    empty = {
        "media": r"No sites yet|Сайтов пока нет",
        "navigation": r"The list is empty\..*|Список пуст\..*",
        "ca": r"No individual domains yet|Индивидуальных доменов пока нет",
    }
    configurations = (("media", add_media, remove_media), ("navigation", add_nav, remove_nav),
                      ("ca", add_ca, remove_ca))
    palettes = {}

    def add_label(key):
        return r"Add domain|Добавить домен" if key == "ca" else r"Add site|Добавить сайт"

    def open_list(key):
        a.launch()
        settings_page(a, key)

    def verify_cards(key, label, labels, step):
        measured = capture_cards(a, f"{key}-{label}", add_label(key), labels, expectation=step)
        palette = (measured["reference"], measured["gutter"])
        if key in palettes:
            expect(palette == palettes[key], f"Палитра списка {key} изменилась после операции {label}.", step)
        else:
            palettes[key] = palette

    a.step(1)
    for key, add, _ in configurations:
        open_list(key)
        a.find(empty[key], scroll=True)
        verify_cards(key, "empty-before", (empty[key],), 1)
        added = []
        for n, domain in enumerate(domains, 1):
            add(a, domain)
            added.append(exact(domain))
            verify_cards(key, f"add-{n}", tuple(added), 1)

    a.step(2)
    for key, _, _ in configurations:
        open_list(key)
        for domain in domains:
            a.find(exact(domain), scroll=True)
        verify_cards(key, "reopened", tuple(map(exact, domains)), 2)

    a.step(3)
    for key, _, remove in configurations:
        open_list(key)
        for n, domain in enumerate(domains, 1):
            remove(a, domain)
            if n == 1:
                a.find(exact(domains[1]), scroll=True)
                remaining = (exact(domains[1]),)
            else:
                a.find(empty[key], scroll=True)
                remaining = (empty[key],)
            expect(not a.matches(a.tree(), exact(domain), resource="title"),
                   f"Правило {domain} осталось после удаления.", 3)
            verify_cards(key, f"remove-{n}", remaining, 3)
    return "На каждом этапе трёх списков измерены реальные фон, боковые отступы, промежутки и скругления карточек; повторное открытие и удаление сохранили оформление."


TIME_RANGES = {
    "last_fifteen_minutes": r"Last 15 minutes|За последние 15 минут|Последние 15 минут",
    "last_hour": r"Last hour|За последний час|Последний час",
    "last_day": r"Last 24 hours|За последние 24 часа|Последние 24 часа",
    "last_week": r"Last 7 days|За последние 7 дней|Последние 7 дней",
    "last_month": r"Last 4 weeks|За последние 4 недели|Последние 4 недели",
    "all_time": r"All time|За всё время|Всё время",
}


def time_range(a):
    node = a.find("|".join(TIME_RANGES.values()))
    return node.get("text") or node.get("content-desc")


def verify_period(a, choice, message):
    actual = time_range(a)
    expect(re.fullmatch(TIME_RANGES[choice], actual, re.IGNORECASE) is not None, message)


def quick_clear(a):
    a.tap(resource="menu_button")
    a.tap(r"Delete browsing data(?:…|\.\.\.)?|Clear browsing data(?:…|\.\.\.)?|Удалить данные браузера(?:…)?",
          scroll=True)


def choose_period(a, value):
    a.tap(exact(time_range(a)))
    a.tap(TIME_RANGES[value])


def clear_period(a):
    a.step(1)
    quick_clear(a)
    verify_period(a, "last_hour", "Начальный период быстрой очистки отличается от последнего часа.")
    a.step(2)
    choose_period(a, "last_day")
    verify_period(a, "last_day", "Быстрая очистка не приняла выбранный период.")
    a.tap(r"Cancel|Отмена")
    quick_clear(a)
    verify_period(a, "last_day", "Быстрая очистка не запомнила выбранный период.")
    a.tap(r"More options|Дополнительные настройки|Дополнительные параметры")
    a.step(3)
    verify_period(a, "last_day", "Полный экран очистки не получил период быстрой очистки.")
    choose_period(a, "all_time")
    verify_period(a, "all_time", "Полный экран не принял верхнюю границу периода очистки.")
    if not a.tap(r"Cancel|Отмена", required=False):
        a.key("KEYCODE_BACK")
    a.launch()
    quick_clear(a)
    verify_period(a, "all_time", "Быстрое окно не получило изменённый период полного экрана.")
    a.capture("shared-clear-period")
    a.tap(r"Cancel|Отмена")


def site_editor(a):
    from android_fixture import secure_fixture
    from android_media import check_deadline, open_media, sample_background
    from https_fixture import CHILD_HOST, FIRST_HOST

    a.step(1)
    settings_page(a, "media")
    switch(a, r"Enable feature|Включить функцию", True)
    add_media(a, FIRST_HOST, minutes=3, verify_limits=True)
    a.tap(exact(FIRST_HOST), scroll=True)
    expect(a.find(resource="seekbar_value", scroll=True).get("text") == "3",
           "После сохранения правило не показывает трёхминутный лимит.")
    expect(not switch(a, r"Include subdomains|Включая поддомены", True),
           "После сохранения родительское правило не покрывает поддомены.")
    a.capture("site-three-minute-limit")
    a.key("KEYCODE_BACK")
    add_media(a, CHILD_HOST, enabled=False)
    a.step(2)
    a.tap(exact(CHILD_HOST), scroll=True)
    a.find(r"Overlaps: 1|Пересечения: 1", resource="argon_background_scope_overlaps", scroll=True)
    a.tap(resource="argon_background_scope_group", scroll=True)
    a.find(rf"(?s).*\b{re.escape(FIRST_HOST)}\b.*", resource="message")
    a.capture("site-overlap")
    a.tap(resource="button1")
    a.launch()
    settings_page(a, "media")
    open_media_editor(a, FIRST_HOST)
    duplicate = a.find(r"This site already has a rule\. Edit the existing rule\.|Для этого сайта уже есть правило.*",
                       scroll=True, required=False)
    save = a.find(r"Save|Сохранить", scroll=True)
    expect(duplicate is not None and save.get("enabled") == "false", "Редактор разрешил сохранить дубликат домена.")
    a.capture("duplicate-rule-rejected")
    a.key("KEYCODE_BACK")
    a.step(3)
    with secure_fixture(a, "media-limit") as (port, _):
        a.browser_toolbar()
        open_media(a, port, CHILD_HOST)
        blocked = sample_background(a, label="blocked-child")
        expect(blocked["after"]["paused"], "Более конкретное правило не остановило дочерний HTTPS-хост.")
        open_media(a, port, FIRST_HOST)
        check_deadline(a, minutes=3)
        a.capture("site-three-minute-limit-expired")
    return "Проверены границы 1–120 минут, сохранение 3 минут, приоритет дочернего запрета, отклонение дубликата и остановка по первоначальному лимиту после паузы и обновления."


CASES = {
    "CA-001": certificate_domains, "LIST-001": first_rule_cards,
    "MEDIA-002": site_editor, "SEARCH-001": search_all, "SEARCH-002": search_keywords,
}
