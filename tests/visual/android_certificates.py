"""Observe the installed APK's TLS state and verify its peer against the locked CA."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from android_adapter import ROOT, Unavailable, expect
from android_fixture import requests
from android_home import native_new_tab, restart
from android_platform import desktop, foreground_ua_document
from android_settings import add_ca, remove_ca, settings_page, zone, switch_control, domain_label_pattern
from ua_fixture import Fixture
from ministry_tls_probe import EXPIRED_URL, known_endpoint, inspect_chain, probe, qualify
from android_tls_netlog import capture_navigation, scoped_policy_failure, assert_quiet_tabs


MINISTRY_CHECK_RU = EXPIRED_URL  # historical name, now negative-only
ZONES = ("ru", "рф", "su")
TRANSPORT_ERRORS = {
    "net::ERR_NAME_NOT_RESOLVED", "net::ERR_ADDRESS_UNREACHABLE", "net::ERR_CONNECTION_REFUSED",
    "net::ERR_CONNECTION_RESET", "net::ERR_CONNECTION_CLOSED", "net::ERR_CONNECTION_TIMED_OUT",
    "net::ERR_TIMED_OUT",
}


def cert_directory(a):
    checkout = Path(os.environ.get("ARGON_VISUAL_SOURCE", ROOT / "_regression_source"))
    try:
        sha = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                                      text=True, timeout=10, stderr=subprocess.PIPE).strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable("Исходники установленного APK недоступны для проверки закреплённой цепочки.") from error
    if sha != a.run.identity["candidate"]["source_sha"]:
        raise Unavailable("Исходный SHA сертификатов расходится с установленной сборкой.")
    return checkout / "certificates"


def configure_zones(a, enabled):
    settings_page(a, "ca")
    for suffix in ZONES:
        zone(a, suffix, suffix in enabled)
    a.browser_toolbar()


def pinned_chain(certs, host, directory):
    return inspect_chain(certs, host, directory)["valid"]


def direct_ministry_peer(url, directory):
    endpoint = urlsplit(url)
    host = endpoint.hostname
    root = directory / "russian_trusted_root_ca.pem"
    try:
        check = subprocess.run([
            "openssl", "s_client", "-connect", f"{host}:{endpoint.port or 443}", "-servername", host,
            "-showcerts", "-verify_hostname", host, "-verify_return_error",
            "-no-CApath", "-no-CAstore", "-CAfile", str(root),
        ], input=b"", capture_output=True, timeout=8, check=False)
    except subprocess.TimeoutExpired:
        return False
    blocks = re.findall(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", check.stdout, re.DOTALL)
    return check.returncode == 0 and pinned_chain(
        [ssl.PEM_cert_to_DER_cert(block.decode()) for block in blocks], host, directory)


def direct_https_probe(url, directory):
    command = ["curl", "--disable", "--noproxy", "*", "--proto", "=https", "--silent", "--show-error",
               "--connect-timeout", "8", "--max-time", "12", "--output", os.devnull,
               "--write-out", "%{http_code}\t%{time_connect}\t%{time_appconnect}",
               "--cacert", str(directory / "russian_trusted_root_ca.pem")]
    capath = ssl.get_default_verify_paths().capath
    if capath:
        command.extend(("--capath", capath))
    try:
        probe = subprocess.run([*command, "--", url], capture_output=True, timeout=15, text=True, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return {"url": url, "probe_error": type(error).__name__}
    metrics = probe.stdout.strip().split("\t")
    status, connected, tls = metrics if len(metrics) == 3 else (None, None, None)
    return {"url": url, "http_status": int(status) if status and status.isdecimal() else None,
            "connected_seconds": connected, "tls_seconds": tls,
            "exit_code": probe.returncode, "detail": probe.stderr.strip()[:400]}


def known_ministry_endpoint(url):
    return known_endpoint(url)


def select_live_endpoint(a):
    # Cache only within this Android run, using the worker that drives
    # the emulator. Never switch host after a browser result.
    report = getattr(a.run, "ministry_tls_selection", None)
    if report is None:
        report = qualify(cert_directory(a))
        a.run.ministry_tls_selection = report
        (a.run.dir / "ministry-tls-selection.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    a.observe("ministry-tls-selection", report)
    if not report["selected"]:
        raise Unavailable("Ни один разрешённый резервный сервер не подтвердил доступность, действительную "
                          "закреплённую TLS-цепочку и HTTP-ответ на этом воркере.", reason="PRECONDITION")
    return report["selected"]


def live_endpoint_dependency(a, url, label, result):
    if not known_ministry_endpoint(url):
        return
    last_request = result.get("lastRequestUrl") if result.get("errorText") in TRANSPORT_ERRORS else None
    observations = result.get("documentProgress", [])
    if result.get("navigationCommandTimedOut") and len(observations) == 1:
        pending = observations[0]
        if (pending.get("mainFrame") and pending.get("responseStatus") is None and not pending.get("committedUrl")
                and not (pending.get("failure") or {}).get("canceled")):
            last_request = pending["url"]
    if not last_request or not same_endpoint({"final": last_request}, url):
        return
    probe = direct_https_probe(last_request, cert_directory(a))
    a.observe(label + "-runner-connection", probe)
    if probe.get("http_status") == 0 and probe.get("exit_code") in {6, 7, 28}:
        raise Unavailable(f"Android не получил ответ от {urlsplit(last_request).hostname}; независимое прямое "
                          f"HTTPS-подключение runner также не получило HTTP-ответ (curl {probe['exit_code']}).",
                          reason="DEPENDENCY")


def verify_visible_document(a, snapshot, target, label):
    # The loader token is checked in the original CDP session. Across new
    # connections use the stable target and the document's navigation origin.
    state = a.evaluate("""({final:location.href, visible:document.visibilityState === 'visible',
        ready:document.readyState, timeOrigin:performance.timeOrigin})""")
    a.observe(label + "-document-check", {"expected_target": target, "actual_target": a.target,
              "expected": snapshot, "actual": state})
    if (a.target != target or not state or not state.get("visible")
            or state.get("ready") not in ("interactive", "complete")
            or state.get("timeOrigin") != snapshot["timeOrigin"]
            or state.get("final", "").split("#", 1)[0] != snapshot["final"].split("#", 1)[0]):
        raise Unavailable("Видимый документ изменился после подтверждения TLS-ответа.")


def chrome_navigation(a, url, label, *, target=None, ready_timeout=10):
    a.browser_toolbar()
    # The first CDP page is not necessarily the active native tab after
    # closing settings or restoring the session. Bind before starting a new
    # navigation so certificate evidence cannot come from a background page.
    foreground_ua_document(a, target=target, allow_interactive=True, timeout=ready_timeout)
    actual_target = a.target
    navigation = a.cdp("navigateWithRedirects", {"url": url, "captureVisibleDocument": True})
    raw_certs = navigation.pop("certificates", [])
    result = {"requested": url, **navigation}
    certs = [base64.b64decode(item, validate=True) for item in raw_certs]
    result["fingerprints"] = [hashlib.sha256(cert).hexdigest() for cert in certs]
    a.observe(label, result)
    if navigation.get("errorText"):
        a.capture(label)
        live_endpoint_dependency(a, url, label, result)
        return result

    response = navigation.get("documentResponse")
    if not response:
        a.capture(label)
        live_endpoint_dependency(a, url, label, result)
        if navigation.get("navigationCommandTimedOut"):
            raise Unavailable(f"Page.navigate не подтвердил завершение перехода на {urlsplit(url).hostname} "
                              f"за {navigation['elapsedMs'] / 1000:.1f} с. См. события главного документа.")
        raise Unavailable("DevTools не подтвердил сетевой ответ открытого HTTPS-документа: "
                          + str(navigation.get("visibleDocumentError", "нет согласованного коммита")))
    snapshot = navigation.get("visibleDocument")
    if (not snapshot or navigation.get("visibleDocumentError")
            or snapshot.get("timeOrigin") == navigation.get("previousTimeOrigin")
            or not snapshot.get("visible") or not snapshot.get("hasContent")
            or snapshot.get("final", "").split("#", 1)[0] != response["url"].split("#", 1)[0]):
        a.capture(label)
        raise Unavailable("DevTools не подтвердил свежий видимый документ в одной TLS-навигации: "
                          + str(navigation.get("visibleDocumentError", "")))
    result.update(snapshot)
    try:
        verify_visible_document(a, snapshot, actual_target, label + "-before-icon")
        status_icon = a.find(resource="location_bar_status_icon")
        result["connection_indicator"] = status_icon.get("content-desc", "")
        verify_visible_document(a, snapshot, actual_target, label + "-after-icon")
    except Unavailable:
        a.capture(label)
        raise
    final = urlsplit(result["final"])
    result["lockedChain"] = bool(certs and final.hostname and pinned_chain(certs, final.hostname, cert_directory(a)))
    a.observe(label, result)
    a.capture(label)
    verify_visible_document(a, snapshot, actual_target, label + "-after-capture")
    return result


def secure_https(result):
    return (not result.get("errorText") and urlsplit(result.get("final", "")).scheme == "https"
            and result.get("secureContext") and result.get("documentResponse", {}).get("securityState") == "secure"
            and bool(re.fullmatch(r"Connection is secure|(?:Соединение|Подключение) защищено",
                                  result.get("connection_indicator", ""), re.IGNORECASE)))


def require_ministry_connection(a, result, url):
    host = urlsplit(url).hostname
    if not result.get("lockedChain"):
        error = result.get("errorText", "")
        if error.startswith("net::ERR_CERT_"):
            attempted = result.get("lastRequestUrl") or url
            endpoint = urlsplit(attempted)
            if same_endpoint({"final": attempted}, url) and direct_ministry_peer(attempted, cert_directory(a)):
                expect(False, f"Argon отклонил сайт {endpoint.hostname}, хотя контрольное соединение с закреплённым УЦ прошло.")
        elif error:
            raise Unavailable(f"Переход на {host} завершился {error}. Внешняя недоступность не подтверждена.")
        elif urlsplit(result.get("final", "")).scheme == "https" and not result["fingerprints"]:
            raise Unavailable(f"Android загрузил HTTPS-документ {host}, но DevTools не вернул DER-цепочку.")
        raise Unavailable(f"Для {host} не подтверждена действительная закреплённая цепочка Минцифры. "
                          "Проверьте фактический адрес, перенаправления и сведения TLS в диагностике.",
                          reason="PRECONDITION")
    if not same_endpoint(result, url):
        raise Unavailable("Конечный TLS-хост не совпал с единственным контрольным сайтом Минцифры.",
                          reason="PRECONDITION")
    expect(secure_https(result), f"У {host} с закреплённой цепочкой появилось предупреждение TLS.")
    if not 200 <= result["documentResponse"]["status"] < 300 or (result.get("status") or 0) >= 400 or not result.get("hasContent"):
        raise Unavailable(f"Удалённый сайт {host} установил TLS, но не вернул доступную страницу.",
                          reason="PRECONDITION")


def connection_panel(a, label):
    a.tap(resource="location_bar_status_icon")
    a.find(resource="page_info_row_wrapper")
    a.capture(label)
    a.key("KEYCODE_BACK")


def authority_warning(a, result, label, expectation=1):
    expect(result.get("errorText") == "net::ERR_CERT_AUTHORITY_INVALID",
           "Не получен ожидаемый отказ в доверии сертификату.", expectation)
    warning = a.wait_web("document.querySelector('#error-code, .error-code')?.textContent.trim()")
    expect("ERR_CERT_AUTHORITY_INVALID" in warning, "Не показано штатное предупреждение о сертификате.", expectation)
    a.capture(label + "-warning")


def live_certificate(a, url, suffix):
    a.step(1)
    configure_zones(a, {suffix})
    a.capture("zone-selected")
    a.step(2)
    target = native_new_tab(a)
    baseline = chrome_navigation(a, url, "mobile-initial", target=target)
    if not baseline.get("errorText"):
        connection_panel(a, "connection-initial")
    a.step(3)
    require_ministry_connection(a, baseline, url)

    a.step(4)
    for enabled in (True, False):
        desktop(a, enabled)
        label = "desktop" if enabled else "mobile-return"
        # Switching the site mode can reload the same external document.
        result = chrome_navigation(a, url, label, target=target, ready_timeout=25)
        require_ministry_connection(a, result, url)
        expect(("Android" not in result["ua"]) == enabled, f"User-Agent не подтвердил режим {label}.", 2)
        connection_panel(a, "connection-" + label)
    return "В обычном и настольном режимах подтверждены адрес, перенаправления, защищённое соединение и закреплённая цепочка."


def fresh_certificate_navigation(a, url, label):
    # A previous TLS request can keep its renderer busy after CDP times out.
    # Inspect only the newly opened target, never the old suspended renderer.
    target = native_new_tab(a)
    return chrome_navigation(a, url, label, target=target)


def same_endpoint(result, url, *, failed=False):
    peer = result.get("lastRequestUrl" if failed else "final", "")
    return bool(peer and known_ministry_endpoint(peer)
                and urlsplit(peer).hostname == urlsplit(url).hostname)


def quiesce_matrix_tabs(a, label):
    # The disposable profile may restore the previous MKB tab during a
    # restart, before chrome://net-export is opened. Remove the old document
    # from every inspectable test tab; do not clear settings or trust stores.
    a.browser_toolbar()
    previous = a.target
    tabs = a.tabs()
    a.observe(label + "-tabs-before-quiesce", tabs)
    try:
        for tab in tabs:
            a.use_tab(tab["id"])
            if tab["url"] != "about:blank":
                if a.navigate("about:blank"):
                    raise Unavailable("Не удалось остановить прежний документ CA-004.")
            a.wait_web("location.href === 'about:blank' && document.readyState === 'complete'", timeout=10)
        assert_quiet_tabs(a, label + "-quiesced", allowed={"about:blank"})
    finally:
        a.use_tab(previous)


def matrix_restart(a, label):
    quiesce_matrix_tabs(a, label)
    before = a.process_id()
    if not before:
        raise Unavailable("Не установлен PID перед перезапуском TLS-матрицы.")
    restart(a)
    after = a.process_id()
    a.observe(label + "-process", {"before": before, "after": after})
    if not after or before == after:
        raise Unavailable("Не подтверждён новый процесс TLS-матрицы.")
    assert_quiet_tabs(a, label + "-restored-tabs")


def verify_matrix_policy(a, label, enabled, rules, host, unrelated):
    # Read, never set, the actual switches and exact rule rows AFTER restart.
    settings_page(a, "ca")
    measured = {}
    for suffix in ZONES:
        _, control = switch_control(a, rf"(?:.*\s)?\.{re.escape(suffix)}(?:\s.*)?")
        raw = control.get("checked")
        if raw not in ("true", "false"):
            raise Unavailable("Не прочитано состояние зоны ." + suffix)
        measured[suffix] = raw == "true"
    actual_rules = {}
    for domain in (host, unrelated):
        actual_rules[domain] = a.find(domain_label_pattern(domain), resource="title",
                                      scroll=True, required=False) is not None
    a.observe(label + "-policy", {"zones": measured, "rules": actual_rules,
                                  "expected_zones": sorted(enabled), "expected_rules": sorted(rules)})
    expect({zone for zone, on in measured.items() if on} == enabled,
           "Состояние зон CA после перезапуска не совпало с заданным.")
    expect({domain for domain, exists in actual_rules.items() if exists} == rules,
           "Индивидуальные правила CA после перезапуска не совпали с заданными.")
    a.capture(label + "-policy")
    a.browser_toolbar()
    assert_quiet_tabs(a, label + "-before-navigation")


def ca_sites(a):
    # All positive and negative live TLS checks target the SAME host.
    # An unrelated rule is synthetic; it is never navigated to.
    url = select_live_endpoint(a)
    host = urlsplit(url).hostname
    unrelated = "example.org"  # Reserved registrable domain; .invalid is rejected by policy.
    if host == unrelated or host.endswith("." + unrelated):
        raise Unavailable("Контрольное правило покрывает выбранный TLS-хост.", reason="PRECONDITION")
    changed = []
    observations = []
    baseline_fingerprints = []
    incomplete = []
    failures = []
    enabled = set()

    def cell(label, permitted, expectation):
        # A failed/unknown baseline invalidates comparisons. Other incomplete
        # cells must not prevent independent later cells from being exercised.
        try:
            verify_matrix_policy(a, label, enabled, set(changed), host, unrelated)
            if permitted or label == "all-zones-denied":
                result = fresh_certificate_navigation(a, url, label)
                netlog = None
            else:
                # A nonempty but nonmatching policy installs a constrained
                # anchor. Generic CERT_INVALID is accepted ONLY when a fresh
                # browser NetLog proves the precise name-constraint error.
                result, netlog = capture_navigation(a, label, lambda: fresh_certificate_navigation(a, url, label))
            if permitted:
                require_ministry_connection(a, result, url)
                if not baseline_fingerprints:
                    baseline_fingerprints.extend(result.get("fingerprints", []))
                    if len(baseline_fingerprints) != 3:
                        raise Unavailable("Не получены все три отпечатка исходной закреплённой цепочки.")
                elif result.get("fingerprints", []) != baseline_fingerprints:
                    raise Unavailable("Положительная цепочка изменилась во время матрицы.", reason="PRECONDITION")
            else:
                error = result.get("errorText")
                if error in ("net::ERR_CERT_AUTHORITY_INVALID", "net::ERR_CERT_INVALID",
                             "net::ERR_CERT_NAME_CONSTRAINT_VIOLATION"):
                    if not same_endpoint(result, url, failed=True):
                        raise Unavailable("Не подтверждён хост отклонённого TLS-соединения.",
                                          reason="PRECONDITION")
                    independent = probe(result["lastRequestUrl"], cert_directory(a))
                    a.observe(label + "-independent-peer", independent)
                    chain = independent.get("chain", {})
                    if (not chain.get("valid") or
                            chain.get("verified_fingerprints") != baseline_fingerprints):
                        raise Unavailable("В момент отказа не подтверждена та же действительная закреплённая цепочка.",
                                          reason="PRECONDITION")
                    if error == "net::ERR_CERT_AUTHORITY_INVALID":
                        authority_warning(a, result, label, expectation)
                    else:
                        net_error = -207 if error == "net::ERR_CERT_INVALID" else -212
                        evidence = scoped_policy_failure(netlog, host, baseline_fingerprints, net_error)
                        a.observe(label + "-scoped-policy", evidence)
                        if not evidence:
                            raise Unavailable("Общая TLS-ошибка не подтверждена журналом ограничения имени хоста.")
                        code = error.removeprefix("net::")
                        warning = a.wait_web("document.querySelector('#error-code, .error-code')?.textContent.trim()")
                        expect(code in warning, "Не показано соответствующее TLS-предупреждение.", expectation)
                        a.capture(label + "-warning")
                elif error:
                    raise Unavailable(f"Не подтверждён отказ по политике CA: {error}.")
                elif same_endpoint(result, url) and result.get("lockedChain"):
                    expect(False, "Закреплённая цепочка принята без разрешающего правила.", expectation)
                else:
                    raise Unavailable("У ответа без правила не подтверждена ожидаемая цепочка Минцифры.",
                                      reason="PRECONDITION")
        except (Unavailable, AssertionError) as error:
            observations.append({"url": url, "phase": label, "status":
                                 "NOT_RUN" if isinstance(error, Unavailable) else "FAIL", "detail": str(error)})
            a.observe("ca-matrix", observations)
            if label == "ru-allowed" or not baseline_fingerprints:
                raise
            if isinstance(error, Unavailable):
                incomplete.append(error)
            else:
                failures.append(error)
            return
        observations.append({"url": url, "phase": label, "status": "PASS", "detail": None})
        a.observe("ca-matrix", observations)

    def change_zones(value, label):
        nonlocal enabled
        quiesce_matrix_tabs(a, label + "-before-policy")
        configure_zones(a, value)
        enabled = set(value)
        matrix_restart(a, label)

    def add_rule(domain):
        quiesce_matrix_tabs(a, "add-" + domain)
        settings_page(a, "ca")
        add_ca(a, domain)
        changed.append(domain)
        matrix_restart(a, "added-" + domain)

    def remove_rule(domain):
        quiesce_matrix_tabs(a, "remove-" + domain)
        settings_page(a, "ca")
        remove_ca(a, domain)
        changed.remove(domain)
        matrix_restart(a, "removed-" + domain)

    pending_failure = None
    try:
        a.step(1)
        change_zones({"ru"}, "enable-ru")
        cell("ru-allowed", True, 1)

        a.step(2)
        change_zones(set(), "disable-all")
        cell("all-zones-denied", False, 1)
        change_zones({"рф", "su"}, "enable-other")
        cell("other-zones-denied", False, 1)
        change_zones(set(), "disable-other")

        a.step(3)
        add_rule(unrelated)
        cell("unrelated-rule-denied", False, 2)
        add_rule(host)
        cell("exact-rule-allowed", True, 2)

        a.step(4)
        remove_rule(host)
        cell("exact-rule-revoked", False, 2)
        remove_rule(unrelated)
        change_zones({"ru"}, "restore-ru")
        cell("ru-restored", True, 2)
    except AssertionError as error:
        pending_failure = error
        raise
    finally:
        try:
            if changed:
                settings_page(a, "ca")
                for domain in changed:
                    remove_ca(a, domain)
            configure_zones(a, set(ZONES))
        except Exception as cleanup_error:
            # Cleanup must not downgrade an already observed FAIL to NOT_RUN.
            # Keep its expectation number and chain the cleanup exception.
            if pending_failure is not None:
                raise pending_failure from cleanup_error
            if failures:
                raise failures[0] from cleanup_error
            raise
    a.step(5)
    if failures:
        raise failures[0]
    if incomplete:
        raise Unavailable("Матрица CA-004 неполна: " + "; ".join(str(error) for error in incomplete))
    return "На единственном контрольном сайте подтверждены разрешение зоны .ru, отказ без правила, изоляция других зон и чужого правила, точечное разрешение, отзыв и восстановление доверия."


def check_local_refusal(a, url, label, traffic):
    endpoint = urlsplit(url)
    result = fresh_certificate_navigation(a, url, label)
    expect(not requests(traffic, host=endpoint.netloc, path=endpoint.path),
           "Локальный сервер получил GET через недоверенное TLS-соединение.", 1)
    if result.get("errorText") not in (None, "net::ERR_CERT_AUTHORITY_INVALID"):
        raise Unavailable("Не подтверждён отказ недоверенному локальному УЦ.")
    if (result.get("lastRequestUrl") != url or result.get("redirects")):
        raise Unavailable("Отказ не привязан к исходному локальному адресу без перенаправлений.")
    authority_warning(a, result, label, 1)
    a.observe(label + "-refusal", {"url": url, "error": result["errorText"],
                                  "warning_visible": True, "http_get_received": False})


def build_local_negative_certs(certs):
    """Create disposable local negative TLS profiles without touching any external CA."""
    key_args = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    profiles = {}

    def run_openssl(*args):
        subprocess.run(["openssl", *args], capture_output=True, timeout=10, check=True)

    # 1. Self-signed valid cert for 127.0.0.1 (untrusted authority)
    self_dir = certs / "self-signed"
    self_dir.mkdir()
    run_openssl("req", "-x509", *key_args, "-days", "1", "-subj", "/CN=127.0.0.1",
                "-addext", "subjectAltName=IP:127.0.0.1",
                "-keyout", str(self_dir / "server.key"), "-out", str(self_dir / "server.pem"))
    profiles["self-signed"] = (self_dir, ("net::ERR_CERT_AUTHORITY_INVALID",))

    # 2. Disposable local CA for expired, wrong-host and incomplete-chain cases
    ca_dir = certs / "local-ca"
    ca_dir.mkdir()
    ca_key = ca_dir / "ca.key"
    ca_pem = ca_dir / "ca.pem"
    run_openssl("req", "-x509", *key_args, "-days", "7", "-subj", "/CN=Argon Local Negative CA",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-keyout", str(ca_key), "-out", str(ca_pem))

    # 2a. Expired leaf (valid window ended yesterday)
    exp_dir = certs / "expired"
    exp_dir.mkdir()
    exp_csr = exp_dir / "server.csr"
    exp_ext = exp_dir / "ext.cnf"
    exp_ext.write_text("subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\n")
    run_openssl("req", "-new", *key_args, "-subj", "/CN=127.0.0.1",
                "-keyout", str(exp_dir / "server.key"), "-out", str(exp_csr))
    (ca_dir / "index.txt").write_text("")
    (ca_dir / "serial").write_text("1000\n")
    ca_cnf = ca_dir / "ca.cnf"
    ca_cnf.write_text(
        "[ca]\ndefault_ca = local_ca\n"
        "[local_ca]\n"
        f"dir = {ca_dir}\n"
        f"database = {ca_dir / 'index.txt'}\n"
        f"new_certs_dir = {ca_dir}\n"
        f"certificate = {ca_pem}\n"
        f"serial = {ca_dir / 'serial'}\n"
        f"private_key = {ca_key}\n"
        "default_md = sha256\n"
        "policy = policy_any\n"
        "[policy_any]\n"
        "commonName = supplied\n"
    )
    run_openssl("ca", "-batch", "-config", str(ca_cnf), "-startdate", "20200101000000Z",
                "-enddate", "20200102000000Z", "-extfile", str(exp_ext),
                "-in", str(exp_csr), "-out", str(exp_dir / "server.pem"))
    profiles["expired"] = (exp_dir, ("net::ERR_CERT_AUTHORITY_INVALID", "net::ERR_CERT_DATE_INVALID"))

    # 2b. Wrong SAN/CN leaf
    name_dir = certs / "wrong-host"
    name_dir.mkdir()
    name_csr = name_dir / "server.csr"
    name_ext = name_dir / "ext.cnf"
    name_ext.write_text("subjectAltName=DNS:wrong.invalid\nbasicConstraints=CA:FALSE\n")
    run_openssl("req", "-new", *key_args, "-subj", "/CN=wrong.invalid",
                "-keyout", str(name_dir / "server.key"), "-out", str(name_csr))
    run_openssl("x509", "-req", "-in", str(name_csr), "-CA", str(ca_pem), "-CAkey", str(ca_key),
                "-CAcreateserial", "-extfile", str(name_ext), "-days", "1",
                "-out", str(name_dir / "server.pem"))
    profiles["wrong-host"] = (name_dir, ("net::ERR_CERT_AUTHORITY_INVALID", "net::ERR_CERT_COMMON_NAME_INVALID"))

    # 2c. Incomplete chain (signed by intermediate CA, only leaf served)
    int_dir = certs / "intermediate"
    int_dir.mkdir()
    int_csr = int_dir / "int.csr"
    int_ext = int_dir / "int.cnf"
    int_ext.write_text("basicConstraints=critical,CA:TRUE,pathlen:0\n")
    run_openssl("req", "-new", *key_args, "-subj", "/CN=Argon Local Intermediate CA",
                "-keyout", str(int_dir / "int.key"), "-out", str(int_csr))
    run_openssl("x509", "-req", "-in", str(int_csr), "-CA", str(ca_pem), "-CAkey", str(ca_key),
                "-CAcreateserial", "-extfile", str(int_ext), "-days", "2",
                "-out", str(int_dir / "int.pem"))
    inc_dir = certs / "incomplete-chain"
    inc_dir.mkdir()
    inc_csr = inc_dir / "server.csr"
    inc_ext = inc_dir / "ext.cnf"
    inc_ext.write_text("subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\n")
    run_openssl("req", "-new", *key_args, "-subj", "/CN=127.0.0.1",
                "-keyout", str(inc_dir / "server.key"), "-out", str(inc_csr))
    run_openssl("x509", "-req", "-in", str(inc_csr), "-CA", str(int_dir / "int.pem"),
                "-CAkey", str(int_dir / "int.key"), "-CAcreateserial",
                "-extfile", str(inc_ext), "-days", "1",
                "-out", str(inc_dir / "server.pem"))
    profiles["incomplete-chain"] = (inc_dir, ("net::ERR_CERT_AUTHORITY_INVALID",))
    return profiles


def check_local_refusal_errors(a, url, label, traffic, allowed_errors):
    endpoint = urlsplit(url)
    result = fresh_certificate_navigation(a, url, label)
    expect(not requests(traffic, host=endpoint.netloc, path=endpoint.path),
           "Локальный сервер получил GET через недоверенное TLS-соединение.", 1)
    if result.get("errorText") not in allowed_errors:
        raise Unavailable(f"Не подтверждён ожидаемый отказ TLS для {label}: {result.get('errorText')}.")
    if result.get("lastRequestUrl") != url or result.get("redirects"):
        raise Unavailable("Отказ не привязан к исходному локальному адресу без перенаправлений.")
    a.observe(label + "-refusal", {"url": url, "error": result["errorText"], "http_get_received": False})


def ca_negative_local(a):
    # Release APK runs the expanded local negative TLS matrix on Android.
    # The pinned Ministry PKI negative matrix is verified by C++ tests:
    # tests/scoped_ca_test.cc and tests/domain_policy/argon_ca_policy_unittest.cc.
    a.step(1)
    configure_zones(a, set(ZONES))
    restart(a)
    a.step(2)
    traffic = a.folder / "untrusted-traffic.jsonl"
    checked = []
    with TemporaryDirectory() as folder:
        profiles = build_local_negative_certs(Path(folder))
        a.step(3)
        for enabled in (True, False):
            configure_zones(a, set(ZONES) if enabled else set())
            restart(a)
            state = "zones-on" if enabled else "zones-off"
            for name, (tls_dir, allowed_errors) in profiles.items():
                label = f"untrusted-local-{name}-{state}"
                with Fixture(traffic, tls_dir=tls_dir,
                             expect_certificate_rejection=True) as port, a.reverse(port):
                    if name == "self-signed":
                        check_local_refusal(a, f"https://127.0.0.1:{port}/{label}", label, traffic)
                    else:
                        check_local_refusal_errors(a, f"https://127.0.0.1:{port}/{label}",
                                                   label, traffic, allowed_errors)
                checked.append(label)
    a.observe("ca-005-scope", {
        "local_matrix": checked,
        "pinned_pki_tests": ["tests/scoped_ca_test.cc", "tests/domain_policy/argon_ca_policy_unittest.cc"],
    })
    a.finish_step()
    try:
        evidence = json.loads(os.environ.get("ARGON_CA_CPP_EVIDENCE", "{}"))
        source = Path(os.environ["ARGON_VISUAL_SOURCE"])
        sha = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                      text=True, timeout=5).strip()
        verified = (evidence["source_sha"] == sha and type(evidence["run_id"]) is int
                    and evidence["run_id"] > 0 and type(evidence["attempt"]) is int
                    and evidence["attempt"] > 0)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        verified = False
    if not verified:
        raise Unavailable("Локальная матрица TLS выполнена; нет подтверждения обеих C++ проверок точного SHA.",
                          reason="PRECONDITION", passed_expectations=(1,))
    a.observe("ca-005-cpp-evidence", evidence)
    return "Восемь локальных отказов TLS и обе обязательные C++ проверки точного SHA подтверждены."


def expired_certificate(a):
    url = EXPIRED_URL
    host = urlsplit(url).hostname
    directory = cert_directory(a)
    before = probe(url, directory)
    a.observe("expired-peer-before", before)
    if not before.get("chain", {}).get("expired_only"):
        raise Unavailable("Контрольный сайт не подтвердил доступную закреплённую цепочку, "
                          "единственный дефект которой — истёкший срок.", reason="PRECONDITION")
    fingerprints = before["chain"]["fingerprints"]
    verified_fingerprints = before["chain"].get("verified_fingerprints", fingerprints)
    changed = False
    try:
        a.step(1)
        configure_zones(a, {"ru"})
        restart(a)
        a.step(2)
        for label in ("expired-zone", "expired-exact-rule"):
            if label == "expired-exact-rule":
                a.step(3)
                configure_zones(a, set())
                settings_page(a, "ca")
                add_ca(a, host)
                changed = True
                restart(a)
            result = fresh_certificate_navigation(a, url, label)
            after = probe(url, directory)
            a.observe(label + "-peer", after)
            if (not after.get("chain", {}).get("expired_only")
                    or after["chain"]["fingerprints"] != fingerprints
                    or after["chain"].get("verified_fingerprints", after["chain"]["fingerprints"]) != verified_fingerprints):
                raise Unavailable("Сертификат контрольного сайта изменился во время проверки.",
                                  reason="PRECONDITION")
            if not result.get("errorText") and same_endpoint(result, url):
                if result.get("fingerprints", [])[:1] == fingerprints[:1]:
                    expect(False, "Argon принял просроченную закреплённую цепочку.")
            if not same_endpoint(result, url, failed=True):
                raise Unavailable("Не подтверждён хост отказа просроченной цепочке.")
            if result.get("errorText") != "net::ERR_CERT_DATE_INVALID":
                raise Unavailable("Не подтверждена именно ошибка срока действия: " +
                                  str(result.get("errorText")))
            warning = a.wait_web("document.querySelector('#error-code, .error-code')?.textContent.trim()")
            expect("ERR_CERT_DATE_INVALID" in warning, "Не показана штатная ошибка срока действия.")
            a.capture(label + "-warning")
    finally:
        if changed:
            settings_page(a, "ca")
            remove_ca(a, host)
        configure_zones(a, set(ZONES))
    return "Одна и та же просроченная закреплённая цепочка отклонена по сроку при зоне .ru и точечном правиле."


CASES = {"CA-002": lambda a: live_certificate(a, select_live_endpoint(a), "ru"),
         "CA-004": ca_sites, "CA-005": ca_negative_local, "CA-010": expired_certificate}
