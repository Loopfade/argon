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
from android_home import native_new_tab, restart
from android_platform import desktop, foreground_ua_document
from android_settings import add_ca, remove_ca, settings_page, zone
from ua_fixture import Fixture


MINISTRY_CHECK_RU = "https://check.russian-trusted.ru/"
IDN = "https://xn--b1afabzvcegckfhg.xn--p1ai/lkrp/landing_fl.html"
PUBLIC = "https://example.com/"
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
    lock = json.loads((directory / "ministry-ca-lock.json").read_text())
    fingerprints = [hashlib.sha256(cert).hexdigest() for cert in certs]
    allowed_issuers = {record["der_sha256"] for record in lock["intermediates"]}
    if len(certs) not in (2, 3) or fingerprints[1] not in allowed_issuers:
        return False
    if len(certs) == 3 and fingerprints[2] != lock["der_sha256"]:
        return False

    root = directory / "russian_trusted_root_ca.pem"
    root_digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(root.read_text())).hexdigest()
    if root_digest != lock["der_sha256"]:
        raise RuntimeError("The local Ministry CA root disagrees with ministry-ca-lock.json")
    with TemporaryDirectory() as working:
        leaf, intermediate = Path(working, "leaf.pem"), Path(working, "intermediate.pem")
        leaf.write_text(ssl.DER_cert_to_PEM_cert(certs[0]))
        intermediate.write_text(ssl.DER_cert_to_PEM_cert(certs[1]))
        result = subprocess.run(["openssl", "verify", "-no-CApath", "-no-CAstore", "-CAfile", str(root),
                                 "-untrusted", str(intermediate), "-purpose", "sslserver",
                                 "-verify_hostname", host, str(leaf)], capture_output=True, timeout=8, check=False)
        return result.returncode == 0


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
    endpoint = urlsplit(url)
    return (endpoint.scheme == "https" and endpoint.hostname in {urlsplit(MINISTRY_CHECK_RU).hostname, urlsplit(IDN).hostname}
            and endpoint.port in (None, 443) and endpoint.username is None and endpoint.password is None)


def live_endpoint_dependency(a, url, label, result):
    if url not in (MINISTRY_CHECK_RU, IDN):
        return
    last_request = result.get("lastRequestUrl") if result.get("errorText") in TRANSPORT_ERRORS else None
    observations = result.get("documentProgress", [])
    if result.get("navigationCommandTimedOut") and len(observations) == 1:
        pending = observations[0]
        if (pending.get("mainFrame") and pending.get("responseStatus") is None and not pending.get("committedUrl")
                and not (pending.get("failure") or {}).get("canceled")):
            last_request = pending["url"]
    if not last_request or not known_ministry_endpoint(last_request):
        return
    probe = direct_https_probe(last_request, cert_directory(a))
    a.observe(label + "-runner-connection", probe)
    if probe.get("http_status") == 0 and probe.get("exit_code") in {6, 7, 28}:
        raise Unavailable(f"Android не получил ответ от {urlsplit(last_request).hostname}; независимое прямое "
                          f"HTTPS-подключение runner также не получило HTTP-ответ (curl {probe['exit_code']}).",
                          reason="DEPENDENCY")


