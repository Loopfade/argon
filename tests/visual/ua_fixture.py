"""Local deterministic HTTP or HTTPS fixture for Android browser measurements."""
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from html import escape
import json
import math
from pathlib import Path
import re
import ssl
import struct
import sys
from threading import Thread, Lock
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
import wave

PAGE = b"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Argon UA fixture</title><style>body{font:18px sans-serif;margin:12px;min-height:3200px}pre{white-space:pre-wrap;overflow-wrap:anywhere}#mode:after{content:'wide'}@media(max-width:600px){#mode:after{content:'narrow'}}</style>
<h1>Argon UA fixture</h1><p id="mode">Layout: </p><pre id="result">Loading</pre><a href="/b">Page B</a>
<form action="/form" method="post"><input name="fixture-value" aria-label="Fixture value"><button>Submit</button></form>
<script>
window.argonFixtureDocument = '__ARGON_DOCUMENT_ID__';
const documentHeader = {'X-Argon-Document': window.argonFixtureDocument};
function sample() {
  const data = {ua: navigator.userAgent, width: innerWidth, height: innerHeight,
    clientWidth: document.documentElement.clientWidth, scale: visualViewport?.scale,
    scrollY, dpr: devicePixelRatio};
  document.getElementById('result').textContent = JSON.stringify(data, null, 2);
  fetch('/sample', {method: 'POST', headers: {...documentHeader, 'Content-Type': 'application/json'},
    body: JSON.stringify(data)}).catch(() => {});
}
sample();
addEventListener('resize', sample);
addEventListener('scroll', sample);
fetch('/subresource' + location.search, {headers: documentHeader}).catch(() => {});
</script>"""

MEDIA_PAGE = b"""<!doctype html><meta charset="utf-8"><title>Argon media fixture</title>
<audio controls preload="auto" src="/tone.wav"></audio>
<script>
const player = document.querySelector('audio');
navigator.mediaSession.metadata = new MediaMetadata({title: 'Argon media fixture'});
navigator.mediaSession.setActionHandler('play', () => player.play());
navigator.mediaSession.setActionHandler('pause', () => player.pause());
</script>"""


@lru_cache(maxsize=1)
def tone():
    sample_rate = 8000
    output = io.BytesIO()
    second = b"".join(struct.pack("<h", int(1200 * math.sin(2 * math.pi * 440 * i / sample_rate)))
                      for i in range(sample_rate))
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        audio.writeframes(second * 310)
    return output.getvalue()


class UntrustedCertificateServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        reason = getattr(error, "reason", None) if isinstance(error, ssl.SSLError) else None
        if reason in {
            "SSLV3_ALERT_CERTIFICATE_UNKNOWN", "TLSV1_ALERT_UNKNOWN_CA",
        }:
            print(f"HTTPS-стенд: клиент отклонил намеренно недоверенный сертификат ({reason}).",
                  flush=True)
            return
        super().handle_error(request, client_address)


class Fixture:
    def __init__(self, path, *, tls_dir=None, page=PAGE, before_get=None,
                 expect_certificate_rejection=False, redirects=None, resources=None, login=None):
        self.path = Path(path)
        self.lock = Lock()
        self.page = page
        owner = self
        session = uuid4().hex if login else None
        cookie = f'argon_login_session={session}'
        cookie_flags = '; Path=/; HttpOnly; SameSite=Lax' + ('; Secure' if tls_dir else '')
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def event(self, payload=None, *, document_id=None):
                entry = {"time": datetime.now(timezone.utc).isoformat(),
                         "path": self.path, "method": self.command, "host": self.headers.get("Host"),
                         "ua": self.headers.get("User-Agent"),
                         "client_hints": {k.lower(): v for k,v in self.headers.items()
                                          if k.lower().startswith("sec-ch-ua")},
                         "js": payload}
                document_id = document_id or self.headers.get("X-Argon-Document")
                if document_id:
                    entry["document_id"] = document_id
                with owner.lock, owner.path.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(entry, ensure_ascii=False) + "\n")

            def send(self, body, kind, *, status=200, headers=()):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                for header, value in headers:
                    self.send_header(header, value)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    # Navigation away from an audio range or resource can cancel it.
                    pass

            def audio(self):
                data = tone()
                headers = [("Accept-Ranges", "bytes")]
                interval = self.headers.get("Range")
                if interval is None:
                    self.send(data, "audio/wav", headers=headers)
                    return
                parts = re.fullmatch(r"bytes=(\d+)-(\d*)", interval)
                if not parts:
                    self.send(b"", "audio/wav", status=416)
                    return
                left, right = parts.groups()
                start = int(left)
                end = min(int(right), len(data) - 1) if right else len(data) - 1
                if not 0 <= start <= end:
                    self.send(b"", "audio/wav", status=416, headers=[("Content-Range", f"bytes */{len(data)}")])
                    return
                headers.append(("Content-Range", f"bytes {start}-{end}/{len(data)}"))
                self.send(data[start:end + 1], "audio/wav", status=206, headers=headers)

            def document(self, document_id, title=""):
                page = owner.page.replace(b"__ARGON_DOCUMENT_ID__", document_id.encode())
                if title:
                    page = page.replace(b"<title>Argon UA fixture</title>", f"<title>{escape(title[:80])}</title>".encode())
                self.send(page, "text/html; charset=utf-8")

            def do_GET(self):
                endpoint = urlsplit(self.path)
                route = endpoint.path
                document_id = uuid4().hex if route in {"/", "/b", "/form"} else None
                self.event(document_id=document_id)
                if before_get is not None:
                    before_get(self.path)
                if login and route == '/account':
                    if cookie not in [item.strip() for item in self.headers.get('Cookie', '').split(';')]:
                        self.send(b'', 'text/plain', status=303, headers=(('Location', '/login'),))
                    else:
                        account = ('<!doctype html><title>Signed in</title><h1>Signed in</h1>'
                                   f'<p id="account">{escape(login[0])}</p><a href="/logout">Logout</a>').encode()
                        self.send(account, 'text/html; charset=utf-8')
                elif login and route == '/logout':
                    self.send(b'', 'text/plain', status=303, headers=(('Location', '/login'),
                              ('Set-Cookie', 'argon_login_session=; Max-Age=0' + cookie_flags)))
                elif redirects is not None and self.path in redirects:
                    status, destination = redirects[self.path]
                    self.send(b"", "text/plain", status=status, headers=(("Location", destination),))
                elif resources and route in resources:
                    self.send(*resources[route])
                elif document_id:
                    self.document(document_id, parse_qs(endpoint.query).get("title", [""])[0])
                elif route == "/media":
                    self.send(MEDIA_PAGE, "text/html; charset=utf-8")
                elif route == "/tone.wav":
                    self.audio()
                else:
                    self.send(b"ok", "text/plain")

            def do_POST(self):
                route = urlsplit(self.path).path
                if login and route == '/login-complete':
                    try:
                        size = int(self.headers.get('Content-Length', '0'))
                        if not 0 < size <= 8192:
                            raise ValueError('Invalid form size')
                        body = self.rfile.read(size)
                        if len(body) != size:
                            raise ValueError('Incomplete form')
                        fields = parse_qs(body.decode('utf-8'), strict_parsing=True)
                    except (ValueError, UnicodeError):
                        self.send_error(400)
                        return
                    self.event()
                    if fields != {'username': [login[0]], 'password': [login[1]]}:
                        self.send_error(403)
                        return
                    self.send(b'', 'text/plain', status=303, headers=(('Location', '/account'),
                              ('Set-Cookie', cookie + cookie_flags)))
                    return
                if resources and route in resources:
                    try:
                        size = int(self.headers.get("Content-Length", "0"))
                    except ValueError:
                        self.send_error(400)
                        return
                    if not 0 <= size <= 8192:
                        self.send_error(400)
                        return
                    if size:
                        # Discard synthetic credentials without recording them in traffic logs.
                        self.rfile.read(size)
                    self.event()
                    self.send(*resources[route])
                    return
                if self.path == "/form":
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 8192:
                        self.send_error(400)
                        return
                    document_id = uuid4().hex
                    self.event({"form": self.rfile.read(size).decode("ascii", errors="replace")}, document_id=document_id)
                    self.document(document_id)
                    return
                if self.path != "/sample":
                    self.send_error(404)
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 8192:
                        raise ValueError("Invalid sample size")
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict):
                        raise ValueError("Invalid sample")
                except (ValueError, TypeError):
                    self.send_error(400)
                    return
                self.event(data)
                self.send(b"ok", "text/plain")
        server = UntrustedCertificateServer if expect_certificate_rejection else ThreadingHTTPServer
        self.server = server(("127.0.0.1", 0), Handler)
        if tls_dir:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(tls_dir / "server.pem", tls_dir / "server.key")
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.thread.start()
        return self.server.server_port

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
