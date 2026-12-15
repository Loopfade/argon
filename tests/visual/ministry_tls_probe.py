"""Read-only live TLS qualification using the locked Ministry CA, never an insecure HTTP fetch."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import re
import socket
import ssl
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.parse import urljoin, urlsplit

EXPIRED_URL = "https://check.russian-trusted.ru/"
CANDIDATES = (
    "https://mkb.ru/", "https://26.ctlog.digital.gov.ru/2026/ct/v1/get-sth",
    "https://bspb.ru/", "https://uralsib.ru/",
    "https://alfabank.ru/", "https://psbank.ru/", "https://rshb.ru/",
    "https://vtb.ru/", "https://tinkoff.ru/",
)
ALLOWED_HOSTS = frozenset(urlsplit(url).hostname for url in (*CANDIDATES, EXPIRED_URL))


def known_endpoint(url):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.hostname in ALLOWED_HOSTS
                and p.port in (None, 443) and p.username is None and p.password is None)
    except ValueError:
        return False


def same_host(a, b):
    return known_endpoint(a) and known_endpoint(b) and urlsplit(a).hostname == urlsplit(b).hostname


def run(command, *, timeout=10, data=None):
    try:
        r = subprocess.run(command, input=data, capture_output=True, timeout=timeout, check=False)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as error:
        return None, b"", str(error).encode()


def inspect_chain(certs, host, directory, *, allow_pinned_hint=False):
    """Validate the presented path or diagnose an omitted, exactly pinned issuer.

    The hint is restricted to the expired control; it is not an alternate
    trust anchor and never permits a positive HTTPS qualification.
    """
    lock = json.loads((directory / "ministry-ca-lock.json").read_text())
    hashes = [hashlib.sha256(cert).hexdigest() for cert in certs]
    result = {"fingerprints": hashes, "pinned": False, "valid": False, "expired_only": False,
              "issuer_from_lock": False}
    root = directory / "russian_trusted_root_ca.pem"
    root_bytes = ssl.PEM_cert_to_DER_cert(root.read_text())
    if hashlib.sha256(root_bytes).hexdigest() != lock["der_sha256"]:
        raise RuntimeError("Ministry root SHA-256 disagrees with lock")
    allowed = {i["der_sha256"] for i in lock["intermediates"]}
    if len(certs) in (2, 3) and hashes[1] in allowed and (len(certs) == 2 or hashes[2] == lock["der_sha256"]):
        issuers = [certs[1]]
    elif len(certs) == 1 and allow_pinned_hint:
        issuers = []
        for record in lock["intermediates"]:
            der = ssl.PEM_cert_to_DER_cert((directory / record["file"]).read_text())
            if hashlib.sha256(der).hexdigest() != record["der_sha256"]:
                raise RuntimeError("Ministry intermediate SHA-256 disagrees with lock")
            issuers.append(der)
    else:
        return result

    matches = []
    attempts = []
    with TemporaryDirectory() as working:
        leaf, intermediate = Path(working, "leaf.pem"), Path(working, "intermediate.pem")
        leaf.write_text(ssl.DER_cert_to_PEM_cert(certs[0]))
        for issuer in issuers:
            intermediate.write_text(ssl.DER_cert_to_PEM_cert(issuer))
            digest = hashlib.sha256(issuer).hexdigest()
            dates = []
            now = time.time()
            for path in (leaf, intermediate, root):
                code, out, err = run(["openssl", "x509", "-in", str(path), "-noout", "-dates"])
                fields = dict(line.split("=", 1) for line in out.decode().splitlines() if "=" in line)
                if code != 0 or not {"notBefore", "notAfter"} <= fields.keys():
                    return result
                dates.append({"not_before": fields["notBefore"], "not_after": fields["notAfter"],
                              "future": ssl.cert_time_to_seconds(fields["notBefore"]) > now,
                              "expired": ssl.cert_time_to_seconds(fields["notAfter"]) < now})
            command = ["openssl", "verify", "-no-CApath", "-no-CAstore", "-CAfile", str(root),
                       "-untrusted", str(intermediate), "-purpose", "sslserver", "-verify_hostname", host]
            code, out, err = run([*command, str(leaf)])
            verify = (out + err).decode(errors="replace")[:2000]
            valid = code == 0 and not any(d["future"] or d["expired"] for d in dates)
            expired = False
            if (not valid and any(d["expired"] for d in dates) and not any(d["future"] for d in dates)
                    and re.search(r"\berror 10\b", verify)):
                # Offline diagnosis only; no HTTP and no changes to trust.
                ignore_code, _, _ = run([*command, "-no_check_time", str(leaf)])
                expired = ignore_code == 0
            attempts.append({"issuer_sha256": digest, "verify": verify, "dates": dates})
            if valid or expired:
                matches.append({"verified_fingerprints": [hashes[0], digest, lock["der_sha256"]],
                                "dates": dates, "verify": verify, "valid": valid, "expired_only": expired})
    result["attempts"] = attempts
    if len(matches) == 1:
        result.update(matches[0])
        result["pinned"] = True
        result["issuer_from_lock"] = len(certs) == 1
        # A reconstructed but valid chain is diagnostic only; the candidate
        # selector must not treat it as a valid server-presented chain.
        if result["issuer_from_lock"]:
            result["valid"] = False
    return result


def probe(url, directory):
    if not known_endpoint(url):
        raise ValueError("Endpoint outside explicit allowlist")
    host = urlsplit(url).hostname
    row = {"url": url, "host": host, "checked_at": datetime.now(timezone.utc).isoformat(),
           "dns": [], "tcp": False, "chain": {}, "http": [], "eligible": False}
    code, out, err = run(["getent", "ahosts", host], timeout=6)
    row["dns"] = list(dict.fromkeys(line.split()[0] for line in out.decode().splitlines() if line.split()))
    row["dns_exit"] = code
    for ip in row["dns"][:3]:
        try:
            with socket.create_connection((ip, 443), timeout=3):
                row["tcp"] = True
                break
        except OSError:
            continue
    if not row["tcp"]:
        return row
    root = directory / "russian_trusted_root_ca.pem"
    # s_client may collect an invalid peer's public DER chain for diagnosis.
    # Its exit code is NOT evidence of trust; openssl verify below is.
    code, out, err = run(["openssl", "s_client", "-connect", host + ":443", "-servername", host,
                          "-showcerts", "-verify_hostname", host, "-no-CApath", "-no-CAstore",
                          "-CAfile", str(root)], timeout=12, data=b"")
    row["tls_exit"] = code
    row["tls_detail"] = err.decode(errors="replace")[:2000]
    blocks = re.findall(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", out, re.DOTALL)
    row["chain"] = inspect_chain([ssl.PEM_cert_to_DER_cert(block.decode()) for block in blocks], host, directory,
                                 allow_pinned_hint=url == EXPIRED_URL)
    if not row["chain"]["valid"] or url == EXPIRED_URL:
        return row
    # Only verified HTTPS GETs. No curl -k, no cookies, no credentials,
    # no automatic redirects or requests outside the exact original host.
    current = url
    with TemporaryDirectory() as empty_ca_path:
        for _ in range(4):
            code, out, err = run(["curl", "--disable", "--noproxy", "*", "--proto", "=https",
                "--silent", "--show-error", "--connect-timeout", "6", "--max-time", "12",
                "--cacert", str(root), "--capath", empty_ca_path, "--output", "/dev/null",
                "--write-out", "%{http_code}\t%{time_connect}\t%{time_appconnect}\t%{redirect_url}",
                "--", current], timeout=15)
            fields = out.decode(errors="replace").strip().split("\t", 3)
            status = int(fields[0]) if fields and fields[0].isdigit() else 0
            redirect = fields[3] if len(fields) == 4 else ""
            row["http"].append({"url": current, "status": status, "exit": code,
                "tcp_seconds": fields[1] if len(fields) > 1 else None,
                "tls_seconds": fields[2] if len(fields) > 2 else None,
                "redirect": redirect, "error": err.decode(errors="replace")[:400]})
            if code == 0 and 200 <= status < 300:
                row["eligible"] = True
                row["final_url"] = current
                break
            if code != 0 or not 300 <= status < 400 or not redirect:
                break
            target = urljoin(current, redirect)
            if not same_host(url, target):
                row["excluded_redirect"] = target
                break
            current = target
    return row


def choose(rows):
    by_url = {row["url"]: row for row in rows}
    for url in CANDIDATES:
        row = by_url.get(url, {})
        final = row.get("final_url", "")
        if row.get("eligible") and row.get("chain", {}).get("valid") and same_host(url, final):
            return final
    return None


def qualify(directory):
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda url: probe(url, directory), (*CANDIDATES, EXPIRED_URL)))
    return {"architecture": platform.machine(), "checked_at": datetime.now(timezone.utc).isoformat(),
            "selected": choose(rows), "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--certificates", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = qualify(args.certificates)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    for row in report["rows"]:
        print(row["url"], "DNS", bool(row["dns"]), "TCP", row["tcp"], "TLS",
              row["chain"].get("valid", False), "expired", row["chain"].get("expired_only", False),
              "HTTP", [x["status"] for x in row["http"]], "eligible", row["eligible"], flush=True)
    print("Selected:", report["selected"] or "NONE", flush=True)


if __name__ == "__main__":
    main()
