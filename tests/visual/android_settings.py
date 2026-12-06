"""Native settings adapters for the Argon Test APK."""

import re
import time

from android_adapter import APP, Unavailable, bounds, expect


MEDIA_LIMIT_MINUTES = (1, 120)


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


def exact(value):
    return re.escape(value)


def settings_page(a, key):
    path = PATHS.get(key, ())
    names = "|".join(exact(n) for n in NAMES[key])
    a.settings()
    for section in path:
        a.tap(section, scroll=True)
    a.tap(names, scroll=True)


def locale(a, value):
    a.shell("cmd", "locale", "set-app-locales", APP, "--user", "current", "--locales", value)
    a.shell("am", "force-stop", APP)
    a.disconnect_devtools()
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


def search(a, value):
    a.tap(resource="clear_text", required=False)
    a.tap(resource="search_query", kind="EditText")
    if value:
        a.text(value)
    a.hide_keyboard()


def result_list(a, pattern):
    """Read search results only, excluding the underlying list of preferences."""
    previous = None
    for _ in range(9):
        tree = a.tree()
        if not a.matches(tree, resource="search_query"):
            raise Unavailable("Глобальное поле поиска настроек закрылось до проверки результата.")
        lists = a.matches(tree, resource="recycler_view")
        if len(lists) < 2:
            if a.matches(tree, resource="empty_state_text_title"):
                return []
            time.sleep(0.3)
            continue
        results = lists[-1]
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


