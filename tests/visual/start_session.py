"""Cold restart with real tab cards and optional unpacked MV3 actions."""
from contextlib import ExitStack
import json
import time
from uuid import uuid4

from android_adapter import ExpectationFailed, Unavailable, expect, preserving_cleanup
from android_extension_toolbar import install_action_fixture, popup
from android_home import native_new_tab, wait_foreground_document
from ua_fixture import Fixture


TITLES = ("Argon Start A", "Argon Start B")


def session_pages():
    return {f"/start-{index}": (
        (f'<!doctype html><meta name="viewport" content="width=device-width">'
         f'<title>{title}</title><h1>{title}</h1>'
         '<button onclick="this.value=String(Number(this.value)+1)" value="0">Check</button>').encode(),
        "text/html") for index, title in enumerate(TITLES)}


def check_document(a, pages, index, label):
    title = TITLES[index]
    condition = (f"document.title === {json.dumps(title)} && document.readyState === 'complete'"
                 " && !!document.querySelector('button')?.getClientRects().length")
    try:
        wait_foreground_document(a, pages[index], condition, label=label)
    except Unavailable:
        # A visible, different session page is evidence of a wrong selection.
        # Missing DevTools alone cannot establish that the browser lost a tab.
        for tab in a.tabs():
            if tab.get("type", "page") == "page" and tab["url"] != pages[index]:
                a.use_tab(tab["id"])
                try:
                    wrong = a.evaluate("document.visibilityState === 'visible' && location.href !== "
                                       + json.dumps(pages[index]))
                except Unavailable:
                    continue
                expect(not wrong, f"Вместо {title} открылась другая страница.")
        raise
    value = "Number(document.querySelector('button').value)"
    before = a.evaluate(value)
    a.web_click("button")
    after = a.evaluate(value)
    a.observe(label, {"title": title, "before": before, "after": after})
    expect(isinstance(before, int) and after == before + 1, f"Страница {title} не реагирует на кнопку.")
    a.capture(label)


def switch_card(a, pages, index, label, *, preparing=False):
    a.tap(resource="tab_switcher_button")
    # Restored background tabs can be frozen and absent from CDP until selected.
    for attempt in range(4):
        grid = a.find(resource="tab_list_recycler_view")
        cards = a.matches(grid, resource="tab_title")
        titles = [node.get("text", "") for node in cards]
        if sorted(titles) == sorted(TITLES):
            break
        if attempt < 3:
            time.sleep(.4)
    a.observe(label + "-cards", titles)
    a.capture(label + "-overview")
    if sorted(titles) != sorted(TITLES):
        if preparing or not cards:
            raise Unavailable("Не подтверждены две контрольные карточки в обзоре вкладок.")
        expect(False, "После запуска изменился набор карточек двух обычных вкладок.")
    a.tap_node(cards[titles.index(TITLES[index])])
    a.find(resource="menu_button")
    check_document(a, pages, index, label)


def check_actions(a, items, phase):
    for item in items:
        try:
            # Empty visible set forces the actual extensions menu, not a toolbar pin.
            popup(a, item, set())
        except ExpectationFailed as error:
            if phase == "before":
                raise Unavailable(str(error), reason="PRECONDITION") from error
            raise ExpectationFailed(1, str(error)) from error
        a.observe(f"{phase}-{item['id']}", {"id": item["id"], "marker": item["marker"]})
        a.find(resource="menu_button")


def restore_session(a):
    from android_start import cold_launch

    a.step(1)
    resources = session_pages()
    with ExitStack() as stack:
        port = stack.enter_context(Fixture(a.folder / "session.jsonl", resources=resources))
        stack.enter_context(a.reverse(port))
        pages = [f"http://127.0.0.1:{port}{path}" for path in resources]
        items = []
        a.browser_toolbar()
        if a.case == "START-003":
            for number in (1, 2):
                directory = f"argon-start-{uuid4().hex}-{number}"
                remote = "/sdcard/Download/" + directory
                stack.enter_context(preserving_cleanup(a, f"start-extension-{number}",
                                    lambda path=remote: a.shell("rm", "-rf", path)))
                items.append(install_action_fixture(a, name=f"Argon start {number}",
                             marker=f"Argon start popup {number}", directory=directory))
            if len({item["id"] for item in items}) != 2:
                raise Unavailable("Не подтверждены два разных расширения.", reason="PRECONDITION")
        for index, url in enumerate(pages):
            if index:
                native_new_tab(a)
            if a.navigate(url):
                raise Unavailable("Не удалось открыть контрольную страницу.", reason="PRECONDITION")
            check_document(a, pages, index, f"seed-{index}")
            if not index:
                check_actions(a, items, "before")
        switch_card(a, pages, 1, "before-stop", preparing=True)
        a.step(2)
        cold_launch(a, "session")
        a.step(3)
        # Never navigate/open after the stop. Verify selection before touching the tab grid.
        check_document(a, pages, 1, "restored-active")
        for index in range(len(pages)):
            switch_card(a, pages, index, f"restored-{index}")
        check_actions(a, items, "after")
        return ("После остановки активна вторая вкладка. Обе страницы открыты по исходным адресам "
                "и реагируют на ввод." + (" Оба расширения открыли свои окна." if items else ""))


CASES = dict.fromkeys(("START-002", "START-003"), restore_session)
