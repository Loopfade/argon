"""Local deterministic HTTP fixture for UA/viewport measurements (not a TLS fixture)."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread, Lock
from datetime import datetime, timezone
from urllib.parse import urlsplit

PAGE = b"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Argon UA fixture</title><style>body{font:18px sans-serif;margin:12px;min-height:3200px}pre{white-space:pre-wrap;overflow-wrap:anywhere}#mode:after{content:'wide'}@media(max-width:600px){#mode:after{content:'narrow'}}</style>
<h1>Argon UA fixture</h1><p id="mode">Layout: </p><pre id="result">Loading</pre><a href="/b">Page B</a>
<script>
function sample(){const d={ua:navigator.userAgent,width:innerWidth,height:innerHeight,clientWidth:document.documentElement.clientWidth,scale:visualViewport?.scale,scrollY:scrollY,dpr:devicePixelRatio};document.getElementById('result').textContent=JSON.stringify(d,null,2);fetch('/sample',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)}).catch(()=>{});}
sample();addEventListener('resize',sample);addEventListener('scroll',sample);
fetch('/subresource').catch(()=>{});
</script>"""


class Fixture:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = Lock()
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def event(self, payload=None):
                entry = {"time": datetime.now(timezone.utc).isoformat(),
                         "path": self.path, "method": self.command,
                         "ua": self.headers.get("User-Agent"),
                         "client_hints": {k.lower(): v for k,v in self.headers.items()
                                          if k.lower().startswith("sec-ch-ua")},
                         "js": payload}
                with owner.lock, owner.path.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(entry, ensure_ascii=False) + "\n")

            def send(self, body, kind):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.event()
                document = urlsplit(self.path).path in {"/", "/b"}
                self.send(PAGE if document else b"ok",
                          "text/html; charset=utf-8" if document else "text/plain")

            def do_POST(self):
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
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.thread.start()
        return self.server.server_port

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
