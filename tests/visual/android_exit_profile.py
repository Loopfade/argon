"""Local-only profile controls for the isolated EXIT-001 and EXIT-004 cases."""

import json
import os
import re
import time
from pathlib import Path
from uuid import uuid4

from android_adapter import APP, Unavailable, bounds, expect
from android_settings import switch_control
from ua_fixture import Fixture
from https_fixture import FIRST_HOST


AUTOFILL = r"Autofill and passwords|Автозаполнение и пароли"
AUTOFILL_OPTIONS = r"Autofill services|Autofill settings|Сервисы автозаполнения|Настройки автозаполнения|Службы автозаполнения"
RESTART_AUTOFILL = r"(?:Restart|Перезапустить)(?: (?:Argon(?: Test)?|Chromium|Chrome|Titanium|браузер))?"
ADDRESSES = r"Contact info|Contact information|Addresses and more|Контактные данные|Адреса и другие данные"
ADD_ADDRESS = r"Add address|Добавить адрес"
MANAGER = r"Password Manager|Менеджер паролей"
SAVE_PASSWORDS = r"Save passwords|Сохранение паролей|Сохранять пароли"
SAVE_PASSWORD_PROMPT = r"(?:Save\s+(?:your\s+)?password|Сохранить\s+парол[ья]).*"
EMPTY_PASSWORDS = r"Saved passwords will appear here\.|Здесь появятся сохран[её]нные пароли\."
PROFILE_NAME = "Argon Exit Fixture"
LOGIN = "ArgonExitFixture"
PASSWORD_SITE = rf"(?:(?:http://)?127\.0\.0\.1|(?:https://)?{re.escape(FIRST_HOST)})(?::\d+)?/?"
LOGIN_FORM = b"""<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Argon local login</title><form action="/login-complete" method="post">
<label>Username <input id="login" name="username" autocomplete="username"></label><br>
<label>Password <input id="secret" name="password" type="password" autocomplete="current-password"></label><br>
<button type="submit" id="sign-in">Sign in</button></form>"""


def owned(a, tree, pattern=None, **options):
    return [node for node in a.matches(tree, pattern, **options) if node.get("package") == APP]


def open_profile_page(a, category):
    a.settings()
    section = a.find(AUTOFILL, required=False, scroll=True)
    if section is not None:
        if section.get("package") != APP:
            raise Unavailable("Настройки автозаполнения открыты вне Argon.")
        a.tap_node(section)
    row = a.find(category, scroll=True)
    if row.get("package") != APP or row.get("enabled") != "true":
        raise Unavailable("Локальная настройка профиля Argon недоступна.")
    a.tap_node(row)


def read_autofill_provider(a):
    open_profile_page(a, AUTOFILL_OPTIONS)
    for _ in range(3):
        tree = a.tree()
        options = []
        for suffix in ("default", "opt_in"):
            rows = owned(a, tree, resource="autofill_third_party_filling_" + suffix)
            if len(rows) != 1:
                break
            row = rows[0]
            radios = owned(a, row, resource="radio_button")
            if not radios and row.get("checkable") == "true":
                radios = [row]
            if len(radios) != 1 or radios[0].get("checkable") != "true":
                break
            checked = radios[0].get("checked")
            if checked not in ("true", "false"):
                break
            options.append((row, checked == "true"))
        if len(options) == 2 and options[0][1] != options[1][1]:
            return options[0]
        time.sleep(.35)
    raise Unavailable("Не подтверждён однозначный выбор провайдера автозаполнения Argon.")


def select_local_autofill(a):
    # Vanadium defaults to the Android framework. EXIT exercises Argon's
    # local password store, not an installed system credential provider.
    row, local = read_autofill_provider(a)
    a.observe("exit-autofill-provider-initial", {"local": local})
    if not local:
        if row.get("enabled") != "true":
            raise Unavailable("Встроенное автозаполнение недоступно.")
        previous = a.process_id()
        if not re.fullmatch(r"[1-9][0-9]*", previous):
            raise Unavailable("Перед сменой провайдера не подтверждён процесс Argon.")
        a.tap_node(row)
        confirm = a.find(RESTART_AUTOFILL, resource="positive_button")
        if confirm.get("package") != APP or confirm.get("enabled") != "true":
            raise Unavailable("Не подтверждена кнопка перезапуска Argon.")
        a.tap_node(confirm)
        a.disconnect_devtools()
        a.wait_process_replaced(previous)
        a.browser_toolbar()
        _, local = read_autofill_provider(a)
        a.observe("exit-autofill-provider-restored", {"local": local})
        if not local:
            raise Unavailable("Встроенное автозаполнение не выбрано после перезапуска Argon.")
    a.browser_toolbar()