def chrome_navigation(a, url, label, *, target=None):
    a.browser_toolbar()
    # The first CDP page is not necessarily the active native tab after
    # closing settings or restoring the session. Bind before starting a new
    # navigation so certificate evidence cannot come from a background page.
    foreground_ua_document(a, target=target)
    navigation = a.cdp("navigateWithRedirects", {"url": url})
    raw_certs = navigation.pop("certificates", [])
    result = {"requested": url, **navigation}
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
        raise Unavailable("DevTools не подтвердил сетевой ответ открытого HTTPS-документа.")
    try:
        a.wait_web("document.visibilityState === 'visible' && document.readyState === 'complete'"
                   f" && location.href.split('#', 1)[0] === {json.dumps(response['url'].split('#', 1)[0])}", timeout=15)
    except Unavailable:
        a.capture(label)
        raise
    result.update(a.evaluate("""({final: location.href, secureContext: isSecureContext,
               title: document.title, status: performance.getEntriesByType('navigation')[0]?.responseStatus,
               hasContent: (document.body?.innerText.trim().length ?? 0) > 0, ua: navigator.userAgent})"""))
    status_icon = a.find(resource="location_bar_status_icon")
    result["connection_indicator"] = status_icon.get("content-desc", "")
    certs = [base64.b64decode(item, validate=True) for item in raw_certs]
    result["fingerprints"] = [hashlib.sha256(cert).hexdigest() for cert in certs]
    final = urlsplit(result["final"])
    result["lockedChain"] = bool(certs and final.hostname and pinned_chain(certs, final.hostname, cert_directory(a)))
    a.observe(label, result)
    a.capture(label)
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
            if known_ministry_endpoint(attempted) and direct_ministry_peer(attempted, cert_directory(a)):
                expect(False, f"Argon отклонил сайт {endpoint.hostname}, хотя контрольное соединение с закреплённым УЦ прошло.")
        elif error:
            raise Unavailable(f"Переход на {host} завершился {error}. Внешняя недоступность не подтверждена.")
        elif urlsplit(result.get("final", "")).scheme == "https" and not result["fingerprints"]:
            raise Unavailable(f"Android загрузил HTTPS-документ {host}, но DevTools не вернул DER-цепочку.")
        raise Unavailable(f"Для {host} не подтверждена действительная закреплённая цепочка Минцифры. "
                          "Проверьте фактический адрес, перенаправления и сведения TLS в диагностике.",
                          reason="PRECONDITION")
    expect(secure_https(result), f"У {host} с закреплённой цепочкой появилось предупреждение TLS.")
    if result["documentResponse"]["status"] >= 400 or (result.get("status") or 0) >= 400 or not result.get("hasContent"):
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
    native_new_tab(a)
    baseline = chrome_navigation(a, url, "mobile-initial")
    if not baseline.get("errorText"):
        connection_panel(a, "connection-initial")
    a.step(3)
    require_ministry_connection(a, baseline, url)

    a.step(4)
    for enabled in (True, False):
        desktop(a, enabled)
        label = "desktop" if enabled else "mobile-return"
        result = chrome_navigation(a, url, label)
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


