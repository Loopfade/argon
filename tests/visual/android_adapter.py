"""Drive the installed Argon Test APK through native controls and actual WebContents."""

from contextlib import contextmanager
import base64
import json
import mimetypes
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[2]
APP = "app.titaniumru.browser.test"
ACTIVITY = APP + "/org.chromium.chrome.browser.ChromeTabbedActivity"


class Unavailable(RuntimeError):
    """A prerequisite or an observation needed to judge the case is missing."""

    def __init__(self, message, *, reason=None, passed_expectations=()):
        super().__init__(message)
        self.reason = reason
        self.passed_expectations = passed_expectations


class TargetNotReady(Unavailable):
    """Only read-only window probes may retry during an activity handoff."""


class MissingTarget(TargetNotReady):
    """The selected page disappeared before CDP opened its WebSocket."""


class ExpectationFailed(AssertionError):
    def __init__(self, number, message):
        super().__init__(message)
        self.number = number


def expect(condition, message, number=1):
    if not condition:
        raise ExpectationFailed(number, message)


@contextmanager
def preserving_cleanup(a, label, cleanup):
    """Keep the original observation; an unverified restoration stops the worker."""
    primary = False
    try:
        yield
    except BaseException:
        primary = True
        raise
    finally:
        try:
            cleanup()
        except Exception as error:
            message = f"Не подтверждена очистка {label}: {type(error).__name__}: {error}"
            # Set the isolation state before writing potentially fallible evidence.
            a.run.mark_isolation_error(message)
            try:
                a.observe(label + "-cleanup-error", {"reason": str(error),
                                                     "type": type(error).__name__})
            except Exception as observation_error:
                a.run.mark_isolation_error(
                    f"Не удалось сохранить диагностику {label}: {type(observation_error).__name__}")
            if not primary:
                raise Unavailable(message, reason="MISSING_RESULT") from error


PERMISSION_CONTROLLERS = frozenset({
    "com.android.permissioncontroller", "com.google.android.permissioncontroller",
})


def default_browser_prompt(device, tree):
    """Recognize only Android's role-selection dialog, not a browser page."""
    return any(node.get("package") in PERMISSION_CONTROLLERS
               for node in device.matches(
                   tree, r"Set .* as your default browser app\?|.*браузер.*по умолчанию\?"))


def dismiss_browser_prompt(device, tree, label):
    if not default_browser_prompt(device, tree):
        return False
    cancel = [node for node in device.matches(tree, r"Cancel|Отмена", resource="button2")
              if node.get("package") in PERMISSION_CONTROLLERS]
    if not cancel:
        require_no_browser_prompt(device, tree, label)
    device.tap_node(cancel[-1])
    time.sleep(.35)
    return True


def require_no_browser_prompt(device, tree, label):
    if default_browser_prompt(device, tree):
        device.capture(label + "-system-browser-role")
        raise Unavailable("Системный диалог выбора браузера перекрывает проверяемое окно.",
                          reason="PRECONDITION")


def bounds(node):
    values = tuple(map(int, re.findall(r"-?\d+", node.get("bounds", ""))))
    if len(values) != 4 or values[2] <= values[0] or values[3] <= values[1]:
        return None
    return values


def prepare_disposable_browser_role(device, label):
    """Establish the browser role before observing a case, only in the CI guest.

    The role prompt is a platform precondition, not an Argon Home frame.
    Never change the role on a connected/manual Android device. The guest
    identifier is exported by run-on-arm64.sh after creating its own container.
    """
    if not os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER"):
        return
    observation = {"confirmed": False}
    try:
        device.shell("cmd", "role", "add-role-holder", "--user", "0",
                     "android.app.role.BROWSER", APP)
        # Resolve an inert synthetic URL without opening it. Successful shell
        # execution alone is not evidence that the desired role took effect.
        answer = device.shell("cmd", "package", "resolve-activity", "--user", "0",
                              "--brief", "-a", "android.intent.action.VIEW",
                              "-c", "android.intent.category.BROWSABLE",
                              "-d", "https://argon-role-probe.invalid/")
        component = re.search(r"^([\w.]+)/\S+\s*$", answer, re.MULTILINE)
        observation["resolved"] = component[1] if component else None
        observation["confirmed"] = observation["resolved"] == APP
    except Unavailable as error:
        # Keep independent cases runnable with their existing guarded dialog
        # recovery. A later covered frame is still not evidence of PASS.
        observation["reason"] = str(error)
    device.observe(label + "-browser-role", observation)