def read_profile(a, key):
    """Only acknowledge absence on a loaded list, never on a missing screen."""
    password = key == "password"
    open_profile_page(a, MANAGER if password else ADDRESSES)
    previous = None
    for _ in range(5):
        tree = a.tree()
        present = None
        if password and owned(a, tree, SAVE_PASSWORDS):
            if owned(a, tree, LOGIN) and owned(a, tree, PASSWORD_SITE):
                present = True
            elif owned(a, tree, EMPTY_PASSWORDS):
                present = False
        elif not password and owned(a, tree, ADD_ADDRESS) and owned(a, tree, ADDRESSES):
            # The disposable profile starts empty and has exactly one local row.
            present = bool(owned(a, tree, PROFILE_NAME, resource="title"))
        if present is not None and previous == present:
            return present
        previous = present
        time.sleep(.4)
    raise Unavailable("Нет двух согласованных наблюдений локального списка профиля.")


def seed_password(a):
    tls_value = os.environ.get("ARGON_VISUAL_TLS_DIR")
    if not tls_value:
        raise Unavailable("Для тестового входа требуется локальная HTTPS-фикстура.")
    tls_dir = Path(tls_value)
    row, toggle = switch_control(a, SAVE_PASSWORDS)
    if toggle.get("checked") != "true":
        a.tap_node(toggle if toggle.get("clickable") == "true" else row)
        if switch_control(a, SAVE_PASSWORDS)[1].get("checked") != "true":
            raise Unavailable("Локальное сохранение паролей выключено.")
    a.browser_toolbar()
    password = uuid4().hex
    resources = {"/login": (LOGIN_FORM, "text/html; charset=utf-8")}
    with Fixture(a.folder / "exit-password-traffic.jsonl", tls_dir=tls_dir,
                 resources=resources, login=(LOGIN, password)) as port, a.reverse(port):
        return submit_local_login(a, f"https://{FIRST_HOST}:{port}/", password)


def tap_login_control(a, selector):
    # Calculate an unobstructed hit point in the current viewport; do not call
    # element.click(), which does not synthesize a trusted input event.
    point = a.wait_web(f"""(() => {{
        const node = document.querySelector({json.dumps(selector)});
        if (!node || node.disabled || document.visibilityState !== 'visible') return false;
        node.scrollIntoView({{block: 'center', inline: 'nearest', behavior: 'instant'}});
        const rect = node.getBoundingClientRect();
        const x = rect.x + rect.width / 2;
        const y = rect.y + rect.height / 2;
        if (!node.contains(document.elementFromPoint(x, y))) return false;
        return {{x, y}};
    }})()""")
    # Keep press and release on the same DevTools connection.
    a.cdp("clickAt", point)


def password_save_action(a, tree):
    """Only choose a Save action inside one identifiable password prompt."""
    banners = owned(a, tree, resource="message_banner")
    prompts = [banner for banner in banners if owned(
        a, banner, SAVE_PASSWORD_PROMPT, resource="message_title")]
    primary = [button for banner in prompts
               for button in owned(a, banner, r"Save|Сохранить", resource="message_primary_button")
               if button.get("enabled", "true") == "true" and bounds(button)]
    # Resource and TextView searches can identify the same accessibility node.
    titles = set(owned(a, tree, SAVE_PASSWORD_PROMPT, resource="message_title"))
    titles.update(owned(a, tree, SAVE_PASSWORD_PROMPT, kind="TextView"))
    observed = {"banners": len(banners), "password_prompts": len(titles),
                "save_actions": len(primary)}
    if len(titles) != 1 or len(prompts) > 1:
        return None, observed
    if len(prompts) == len(primary) == 1:
        return primary[0], observed
    if primary:
        return None, observed
    # Some password dialogs expose a standard Button instead of a banner
    # primary action. Scope the alternative to the title's own dialog/banner;
    # neither unrelated message banners nor a Save elsewhere are sufficient.
    parents = {child: parent for parent in tree.iter() for child in parent}
    title = next(iter(titles))
    container = parents.get(title)
    while container is not None and container.tag == "node":
        if container.get("package") != APP:
            break
        resource = container.get("resource-id", "").rsplit(":id/", 1)[-1]
        if (resource in {"message_banner", "modal_dialog_view", "dialog", "parentPanel", "alert_dialog"}
                or container.get("class", "").endswith("Dialog")):
            buttons = [button for button in owned(a, container, r"Save|Сохранить", kind="Button")
                       if button.get("enabled", "true") == "true" and bounds(button)]
            observed["save_actions"] = len(buttons)
            return (buttons[0] if len(buttons) == 1 else None), observed
        container = parents.get(container)
    return None, observed