def search_result(a, query, title, *, enter=False, destination=None):
    search(a, query)
    pattern = exact(title)
    results = result_list(a, pattern)
    expect(bool(results), f"По запросу «{query}» не найден пункт «{title}».")
    expect(len(results) == 1, f"В поиске показано несколько совпадающих пунктов «{title}».", 2)
    if enter:
        a.tap_node(results[0])
        a.find(pattern)
        if a.matches(a.tree(), resource="search_query"):
            raise Unavailable(f"Android не подтвердил переход из поиска к «{title}».")
        if destination and not a.matches(a.tree(), destination):
            # Chromium can open the parent settings page and bring the matching row into view.
            a.tap(pattern, resource="title")
            a.find(destination)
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
            actual.append((lang, key, names[index]))
            a.browser_toolbar()
    a.observe("visible-settings", actual)
    a.step(2)
    results = []
    for index, lang in enumerate(("en-US", "ru-RU")):
        locale(a, lang)
        start_search(a)
        for names in NAMES.values():
            title = names[index]
            for value in (title, title.split()[0][:max(3, len(title.split()[0]) // 2)]):
                search_result(a, value, title, enter=True)
                results.append({"language": lang, "query": value, "result": title})
    a.step(3)
    a.observe("settings-search-results", results)
    a.step(4)
    return "Фактические названия и переходы семи пунктов проверены по полным и частичным запросам на русском и английском."


def search_keywords(a):
    records = []
    for number, (lang, index, words) in enumerate((
        ("ru-RU", 1, ["Переходы в приложения", "ПЕРЕХОДЫ", "открытие ссылок", "ссылки", "приложения",
                   "внешние приложения", "телефон", "звонки"]),
        ("en-US", 0, ["Switching to apps", "LINKS", "apps", "external apps", "phone", "calls"]),
    ), 1):
        a.step(number)
        locale(a, lang)
        start_search(a)
        target = NAMES["navigation"][index]
        for i, word in enumerate(words):
            search_result(a, word, target, enter=(i == 0), destination=r"Link navigation mode|Режим переходов")
            records.append({"language": lang, "query": word, "result": target})
        search(a, "argonadaptermissingzqx")
        a.find(resource="empty_state_text_title")
        expect(not a.matches(a.tree(), exact(target), resource="title"),
               "Поиск оставил результат от предыдущего запроса.", 3)
        search(a, "")
        search_result(a, words[0], target)
    a.step(4)
    a.observe("search-keywords", records)
    return "Оба языка и регистр проверены. Переключение ссылки открывается, пустой результат и повторный поиск работают."


def switch(a, label, value):
    node = a.find(label, scroll=True)
    tree = a.tree()
    parents = {child: parent for parent in tree.iter() for child in parent}
    matches = a.matches(tree, label)
    row = matches[-1] if matches else node
    for _ in range(5):
        controls = [child for child in row.iter("node") if child.get("checkable") == "true"]
        if len(controls) == 1:
            old = controls[0].get("checked") == "true"
            if old != value:
                a.tap_node(controls[0] if controls[0].get("clickable") == "true" else row)
                return True
            return False
        if row not in parents:
            break
        row = parents[row]
    raise Unavailable(f"Не удалось прочитать состояние переключателя {label}.")


def type_field(a, value):
    node = a.find(kind="EditText")
    a.replace_text(node, value)


def add_ca(a, domain, *, reject=False):
    a.tap(r"Add domain|Добавить домен", scroll=True)
    type_field(a, domain)
    a.tap(r"Add|Добавить")
    if reject:
        error = a.find(r"Trust is already provided through:.*|This domain is already in the list\.|"
                       r"Enter a specific site\..*|Trust.*already.*|.*уже.*", required=False)
        expect(error is not None, f"Правило {domain} не отклонено как перекрывающееся.")
        a.tap(r"Cancel|Отмена")
        return
    expect(a.find(exact(domain), scroll=True, required=False) is not None, f"Домен {domain} не появился в списке.")


def zone(a, zone, value):
    switch(a, rf"(?:.*\s)?\.{re.escape(zone)}(?:\s.*)?", value)


def certificate_domains(a):
    a.step(1)
    settings_page(a, "ca")
    for suffix in ("ru", "рф", "su"):
        zone(a, suffix, False)
    add_ca(a, "example.org")
    add_ca(a, "www.example.org", reject=True)
    a.capture("individual-domain-overlap")
    a.step(2)
    zone(a, "ru", True)
    add_ca(a, "example.ru", reject=True)
    zone(a, "ru", False)
    add_ca(a, "example.ru")
    a.capture("individual-domain-after-zone")
    a.step(3)
    a.tap(exact("example.ru"), scroll=True)
    a.find(r"Rules for example\.ru|Правила для example\.ru", resource="alertTitle")
    a.tap(r"Close|Закрыть", resource="button1")
    remove_ca(a, "example.ru", cancel=True)
    a.find(exact("example.ru"), scroll=True)
    remove_ca(a, "example.ru")
    remove_ca(a, "example.org")
    expect(a.find(r"No individual domains yet|Индивидуальных доменов пока нет", required=False) is not None,
           "Пустое состояние индивидуальных доменов не восстановилось.")
    return "Зоны переключаются, перекрывающиеся домены отклоняются, точечное исключение добавляется при отключённой зоне и удаляется."


def remove_ca(a, domain, *, cancel=False):
    a.tap(rf".*{exact(domain)}.*", resource="argon_certificate_actions", scroll=True)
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
    domains = ("one.example.org", "two.example.net")
    a.step(1)
    for key, add, remove in (("media", add_media, remove_media), ("navigation", add_nav, remove_nav),
                             ("ca", add_ca, remove_ca)):
        a.launch()
        settings_page(a, key)
        for n, domain in enumerate(domains, 1):
            add(a, domain)
            a.capture(f"{key}-add-{n}")
        a.key("KEYCODE_BACK")
        a.launch()
        settings_page(a, key)
        for domain in domains:
            a.find(exact(domain), scroll=True)
        a.capture(f"{key}-reopened")
        for n, domain in enumerate(domains, 1):
            remove(a, domain)
            expect(not a.find(exact(domain), required=False), f"Правило {domain} осталось после удаления.")
            a.capture(f"{key}-remove-{n}")
    a.step(2)
    a.step(3)
    raise Unavailable("Карточки добавлены, повторно открыты и удалены. Для цветов, отступов и скруглений сохранены кадры до и после повторного входа.")


def time_range(a):
    node = a.find(r"Last hour|Last 24 hours|Last 7 days|Last 4 weeks|All time|"
                  r"За последний час|Последний час|За последние 24 часа|За всё время")
    return node.get("text") or node.get("content-desc")


def quick_clear(a):
    a.tap(resource="menu_button")
    a.tap(r"Delete browsing data(?:…|\.\.\.)?|Clear browsing data(?:…|\.\.\.)?|Удалить данные браузера(?:…)?",
          scroll=True)


def choose_period(a, value):
    a.tap(exact(time_range(a)))
    a.tap(value)


def clear_period(a):
    a.step(1)
    quick_clear(a)
    expect(time_range(a) in {"Last hour", "За последний час", "Последний час"},
           "Начальный период быстрой очистки отличается от последнего часа.")
    a.step(2)
    choose_period(a, r"Last 24 hours|За последние 24 часа")
    a.tap(r"Cancel|Отмена")
    quick_clear(a)
    expect(time_range(a) in {"Last 24 hours", "За последние 24 часа"},
           "Быстрая очистка не запомнила выбранный период.")
    a.tap(r"More options|Дополнительные настройки|Дополнительные параметры")
    a.step(3)
    expect(time_range(a) in {"Last 24 hours", "За последние 24 часа"},
           "Полный экран очистки не получил период быстрой очистки.")
    choose_period(a, r"Last 7 days|За последние 7 дней")
    if not a.tap(r"Cancel|Отмена", required=False):
        a.key("KEYCODE_BACK")
    a.launch()
    quick_clear(a)
    expect(time_range(a) in {"Last 7 days", "За последние 7 дней"},
           "Быстрое окно не получило изменённый период полного экрана.")
    a.capture("shared-clear-period")
    a.tap(r"Cancel|Отмена")


def site_editor(a):
    a.step(1)
    settings_page(a, "media")
    switch(a, r"Enable feature|Включить функцию", True)
    add_media(a, "example.org", minutes=3, verify_limits=True)
    a.capture("site-three-minute-limit")
    add_media(a, "sub.example.org", enabled=False)
    a.step(2)
    a.tap(r"sub\.example\.org", scroll=True)
    a.find(r"Overlaps: 1|Пересечения: 1", resource="argon_background_scope_overlaps", scroll=True)
    a.tap(resource="argon_background_scope_group", scroll=True)
    a.find(r"(?s).*\bexample\.org\b.*", resource="message")
    a.capture("site-overlap")
    a.tap(resource="button1")
    a.launch()
    settings_page(a, "media")
    open_media_editor(a, "example.org")
    duplicate = a.find(r"This site already has a rule\. Edit the existing rule\.|Для этого сайта уже есть правило.*",
                       scroll=True, required=False)
    save = a.find(r"Save|Сохранить", scroll=True)
    expect(duplicate is not None and save.get("enabled") == "false", "Редактор разрешил сохранить дубликат домена.")
    a.capture("duplicate-rule-rejected")
    a.key("KEYCODE_BACK")
    a.step(3)
    raise Unavailable("Редактор подтвердил границы 1–120 мин., лимит 3 мин., пересечение и запрет дубликата. Действие лимита требует управляемой HTTPS-медиастраницы.")


CASES = {
    "CA-001": certificate_domains, "LIST-001": first_rule_cards,
    "MEDIA-002": site_editor, "SEARCH-001": search_all, "SEARCH-002": search_keywords,
}