class Android:
    def __init__(self, run, case):
        self.run = run
        self.case = case
        self.folder = run.dir / case
        self.folder.mkdir(parents=True, exist_ok=True)
        self.remote = f"/data/local/tmp/argon-{case}.xml"
        self.port = None
        self.target = None
        self.steps = []
        self.started = None
        self.unicode_inputs = 0

    def adb(self, *args, timeout=25):
        try:
            answer = subprocess.run(["adb", *args], capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unavailable(f"ADB недоступен для {args[0]}.") from error
        if answer.returncode:
            raise Unavailable(f"ADB завершил {args[0]} с кодом {answer.returncode}.")
        return answer.stdout

    def shell(self, *args, timeout=25):
        return self.adb("shell", shlex.join(map(str, args)), timeout=timeout).decode("utf-8", "replace")

    def prepare(self):
        self.disconnect_devtools()
        self.shell("am", "force-stop", APP)
        if "Success" not in self.shell("pm", "clear", APP):
            raise Unavailable("Не удалось подготовить чистый профиль Argon Test.")
        self.prepare_browser("prepare")
        position = getattr(self.run, "toolbar_position", None)
        if position is not None:
            from android_omnibox import select_position
            self.run.position_verified = False
            select_position(self, position)
            self.run.position_verified = True

    def prepare_browser(self, label):
        prepare_disposable_browser_role(self, label)
        if self.run.flow(self.case, label, "start-browser") == 0:
            return
        # Only dismiss the exact system role dialog; retry preparation once.
        if not dismiss_browser_prompt(self, self.tree(), label):
            raise Unavailable("Maestro не подтвердил готовность обычной вкладки Argon Test.")
        if self.run.flow(self.case, label + "-after-role-dialog", "start-browser"):
            raise Unavailable("Maestro не подтвердил готовность после системного диалога.",
                              reason="PRECONDITION")

    def disconnect_devtools(self):
        if self.port:
            try:
                self.adb("forward", "--remove", f"tcp:{self.port}")
            except Unavailable:
                pass
        self.port = self.target = None

    def close(self):
        self.disconnect_devtools()
        try:
            self.shell("rm", "-f", self.remote)
        except Unavailable:
            pass

    def tree(self):
        # UIAutomator may exit successfully without producing XML while an
        # activity is changing or accessibility is busy. Retry the observation,
        # not the user action. Never use an old dump or cached screen.
        last_error = None
        for attempt in range(3):
            raw = b""
            dump = ""
            try:
                self.shell("rm", "-f", self.remote)
                dump = self.shell("uiautomator", "dump", self.remote, timeout=20)
                raw = self.adb("exec-out", "cat", self.remote)
                root = ElementTree.fromstring(raw)
                if root.tag != "hierarchy" or root.find(".//node") is None:
                    raise ValueError("Empty or unexpected UIAutomator hierarchy")
            except (Unavailable, ElementTree.ParseError, ValueError) as error:
                last_error = error
                with (self.folder / "uiautomator-retries.log").open("a", encoding="utf-8") as stream:
                    stream.write(f"{time.time():.3f} attempt={attempt + 1} error={error!s} "
                                 f"dump={dump[:500]!r} bytes={len(raw)} head={raw[:160]!r}\n")
                if attempt < 2:
                    time.sleep(.5 * (attempt + 1))
                continue
            (self.folder / "screen.xml").write_bytes(raw)
            return root
        raise Unavailable("Android не вернул читаемое дерево интерфейса после трёх новых запросов.") from last_error

    def matches(self, tree, pattern=None, *, resource=None, kind=None):
        output = []
        regex = re.compile(pattern, re.IGNORECASE) if pattern else None
        for node in tree.iter("node"):
            if not bounds(node):
                continue
            if resource and not node.get("resource-id", "").endswith(":id/" + resource):
                continue
            if kind and not node.get("class", "").endswith(kind):
                continue
            if regex and not any(regex.fullmatch(node.get(name, "")) for name in ("text", "content-desc")):
                continue
            output.append(node)
        return output

    def find(self, pattern=None, *, resource=None, kind=None, scroll=False, required=True):
        attempts = 17 if scroll else 3
        for attempt in range(attempts):
            root = self.tree()
            nodes = self.matches(root, pattern, resource=resource, kind=kind)
            if nodes:
                return nodes[-1]
            if scroll and attempt < attempts - 1:
                self.swipe(root, down=attempt < (attempts - 1) // 2)
            elif not scroll and attempt < attempts - 1:
                time.sleep(0.35)
        if required:
            raise Unavailable(f"На экране не найден элемент {pattern or resource or kind}.")
        return None

    def swipe(self, tree, *, down):
        lists = [n for n in tree.iter("node") if bounds(n) and n.get("scrollable") == "true"]
        root = lists[-1] if lists else next(n for n in tree.iter("node") if bounds(n))
        left, top, right, bottom = bounds(root)
        x = (left + right) // 2
        upper = top + (bottom - top) // 8
        lower = bottom - (bottom - top) // 8
        self.shell("input", "swipe", x, lower if down else upper, x, upper if down else lower, 380)

    def tap_node(self, node):
        x1, y1, x2, y2 = bounds(node)
        self.shell("input", "tap", (x1 + x2) // 2, (y1 + y2) // 2)

    def long_press(self, node):
        left, top, right, bottom = bounds(node)
        x, y = (left + right) // 2, (top + bottom) // 2
        self.shell("input", "swipe", x, y, x, y, 850)

    def tap(self, pattern=None, **options):
        node = self.find(pattern, **options)
        if node is not None:
            self.tap_node(node)
        return node is not None

    def key(self, key):
        self.shell("input", "keyevent", key)

    def keyboard_shown(self):
        return bool(re.search(r"\bmInputShown=true\b", self.shell("dumpsys", "input_method")))

    def wait_keyboard_hidden(self, timeout=6):
        # Enter and blur can hide the IME asynchronously. Back during that
        # transition can instead be delivered to Chrome as history navigation.
        deadline = time.monotonic() + timeout
        consecutive = 0
        while time.monotonic() < deadline:
            consecutive = 0 if self.keyboard_shown() else consecutive + 1
            if consecutive >= 2:
                return
            time.sleep(.25)
        raise Unavailable("IME не завершила скрытие; команда Назад не отправлена.")

    def hide_keyboard(self):
        if self.keyboard_shown():
            self.key("KEYCODE_BACK")

    def text(self, value, *, via_maestro=False):
        if value.isascii() and not via_maestro:
            self.shell("input", "text", value.replace(" ", "%s"))
            return
        self.unicode_inputs += 1
        if self.run.flow(self.case, f"input-{self.unicode_inputs}", "input-test-text", "-e", f"ARGON_INPUT_TEXT={value}"):
            raise Unavailable("Maestro не смог ввести тестовый текст.")

    def replace_text(self, node, value):
        self.tap_node(node)
        original = node.get("text", "")
        self.key("KEYCODE_MOVE_END")
        if original:
            self.shell("input", "keyevent", *("KEYCODE_DEL" for _ in original))
        self.text(value)

    def settings(self, *path):
        self.open_menu()
        self.tap(r"Settings|Настройки", scroll=True)
        for item in path:
            self.tap(item, scroll=True)

    def launch(self):
        self.shell("am", "start", "-W", "-n", ACTIVITY, timeout=40)

    def dismiss_native_popup(self, resource):
        # Only send Back when the requested native popup is actually present.
        # KEYCODE_MENU on Argon Home can open the unrelated page context menu.
        if not self.matches(self.tree(), resource=resource):
            return False
        self.key("KEYCODE_BACK")
        if self.find(resource=resource, required=False) is not None:
            raise Unavailable(f"Не подтверждено закрытие нативного окна {resource}.")
        return True

    def reveal_home_toolbar(self, screen):
        # A scrolled Home can hide the menu even when Android reports the
        # address bar's full bounds. Only swipe a ready, visible Home.
        toolbar = self.matches(screen, resource="toolbar")
        bar = self.matches(screen, resource="url_bar")
        compositor = self.matches(screen, resource="compositor_view_holder")
        if not (toolbar and bar and compositor):
            return False
        t, b, c = (bounds(nodes[-1]) for nodes in (toolbar, bar, compositor))
        clipped = (b[3] - b[1]) * 4 < t[3] - t[1]
        scroll_condition = "true" if clipped else "window.scrollY > 0"
        try:
            visible = self.evaluate("location.href === 'chrome://argon/' && document.readyState === 'complete' && "
                                    "document.visibilityState === 'visible' && !document.querySelector('.dialog') && "
                                    + scroll_condition)
        except Unavailable:
            return False
        if visible is not True:
            return False
        left, top, right, bottom = c
        x = (left + right) // 2
        upper = top + (bottom - top) // 4
        lower = top + (bottom - top) * 3 // 4
        self.shell("input", "swipe", x, upper, x, lower, 380)
        return True

    def browser_toolbar(self):
        for attempt in range(12):
            screen = self.tree()
            if dismiss_browser_prompt(self, screen, "browser-toolbar"):
                continue
            if self.matches(screen, resource="context_menu_list_view"):
                self.dismiss_native_popup("context_menu_list_view")
                continue
            if self.matches(screen, resource="app_menu_list"):
                self.dismiss_native_popup("app_menu_list")
                continue
            if self.matches(screen, resource="settings_activity"):
                self.key("KEYCODE_BACK")
                time.sleep(.5)
                continue
            menus = [node for node in self.matches(screen, resource="menu_button")
                     if node.get("package") == APP and node.get("enabled", "true") == "true"]
            if menus:
                return menus[-1]
            if self.matches(screen, resource="compositor_view_holder"):
                # Never unwind the history of a live browser document. A
                # resumed NTP can expose its toolbar later than its compositor.
                if attempt in (2, 8):
                    self.reveal_home_toolbar(screen)
                elif attempt == 5:
                    self.launch()
                time.sleep(.5)
                continue
            if (self.matches(screen, resource="tab_list_recycler_view") or
                    self.matches(screen, resource="action_bar")) and any(
                    node.get("package") == APP for node in screen.iter("node")):
                self.key("KEYCODE_BACK")
                time.sleep(.5)
            elif attempt in (0, 3, 6, 9):
                self.launch()
        self.capture("native-toolbar-unavailable")
        raise Unavailable("Не появилась штатная панель Argon Test. См. native-toolbar-unavailable.")

    def open_menu(self, *, dismiss_keyboard=True):
        if self.matches(self.tree(), resource="app_menu_list"):
            return
        if dismiss_keyboard:
            self.hide_keyboard()
        self.wait_keyboard_hidden()
        for _ in range(3):
            screen = self.tree()
            if self.matches(screen, resource="app_menu_list"):
                return
            if self.matches(screen, resource="context_menu_list_view"):
                self.dismiss_native_popup("context_menu_list_view")
            self.tap_node(self.browser_toolbar())
            if self.find(resource="app_menu_list", required=False) is not None:
                return
            # A context menu is not the app menu. Close it before another
            # native toolbar attempt; never issue a blind KEYCODE_MENU.
            self.dismiss_native_popup("context_menu_list_view")
        self.capture("native-app-menu-unavailable")
        raise Unavailable("Не подтверждено открытие штатного меню браузера.")

    def dismiss_menu(self):
        self.wait_keyboard_hidden()
        if not self.matches(self.tree(), resource="app_menu_list"):
            return
        self.key("KEYCODE_BACK")
        if self.find(resource="app_menu_list", required=False) is not None:
            raise Unavailable("Не подтверждено закрытие штатного меню.")

    def process_id(self):
        return self.shell("sh", "-c", f"pidof {APP} || true").strip()

    def wait_process_replaced(self, previous, timeout=28):
        if not previous:
            raise Unavailable("Не удалось определить прежний процесс Argon Test.")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            current = self.process_id()
            if current != previous:
                return current
            time.sleep(0.35)
        raise Unavailable("Android не подтвердил завершение прежнего процесса Argon Test.")

    def exit_app(self):
        self.open_menu()
        previous = self.process_id()
        self.tap(r"Exit|Выход", scroll=True)
        self.disconnect_devtools()
        self.wait_process_replaced(previous)

    def open(self, url):
        self.shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", url, "-p", APP, timeout=40)

    def step(self, number):
        if self.started is not None:
            if number <= self.started:
                return
            self.steps.append(self.started)
        self.started = number
        self.run.marker(self.case, "STEP", number)

    def finish_step(self):
        if self.started is not None:
            self.steps.append(self.started)
            self.started = None

    def observe(self, label, value):
        (self.folder / (label + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")

        if self.case in {"THEME-001", "HOME-008"} and label.startswith("cold-") and isinstance(value, dict):
            requested = value.get("launch_requested_at_ns", value.get("requested_at_ns"))
            if requested is not None:
                self.run.capture.mark_transition(label, requested)

    def observe_web_state(self):
        if self.port is None:
            return
        try:
            state = self.evaluate("""({
                url: location.href, ready: document.readyState,
                title: document.title, focus: document.activeElement?.id,
                scrollY: window.scrollY, visibility: document.visibilityState,
                fakebox: (() => {
                    const node = document.querySelector('#search-form');
                    if (!node) return null;
                    const rect = node.getBoundingClientRect();
                    return {x: rect.x, y: rect.y, width: rect.width, height: rect.height,
                            opacity: getComputedStyle(node).opacity, inert: node.inert};
                })(),
                modal: document.querySelector('#dialog-title')?.textContent,
                controls: Array.from(document.querySelectorAll('.dialog [id], .dialog [data-theme-choice]'),
                    node => ({id: node.id, theme:node.dataset.themeChoice, visible:!!node.getClientRects().length})),
                error: document.querySelector('.dialog [role=alert]:not([hidden])')?.textContent
            })""")
        except Unavailable:
            return
        self.observe("web-state-on-stop", state)

    def capture(self, label):
        self.run.capture.snapshot(label, dump=True)

    def devtools_port(self):
        if self.port is not None:
            return self.port
        deadline = time.monotonic() + 16
        while time.monotonic() < deadline:
            try:
                sockets = self.shell("cat", "/proc/net/unix")
            except Unavailable:
                sockets = ""
            names = re.findall(r"@(\S*devtools_remote\S*)\s*$", sockets, re.MULTILINE)
            for name in dict.fromkeys(["chrome_devtools_remote", *names]):
                raw = self.adb("forward", "tcp:0", f"localabstract:{name}").decode().strip()
                if not raw.isdigit():
                    continue
                self.port = int(raw)
                try:
                    if self.cdp("list"):
                        return self.port
                except Unavailable:
                    pass
                self.adb("forward", "--remove", f"tcp:{self.port}")
                self.port = None
            time.sleep(0.35)
        raise Unavailable("У установленного APK недоступна сессия Android DevTools.")

    def cdp(self, method, params=None, target=None):
        port = self.port or self.devtools_port()
        request = {"port": port, "method": method, "params": params or {},
                   "target": self.target if target is None else target}
        def error_log(message):
            with (self.folder / "devtools-error.log").open("a", encoding="utf-8") as stream:
                stream.write(f"{method}, target={request['target']}: {message.rstrip()}\n")

        try:
            result = subprocess.run(["node", str(ROOT / "tests/visual/android_cdp.mjs")],
                                    input=json.dumps(request), text=True, capture_output=True,
                                    timeout=105 if method == "navigateWithRedirects" else 16, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            error_log(type(error).__name__)
            raise Unavailable("Android DevTools не ответил на команду.") from error
        if result.returncode:
            error_log(result.stderr)
            if (method == "Runtime.evaluate" and request["target"] and
                    "Error: No matching inspectable Android tab" in result.stderr.splitlines()):
                raise MissingTarget("Выбранное окно Android DevTools исчезло до подключения.")
            if (method == "Runtime.evaluate" and request["target"] and
                    {"Error: Cannot find default execution context",
                     "CommandTimeout [Error]: DevTools Runtime.evaluate timed out"}
                    .intersection(result.stderr.splitlines())):
                raise TargetNotReady("Нет ответа от контекста выбранного окна DevTools.")
            raise Unavailable(f"Android DevTools не выполнил {method}.")
        return json.loads(result.stdout)

    def tabs(self):
        return self.cdp("list")

    def use_tab(self, target):
        self.target = target

    def evaluate(self, expression):
        result = self.cdp("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                               "returnByValue": True, "userGesture": True})
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            raise Unavailable(details.get("exception", {}).get("description", "WebContents не выполнил проверку."))
        return result.get("result", {}).get("value")

    def wait_web(self, expression, *, timeout=10):
        end = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < end:
            try:
                value = self.evaluate(expression)
                if value:
                    return value
            except Unavailable as error:
                last_error = error
            time.sleep(0.3)
        if last_error is not None:
            raise last_error
        raise Unavailable(f"Вкладка не достигла ожидаемого состояния {expression[:110]}.")

    def navigate(self, url):
        result = self.cdp("Page.navigate", {"url": url})
        if result.get("errorText"):
            return result["errorText"]
        return None

    def web_click(self, selector):
        query = json.dumps(selector)
        self.wait_web(f"""(() => {{
            const node = [...document.querySelectorAll({query})].find(
                option => option.getClientRects().length && !option.disabled);
            if (!node) return false;
            // Do not move an already visible control to the center of the page:
            // a real scroll on Home deliberately changes the native toolbar.
            node.scrollIntoView({{block: "nearest", inline: "nearest", behavior: "instant"}});
            node.click();
            return true;
        }})()""")

    def web_value(self, selector, value):
        query, content = json.dumps(selector), json.dumps(value, ensure_ascii=False)
        self.wait_web(f"!!document.querySelector({query})")
        self.evaluate(f"""(() => {{
            const element = document.querySelector({query});
            element.value = {content};
            element.dispatchEvent(new Event('input', {{bubbles: true}}));
            element.dispatchEvent(new Event('change', {{bubbles: true}}));
        }})()""")

    def submit(self, selector):
        query = json.dumps(selector)
        self.wait_web(f"!!document.querySelector({query})")
        self.evaluate(f"document.querySelector({query}).requestSubmit()")

    def file_input(self, selector, filename):
        # Feed the fixture bytes to the real WebUI input without requiring a storage grant
        # for the renderer to open an ADB path under Android's scoped storage.
        name = Path(filename).name
        local = self.folder / name
        data = local.read_bytes() if local.is_file() else self.adb("exec-out", "cat", filename)
        if not data or len(data) > 1024 * 1024:
            raise Unavailable("Фикстура Android пуста или превышает 1 МБ.")
        encoded = json.dumps(base64.b64encode(data).decode("ascii"))
        query = json.dumps(selector)
        mime = json.dumps(mimetypes.guess_type(name)[0] or "application/octet-stream")
        self.wait_web(f"!!document.querySelector({query})")
        self.evaluate(f"""(() => {{
            const input = document.querySelector({query});
            const contents = Uint8Array.from(atob({encoded}), char => char.charCodeAt(0));
            const transfer = new DataTransfer();
            transfer.items.add(new File([contents], {json.dumps(name)}, {{type: {mime}}}));
            input.files = transfer.files;
            input.dispatchEvent(new Event('change', {{bubbles: true}}));
        }})()""")

    def home(self):
        ready = ("location.href === 'chrome://argon/' && document.readyState === 'complete' && "
                 "!document.documentElement.classList.contains('argon-home-starting') && "
                 "!!document.querySelector('#settings-button')")
        try:
            self.wait_web(ready, timeout=4)
            return
        except Unavailable:
            pass
        if self.target is None:
            # Use the real Home action for the foreground tab. Direct navigation to this
            # WebUI can leave the native NTP toolbar in its fake address bar transition.
            self.browser_toolbar()
            self.tap(resource="home_button")
        elif self.navigate("chrome://argon/"):
            raise Unavailable("Испытуемый APK не открыл chrome://argon/.")
        self.wait_web(ready)

    @contextmanager
    def reverse(self, port):
        self.adb("reverse", f"tcp:{port}", f"tcp:{port}")
        try:
            yield
        finally:
            try:
                self.adb("reverse", "--remove", f"tcp:{port}")
            except Unavailable:
                pass
