"""HTTP contract of the isolated EXIT login fixture."""
import sys
import tempfile
import unittest
from pathlib import Path
from http.client import HTTPConnection, HTTPSConnection
import ssl
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent / "visual"))
from ua_fixture import Fixture
from https_fixture import make_identity


class ExitLoginFixtureTest(unittest.TestCase):
    def test_login_session(self):
        self.check_login_session(False)

    def test_https_login_session(self):
        self.check_login_session(True)

    def check_login_session(self, tls):
        with tempfile.TemporaryDirectory() as directory:
            traffic = Path(directory) / "traffic.jsonl"
            password = "synthetic-secret"
            tls_dir = Path(directory) if tls else None
            if tls:
                make_identity(tls_dir)
            with Fixture(traffic, tls_dir=tls_dir, resources={"/login": (b"<form></form>", "text/html")},
                         login=("fixture-user", password)) as port:
                def request(method, path, body=None, cookie=None):
                    connection = (HTTPSConnection("127.0.0.1", port, timeout=5,
                                  context=ssl._create_unverified_context()) if tls else
                                  HTTPConnection("127.0.0.1", port, timeout=5))
                    headers = {"Content-Type": "application/x-www-form-urlencoded"}
                    if cookie:
                        headers["Cookie"] = cookie
                    try:
                        connection.request(method, path, body=body, headers=headers)
                        response = connection.getresponse()
                        return response.status, dict(response.getheaders()), response.read()
                    finally:
                        connection.close()

                self.assertEqual(request("GET", "/account")[0], 303)
                self.assertEqual(request("GET", "/login")[0], 200)
                self.assertEqual(request("POST", "/login-complete",
                    urlencode({"username": "fixture-user", "password": "wrong"}))[0], 403)
                status, headers, _ = request("POST", "/login-complete",
                    urlencode({"username": "fixture-user", "password": password}))
                self.assertEqual(status, 303)
                self.assertEqual(headers["Location"], "/account")
                self.assertIn("HttpOnly", headers["Set-Cookie"])
                self.assertEqual("; Secure" in headers["Set-Cookie"], tls)
                cookie = headers["Set-Cookie"].split(";", 1)[0]
                status, _, page = request("GET", "/account", cookie=cookie)
                self.assertEqual(status, 200)
                self.assertIn(b"fixture-user", page)
                self.assertEqual(request("GET", "/account", cookie="other=1;  " + cookie + ";extra=2")[0], 200)
                self.assertEqual(request("GET", "/account", cookie="other=1;session=invalid")[0], 303)
                status, headers, _ = request("GET", "/logout", cookie=cookie)
                self.assertEqual(status, 303)
                self.assertIn("Max-Age=0", headers["Set-Cookie"])
                self.assertEqual(request("GET", "/account")[0], 303)
            self.assertNotIn(password, traffic.read_text())


if __name__ == "__main__":
    unittest.main()
