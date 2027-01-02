"""Create the short-lived HTTPS identity used inside the isolated reDroid runner."""

import argparse
import json
from pathlib import Path
import subprocess


FIRST_HOST = "argon-visual.example.com"
CHILD_HOST = f"child.{FIRST_HOST}"
SECOND_HOST = "argon-visual.example.org"
NAVIGATION_HOST = "argon-link-handler.example.net"
HOSTS = (FIRST_HOST, CHILD_HOST, SECOND_HOST, NAVIGATION_HOST)
HTTPS_CASES = {"UA-001", "UA-002", "UA-003", "UA-004", "UA-007", "UA-008", "CA-009",
               "EXIT-001", "EXIT-004", "EXIT-008", "HOME-018", "MEDIA-001", "MEDIA-002", "MEDIA-004", "NAV-001", "PWA-002", "PWA-004", "PWA-005", "PWA-006"}


def openssl(*args):
    return subprocess.check_output(["openssl", *map(str, args)], text=True)


def make_identity(directory):
    root = directory / "root.pem"
    root_key = directory / "root.key"
    leaf = directory / "server.pem"
    leaf_key = directory / "server.key"
    request = directory / "server.csr"
    extensions = directory / "server.cnf"
    # Limit the private CA to the fixture DNS names for the duration of this job.
    constraints = ",".join(f"permitted;DNS:{host}" for host in (FIRST_HOST, SECOND_HOST, NAVIGATION_HOST))
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
            "-subj", "/CN=Argon Visual Fixture", "-days", 1, "-keyout", root_key, "-out", root,
            "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-addext", f"nameConstraints=critical,{constraints}")
    openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
            "-subj", f"/CN={FIRST_HOST}", "-keyout", leaf_key, "-out", request)
    extensions.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                          "extendedKeyUsage=serverAuth\nsubjectAltName=" + ",".join(f"DNS:{host}" for host in HOSTS))
    openssl("x509", "-req", "-in", request, "-CA", root, "-CAkey", root_key, "-set_serial", 1,
            "-days", 1, "-extfile", extensions, "-out", leaf)
    digest = openssl("x509", "-in", root, "-subject_hash_old", "-noout").strip()
    root.rename(directory / f"{digest}.0")
    root_key.unlink()
    (directory / "hosts").write_text("127.0.0.1 localhost\n::1 localhost ip6-localhost\n"
                                     + "127.0.0.1 " + " ".join(HOSTS) + "\n")
    return digest + ".0"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("selection", type=Path)
    args = parser.parse_args()
    selected = json.loads(args.selection.read_text())["case_ids"]
    if HTTPS_CASES.intersection(selected):
        print(make_identity(args.directory))


if __name__ == "__main__":
    main()
