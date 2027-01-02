"""Run each selected Android adapter and record its observed result."""

import os
import traceback
from contextlib import contextmanager

from startup_frames import REFERENCES, verify_startup

from android_adapter import Android, ExpectationFailed, Unavailable, preserving_cleanup
from android_certificates import CASES as CERTIFICATE_CASES
from android_start import CASES as START_CASES
from start_session import CASES as SESSION_CASES
from android_home import CASES as HOME_CASES
from android_platform import CASES as PLATFORM_CASES
from android_settings import CASES as SETTINGS_CASES
from android_site import CASES as SITE_CASES
from android_theme import theme_native
from android_exit import CASES as EXIT_CASES
from android_expanded import CASES as EXPANDED_CASES
from android_site_search import site_search_dialogs
from android_dialogs import editor_case
from android_extension_toolbar import extension_toolbar_stress


CASES = {**START_CASES, **SESSION_CASES, **HOME_CASES, **SETTINGS_CASES, **PLATFORM_CASES, **SITE_CASES, **EXIT_CASES, **CERTIFICATE_CASES,
         "THEME-001": theme_native, "SEARCH-004": site_search_dialogs, "DIALOG-001": editor_case, "EXT-005": extension_toolbar_stress, **EXPANDED_CASES}


@contextmanager
def recording_clock(device, case):
    # A static SurfaceFlinger display can yield a single encoded frame for
    # several seconds. A real SystemUI tick supplies new samples outside Home.
    if case not in REFERENCES or not os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER"):
        yield
        return
    key = ("secure", "clock_seconds")
    original = device.shell("settings", "get", *key).strip()
    if original not in ("null", "0"):
        yield
        return

    def restore():
        if original == "null":
            device.shell("settings", "delete", *key)
        else:
            device.shell("settings", "put", *key, original)
        if device.shell("settings", "get", *key).strip() != original:
            raise Unavailable("Не восстановлены настройки системных часов.")

    with preserving_cleanup(device, "recording-clock", restore):
        device.shell("settings", "put", *key, "1")
        device.observe("recording-clock", {"seconds": device.shell("settings", "get", *key).strip() == "1"})
        yield


def run_adapter(run, case):
    device = Android(run, case)
    failed_expectation = None
    not_run_reason = None
    passed_expectations = ()
    try:
        run.begin_case(case)
        device.prepare()
        with recording_clock(device, case):
            actual = CASES[case](device)
        device.finish_step()
        status = "PASS"
    except ExpectationFailed as error:
        status, actual = "FAIL", str(error)
        failed_expectation = error.number
    except Unavailable as error:
        status, actual = "NOT_RUN", str(error)
        not_run_reason = error.reason
        passed_expectations = error.passed_expectations
    except Exception:
        diagnostic = traceback.format_exc()
        try:
            (device.folder / "adapter-error.log").write_text(diagnostic)
            actual = "Необработанная ошибка адаптера. См. adapter-error.log."
        except OSError as error:
            actual = "Необработанная ошибка адаптера; журнал недоступен: " + type(error).__name__
            run.mark_isolation_error(actual)
        status = "NOT_RUN"
        not_run_reason = "MISSING_RESULT"
    try:
        if run.active_case == case:
            review_pending = status == "NOT_RUN" and not_run_reason == "MANUAL_REVIEW" and case in REFERENCES
            run.end_case(case, failed=status != "PASS" and not review_pending)
        if status != "PASS":
            device.observe_web_state()
    except Exception as error:
        run.note_isolation_error(device.folder / "adapter-error.log",
            "Не удалось сохранить наблюдение WebContents: " + type(error).__name__,
            details=traceback.format_exc())
    finally:
        try:
            device.close()
        except Exception as error:
            run.note_isolation_error(device.folder / "adapter-error.log",
                "Не удалось завершить адаптер: " + type(error).__name__,
                details=traceback.format_exc())
    issues = []
    # Only a completed functional case awaiting its video can be promoted.
    if (status == "NOT_RUN" and not_run_reason == "MANUAL_REVIEW" and case in REFERENCES
            and not run.isolation_error and verify_startup(device.folder / "evidence", case, issues=issues)):
        device.finish_step()
        status, not_run_reason, passed_expectations = "PASS", None, ()
        actual = "Функциональные проверки завершены. Переходы к эталонным экранам подтверждены по видео."
    elif issues and case in ("HOME-008", "THEME-001"):
        actual += "\nПереходы для проверки — " + ", ".join(issues)
    elif case == "HOME-013" and not_run_reason == "MANUAL_REVIEW":
        # Targeted runs exempt manual review. This automated case requires video.
        not_run_reason = "MISSING_RESULT"
        actual = "Видео не подтвердило восстановление Home. См. startup-analysis.json."
    run.record(case, status, actual, sorted(set(device.steps)), failed_expectation,
               not_run_reason=not_run_reason, passed_expectations=passed_expectations)
