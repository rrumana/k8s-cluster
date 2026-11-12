"""Verify native authentication survives removal of a proxy's subnet bypass."""

import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import threading
import unittest
from urllib.parse import parse_qs


SOURCE = Path(__file__).resolve().parents[2] / "cluster/apps/media/arr/qbit-api-auth.py"
SPEC = importlib.util.spec_from_file_location("qbit_api_auth", SOURCE)
AUTH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUTH)


class QbitApiAuthTests(unittest.TestCase):
    def setUp(self):
        self.preferences = {"bypass_auth_subnet_whitelist_enabled": True, "bypass_local_auth": False}
        self.ignore_changes = False
        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def authorized(self):
                return case.preferences["bypass_auth_subnet_whitelist_enabled"] or self.headers.get("Cookie") == "SID=valid"

            def reply(self, status, body=b"", cookie=False):
                self.send_response(status)
                if cookie:
                    self.send_header("Set-Cookie", "SID=valid; Path=/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self.authorized():
                    self.reply(403)
                elif self.path.endswith("preferences"):
                    self.reply(200, json.dumps(case.preferences).encode())
                else:
                    self.reply(200, b"v5.3.0")

            def do_POST(self):
                fields = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                if self.path.endswith("login"):
                    # A bypassed login succeeds without creating a real session.
                    if case.preferences["bypass_auth_subnet_whitelist_enabled"]:
                        self.reply(204)
                    elif fields == {"username": ["owner"], "password": ["existing-secret"]}:
                        self.reply(204, cookie=True)
                    else:
                        self.reply(403)
                elif not self.authorized():
                    self.reply(403)
                else:
                    if not case.ignore_changes:
                        case.preferences.update(json.loads(fields["json"][0]))
                    self.reply(204)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def enforce(self, password="existing-secret"):
        with contextlib.redirect_stdout(io.StringIO()):
            AUTH.enforce(self.url, "owner", password)

    def test_disables_bypass_reauthenticates_and_is_idempotent(self):
        self.enforce()
        self.enforce()
        self.assertEqual(self.preferences, {"bypass_auth_subnet_whitelist_enabled": False, "bypass_local_auth": False})

    def test_does_not_report_success_when_existing_credential_is_invalid(self):
        with self.assertRaisesRegex(RuntimeError, "rejected the existing service credential"):
            self.enforce("wrong-secret")
        self.assertFalse(self.preferences["bypass_auth_subnet_whitelist_enabled"])

    def test_refuses_a_server_that_ignores_authentication_preferences(self):
        self.ignore_changes = True
        with self.assertRaisesRegex(RuntimeError, "did not take effect"):
            self.enforce()


if __name__ == "__main__":
    unittest.main()
