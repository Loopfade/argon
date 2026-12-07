#!/usr/bin/env python3
"""Execute implemented regression adapters; never infer missing observations."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
import traceback
from xml.etree import ElementTree

from android_adapter import Unavailable
from android_evidence import AndroidEvidence
from android_cases import CASES as ANDROID_ADAPTERS, run_adapter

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
        catalog = json.loads((ROOT / "tests/visual/cases.json").read_text())
        self.case_steps = {case["id"]: len(case["steps"]) for case in catalog["cases"]}
        self.selected = set(json.loads((root / "selection.json").read_text())["case_ids"]) if (root / "selection.json").exists() else None
        self.log = self.dir / ("logcat.txt" if target == "android" else "browser.log")
        self.installed = False
        self.candidate_ready = False
        self.capture = None
        self.active_case = None

    def wanted(self, case):
        return self.selected is None or case in self.selected

    def save(self):
        temporary = self.dir / "progress.tmp"
        temporary.write_text(json.dumps({"installed": self.installed, "cases": self.progress},
                                        ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.dir / "progress.json")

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

    def record(self, case, status, actual, steps=(), failed_expectation=None, *,
               not_run_reason=None, passed_expectations=()):
        completed_steps = list(steps)
        if status == "PASS":
            missing = set(range(1, self.case_steps[case] + 1)) - set(completed_steps)
            if missing:
                numbers = ", ".join(map(str, sorted(missing)))
                status = "NOT_RUN"
                actual = f"Не подтверждены шаги {numbers}. {actual}"
        if not_run_reason == "MANUAL_REVIEW" and case in {"HOME-008", "THEME-001", "EXIT-005"}:
            evidence = self.dir / case / "evidence"
            manifest = evidence / "capture.json"
            captures = json.loads(manifest.read_text()) if manifest.is_file() else []
            if not any(item["kind"] == "video" and item["status"] == "SAVED"
                       and (evidence / item["file"]).is_file() for item in captures):
                not_run_reason = None
                actual = "Видео первых кадров не сохранилось. Результат перехода черновой."
        self.progress[case] = {"status": status, "actual": actual, "steps": completed_steps,
                               "failed_expectation": failed_expectation,
                               "passed_expectations": list(passed_expectations),
                               "not_run_reason": not_run_reason}
        self.save()
        summary = f"{case} завершён со статусом {status}"
        if status != "PASS":
            if not_run_reason:
                summary += f" ({not_run_reason})"
            summary += ". " + " ".join(actual.splitlines())
        print(summary, flush=True)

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
        self.verify_installed_bytes(identity)
        if identity == self.identity["candidate"]:
            self.installed = True
            self.candidate_ready = True
            self.save()

    def restore_candidate(self, case):
        execute(["adb", "uninstall", APP], self.dir / case / "reset.log", timeout=60)
        self.verify_install(self.root / "candidate/test.apk", self.identity["candidate"])

    def verify_installed_bytes(self, identity):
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

    def webapks(self):
        packages = subprocess.check_output(["adb", "shell", "pm", "list", "packages",
                                            "org.chromium.webapk"], text=True, timeout=30)
        names = [line.removeprefix("package:") for line in packages.splitlines()]
        return {name for name in names if re.fullmatch(r"org\.chromium\.webapk\.[A-Za-z0-9_.]+", name)}

    def remove_new_webapks(self, case, original):
        for package in sorted(self.webapks() - original):
            execute(["adb", "uninstall", package], self.dir / case / "cleanup.log", timeout=60)

    def reset_test_profile(self):
        outcome = subprocess.check_output(["adb", "shell", "pm", "clear", APP], text=True, timeout=30)
        if outcome.strip() != "Success":
            raise RuntimeError("Argon Test profile did not reset")

    def install_pwa(self, case, label, url):
        before = self.webapks()
        launch = shlex.join(["am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", url, "-p", APP])
        if execute(["adb", "shell", launch], self.dir / case / f"{label}-open.log", timeout=40):
            raise Unavailable(f"Не удалось открыть {url} для установки PWA.")
        if self.flow(case, label, "install-pwa"):
            raise Unavailable(f"Maestro не завершил установку PWA для {url}.")
        if any((self.dir / case / label).rglob("pwa-shortcut-fallback.png")):
            raise Unavailable(f"Для {url} Android предложил только ярлык на домашнем экране. Нужен устанавливаемый WebAPK.",
                              reason="DEPENDENCY")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            added = self.webapks() - before
            if len(added) == 1:
                package = added.pop()
                (self.dir / case / f"{label}-package.txt").write_text(package + "\n")
                return package
            if len(added) > 1:
                raise Unavailable(f"Для {url} появилось несколько WebAPK; установить соответствие не удалось.")
            time.sleep(2)
        raise Unavailable(f"Android не подтвердил появление нового WebAPK для {url} за 120 секунд.")

    def pwa_001(self):
        case = "PWA-001"
        if self.webapks():
            self.record(case, "NOT_RUN", "На устройстве уже есть WebAPK; пустое исходное состояние недоступно.")
            return
        self.begin_case(case)
        self.reset_test_profile()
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

    def pwa_002(self):
        case = "PWA-002"
        original = self.webapks()
        self.begin_case(case)
        first = second = 125
        setup_error = None
        not_run_reason = None
        try:
            self.reset_test_profile()
            if self.flow(case, "prepare-browser", "start-browser"):
                raise Unavailable("Maestro не смог подготовить браузер для установки PWA.")
            for label, url in (("airhorner", "https://airhorner.com/"),
                               ("pwa-today", "https://whatpwacando.today/")):
                self.install_pwa(case, label, url)
            self.marker(case, "STEP", 1)
            self.marker(case, "STEP", 2)
            first = self.flow(case, "first", "pwa-list", "-e", "CHECK_REFERENCE=false",
                              "-e", "REOPEN_PWA_LIST=false")
            images = list((self.dir / case / "first").rglob("pwa-list.png"))
            if first == 0 and len(images) == 1:
                shutil.copyfile(images[0], self.flows / "pwa-reference.png")
                self.marker(case, "STEP", 3)
                second = self.flow(case, "reopen", "pwa-list", "-e", "CHECK_REFERENCE=true",
                                   "-e", "REOPEN_PWA_LIST=true")
        except Unavailable as error:
            setup_error = str(error)
            not_run_reason = error.reason
        finally:
            self.end_case(case, failed=second != 0)
            self.remove_new_webapks(case, original)
        self.record(case, "NOT_RUN",
            "Maestro нашёл оба PWA и сравнил первый/повторный кадры; абсолютная корректность фона, отступов и скруглений требует визуального анализа."
            if second == 0 else setup_error or "Сравнение кадров списка PWA не завершилось. См. отчёты Maestro.",
            (1, 2, 3) if second == 0 else (1, 2) if first == 0 else (),
            not_run_reason="MANUAL_REVIEW" if second == 0 else not_run_reason)

    def pwa_003(self):
        if self.identity.get("baseline"):
            # Existing upgrade runner requires a fresh isolated profile.
            original = self.webapks()
            if original:
                self.record("PWA-003", "NOT_RUN", "У профиля обновления уже есть посторонние WebAPK.")
                return
            work = self.root / "upgrade"
            for role in ("baseline", "candidate"):
                (work / role).mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.root / role / "test.apk", work / role / "test.apk")
            self.begin_case("PWA-003")
            status = 125
            try:
                self.candidate_ready = False
                if execute(["adb", "uninstall", APP], self.dir / "upgrade-reset.log", timeout=60):
                    raise RuntimeError("Could not reset Argon Test before update test")
                status = execute(["bash", str(ROOT / "tests/android/run-pwa-upgrade.sh")],
                                 self.dir / "PWA-003" / "upgrade.log",
                                 env={**os.environ, "ARGON_UI_DIR": str(work),
                                      "ARGON_VISUAL_REPORT_ID": self.report_id}, timeout=900)
                if (work / "reports").is_dir():
                    shutil.copytree(work / "reports", self.dir / "PWA-003" / "upgrade-reports", dirs_exist_ok=True)
                if status == 0:
                    self.verify_installed_bytes(self.identity["candidate"])
                    self.candidate_ready = True
            finally:
                try:
                    self.end_case("PWA-003", failed=not self.candidate_ready)
                    self.remove_new_webapks("PWA-003", original)
                finally:
                    if not self.candidate_ready:
                        self.restore_candidate("PWA-003")
            pending_webapk = work / "reports" / "pending-webapk.txt"
            shortcut_fallback = work / "reports" / "shortcut-fallback.txt"
            not_run_reason = None
            if status == 0:
                actual = "Сценарий Maestro завершён, обе записи и кадры сверены с baseline, пустое состояние подтверждено."
            elif shortcut_fallback.is_file():
                url = shortcut_fallback.read_text(encoding="utf-8").strip()
                actual = f"На baseline Android предложил только ярлык для {url}. Для обновления нужен WebAPK."
                not_run_reason = "DEPENDENCY"
            elif pending_webapk.is_file():
                url = pending_webapk.read_text(encoding="utf-8").strip()
                actual = f"Установка WebAPK для {url} на базовом APK не подтверждена. Проверка обновления не началась."
            else:
                actual = "Сценарий обновления не завершился. См. этапы и журналы."
            self.record("PWA-003", "PASS" if status == 0 else "NOT_RUN",
                        actual,
                        (1, 2, 3, 4, 5) if status == 0 else (), not_run_reason=not_run_reason)
        else:
            if self.identity.get("baseline_error"):
                self.record("PWA-003", "NOT_RUN", "Выбранную baseline-сборку не удалось подтвердить.")
            else:
                self.record("PWA-003", "NOT_RUN", "Не указан baseline_run_id.",
                            not_run_reason="PRECONDITION")

    def run_android_case(self, case, handler):
        try:
            handler()
        except Exception:
            log = self.dir / case / "runner-error.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(traceback.format_exc(), encoding="utf-8")
            if self.active_case == case:
                self.end_case(case, failed=True)
            self.record(case, "NOT_RUN", "Ошибка исполнения кейса. См. runner-error.log.")
        if case not in self.progress:
            self.record(case, "NOT_RUN", "Исполнитель завершился без результата кейса.")

    def android(self):
        self.flows = self.dir / "maestro"
        shutil.copytree(ROOT / "tests/android/maestro", self.flows, dirs_exist_ok=True)
        with self.log.open("w") as stream:
            collector = subprocess.Popen(["adb", "logcat", "-b", "all", "-v", "epoch", "-T", "1"],
                                         stdout=stream, stderr=subprocess.STDOUT)
            try:
                self.verify_install(self.root / "candidate/test.apk", self.identity["candidate"])
                cases = json.loads((ROOT / "tests/visual/plan.json").read_text())["stages"]
                handlers = {"PWA-001": self.pwa_001, "PWA-002": self.pwa_002,
                            "PWA-003": self.pwa_003}
                for stage in cases:
                    if stage["target"] != "android":
                        continue
                    for case in stage["case_ids"]:
                        if not self.wanted(case):
                            continue
                        if not self.candidate_ready:
                            self.record(case, "NOT_RUN", "После проверки обновления APK не удалось подтвердить повторно.")
                        elif case in ANDROID_ADAPTERS:
                            self.run_android_case(case, lambda: run_adapter(self, case))
                        elif case in handlers:
                            self.run_android_case(case, handlers[case])
                        else:
                            self.record(case, "NOT_RUN", "У кейса из каталога нет исполнителя.")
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
            widths = ("320", "620", "621", "1200") if case == "WEB-001" else ("",)
            case_log = self.dir / (case + ".log")
            case_log.write_text("", encoding="utf-8")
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
            if passed and not any((self.dir / case).rglob("*.png")):
                self.record(case, "NOT_RUN", "Playwright выполнил assertions, но снимки состояний отсутствуют.",
                            (1,))
                continue
            self.record(case, "PASS" if passed else "FAIL" if failed else "NOT_RUN",
                        "Playwright Chromium: ожидания подтверждены на ресурсах выбранного SHA. "
                        + ("Проверены ширины 320, 620, 621 и 1200 px." if case == "WEB-001"
                           else "Использован тестовый транспорт WebUI.")
                        if passed else "Playwright: обнаружено нарушение assertion; см. лог."
                        if failed else "Playwright не завершил проверки; требуется разбор лога.",
                        range(1, n + 1) if passed else (), 1 if failed else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target", choices=["android", "browser"])
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--source", type=Path)
    a = p.parse_args()
    if a.target == "browser" and a.source is None:
        p.error("browser requires --source")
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
