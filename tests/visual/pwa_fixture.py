"""Installable site for PWA measurements on the isolated HTTPS worker."""

from contextlib import contextmanager
import json

from android_fixture import secure_fixture
from android_theme import frame_png
from https_fixture import FIRST_HOST


PAGE = b"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Argon Permissions</title><link rel="manifest" href="manifest.webmanifest">
<style>html,body{background:#fff;color:#111;min-height:100%;margin:0}</style>
<h1>Argon Permissions</h1>
<script>
navigator.serviceWorker.register('./sw.js').then(() => navigator.serviceWorker.ready)
  .then(() => {window.argonPwaReady = true;});
</script>"""

WORKER = b"""self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', event => event.respondWith(fetch(event.request)));"""


def pwa_resources(title="Argon Permissions"):
    resources = {"/pwa/": (PAGE, "text/html; charset=utf-8"),
                 "/pwa/sw.js": (WORKER, "text/javascript")}
    manifest = {"name": title, "short_name": title,
                "id": "/pwa/", "start_url": "/pwa/", "scope": "/pwa/", "display": "standalone",
                "background_color": "#ffffff", "theme_color": "#ffffff", "icons": []}
    for size in (192, 512):
        path = f"/pwa/icon-{size}.png"
        manifest["icons"].append({"src": path, "sizes": f"{size}x{size}", "type": "image/png"})
        pixels = b"\x31\x56\xb0\xff" * (size * size)
        resources[path] = (frame_png((size, size, pixels)), "image/png")
    resources["/pwa/manifest.webmanifest"] = (json.dumps(manifest).encode(), "application/manifest+json")
    return resources


@contextmanager
def pwa_site(a, name="pwa-permissions", *, title="Argon Permissions", host=FIRST_HOST):
    with secure_fixture(a, name, resources=pwa_resources(title)) as (port, _):
        yield f"https://{host}:{port}/pwa/"