def ca_sites(a):
    sites = (MINISTRY_CHECK_RU, IDN)
    a.step(1)
    changed = []
    baseline = set()
    unavailable = []
    observations = []

    def record(url, label, status, detail=None):
        observations.append({"url": url, "phase": label, "status": status, "detail": detail})
        a.observe("ca-matrix", observations)

    def attempt(url, label, check):
        try:
            result = fresh_certificate_navigation(a, url, label)
            check(result)
        except Unavailable as error:
            unavailable.append(error)
            record(url, label, "NOT_RUN", str(error))
            return False
        record(url, label, "PASS")
        return True

    def allowed(result, url):
        require_ministry_connection(a, result, url)
        if not same_endpoint(result, url):
            raise Unavailable("Перенаправление переносит проверку точечного правила на другой хост.",
                              reason="PRECONDITION")

    def denied(result, url, label, expectation):
        error = result.get("errorText")
        if error == "net::ERR_CERT_AUTHORITY_INVALID":
            if not same_endpoint(result, url, failed=True):
                raise Unavailable("Не подтверждён хост отклонённого TLS-соединения.", reason="PRECONDITION")
            if not direct_ministry_peer(result["lastRequestUrl"], cert_directory(a)):
                raise Unavailable("В момент отказа не подтверждена действительная закреплённая цепочка.",
                                  reason="PRECONDITION")
            authority_warning(a, result, label, expectation)
            return
        if error:
            raise Unavailable(f"Не подтверждён отказ по политике CA: {error}.")
        if same_endpoint(result, url) and result.get("lockedChain"):
            expect(False, "Закреплённая цепочка принята при отключённой зоне и отсутствии разрешения.", expectation)
        raise Unavailable("У ответа без правила не подтверждена ожидаемая цепочка Минцифры.",
                          reason="PRECONDITION")

    def verify_rules(expected, label):
        for index, url in enumerate(sites):
            observation = f"{label}-{index}"
            if url not in baseline:
                record(url, observation, "NOT_RUN", "Не подтверждена исходная цепочка этого хоста.")
                continue
            if url in expected:
                attempt(url, observation, lambda result: allowed(result, url))
            else:
                attempt(url, observation, lambda result: denied(result, url, observation, 2 if expected else 1))

    try:
        configure_zones(a, {"ru", "рф"})
        for index, url in enumerate(sites):
            if attempt(url, f"allowed-{index}", lambda result: allowed(result, url)):
                baseline.add(url)
        if baseline:
            a.step(2)
            configure_zones(a, set())
            restart(a)
            verify_rules(set(), "both-denied")

            a.step(3)
            settings_page(a, "ca")
            add_ca(a, urlsplit(MINISTRY_CHECK_RU).hostname)
            changed.append(MINISTRY_CHECK_RU)
            restart(a)
            verify_rules({MINISTRY_CHECK_RU}, "first-allowed")

            a.step(4)
            settings_page(a, "ca")
            add_ca(a, urlsplit(IDN).hostname)
            changed.append(IDN)
            restart(a)
            verify_rules(set(sites), "both-allowed")
            settings_page(a, "ca")
            remove_ca(a, urlsplit(MINISTRY_CHECK_RU).hostname)
            changed.remove(MINISTRY_CHECK_RU)
            restart(a)
            verify_rules({IDN}, "first-revoked")
            expect(secure_https(fresh_certificate_navigation(a, PUBLIC, "public-zones-off")),
                   "При выключенных зонах перестал работать контрольный публичный HTTPS.", 3)
    finally:
        if changed:
            settings_page(a, "ca")
            for url in changed:
                remove_ca(a, urlsplit(url).hostname)
        configure_zones(a, set(ZONES))
    a.step(5)
    if unavailable:
        error = next((error for error in unavailable if not error.reason), unavailable[0])
        raise Unavailable(f"Матрица CA-004 неполная; подтверждено ячеек: "
                          f"{sum(row['status'] == 'PASS' for row in observations)}. {error}",
                          reason=error.reason) from error
    return "Оба сайта проверены с включёнными и выключенными зонами, с отдельными правилами и после удаления первого правила."


def ca_public(a):
    a.step(1)
    for enabled in (True, False):
        configure_zones(a, set(ZONES) if enabled else set())
        restart(a)
        label = "public-zones-on" if enabled else "public-zones-off"
        expect(secure_https(chrome_navigation(a, PUBLIC, label)),
               "Контрольный публичный HTTPS не подтвердил защищённое соединение.")
        connection_panel(a, label + "-connection")

    a.step(2)
    with TemporaryDirectory() as folder:
        certs = Path(folder)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(certs / "server.key"), "-out", str(certs / "server.pem")],
                       capture_output=True, timeout=8, check=True)
        with Fixture(a.folder / "untrusted-traffic.jsonl", tls_dir=certs,
                     expect_certificate_rejection=True) as port, a.reverse(port):
            result = chrome_navigation(a, f"https://127.0.0.1:{port}/", "untrusted-local-issuer")
            a.step(3)
            authority_warning(a, result, "untrusted-local", 2)
    a.finish_step()
    raise Unavailable("Публичный HTTPS проверен при обоих состояниях зон, отдельный локальный сайт с недоверенным УЦ "
                      "отклонён. Остальная отрицательная матрица требует контролируемой закреплённой PKI Минцифры.",
                      reason="PRECONDITION", passed_expectations=(1,))


CASES = {"CA-002": lambda a: live_certificate(a, MINISTRY_CHECK_RU, "ru"),
         "CA-003": lambda a: live_certificate(a, IDN, "рф"),
         "CA-004": ca_sites, "CA-005": ca_public}
