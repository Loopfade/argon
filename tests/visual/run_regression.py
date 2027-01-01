#!/usr/bin/env python3
"""Execute implemented regression adapters; never infer missing observations."""
import argparse
import copy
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

from pwa_readiness import prepare_install, record_install_failure, shortcut_diagnostic
from android_adapter import Android, ExpectationFailed, Unavailable
from android_list_visual import card_metrics, delta, density, pixel, visible_rows, unclipped
from android_omnibox import select_position
from toolbar_matrix import POSITIONS, aggregate, missing_variant, checked_observation
from android_evidence import AndroidEvidence, recorded_transitions
from android_platform import WebApkServerUnavailable, installed_pair, local_pair_site
from android_cases import CASES as ANDROID_ADAPTERS, run_adapter

ROOT = Path(__file__).resolve().parents[2]
APP = "app.titaniumru.browser.test"


def append_diagnostic(log, message):
    """Auxiliary logs must not control device actions or erase observations."""
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(message)
    except OSError as error:
        return "Не удалось записать " + log.name + ": " + type(error).__name__
    return None


def execute(cmd, log, *, env=None, timeout=600, independent_log=False, on_log_error=None):
    if independent_log:
        # Cleanup must run even when its auxiliary log cannot be opened.
        try:
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    env=env, timeout=timeout, check=False, text=True,
                                    errors="replace")
            code, output = result.returncode, result.stdout or ""
        except (OSError, subprocess.TimeoutExpired) as error:
            code, output = 125, f"Runner error: {error}\n"
        warning = append_diagnostic(log, output)
        if warning:
            if on_log_error:
                on_log_error(warning)
            else:
                print(warning, flush=True)
        return code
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


def pwa_list_capture(folder):
    images = list(folder.rglob("pwa-list.png"))
    if len(images) == 1 and images[0].is_file() and images[0].stat().st_size:
        return images[0]
    return None


