"""Access the deterministic HTTPS fixture through the installed Android browser."""

from contextlib import contextmanager
import json
import os
from pathlib import Path

from android_adapter import Unavailable
from ua_fixture import Fixture


@contextmanager
def secure_fixture(device, name, *, before_get=None, redirects=None, resources=None):
    configured = os.environ.get("ARGON_VISUAL_TLS_DIR")
    if not configured:
        raise Unavailable("В reDroid не подготовлен локальный HTTPS-стенд. См. https-fixture.log.")
    directory = Path(configured)
    traffic = device.folder / f"{name}-traffic.jsonl"
    with Fixture(traffic, tls_dir=directory, before_get=before_get, redirects=redirects,
                 resources=resources) as port, device.reverse(port):
        yield port, traffic


def open_fixture(device, url, title="Argon UA fixture"):
    error = device.navigate(url)
    try:
        if error:
            raise Unavailable(error)
        return device.wait_web(f"location.href === {json.dumps(url)} && isSecureContext && "
                               f"document.readyState === 'complete' && document.title === {json.dumps(title)} && "
                               "performance.timeOrigin")
    except Unavailable as error:
        raise Unavailable(f"Контрольный HTTPS-документ {url} не загрузился: {error}") from error


def requests(traffic, *, host, path, method="GET"):
    if not traffic.is_file():
        return []
    rows = (json.loads(row) for row in traffic.read_text().splitlines() if row.endswith("}"))
    return [row for row in rows if row["host"] == host and row["path"] == path and row["method"] == method]
