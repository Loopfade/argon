"""Run each selected Android adapter and record its observed result."""

import traceback

from android_adapter import Android, ExpectationFailed, Unavailable
from android_certificates import CASES as CERTIFICATE_CASES
from android_home import CASES as HOME_CASES
from android_platform import CASES as PLATFORM_CASES
from android_settings import CASES as SETTINGS_CASES
from android_site import CASES as SITE_CASES
from android_theme import theme_native
from android_exit import CASES as EXIT_CASES
from android_expanded import CASES as EXPANDED_CASES
from android_site_search import site_search_dialogs
from android_dialogs import editor_case


CASES = {**HOME_CASES, **SETTINGS_CASES, **PLATFORM_CASES, **SITE_CASES, **EXIT_CASES, **CERTIFICATE_CASES,
         "THEME-001": theme_native, "SEARCH-004": site_search_dialogs, "DIALOG-001": editor_case, **EXPANDED_CASES}


def run_adapter(run, case):
    device = Android(run, case)
    run.begin_case(case)
    failed_expectation = None
    not_run_reason = None
    passed_expectations = ()
    try:
        device.prepare()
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
        (device.folder / "adapter-error.log").write_text(traceback.format_exc())
        status, actual = "NOT_RUN", "Необработанная ошибка адаптера. См. adapter-error.log."
    try:
        run.end_case(case, failed=status != "PASS")
        if status != "PASS":
            device.observe_web_state()
    finally:
        device.close()
    run.record(case, status, actual, sorted(set(device.steps)), failed_expectation,
               not_run_reason=not_run_reason, passed_expectations=passed_expectations)