def pwa_cards(device, image, apps):
    """Measure the Maestro crop itself, using accessibility coordinates relative to the list."""
    try:
        dp = density(device)
        view, rows = visible_rows(device.tree(), [app[2] for app in apps])
        if not view or len(rows) != 2 or not unclipped(view, rows) or dp <= 0:
            return None
        x, y, right, bottom = view
        width, height = right-x, bottom-y
        def local(rect):
            return rect[0]-x, rect[1]-y, rect[2]-x, rect[3]-y
        rows = sorted((local(row), local(label)) for row, label in rows)
        if rows[0][0][3] >= rows[1][0][1]:
            return None
        header = image.read_bytes()[:24]
        if (not header.startswith(b"\x89PNG\r\n\x1a\n") or int.from_bytes(header[16:20], "big") != width
                or int.from_bytes(header[20:24], "big") != height):
            return None
        pixels = subprocess.check_output(["ffmpeg", "-v", "error", "-xerror", "-i", str(image),
                                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"], timeout=15)
        if len(pixels) != width*height*4:
            return None
        frame = (width, height, pixels)
        metrics = card_metrics(frame, local(view), rows, dp, app_pair=True)
        for (l, t, r, b), (left, top, right, bottom) in rows:
            if not (l <= left < right <= r and t <= top < bottom <= b):
                return None
            # A label in a later UI dump cannot prove that the cropped frame had text.
            ink = sum(delta(pixel(frame, i, j), metrics["reference"]) >= 40
                      for j in range(top, bottom) for i in range(left, right))
            if ink < 12*dp*dp:
                metrics["failures"].append("На снимке не подтверждён текст записи PWA.")
        image.with_suffix(".json").write_text(json.dumps(metrics, indent=2) + "\n")
        return metrics
    except (OSError, Unavailable, subprocess.SubprocessError):
        return None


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
        self.case_expectations = {case["id"]: len(case["expected"]) for case in catalog["cases"]}
        self.selected = set(json.loads((root / "selection.json").read_text())["case_ids"]) if (root / "selection.json").exists() else None
        self.log = self.dir / ("logcat.txt" if target == "android" else "browser.log")
        self.installed = False
        self.candidate_ready = False
        self.isolation_error = None
        self.capture = None
        self.active_case = None
        self.toolbar_position = None
        self.position_verified = False
        self.deadline = None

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
            code = execute(["adb", "shell", "log", "-t", "ArgonUiCheck", msg],
                           self.dir / "markers.log", timeout=15, independent_log=True,
                           on_log_error=self.mark_isolation_error)
            if code:
                self.mark_isolation_error(f"Не подтверждён маркер {case}/{event}: {code}")
        else:
            warning = append_diagnostic(self.log, msg + "\n")
            if warning:
                self.mark_isolation_error(warning)

    def begin_case(self, case):
        self.active_case = case
        self.marker(case, "BEGIN")
        self.capture = AndroidEvidence(self.dir / case / "evidence")
        self.capture.start()
        self.capture.snapshot("before")

    def end_case(self, case, failed=False):
        # Clear ownership before fallible I/O; never finalize the same capture twice.
        capture, self.capture = self.capture, None
        self.active_case = None
        actions = []
        if capture:
            actions.extend((("snapshot", lambda: capture.snapshot(
                "after" if not failed else "failure", dump=failed)),
                ("finish", capture.finish)))
        actions.append(("marker", lambda: self.marker(case, "END")))
        for stage, action in actions:
            try:
                action()
            except Exception as error:
                self.note_isolation_error(self.dir / case / "end-case-error.log",
                    "Не удалось завершить сбор доказательств (" + stage + "): " + type(error).__name__,
                    details=traceback.format_exc())

    def qualify_isolation(self, case, row):
        row = dict(row)
        if self.isolation_error:
            lines = row["actual"].splitlines()
            for message in self.isolation_error.splitlines():
                if message not in lines:
                    lines.append(message)
            row["actual"] = "\n".join(lines)
            if row["status"] == "PASS" or row.get("not_run_reason") == "MANUAL_REVIEW":
                row.update(status="NOT_RUN", not_run_reason="MISSING_RESULT")
                passed = row["passed_expectations"]
                if set(passed) == set(range(1, self.case_expectations[case] + 1)):
                    row["actual"] += "\nНаблюдавшиеся ожидания до сбоя: " + str(passed)
                    row["passed_expectations"] = []
        return checked_observation(row, self.case_steps[case], self.case_expectations[case])

    def record(self, case, status, actual, steps=(), failed_expectation=None, *,
               not_run_reason=None, passed_expectations=()):
        completed_steps = list(steps)
        if status == "PASS":
            missing = set(range(1, self.case_steps[case] + 1)) - set(completed_steps)
            if missing:
                numbers = ", ".join(map(str, sorted(missing)))
                status = "NOT_RUN"
                actual = f"Не подтверждены шаги {numbers}. {actual}"
        if not self.isolation_error and not_run_reason == "MANUAL_REVIEW" and case in {"HOME-008", "THEME-001", "EXIT-004", "EXIT-005"}:
            evidence = self.dir / case / "evidence"
            if not recorded_transitions(evidence):
                not_run_reason = "MISSING_RESULT"
                actual = "Не подтверждена запись всех переходов для проверки первых кадров. " + actual
        row = self.qualify_isolation(case,
            {"status": status, "actual": actual, "steps": completed_steps,
             "failed_expectation": failed_expectation, "passed_expectations": list(passed_expectations),
             "not_run_reason": not_run_reason})
        self.progress[case] = row
        status, actual, not_run_reason = row["status"], row["actual"], row["not_run_reason"]
        if self.toolbar_position is not None:
            self.progress[case]["position_verified"] = self.position_verified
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
        if case == "PWA-002" and name == "pwa-list":
            for previous in path.rglob("pwa-list.png"):
                previous.unlink()
        code = execute(["maestro", "test", "-e", f"ARGON_APP_ID={APP}", *args,
                        "--format", "junit", "--output", str(path / "junit.xml"),
                        "--test-output-dir", str(path), str(self.flows / (name + ".yml"))],
                       path / "maestro.log", timeout=240)
        if code and self.capture:
            self.capture.snapshot("failure-" + label, dump=True)
        return code

    def verify_install(self, apk, identity, *, replace=False):
        sdk = Path(os.environ.get("ANDROID_HOME") or os.environ["ANDROID_SDK_ROOT"])
        tools = sorted((sdk / "build-tools").glob("*/aapt2"))
        if not tools:
            raise RuntimeError("Missing Android build tools")
        aapt = tools[-1]
        badging = subprocess.check_output([str(aapt), "dump", "badging", str(apk)], text=True)
        if f"package: name='{APP}'" not in badging or "'arm64-v8a'" not in badging:
            raise RuntimeError("Unexpected APK package or ABI")
        subprocess.run([str(aapt.with_name("apksigner")), "verify", str(apk)], check=True)
        args = ["adb", "install"]
        if replace:
            args.append("-r")
        if execute([*args, str(apk)], self.dir / ("update.log" if replace else "install.log"), timeout=180):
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
        # Return a separate outcome; never replace the case's primary observation.
        log = self.dir / case / "cleanup.log"
        try:
            for package in sorted(self.webapks() - original):
                execute(["adb", "uninstall", package], log, timeout=60, independent_log=True)
            remaining = self.webapks() - original
            if not remaining:
                return
            message = "Не подтверждено удаление созданных WebAPK: " + ", ".join(sorted(remaining))
        except (OSError, subprocess.SubprocessError) as error:
            message = "Не удалось подтвердить очистку WebAPK: " + type(error).__name__
        return self.note_isolation_error(log, message)

    def mark_isolation_error(self, message):
        lines = (self.isolation_error or "").splitlines()
        for line in message.splitlines():
            if line not in lines:
                lines.append(line)
        self.isolation_error = "\n".join(lines)

    def note_isolation_error(self, log, message, *, details=""):
        # Mark the worker unsafe before attempting any fallible diagnostics.
        self.mark_isolation_error(message)
        warning = append_diagnostic(log, message + "\n" + details)
        if warning:
            self.mark_isolation_error(warning)
            message += "\n" + warning
        return message

    def reset_test_profile(self):
        outcome = subprocess.check_output(["adb", "shell", "pm", "clear", APP], text=True, timeout=30)
        if outcome.strip() != "Success":
            raise RuntimeError("Argon Test profile did not reset")

    def prepare_browser(self, case, label):
        device = Android(self, case)
        try:
            device.prepare_browser(label)
        finally:
            device.close()

    def prepare_toolbar(self, case):
        if self.toolbar_position is None:
            return
        device = Android(self, case)
        try:
            select_position(device, self.toolbar_position)
            self.position_verified = True
        finally:
            device.close()

    def install_pwa(self, case, label, url, *, standalone_probe=False):
        before = self.webapks()
        launch = shlex.join(["am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", url, "-p", APP])
        if execute(["adb", "shell", launch], self.dir / case / f"{label}-open.log", timeout=40):
            raise Unavailable(f"Не удалось открыть {url} для установки PWA.")
        prepare_install(self, case, label, url)
        probe = (standalone_probe and ((case == "PWA-005" and label == "permission-fixture")
                                       or local_pair_site(case, label, url))
                 and os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER"))
        if self.flow(case, label, "install-pwa", "-e", "ARGON_STANDALONE_PROBE=" + ("yes" if probe else "no")):
            raise Unavailable(f"Maestro не завершил установку PWA для {url}.")
        if any((self.dir / case / label).rglob("pwa-shortcut-fallback.png")):
            if probe:
                # The adapter must verify the Launcher3 prompt and the resulting window.
                return None
            code = record_install_failure(self, case, label)
            failure = WebApkServerUnavailable if code == "SERVER_URL_INVALID" else Unavailable
            raise failure(shortcut_diagnostic(self.dir / case / label, url), reason="DEPENDENCY")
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
        self.prepare_browser(case, "start")
        self.prepare_toolbar(case)
        self.marker(case, "STEP", 2)
        empty = self.flow(case, "empty", "pwa-empty-settings")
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
        verified = False
        original = self.webapks()
        self.begin_case(case)
        # Shared flows are used sequentially on this worker; never reuse an old reference.
        (self.flows / "pwa-reference.png").unlink(missing_ok=True)
        first = second = 125
        setup_error = None
        mode = ""
        not_run_reason = None
        try:
            self.reset_test_profile()
            self.prepare_browser(case, "prepare-browser")
            self.prepare_toolbar(case)
            device = Android(self, case)
            try:
                with installed_pair(device) as (apps, packages):
                    names = []
                    if not any(packages.values()):
                        mode = "Локальные standalone PWA (WebAPK SERVER_URL_INVALID). "
                        names = ["-e", "ARGON_PAIR_FIRST=" + apps[0][2], "-e", "ARGON_PAIR_SECOND=" + apps[1][2]]
                    self.marker(case, "STEP", 1)
                    self.marker(case, "STEP", 2)
                    first = self.flow(case, "first", "pwa-list", "-e", "CHECK_REFERENCE=false",
                                      "-e", "REOPEN_PWA_LIST=false", *names)
                    image = pwa_list_capture(self.dir / case / "first")
                    if first == 0 and image is None:
                        raise Unavailable("Нет однозначного первого снимка списка PWA.", reason="MISSING_RESULT")
                    if first == 0:
                        initial = pwa_cards(device, image, apps)
                        shutil.copyfile(image, self.flows / "pwa-reference.png")
                        self.marker(case, "STEP", 3)
                        second = self.flow(case, "reopen", "pwa-list", "-e", "CHECK_REFERENCE=true",
                                           "-e", "REOPEN_PWA_LIST=true", *names)
                        if second == 0:
                            reopened = pwa_list_capture(self.dir / case / "reopen")
                            repeat = pwa_cards(device, reopened, apps) if reopened else None
                            verified = bool(initial and not initial["failures"] and initial == repeat
                                            and image.read_bytes() == reopened.read_bytes())
            finally:
                device.close()
        except Unavailable as error:
            setup_error = str(error)
            not_run_reason = error.reason
        finally:
            try:
                self.end_case(case, failed=second != 0)
            finally:
                cleanup_error = self.remove_new_webapks(case, original)
        actual = (
            "Maestro нашёл оба PWA и сравнил первый/повторный кадры; абсолютная корректность фона, отступов и скруглений требует визуального анализа."
            if second == 0 else setup_error or "Сравнение кадров списка PWA не завершилось. См. отчёты Maestro.")
        if second == 0:
            if verified and not cleanup_error and not self.isolation_error:
                self.record(case, "PASS", mode + "Обе записи видны. Фон, отступы и скругления проверены "
                            "на обоих снимках списка. Снимки совпадают.", (1, 2, 3))
                return
            if reopened is None:
                actual = "Нет однозначного повторного снимка списка PWA."
                not_run_reason = "MISSING_RESULT"
            else:
                identical = image.read_bytes() == reopened.read_bytes()
                actual += " Файлы PNG побайтно совпадают." if identical else " Файлы PNG различаются."
                not_run_reason = "MISSING_RESULT" if cleanup_error else "MANUAL_REVIEW"
        if cleanup_error:
            actual += "\n" + cleanup_error
        self.record(case, "NOT_RUN", mode + actual,
            (1, 2, 3) if second == 0 else (1, 2) if first == 0 else (),
            not_run_reason=not_run_reason)

    def pwa_003(self):
        if self.identity.get("baseline"):
            # Existing upgrade runner requires a fresh isolated profile.
            original = self.webapks()
            if original:
                self.record("PWA-003", "NOT_RUN", "У профиля обновления уже есть посторонние WebAPK.")
                return
            work = self.dir / "upgrade"
            for role in ("baseline", "candidate"):
                (work / role).mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.root / role / "test.apk", work / role / "test.apk")
            self.begin_case("PWA-003")
            status = 125
            restore_error = None
            try:
                self.candidate_ready = False
                if execute(["adb", "uninstall", APP], self.dir / "upgrade-reset.log", timeout=60):
                    raise RuntimeError("Could not reset Argon Test before update test")
                status = execute(["bash", str(ROOT / "tests/android/run-pwa-upgrade.sh")],
                                 self.dir / "PWA-003" / "upgrade.log",
                                 env={**os.environ, "ARGON_UI_DIR": str(work),
                                      "ARGON_VISUAL_REPORT_ID": self.report_id,
                                      "ARGON_TOOLBAR_POSITION": self.toolbar_position or ""}, timeout=1200)
                if status == 0 and self.toolbar_position is not None:
                    proofs = [work / "reports" / f"toolbar-{role}.json" for role in ("baseline", "candidate")]
                    self.position_verified = all(
                        path.is_file() and json.loads(path.read_text()).get("position") == self.toolbar_position
                        and json.loads(path.read_text()).get("verified") is True for path in proofs)
                    if not self.position_verified:
                        status = 125
                if (work / "reports").is_dir():
                    shutil.copytree(work / "reports", self.dir / "PWA-003" / "upgrade-reports", dirs_exist_ok=True)
                if status == 0:
                    self.verify_installed_bytes(self.identity["candidate"])
                    self.candidate_ready = True
            finally:
                try:
                    try:
                        self.end_case("PWA-003", failed=not self.candidate_ready)
                    finally:
                        cleanup_error = self.remove_new_webapks("PWA-003", original)
                finally:
                    if not self.candidate_ready:
                        try:
                            self.restore_candidate("PWA-003")
                        except Exception as error:
                            # Restoration is separate from the upgrade observation.
                            # Even if it fails, retain the original result and stop
                            # the worker rather than executing on an unverified APK.
                            self.candidate_ready = False
                            restore_error = self.note_isolation_error(
                                self.dir / "PWA-003" / "restore-error.log",
                                "Не удалось восстановить candidate APK: " + type(error).__name__,
                                details=traceback.format_exc())
            pending_webapk = work / "reports" / "pending-webapk.txt"
            shortcut_fallback = work / "reports" / "shortcut-fallback.txt"
            not_run_reason = None
            if status == 0:
                actual = "Сценарий Maestro завершён, обе записи и кадры сверены с baseline, пустое состояние подтверждено."
            elif shortcut_fallback.is_file():
                url = shortcut_fallback.read_text(encoding="utf-8").strip()
                details = shortcut_diagnostic(work / "reports", url, baseline=True)
                actual = f"{details} Проверка обновления с базовой сборки не началась."
                not_run_reason = "DEPENDENCY"
            elif pending_webapk.is_file():
                url = pending_webapk.read_text(encoding="utf-8").strip()
                actual = f"Установка WebAPK для {url} на базовом APK не подтверждена. Проверка обновления не началась."
            else:
                actual = "Сценарий обновления не завершился. См. этапы и журналы."
            isolation_failure = "\n".join(filter(None, (cleanup_error, restore_error)))
            if isolation_failure:
                actual += "\n" + isolation_failure
                if status == 0:
                    not_run_reason = "MISSING_RESULT"
            self.record("PWA-003", "PASS" if status == 0 and not isolation_failure else "NOT_RUN",
                        actual,
                        (1, 2, 3, 4, 5) if status == 0 else (), not_run_reason=not_run_reason)
        else:
            if self.identity.get("baseline_missing_previous"):
                self.record("PWA-003", "NOT_RUN",
                            "Не найдена предыдущая успешная сборка в доступных PR. Для проверки обновления укажите "
                            "baseline_run_id или запустите следующую сборку этого PR.",
                            not_run_reason="PRECONDITION")
            elif self.identity.get("baseline_error"):
                self.record("PWA-003", "NOT_RUN", "Выбранную baseline-сборку не удалось подтвердить.")
            else:
                self.record("PWA-003", "NOT_RUN", "Не указан baseline_run_id.",
                            not_run_reason="PRECONDITION")

    def run_android_case(self, case, handler):
        try:
            handler()
        except (ExpectationFailed, Unavailable) as error:
            if self.active_case == case:
                self.end_case(case, failed=True)
            failed = isinstance(error, ExpectationFailed)
            self.record(case, "FAIL" if failed else "NOT_RUN", str(error),
                        failed_expectation=error.number if failed else None,
                        not_run_reason=None if failed else error.reason)
        except Exception as error:
            log = self.dir / case / "runner-error.log"
            warning = append_diagnostic(log, traceback.format_exc())
            if self.active_case == case:
                self.end_case(case, failed=True)
            actual = "Ошибка исполнения кейса (" + type(error).__name__ + ")."
            actual += " См. runner-error.log." if not warning else " " + warning
            if warning:
                self.mark_isolation_error(warning)
            if case in self.progress:
                # A failing child checkpoint must not replace an already observed result.
                # The matrix owner will persist the in-memory row and stop the worker.
                if warning:
                    self.mark_isolation_error(actual)
                else:
                    self.note_isolation_error(log, actual)
            else:
                self.record(case, "NOT_RUN", actual, not_run_reason="MISSING_RESULT")
        if case not in self.progress:
            self.record(case, "NOT_RUN", "Исполнитель завершился без результата кейса.",
                        not_run_reason="MISSING_RESULT")

    def pause_android(self, case):
        self.save()
        (self.dir / "time-budget.json").write_text(json.dumps({
            "next_case": case, "reason": "TIME_BUDGET"
        }) + "\n")
        print("Android regression paused before completing " + case, flush=True)

    def android_case_matrix(self, case, handlers):
        """One atomic checkpoint for a pair. Child report IDs separate log markers."""
        rows = {}
        self.marker(case, "BEGIN")
        ended = False
        try:
            for index, position in enumerate(POSITIONS):
                if index and not self.isolation_error and self.deadline is not None and time.monotonic() >= self.deadline:
                    # Preserve completed top evidence, but do not claim a complete pair.
                    self.pause_android(case)
                    return False
                child = copy.copy(self)
                child.dir = self.dir / case / position
                child.dir.mkdir(parents=True, exist_ok=True)
                # The worker has one isolated Maestro tree; case executions are serial.
                # PWA-002 overwrites its own reference before comparing any frames.
                child.flows = getattr(self, "flows", self.dir / "maestro")
                child.report_id = self.report_id + "-" + position
                child.progress = {}
                child.active_case = child.capture = None
                child.toolbar_position = position
                child.position_verified = False
                try:
                    if child.isolation_error:
                        child.record(case, "NOT_RUN", "Изоляция профиля нарушена: " + child.isolation_error,
                                     not_run_reason="MISSING_RESULT")
                    elif not child.candidate_ready:
                        child.record(case, "NOT_RUN", "Не подтверждена установка APK.",
                                     not_run_reason="MISSING_RESULT")
                    elif case in ANDROID_ADAPTERS:
                        child.run_android_case(case, lambda: run_adapter(child, case))
                    elif case in handlers:
                        child.run_android_case(case, getattr(child, handlers[case]))
                    else:
                        child.record(case, "NOT_RUN", "У кейса из каталога нет исполнителя.")
                except Exception as error:
                    child.note_isolation_error(child.dir / case / "matrix-error.log",
                        "Сбой сохранения результата конфигурации: " + type(error).__name__,
                        details=traceback.format_exc())
                    if child.active_case == case:
                        child.end_case(case, failed=True)
                finally:
                    self.candidate_ready = child.candidate_ready
                    self.isolation_error = child.isolation_error
                    row = child.progress.get(case, missing_variant())
                    rows[position] = child.qualify_isolation(case, row) if child.isolation_error else row
                # CA-002 and CA-004 share a single qualified endpoint on this worker.
                if hasattr(child, "ministry_tls_selection"):
                    self.ministry_tls_selection = child.ministry_tls_selection
            # End marker is part of the evidence; qualify the pair before saving.
            previous_error = self.isolation_error
            self.marker(case, "END")
            ended = True
            if self.isolation_error != previous_error:
                rows = {position: self.qualify_isolation(case, row)
                        for position, row in rows.items()}
            combined = aggregate(rows)
            self.progress[case] = combined
            self.save()
            # The atomic progress file is authoritative; failure of the auxiliary
            # matrix copy must not discard the pair already recorded.
            try:
                (self.dir / case / "toolbar-matrix.json").write_text(
                    json.dumps(combined, ensure_ascii=False, indent=2) + "\n")
            except OSError as error:
                self.note_isolation_error(self.dir / case / "matrix-error.log",
                    "Не удалось записать toolbar-matrix.json: " + type(error).__name__)
            return True
        finally:
            if not ended:
                self.marker(case, "END")

    def android(self):
        budget = int(os.environ.get("ARGON_REGRESSION_BUDGET_SECONDS", "0"))
        if budget < 0:
            raise ValueError("Invalid Android regression budget")
        deadline = time.monotonic() + budget if budget else None
        self.deadline = deadline
        self.flows = self.dir / "maestro"
        shutil.copytree(ROOT / "tests/android/maestro", self.flows, dirs_exist_ok=True)
        with self.log.open("w") as stream:
            collector = subprocess.Popen(["adb", "logcat", "-b", "all", "-v", "epoch", "-T", "1"],
                                         stdout=stream, stderr=subprocess.STDOUT)
            try:
                self.verify_install(self.root / "candidate/test.apk", self.identity["candidate"])
                cases = json.loads((ROOT / "tests/visual/plan.json").read_text())["stages"]
                handlers = {"PWA-001": "pwa_001", "PWA-002": "pwa_002", "PWA-003": "pwa_003"}
                for stage in cases:
                    if stage["target"] != "android":
                        continue
                    for case in stage["case_ids"]:
                        if not self.wanted(case):
                            continue
                        # Stop only between cases; the hard step timeout is a
                        # fallback for a case that itself runs too long.
                        if deadline is not None and time.monotonic() >= deadline:
                            self.pause_android(case)
                            return
                        completed = self.android_case_matrix(case, handlers)
                        if self.isolation_error:
                            # The pair and primary diagnostics have been saved.
                            # No more cases may run on this contaminated worker.
                            raise RuntimeError("Нарушена изоляция профиля: " + self.isolation_error)
                        if completed is False:
                            return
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
                        range(1, n + 1) if passed else (), 1 if failed else None,
                        not_run_reason="MISSING_RESULT" if not passed and not failed else None)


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
