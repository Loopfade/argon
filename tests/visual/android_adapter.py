"""Drive the installed Argon Test APK through native controls and actual WebContents."""

from contextlib import contextmanager
import base64
import json
import mimetypes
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


class ExpectationFailed(AssertionError):
    def __init__(self, number, message):
        super().__init__(message)
        self.number = number


def expect(condition, message, number=1):
    if not condition:
        raise ExpectationFailed(number, message)


def bounds(node):
    values = tuple(map(int, re.findall(r"-?\d+", node.get("bounds", ""))))
    if len(values) != 4 or values[2] <= values[0] or values[3] <= values[1]:
        return None
    return values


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
        self.shell("am", "force-stop", APP)
        if "Success" not in self.shell("pm", "clear", APP):
            raise Unavailable("Не удалось подготовить чистый профиль Argon Test.")
        if self.run.flow(self.case, "prepare", "start-browser"):
            raise Unavailable("Maestro не подтвердил готовность обычной вкладки Argon Test.")

    def close(self):
        if self.port:
            try:
                self.adb("forward", "--remove", f"tcp:{self.port}")
            except Unavailable:
                pass
        try:
            self.shell("rm", "-f", self.remote)
        except Unavailable:
            pass

    def tree(self):
        self.shell("rm", "-f", self.remote)
        self.shell("uiautomator", "dump", self.remote, timeout=20)
        raw = self.adb("exec-out", "cat", self.remote)
        try:
            root = ElementTree.fromstring(raw)
        except ElementTree.ParseError as error:
            raise Unavailable("Android не вернул читаемое дерево интерфейса.") from error
        (self.folder / "screen.xml").write_bytes(raw)
        return root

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

    def tap(self, pattern=None, **options):
        node = self.find(pattern, **options)
        if node is not None:
            self.tap_node(node)
        return node is not None

    def key(self, key):
        self.shell("input", "keyevent", key)

    def text(self, value):
        if value.isascii():
            self.shell("input", "text", value.replace(" ", "%s"))
            return
        self.unicode_inputs += 1
        if self.run.flow(self.case, f"input-{self.unicode_inputs}", "input-test-text", "-e", f"ARGON_INPUT_TEXT={value}"):
            raise Unavailable("Maestro не смог ввести тестовый текст Unicode.")

    def replace_text(self, node, value):
        self.tap_node(node)
        original = node.get("text", "")
        self.key("KEYCODE_MOVE_END")
        if original:
            self.shell("input", "keyevent", *("KEYCODE_DEL" for _ in original))
        self.text(value)

    def settings(self, *path):
        if not self.find(resource="menu_button", required=False):
            self.launch()
        self.tap(resource="menu_button")
        self.tap(r"Settings|Настройки", scroll=True)
        for item in path:
            self.tap(item, scroll=True)

    def launch(self):
        self.shell("am", "start", "-W", "-n", ACTIVITY, timeout=40)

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

    def observe_web_state(self):
        if self.port is None:
            return
        try:
            state = self.evaluate("""({
                url: location.href, ready: document.readyState,
                title: document.title, focus: document.activeElement?.id,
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
        try:
            result = subprocess.run(["node", str(ROOT / "tests/visual/android_cdp.mjs")],
                                    input=json.dumps(request), text=True, capture_output=True,
                                    timeout=16, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unavailable("Android DevTools не ответил на команду.") from error
        if result.returncode:
            (self.folder / "devtools-error.log").write_text(result.stderr)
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
            node.scrollIntoView({{block: "center"}});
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
        if self.navigate("chrome://argon/"):
            raise Unavailable("Испытуемый APK не открыл chrome://argon/.")
        self.wait_web("location.href === 'chrome://argon/' && !!document.querySelector('#settings-button')")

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
