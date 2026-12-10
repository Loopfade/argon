"""Capture the browser's own privacy-stripped NetLog for one denied navigation."""
import hashlib
import json
import os
import re
import ssl
import subprocess
import time

from android_adapter import APP, Unavailable
from android_home import native_new_tab

START = "#start-logging, #export-view-start-data"
STOP = "#stop-logging, #export-view-stop-data"
STOPPED = "#startover"


def read_disposable_netlog():
    container = os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER", "")
    if not re.fullmatch(r"[a-f0-9]{64}", container):
        raise Unavailable("Нет доступа к изолированному Android NetLog.")
    root = "/data/user/0/" + APP + "/cache"
    def docker(*args):
        try:
            result = subprocess.run(["docker", "exec", container, *args], capture_output=True,
                                    timeout=10, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unavailable("Не удалось прочитать NetLog тестового контейнера.") from error
        if result.returncode:
            raise Unavailable("Не удалось прочитать NetLog тестового контейнера.")
        return result.stdout
    files = docker("/system/bin/find", root, "-name", "chrome-net-export-log.json", "-type", "f").decode().splitlines()
    files = [p for p in files if p.startswith(root + "/") and p.endswith("/net-export/chrome-net-export-log.json")]
    if len(files) != 1:
        raise Unavailable("Не найден однозначный файл NetLog тестового приложения.")
    path = files[0]
    until = time.monotonic() + 10
    while time.monotonic() < until:
        raw = docker("/system/bin/cat", path)
        if len(raw) > 32 * 1024 * 1024:
            raise Unavailable("NetLog превысил допустимый размер.")
        try:
            report = json.loads(raw)
            if isinstance(report.get("events"), list) and report.get("constants"):
                return report
        except (ValueError, AttributeError):
            pass
        time.sleep(0.5)
    raise Unavailable("NetLog не завершил запись валидного JSON.")


def button_ready(a, selector):
    a.wait_web("Array.from(document.querySelectorAll(" + json.dumps(selector) +
               ")).some(b => !b.disabled && b.getClientRects().length > 0)", timeout=12)


def capture_navigation(a, label, navigate):
    # The export UI is a diagnostic tab, not a bypass of browser security.
    # It remains open while the real native navigation is exercised.
    logging_tab = native_new_tab(a)
    if a.navigate("chrome://net-export/"):
        raise Unavailable("Не открылась штатная страница NetLog.")
    a.wait_web("location.href === 'chrome://net-export/' && document.readyState === 'complete'", timeout=12)
    button_ready(a, START)
    a.wait_web("document.querySelector('#strip-private-data-button')?.checked === true")
    a.web_click(START)  # verified privacy-stripping capture mode
    button_ready(a, STOP)
    result = None
    filtered = None
    try:
        result = navigate()
    finally:
        original = a.target
        try:
            a.use_tab(logging_tab)
            button_ready(a, STOP)
            a.web_click(STOP)
            button_ready(a, STOPPED)
            report = read_disposable_netlog()
            # Preserve only verifier events and type mappings, not unrelated
            # requests, browsing history, cookies or headers.
            constants = report["constants"]
            types = constants.get("logEventTypes", {})
            keys = {types.get("CERT_VERIFY_PROC"), types.get("CERT_VERIFY_PROC_PATH_BUILT")}
            filtered = {"constants": {"logEventTypes": types, "logEventPhase": constants.get("logEventPhase", {}),
                                      "netError": constants.get("netError", {})},
                        "events": [e for e in report["events"] if e.get("type") in keys]}
            a.observe(label + "-netlog", filtered)
        except Unavailable as error:
            # Do not let a diagnostic failure erase an observed successful
            # navigation in a denied state; the caller will still fail it.
            a.observe(label + "-netlog-unavailable", {"detail": str(error)})
        finally:
            a.use_tab(original)
    return result, filtered


def scoped_policy_failure(report, host, fingerprints, error_code=-207):
    """Require the same host, same leaf/issuer/root and exact failed path.

    A generic ERR_CERT_INVALID alone, a different host, a different certificate,
    or a path with additional high-severity errors cannot establish the policy.
    """
    if not report or len(fingerprints) != 3 or error_code not in (-207, -212):
        return []
    types = report.get("constants", {}).get("logEventTypes", {})
    phases = report.get("constants", {}).get("logEventPhase", {})
    proc, path = types.get("CERT_VERIFY_PROC"), types.get("CERT_VERIFY_PROC_PATH_BUILT")
    begin, end = phases.get("PHASE_BEGIN", 1), phases.get("PHASE_END", 2)
    if proc is None or path is None:
        return []
    pending = {}
    matches = []
    for event in report.get("events", []):
        src = event.get("source", {})
        key = (src.get("type"), src.get("id"))
        if key[1] is None:
            continue
        params = event.get("params", {})
        if event.get("type") == proc and event.get("phase") == begin:
            if params.get("host") == host:
                pending[key] = []
        elif event.get("type") == path and event.get("phase") == end and key in pending:
            try:
                hashes = [hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
                          for pem in params.get("certificates", [])]
            except (TypeError, ValueError):
                continue
            errors = params.get("errors", "")
            # BoringSSL emits one ERROR line per high-severity error.
            error_lines = [line.strip() for line in errors.splitlines() if line.strip().startswith("ERROR:")]
            if (params.get("is_valid") is False and hashes == fingerprints
                    and error_lines == ["ERROR: Not permitted by name constraints"]):
                pending[key].append({"source": src, "fingerprints": hashes, "errors": errors})
        elif event.get("type") == proc and event.get("phase") == end and key in pending:
            paths = pending.pop(key)
            if params.get("net_error") == error_code:
                matches.extend(paths)
    return matches