def enter_test_password(a, password):
    try:
        a.text(password)
    except Unavailable:
        # A chained ADB timeout can include the command and its text argument.
        raise Unavailable("Не удалось ввести синтетический пароль.") from None


def submit_local_login(a, url, password):
    login_url = url + "login"
    if a.navigate(login_url):
        raise Unavailable("Не открыт сайт тестового входа.")
    a.wait_web(f"location.href === {json.dumps(login_url)} && document.readyState === 'complete' && "
               "document.visibilityState === 'visible' && isSecureContext && !!document.querySelector('#secret')")
    a.observe('exit-password-form-ready', {'ready': True})
    # The previous JS focus/click plus Input.insertText produced a real POST,
    # but no native password prompt on either toolbar. Feed Android key events
    # into actually tapped fields and submit via a trusted browser input event.
    # Do not log the generated password or the DOM/input values.
    tap_login_control(a, "#login")
    a.wait_web("document.activeElement === document.querySelector('#login')")
    a.text(LOGIN)
    tap_login_control(a, "#secret")
    a.wait_web("document.activeElement === document.querySelector('#secret')")
    enter_test_password(a, password)
    a.wait_web(f"document.querySelector('#login').value === {json.dumps(LOGIN)} && "
               "document.querySelector('#secret').value.length === 32")
    # Blur the focused web input; BACK could instead navigate away if
    # Chromium has already started hiding the IME asynchronously.
    a.evaluate("document.activeElement?.blur(); true")
    a.wait_keyboard_hidden()
    a.wait_web(f"location.href === {json.dumps(login_url)} && "
               f"document.querySelector('#login')?.value === {json.dumps(LOGIN)} && "
               "document.querySelector('#secret')?.value.length === 32")
    a.observe("exit-password-input-ready", {"ready": True})
    tap_login_control(a, "#sign-in")
    # The transient Save banner can disappear while CDP waits for page load.
    # Keep only structural observations. Native prompts can contain account data.
    saved, observations = await_password_prompt(a)
    account = (f"location.origin === {json.dumps(url.rstrip('/'))} && location.pathname === '/account' && "
               "isSecureContext && window.top === window && document.visibilityState === 'visible' && "
               f"document.readyState === 'complete' && document.querySelector('#account')?.textContent === {json.dumps(LOGIN)}")
    a.wait_web(account)
    a.observe("exit-password-login-complete", {"account_loaded": True})
    if not saved:
        a.observe("exit-password-prompt-unresolved", observations)
        raise Unavailable("Не подтверждена единственная кнопка сохранения пароля синтетического сайта.")


def await_password_prompt(a):
    observations = []
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        tree = a.tree()
        button, observation = password_save_action(a, tree)
        observations.append(observation)
        if button is not None:
            a.observe('exit-password-prompt-found', observations)
            a.tap_node(button)
            a.observe('exit-password-save-action', {'tapped': True})
            return True, observations
        time.sleep(.4)
    return False, observations


def address_fields(a, tree):
    # The Android address editor can use suggestion fields instead of EditText.
    return [node for node in owned(a, tree)
            if node.get("class", "").endswith(("EditText", "AutoCompleteTextView"))]


