"""Native settings adapters for the Argon Test APK."""

import re
import time

from android_adapter import APP, Unavailable, expect
from android_home import restart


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
    "ca": (r"Privacy and security|Конфиденциальность и безопасность",),
    "exit": (r"Privacy and security|Конфиденциальность и безопасность",),
}


def exact(value):
    return re.escape(value)


def settings_page(a, key):
    path = PATHS.get(key, ())
    names = "|".join(exact(n) for n in NAMES[key])
    a.settings()
    if not path or a.tap(names, scroll=True, required=False):
        if not path:
            a.tap(names, scroll=True)
        return
    for section in path:
        a.tap(section, scroll=True)
    a.tap(names, scroll=True)


def locale(a, value):
    a.shell("cmd", "locale", "set-app-locales", APP, "--user", "current", "--locales", value)
    a.shell("am", "force-stop", APP)
    a.launch()
    a.find(resource="menu_button")


def start_search(a):
    a.settings()
    if not a.tap(r"Search settings|Search|Поиск настроек|Поиск", required=False):
        a.tap(resource="search")
    a.find(kind="EditText")


def search(a, value):
    node = a.find(kind="EditText")
    a.replace_text(node, value)
    if not value:
        return
    for _ in range(3):
        node = a.find(kind="EditText")
        if node.get("text", "").casefold() == value.casefold():
            return
    raise Unavailable(f"Поле настроек не подтвердило ввод тестового запроса «{value}».")


def search_result(a, query, title, *, enter=False):
    search(a, query)
    pattern = exact(title)
    result = a.find(pattern, required=False)
    expect(result is not None, f"По запросу «{query}» не найден пункт «{title}».")
    tree = a.tree()
    duplicates = a.matches(tree, pattern)
    expect(len(duplicates) == 1, f"В поиске показано несколько совпадающих пунктов «{title}».", 2)
    if enter:
        a.tap_node(result)
        opened = a.tree()
        expect(not a.matches(opened, kind="EditText") or
               len(a.matches(opened, pattern)) > 0,
               f"Поиск не открыл результат «{title}».", 2)
        a.capture("search-result")
        a.key("KEYCODE_BACK")
        if not a.find(kind="EditText", required=False):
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
            a.key("KEYCODE_BACK")
            a.launch()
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
    for index, (lang, words) in enumerate((
        ("en-US", ["Switching to apps", "LINKS", "apps", "external apps", "phone", "calls"]),
        ("ru-RU", ["Переходы в приложения", "ПЕРЕХОДЫ", "открытие ссылок", "ссылки", "приложения",
                   "внешние приложения", "телефон", "звонки"]),
    )):
        a.step(2 if index == 0 else 1)
        locale(a, lang)
        start_search(a)
        target = NAMES["navigation"][index]
        for word in words:
            search_result(a, word, target, enter=True)
            records.append({"language": lang, "query": word, "result": target})
        search(a, "argonadaptermissingzqx")
        expect(not a.find(exact(target), required=False), "Поиск оставил результат от предыдущего запроса.", 3)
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
        a.key("KEYCODE_BACK")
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
    remove_ca(a, "example.ru")
    remove_ca(a, "example.org")
    expect(a.find(r"No individual domains yet|Индивидуальных доменов пока нет", required=False) is not None,
           "Пустое состояние индивидуальных доменов не восстановилось.")
    return "Зоны переключаются, перекрывающиеся домены отклоняются, точечное исключение добавляется при отключённой зоне и удаляется."


def remove_ca(a, domain):
    a.tap(exact(domain), scroll=True)
    if not a.tap(r"Remove|Удалить", required=False):
        a.tap(rf"Actions for {exact(domain)}|Действия для {exact(domain)}", scroll=True)
        a.tap(r"Remove|Удалить")
    a.tap(r"Remove|Удалить", required=False)


def add_nav(a, domain):
    a.tap(r"Add site|Добавить сайт", scroll=True)
    type_field(a, domain)
    a.tap(r"Add to list|Добавить в список")
    a.find(exact(domain), scroll=True)


def remove_nav(a, domain):
    a.tap(exact(domain), scroll=True)
    a.tap(r"Remove|Remove site|Удалить|Удалить сайт")


def add_media(a, domain, *, minutes=None):
    a.tap(r"Add site|Добавить сайт", scroll=True)
    type_field(a, domain)
    if minutes is not None:
        nodes = a.matches(a.tree(), kind="EditText")
        if len(nodes) > 1:
            a.replace_text(nodes[-1], str(minutes))
        else:
            a.tap(r"(Session limit|Time limit|Лимит сеанса|Лимит).*", scroll=True)
            type_field(a, str(minutes))
            a.tap(r"OK|Done|ОК|Готово", required=False)
    a.tap(r"Save|Сохранить", scroll=True)
    a.find(exact(domain), scroll=True)


def remove_media(a, domain):
    a.tap(exact(domain), scroll=True)
    a.tap(r"Remove|Delete|Удалить", scroll=True)
    a.tap(r"Remove|Delete|Удалить", required=False)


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
    a.key("KEYCODE_BACK")
    quick_clear(a)
    expect(time_range(a) in {"Last 24 hours", "За последние 24 часа"},
           "Быстрая очистка не запомнила выбранный период.")
    a.tap(r"More options|Дополнительные настройки|Дополнительные параметры")
    a.step(3)
    expect(time_range(a) in {"Last 24 hours", "За последние 24 часа"},
           "Полный экран очистки не получил период быстрой очистки.")
    choose_period(a, r"Last 7 days|За последние 7 дней")
    a.key("KEYCODE_BACK")
    a.launch()
    quick_clear(a)
    expect(time_range(a) in {"Last 7 days", "За последние 7 дней"},
           "Быстрое окно не получило изменённый период полного экрана.")
    a.capture("shared-clear-period")
    raise Unavailable("Выбранные периоды быстрой и полной очистки сверены. Не подтверждена сохранность контрольных данных после отмены.")


def site_editor(a):
    a.step(1)
    settings_page(a, "media")
    switch(a, r"Enable feature|Включить функцию", True)
    add_media(a, "example.org", minutes=3)
    a.capture("site-three-minute-limit")
    a.step(2)
    add_media(a, "sub.example.org")
    a.tap(r"sub\.example\.org", scroll=True)
    a.find(r"Scope and overlaps|Область и пересечения", scroll=True)
    a.capture("site-overlap")
    a.step(3)
    raise Unavailable("Редактор и пересечение правил открылись. Действие лимита требует медиастраницы с наблюдаемым воспроизведением.")


CASES = {
    "CA-001": certificate_domains, "CLEAR-001": clear_period, "LIST-001": first_rule_cards,
    "MEDIA-002": site_editor, "SEARCH-001": search_all, "SEARCH-002": search_keywords,
}
