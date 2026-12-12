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

QUIET_URLS = {"about:blank", "chrome://argon/", "chrome://newtab/", "chrome://net-export/"}


def assert_quiet_tabs(a, label, *, allowed=None):
    tabs = a.tabs()
    a.observe(label, tabs)
    permitted = QUIET_URLS if allowed is None else allowed
    if not tabs or any(tab["url"] not in permitted for tab in tabs):
        raise Unavailable("Перед новой TLS-проверкой остались прежние или неподтверждённые вкладки.")

START = "#start-logging, #export-view-start-data"
STOP = "#stop-logging, #export-view-stop-data"
STOPPED = "#startover"


MAX_NETLOG_SIZE = 32 * 1024 * 1024

# On Android Q+ Chromium's default NetExportFileWriter uses
# PathUtils.getDownloadsDirectory(): the app-specific external Download
# directory. /data/media/0 is the backing directory of emulated storage
# in this disposable user-0 reDroid device. Use only the exact filename
# under this test package, not recursive searches of unrelated app data.
def netlog_locations():
    private_download = "/Android/data/" + APP + "/files/Download/net-export/chrome-net-export-log.json"
    return {
        "private-download": ("/data/media/0" + private_download,
                             "/storage/emulated/0" + private_download),
        "legacy-cache": ("/data/user/0/" + APP + "/cache/net-export/chrome-net-export-log.json",),
    }


