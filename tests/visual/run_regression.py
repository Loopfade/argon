#!/usr/bin/env python3
"""Execute implemented regression adapters; never infer missing observations."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from xml.etree import ElementTree

from android_evidence import AndroidEvidence
from ua_fixture import Fixture

ROOT = Path(__file__).resolve().parents[2]
APP = "app.titaniumru.browser.test"


def execute(cmd, log, *, env=None, timeout=600):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        try:
            return subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT,
                                  env=env, timeout=timeout, check=False).returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            stream.write(f"\nRunner error: {exc}\n")
            return 125


def check_empty_pwa_list(path):
    try:
        hierarchy = ElementTree.parse(path)
    except (OSError, ElementTree.ParseError):
        return "NOT_RUN", "Дерево интерфейса списка PWA недоступно."

    installed_lists = []
    for view in hierarchy.iter("node"):
        if not view.get("resource-id", "").endswith(":id/recycler_view"):
            continue
        rows = [{node.get("text", "") for node in row.iter("node")} for row in view]
        headers = [i for i, labels in enumerate(rows) if "Installed web apps" in labels]
        if headers:
            installed_lists.append((view, rows, headers))
    if len(installed_lists) != 1:
        return "NOT_RUN", "В дереве интерфейса не удалось определить список установленных PWA."

    view, rows, headers = installed_lists[0]
    if view.get("scrollable") != "false":
        return "NOT_RUN", "Дерево интерфейса не подтверждает, что весь список PWA открыт."

    if len(headers) == 1:
        installed_rows = rows[headers[0] + 1:]
        if len(installed_rows) == 1 and "No installed web apps" in installed_rows[0]:
            return "PASS", "Общие настройки темы и версии сайта открываются. В разделе установленных PWA показано только пустое состояние."
    return "FAIL", "В разделе установленных PWA должен быть только текст пустого состояния."


class Run:
    def __init__(self, root, target):
        self.root, self.target = root, target
        self.dir = root / target
        self.dir.mkdir(parents=True, exist_ok=True)
        self.identity = json.loads((root / "identity.json").read_text())
        self.report_id = f"regression-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}-{target}"
        self.progress = {}
        self.selected = set(json.loads((root / "selection.json").read_text())["case_ids"]) if (root / "selection.json").exists() else None
        self.log = self.dir / ("logcat.txt" if target == "android" else "browser.log")
        self.installed = False
        self.capture = None
        self.active_case = None

    def wanted(self, case):
        return self.selected is None or case in self.selected

    def save(self):
        (self.dir / "progress.json").write_text(json.dumps({
            "installed": self.installed, "cases": self.progress}, ensure_ascii=False, indent=2))

    def marker(self, case, event, step=None):
        if event == "BEGIN":
            print(f"Запущен кейс {case}", flush=True)
        msg = f"ARGON_VISUAL report={self.report_id} case={case} event={event}"
        if step is not None:
            msg += f" step={step}"
        if self.target == "android":
            execute(["adb", "shell", "log", "-t", "ArgonUiCheck", msg],
                    self.dir / "markers.log", timeout=15)
        else:
            with self.log.open("a", encoding="utf-8") as out:
                out.write(msg + "\n")

    def begin_case(self, case):
        self.active_case = case
        self.marker(case, "BEGIN")
        self.capture = AndroidEvidence(self.dir / case / "evidence")
        self.capture.start()
        self.capture.snapshot("before")

    def end_case(self, case, failed=False):
        if self.capture:
            self.capture.snapshot("after" if not failed else "failure", dump=failed)
            self.capture.finish()
            self.capture = None
        self.marker(case, "END")
        self.active_case = None

    def record(self, case, status, actual, steps=(), failed_expectation=None):
        self.progress[case] = {"status": status, "actual": actual, "steps": list(steps),
                               "failed_expectation": failed_expectation}
        self.save()
        print(f"{case} завершён со статусом {status}", flush=True)

    def flow(self, case, label, name, *args):
        path = self.dir / case / label
        path.mkdir(parents=True, exist_ok=True)
        code = execute(["maestro", "test", "-e", f"ARGON_APP_ID={APP}", *args,
                        "--format", "junit", "--output", str(path / "junit.xml"),
                        "--test-output-dir", str(path), str(self.flows / (name + ".yml"))],
                       path / "maestro.log", timeout=240)
        if code and self.capture:
            self.capture.snapshot("failure-" + label, dump=True)
        return code

    def verify_install(self, apk, identity):
        sdk = Path(os.environ.get("ANDROID_HOME") or os.environ["ANDROID_SDK_ROOT"])
        tools = sorted((sdk / "build-tools").glob("*/aapt2"))
        if not tools:
            raise RuntimeError("Missing Android build tools")
        aapt = tools[-1]
        badging = subprocess.check_output([str(aapt), "dump", "badging", str(apk)], text=True)
        if f"package: name='{APP}'" not in badging or "'arm64-v8a'" not in badging:
            raise RuntimeError("Unexpected APK package or ABI")
        subprocess.run([str(aapt.with_name("apksigner")), "verify", str(apk)], check=True)
        if execute(["adb", "install", str(apk)], self.dir / "install.log", timeout=180):
            raise RuntimeError("APK installation failed")
        paths = subprocess.check_output(["adb", "shell", "pm", "path", APP], text=True)
        base = [x.removeprefix("package:") for x in paths.splitlines() if x.endswith("/base.apk")]
        if len(base) != 1:
            raise RuntimeError("Installed base APK could not be identified")
        try:
            digest = subprocess.check_output(["adb", "shell", "sha256sum", base[0]], text=True).split()[0]
        except (subprocess.CalledProcessError, IndexError):
            import hashlib
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                installed = Path(temp) / "base.apk"
                subprocess.run(["adb", "pull", base[0], str(installed)], check=True)
                with installed.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != identity["apk_sha256"]:
            raise RuntimeError("Installed APK does not match selected bytes")
        self.installed = True
        self.save()

    def install_pwa(self, label, url):
        before = set(subprocess.check_output(["adb", "shell", "pm", "list", "packages",
                                              "org.chromium.webapk"], text=True).splitlines())
        if execute(["adb", "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                    "-d", url, "-p", APP], self.dir / "PWA-002" / f"{label}-open.log", timeout=40):
            return f"Не удалось открыть {url} для установки PWA."
        if self.flow("PWA-002", label, "install-pwa"):
            return f"Maestro не завершил установку PWA для {url}."
        for _ in range(60):
            after = set(subprocess.check_output(["adb", "shell", "pm", "list", "packages",
                                                 "org.chromium.webapk"], text=True).splitlines())
            if len(after - before) == 1:
                return None
            time.sleep(2)
        return f"Android не подтвердил появление одного нового WebAPK для {url}. Проверка списка PWA не началась."

    def site_probes(self, only):
        # Capture live HTTPS navigation without asserting certificate provenance
        # or claiming completion of the full multi-step catalog case.
        for case, url in (
            ("SITE-001", "https://example.com/"),
            ("CA-002", "https://rosreestr.gov.ru/"),
            ("CA-003", "https://xn--b1afabzvcegckfhg.xn--p1ai/lkrp/landing_fl.html"),
        ):
            if case not in only or not self.wanted(case):
                continue
            self.begin_case(case)
            failed = True
            try:
                code = self.flow(case, "prepare-browser", "start-browser")
                if code == 0:
                    code = execute(["adb", "shell", "am", "start", "-W", "-a",
                                    "android.intent.action.VIEW", "-d", url, "-p", APP],
                                   self.dir / case / "open.log", timeout=40)
                    time.sleep(8)
                    self.capture.snapshot("loaded", dump=True)
                failed = code != 0
                self.record(case, "NOT_RUN",
                    "Сохранён снимок попытки открытия HTTPS; нужна проверка содержимого, условий TLS и оставшихся ожиданий."
                    if not failed else "Подготовка или открытие URL не завершены; требуется разбор.")
            finally:
                self.end_case(case, failed=failed)

    def ua_probe(self):
        if not self.wanted("UA-003"):
            return
        case = "UA-003"
        self.begin_case(case)
        failed = True
        port = None
        try:
            if self.flow(case, "prepare-browser", "start-browser"):
                self.record(case, "NOT_RUN", "Не удалось запустить браузер для UA-фикстуры.")
                return
            with Fixture(self.dir / case / "ua-samples.log") as port:
                endpoint = f"tcp:{port}"
                if execute(["adb", "reverse", endpoint, endpoint], self.dir / case / "reverse.log"):
                    self.record(case, "NOT_RUN", "ADB reverse недоступен.")
                    return
                try:
                    code = execute(["adb", "shell", "am", "start", "-W", "-a",
                                    "android.intent.action.VIEW", "-d", f"http://127.0.0.1:{port}/",
                                    "-p", APP], self.dir / case / "open.log", timeout=40)
                    if code:
                        self.record(case, "NOT_RUN", "Не удалось открыть локальную фикстуру.")
                        return
                    time.sleep(3)
                    self.marker(case, "STEP", 1)
                    self.capture.snapshot("initial", dump=True)
                    self.marker(case, "STEP", 2)
                    first = self.flow(case, "desktop-toggle", "toggle-desktop")
                    time.sleep(3)
                    self.capture.snapshot("desktop", dump=True)
                    self.marker(case, "STEP", 3)
                    second = self.flow(case, "mobile-toggle", "toggle-desktop") if first == 0 else 125
                    time.sleep(3)
                    self.capture.snapshot("mobile", dump=True)
                    failed = first != 0 or second != 0
                    self.record(case, "NOT_RUN", "Собраны HTTP/JS UA, Client Hints и viewport локального HTTP-стенда; требуется сверка измерений, HTTPS и проверки масштаба/прокрутки."
                                if not failed else "Переключение режима не завершено; изучить снимки и UA-измерения.")
                finally:
                    execute(["adb", "reverse", "--remove", endpoint], self.dir / case / "reverse.log")
        finally:
            self.end_case(case, failed=failed)

    def android(self):
        self.flows = self.dir / "maestro"
        shutil.copytree(ROOT / "tests/android/maestro", self.flows, dirs_exist_ok=True)
        with self.log.open("w") as stream:
            collector = subprocess.Popen(["adb", "logcat", "-b", "all", "-v", "epoch", "-T", "1"],
                                         stdout=stream, stderr=subprocess.STDOUT)
            try:
                self.verify_install(self.root / "candidate/test.apk", self.identity["candidate"])
                self.site_probes({"SITE-001"})
                self.ua_probe()
                self.site_probes({"CA-002", "CA-003"})
                if self.wanted("PWA-001"):
                    case = "PWA-001"
                    self.begin_case(case)
                    self.marker(case, "STEP", 1)
                    start = self.flow(case, "start", "start-browser")
                    self.marker(case, "STEP", 2)
                    empty = self.flow(case, "empty", "pwa-empty-settings") if start == 0 else 125
                    if empty == 0:
                        self.capture.snapshot("pwa-settings", dump=True)
                        tree = self.dir / case / "evidence" / "pwa-settings.xml"
                        status, actual = check_empty_pwa_list(tree)
                        steps = (1, 2)
                    else:
                        status, actual = "NOT_RUN", "Maestro не завершил проверку пустого списка и общих настроек."
                        steps = ()
                    self.end_case(case, failed=status != "PASS")
                    self.record(case, status, actual, steps, 1 if status == "FAIL" else None)
                if self.wanted("PWA-002"):
                    case = "PWA-002"
                    self.begin_case(case)
                    self.marker(case, "STEP", 1)
                    launch = self.flow(case, "prepare-browser", "start-browser")
                    setup_error = "Maestro не смог подготовить браузер для установки PWA." if launch else None
                    if not launch:
                        for label, url in (("airhorner", "https://airhorner.com/"),
                                           ("pwa-today", "https://whatpwacando.today/")):
                            setup_error = self.install_pwa(label, url)
                            if setup_error:
                                break
                    first = second = 125
                    if not setup_error:
                        self.marker(case, "STEP", 2)
                        first = self.flow(case, "first", "pwa-list", "-e", "CHECK_REFERENCE=false",
                                          "-e", "REOPEN_PWA_LIST=false")
                        images = list((self.dir / case / "first").rglob("pwa-list.png"))
                        if first == 0 and len(images) == 1:
                            shutil.copyfile(images[0], self.flows / "pwa-reference.png")
                            self.marker(case, "STEP", 3)
                            second = self.flow(case, "reopen", "pwa-list", "-e", "CHECK_REFERENCE=true",
                                               "-e", "REOPEN_PWA_LIST=true")
                    self.end_case(case, failed=second != 0)
                    self.record(case, "NOT_RUN",
                        "Maestro нашёл оба PWA и сравнил первый/повторный кадры; абсолютная корректность фона, отступов и скруглений требует визуального анализа."
                        if second == 0 else setup_error or "Сравнение кадров списка PWA не завершилось. См. отчёты Maestro.",
                        (1, 2, 3) if second == 0 else (1, 2) if first == 0 else ())
                if self.wanted("PWA-003"):
                    if self.identity.get("baseline"):
                        # Existing upgrade runner requires a fresh isolated profile.
                        self.begin_case("PWA-003")
                        execute(["adb", "uninstall", APP], self.dir / "upgrade-reset.log", timeout=60)
                        packages = subprocess.check_output(["adb", "shell", "pm", "list", "packages",
                                                            "org.chromium.webapk"], text=True)
                        for line in packages.splitlines():
                            pkg = line.removeprefix("package:")
                            if re.fullmatch(r"org\.chromium\.webapk\.[A-Za-z0-9_.]+", pkg):
                                execute(["adb", "uninstall", pkg], self.dir / "upgrade-reset.log", timeout=60)
                        work = self.root / "upgrade"
                        for role in ("baseline", "candidate"):
                            (work / role).mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(self.root / role / "test.apk", work / role / "test.apk")
                        status = execute(["bash", str(ROOT / "tests/android/run-pwa-upgrade.sh")],
                                         self.dir / "PWA-003" / "upgrade.log",
                                         env={**os.environ, "ARGON_UI_DIR": str(work),
                                              "ARGON_VISUAL_REPORT_ID": self.report_id}, timeout=900)
                        if (work / "reports").is_dir():
                            shutil.copytree(work / "reports", self.dir / "PWA-003" / "upgrade-reports", dirs_exist_ok=True)
                        self.end_case("PWA-003", failed=status != 0)
                        pending_webapk = work / "reports" / "pending-webapk.txt"
                        if status == 0:
                            actual = "Сценарий Maestro завершён, обе записи и кадры сверены с baseline, пустое состояние подтверждено."
                        elif pending_webapk.is_file():
                            url = pending_webapk.read_text(encoding="utf-8").strip()
                            actual = f"Установка WebAPK для {url} на базовом APK не подтверждена. Проверка обновления не началась."
                        else:
                            actual = "Сценарий обновления не завершился. См. этапы и журналы."
                        self.record("PWA-003", "PASS" if status == 0 else "NOT_RUN",
                                    actual,
                                    (1, 2, 3, 4, 5) if status == 0 else ())
                    else:
                        self.record("PWA-003", "NOT_RUN", "Не указан или недоступен baseline_run_id.")
            finally:
                if self.active_case:
                    self.end_case(self.active_case, failed=True)
                elif not self.installed:
                    AndroidEvidence(self.dir / "setup-evidence").snapshot("install-failure", dump=True)
                time.sleep(2)
                collector.terminate()
                try:
                    collector.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    collector.kill()
                    collector.wait()
                self.save()

    def browser(self, source):
        scripts = [
            ("WEB-002", ROOT / "tests/homepage/ui-check.mjs", [],
             {"ARGON_HOMEPAGE_SOURCE": str(source / "chromium_overlay/chrome/browser/resources/argon_home"),
              "ARGON_UI_ARTIFACTS": str(self.dir / "WEB-002")}, 2),
            ("WEB-001", ROOT / "tests/dashboard/ui-check.mjs", [str(source / "index.html")],
             {"ARGON_DASHBOARD_ARTIFACTS": str(self.dir / "WEB-001")}, 2)]
        for case, script, args, env, n in scripts:
            if not self.wanted(case):
                continue
            self.marker(case, "BEGIN")
            self.marker(case, "STEP", 1)
            statuses = []
            widths = ("430", "1200") if case == "WEB-001" else ("",)
            case_log = self.dir / (case + ".log")
            for width in widths:
                settings = {**os.environ, **env, "ARGON_RECORD_EVIDENCE": "1"}
                if width:
                    settings["ARGON_DASHBOARD_WIDTH"] = width
                    settings["ARGON_DASHBOARD_ARTIFACTS"] = str(self.dir / case / ("viewport-" + width))
                statuses.append(execute(["node", str(script), *args], case_log, env=settings, timeout=600))
            observed = case_log.read_text(encoding="utf-8", errors="replace")
            with self.log.open("a", encoding="utf-8") as out:
                out.write(observed + "\n")
            self.marker(case, "STEP", 2)
            self.marker(case, "END")
            passed = all(x == 0 for x in statuses)
            failed = not passed and "AssertionError" in observed
            self.record(case, "PASS" if passed else "FAIL" if failed else "NOT_RUN",
                        "Playwright: assertions выполнены на ресурсах выбранного SHA; не Android MCP."
                        if passed else "Playwright: обнаружено нарушение assertion; см. лог."
                        if failed else "Playwright не завершил проверки; требуется разбор лога.",
                        range(1, n + 1) if passed else (), 1 if failed else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target", choices=["android", "browser"])
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--source", type=Path)
    a = p.parse_args()
    run = Run(a.root, a.target)
    try:
        if a.target == "android":
            run.android()
        else:
            run.browser(a.source)
    finally:
        run.save()


if __name__ == "__main__":
    main()