def address_name_field(a, tree):
    labels = r"(?:Full name|Name|Имя|Имя и фамилия|ФИО)\s*\*?"
    fields = address_fields(a, tree)
    matches = [node for node in fields
               if any(re.fullmatch(labels, node.get(k, ""), re.I) for k in ("text", "content-desc", "hint"))]
    if not matches:
        # Some editors expose the floating label separately from its text box.
        parents = {child: parent for parent in tree.iter() for child in parent}
        for label in owned(a, tree, labels, kind="TextView"):
            container = parents.get(label)
            if container is not None and container.get("package") == APP:
                children = address_fields(a, container)
                if len(children) == 1 and not children[0].get("text"):
                    matches.append(children[0])
    if len(matches) != 1:
        a.observe("exit-autofill-name-unresolved", {"fields": len(fields), "candidates": len(matches)})
        raise Unavailable("Редактор локального профиля не показал однозначное поле имени.")
    return matches[0]


def address_save_button(a, tree):
    """Find Save by scrolling the editor containing the entered test name."""
    fields = [node for node in address_fields(a, tree) if node.get("text") == PROFILE_NAME]
    if len(fields) != 1:
        raise Unavailable("В редакторе адреса не подтверждено введённое имя.")
    parents = {child: parent for parent in tree.iter() for child in parent}
    node = fields[0]
    scroll = None
    while node in parents:
        node = parents[node]
        if node.get("package") == APP and node.get("scrollable") == "true" and bounds(node):
            scroll = node
            break
    signature = None if scroll is None else (scroll.get("resource-id"), scroll.get("class"), bounds(scroll))
    for attempt in range(9):
        buttons = owned(a, tree, resource="editor_dialog_done_button")
        if not buttons:
            buttons = owned(a, tree, r"Save|Done|Сохранить|Готово", kind="Button")
        if len(buttons) == 1 and buttons[0].get("enabled") == "true" and bounds(buttons[0]):
            return buttons[0]
        if buttons or signature is None or attempt == 8:
            break
        containers = [n for n in tree.iter("node") if n.get("package") == APP
                      and n.get("scrollable") == "true"
                      and (n.get("resource-id"), n.get("class"), bounds(n)) == signature]
        if len(containers) != 1:
            break
        left, top, right, bottom = bounds(containers[0])
        x = (left + right) // 2
        a.shell("input", "swipe", x, top + (bottom - top) * 7 // 8,
                x, top + (bottom - top) // 2, 380)
        tree = a.tree()
    raise Unavailable("В редакторе адреса не найдена доступная кнопка сохранения.")


def seed_autofill(a):
    a.tap(ADD_ADDRESS)
    try:
        # The keyboard covers the save action on the phone display.
        a.find(ADD_ADDRESS)
        a.hide_keyboard()
        a.wait_keyboard_hidden()
        a.tap_node(address_name_field(a, a.tree()))
        a.text(PROFILE_NAME)
        a.hide_keyboard()
        a.wait_keyboard_hidden()
        done = address_save_button(a, a.tree())
        a.tap_node(done)
        a.find(PROFILE_NAME, resource="title")
    except Unavailable:
        a.hide_keyboard()
        a.tap(resource="payments_edit_cancel_button", required=False)
        raise


def seed_exit_profile(a, url, *, full):
    seeded = set()
    for key in (("password", "autofill") if full else ("password",)):
        try:
            if key == "password":
                select_local_autofill(a)
            if read_profile(a, key):
                raise Unavailable("Синтетическая запись уже существовала до подготовки.")
            if key == "password":
                seed_password(a)
            else:
                seed_autofill(a)
            a.browser_toolbar()
            if not read_profile(a, key):
                raise Unavailable("Синтетическая запись не сохранилась после повторного открытия.")
            seeded.add(key)
            a.observe(f"exit-{key}-before-exit", {"present": True})
        except Unavailable as error:
            a.observe(f"exit-{key}-setup-error", {"reason": str(error)})
        finally:
            a.browser_toolbar()
    return seeded


def check_exit_profile(a, seeded, *, full):
    verified = set()
    for key in sorted(seeded):
        try:
            present = read_profile(a, key)
            a.observe(f"exit-{key}-after-exit", {"present": present})
        except Unavailable as error:
            a.observe(f"exit-{key}-unqualified", {"reason": str(error)})
            a.browser_toolbar()
            continue
        expect(present == (not full), f"Выход неверно обработал контрольную запись {key}.", 2 if full else 1)
        verified.add(key)
        a.browser_toolbar()
    return verified