def docker_command(*args):
    container = os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER", "")
    if not re.fullmatch(r"[a-f0-9]{64}", container):
        raise Unavailable("Нет доступа к изолированному Android NetLog.")
    try:
        return subprocess.run(["docker", "exec", container, *args], capture_output=True,
                              timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable("Не удалось прочитать NetLog тестового контейнера.") from error


def netlog_snapshot():
    """Only exact, bounded log files from the ephemeral test package."""
    files = {}
    diagnostics = []
    for location, aliases in netlog_locations().items():
        for path in aliases:
            # Aliases refer to the same user-0 private Download file; use
            # one readable representation, never count it as two captures.
            stat = docker_command("/system/bin/stat", "-c", "%s", path)
            if stat.returncode:
                diagnostics.append({"location": location, "path": path, "stat": "unavailable",
                                    "detail": stat.stderr.decode("utf-8", "replace")[:200]})
                continue
            try:
                size = int(stat.stdout.strip())
            except ValueError:
                raise Unavailable("Не подтверждён размер NetLog.")
            if not 0 <= size <= MAX_NETLOG_SIZE:
                raise Unavailable("NetLog превысил допустимый размер.")
            # head limits output even if the file grows between stat and read.
            read = docker_command("/system/bin/head", "-c", str(MAX_NETLOG_SIZE + 1), path)
            if read.returncode:
                diagnostics.append({"location": location, "path": path, "read": "unavailable",
                                    "detail": read.stderr.decode("utf-8", "replace")[:200]})
                continue
            raw = read.stdout
            if len(raw) > MAX_NETLOG_SIZE:
                raise Unavailable("NetLog превысил допустимый размер.")
            digest = hashlib.sha256(raw).hexdigest()
            files[location] = {"path": path, "size": len(raw), "sha256": digest, "raw": raw}
            diagnostics.append({"location": location, "path": path, "size": len(raw), "sha256": digest})
            break
    return files, diagnostics


def fresh_netlog(files, before):
    changed = [record for location, record in files.items()
               if record["sha256"] != before.get(location)]
    if len(changed) != 1:
        return None
    try:
        report = json.loads(changed[0]["raw"])
    except (ValueError, UnicodeError):
        return None
    if not isinstance(report, dict) or not isinstance(report.get("events"), list):
        return None
    constants = report.get("constants")
    if not isinstance(constants, dict) or not constants.get("logEventTypes"):
        return None
    for name in ("logEventTypes", "logEventPhase", "netError"):
        mapping = constants.get(name, {})
        if not isinstance(mapping, dict) or any(type(v) is not int for v in mapping.values()):
            return None
    if any(not isinstance(event, dict) or type(event.get("type")) is not int
           for event in report["events"]):
        return None
    # Return the actual newly exported file; never an unchanged old journal.
    return report, {key: value for key, value in changed[0].items() if key != "raw"}


def read_disposable_netlog(a, label, before):
    until = time.monotonic() + 15
    while time.monotonic() < until:
        files, diagnostics = netlog_snapshot()
        a.observe(label + "-netlog-file-search", diagnostics)
        result = fresh_netlog(files, before)
        if result is not None:
            report, identity = result
            a.observe(label + "-netlog-file-identity", identity)
            return report
        time.sleep(0.5)
    raise Unavailable("Не найден однозначный новый завершённый NetLog тестового приложения.")


def button_ready(a, selector):
    a.wait_web("Array.from(document.querySelectorAll(" + json.dumps(selector) +
               ")).some(b => !b.disabled && b.getClientRects().length > 0)", timeout=12)


def prepare_netlog_start(a, label):
    # A completed export survives a browser restart on Android. The WebUI
    # initially shows Start Over instead of Start Logging in that case.
    # Do not adopt an already running log or delete any files.
    state_js = """(() => {
        const ready = selector => [...document.querySelectorAll(selector)].some(
            b => !b.disabled && b.getClientRects().length > 0 &&
                 getComputedStyle(b).visibility === 'visible');
        const states = [["start", %s], ["completed", %s], ["recording", %s]]
            .filter(([name, selector]) => ready(selector));
        return states.length === 1 ? states[0][0] : null;
    })()""" % (json.dumps(START), json.dumps(STOPPED), json.dumps(STOP))
    state = a.wait_web(state_js, timeout=20)
    a.observe(label + "-netlog-initial-state", {"state": state})
    if state == "recording":
        raise Unavailable("NetLog уже записывается; нельзя присвоить чужую запись новой TLS-навигации.")
    if state == "completed":
        a.web_click(STOPPED)
    button_ready(a, START)
    a.wait_web("document.querySelector('#strip-private-data-button')?.checked === true")
    a.observe(label + "-netlog-start-ready", {"state": "start", "strip_private_data": True})


def capture_navigation(a, label, navigate):
    # The export UI is a diagnostic tab, not a bypass of browser security.
    # It remains open while the real native navigation is exercised.
    assert_quiet_tabs(a, label + "-before-netlog")
    logging_tab = native_new_tab(a)
    if a.navigate("chrome://net-export/"):
        raise Unavailable("Не открылась штатная страница NetLog.")
    a.wait_web("location.href === 'chrome://net-export/' && document.readyState === 'complete'", timeout=12)
    try:
        prepare_netlog_start(a, label)
    except Unavailable:
        a.observe(label + "-netlog-start-diagnostics", a.evaluate("""({
            url: location.href, ready: document.readyState,
            buttons: [...document.querySelectorAll('button')].map(b => ({
                id:b.id, disabled:b.disabled, visible:!!b.getClientRects().length
            }))
        })"""))
        raise
    existing, diagnostics = netlog_snapshot()
    before = {location: record["sha256"] for location, record in existing.items()}
    a.observe(label + "-netlog-before", diagnostics)
    a.web_click(START)  # verified privacy-stripping capture mode
    button_ready(a, STOP)
    # Allow the logging observer to propagate to the network/verifier process
    # before the first navigation. The delay is not used as evidence; the
    # parser still demands a matched BEGIN/path/END from this new capture.
    result = None
    filtered = None
    try:
        time.sleep(2)
        assert_quiet_tabs(a, label + "-netlog-active-tabs")
        result = navigate()
    finally:
        original = a.target
        try:
            a.use_tab(logging_tab)
            button_ready(a, STOP)
            a.web_click(STOP)
            button_ready(a, STOPPED)
            report = read_disposable_netlog(a, label, before)
            # Preserve only verifier events and type mappings, not unrelated
            # requests, browsing history, cookies or headers.
            constants = report["constants"]
            types = constants.get("logEventTypes", {})
            keys = {value for name, value in types.items()
                    if name.startswith(("CERT_VERIFY_PROC", "CERT_VERIFIER_")) or
                    name in ("SSL_CONNECT", "SSL_CERTIFICATES_RECEIVED")}
            names = {value: name for name, value in types.items()}
            from collections import Counter
            event_counts = Counter(names.get(event.get("type"), str(event.get("type")))
                                   for event in report["events"])
            filtered = {"constants": {"logEventTypes": types, "logEventPhase": constants.get("logEventPhase", {}),
                                      "netError": constants.get("netError", {})},
                        "events": [e for e in report["events"] if e.get("type") in keys]}
            a.observe(label + "-netlog", filtered)
            a.observe(label + "-netlog-counts", {
                "total_events": len(report["events"]),
                "verifier_events": len(filtered["events"]),
                "event_types": {name: types.get(name) for name in
                                ("CERT_VERIFY_PROC", "CERT_VERIFY_PROC_PATH_BUILT")},
                "all_event_counts": dict(event_counts),
            })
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
    none = phases.get("PHASE_NONE", 0)

    def chain_hashes(pems):
        try:
            return [hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest() for pem in pems]
        except (TypeError, ValueError):
            return []
    for event in report.get("events", []):
        src = event.get("source", {})
        key = (src.get("type"), src.get("id"), src.get("start_time"))
        if key[1] is None:
            continue
        params = event.get("params", {})
        if event.get("type") == proc and event.get("phase") == begin:
            pending.pop(key, None)
            inputs = chain_hashes(params.get("certificates", []))
            if params.get("host") == host and inputs and inputs[0] == fingerprints[0]:
                pending[key] = []
        elif event.get("type") == path and event.get("phase") in (end, none) and key in pending:
            hashes = chain_hashes(params.get("certificates", []))
            errors = params.get("errors", "")
            if not isinstance(errors, str):
                continue
            # BoringSSL emits one ERROR line per high-severity error.
            error_lines = [line.strip() for line in errors.splitlines() if line.strip().startswith("ERROR:")]
            if (params.get("is_valid") is False and hashes == fingerprints
                    and error_lines == ["ERROR: Not permitted by name constraints"]):
                pending[key].append({"source": src, "fingerprints": hashes, "errors": errors})
        elif event.get("type") == proc and event.get("phase") == end and key in pending:
            paths = pending.pop(key)
            final_hashes = chain_hashes((params.get("verified_cert") or {}).get("certificates", []))
            # cert_status: Chromium error bits occupy 0..15 and 24..31.
            # Do not mistake a generic INVALID plus expiry/revocation for
            # an isolated policy refusal. Non-error status bits may coexist.
            status = params.get("cert_status")
            expected_status = 1 << (7 if error_code == -207 else 14)
            if (params.get("net_error") == error_code and final_hashes == fingerprints
                    and type(status) is int and status & 0xFF00FFFF == expected_status):
                matches.extend(paths)
    return matches
