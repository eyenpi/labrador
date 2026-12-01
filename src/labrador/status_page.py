"""The status page: the same list as the status command, served behind a password, and the cases.

It answers /, /cases and /cases/<number>, step 3's /day, /threads, /readings, /items and /sources, and the
same under /api/ as JSON, with one method, and only to a request that carries the password.
"""

import base64
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from labrador import cases_page, insights_page
from labrador.status import page


def make_server(dsn, settings, *, commit: str, password: str, port: int, now) -> ThreadingHTTPServer:
    """The server of the page. now() gives the time, for the late-run line."""
    if not password:
        raise ValueError("The status page does not start without a password.")

    class Handler(BaseHTTPRequestHandler):
        # A connection that sends nothing is closed after the time cap of a request.
        timeout = settings.request_seconds

        def version_string(self):
            # Not the name and version of the software behind the page.
            return "labrador"

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._has_the_password():
                self._answer(401, "The status page needs its password.", {"WWW-Authenticate": 'Basic realm="labrador"'})
            elif self.path == "/":
                self._answer(200, page(dsn, settings, commit, now()), kind="text/html; charset=utf-8")
            elif self.path == "/cases":
                self._answer(200, cases_page.listing(dsn, settings), kind="text/html; charset=utf-8")
            elif (
                (number := self.path.removeprefix("/cases/")).isdecimal()
                and self.path.startswith("/cases/")
                # A case's number is short. A longer one is no case, and int() would refuse it.
                and len(number) <= 9
            ) and (
                body := cases_page.one(dsn, settings, int(number))
            ):
                self._answer(200, body, kind="text/html; charset=utf-8")
            elif found := insights_page.answer(dsn, self.path):
                kind, body = found
                self._answer(200, body, kind=kind)
            else:
                self._answer(404, "Nothing here.")

        def _has_the_password(self) -> bool:
            kind, _, packed = self.headers.get("Authorization", "").partition(" ")
            try:
                given = base64.b64decode(packed, validate=True).decode().partition(":")[2]
            except ValueError:
                return False
            # Compared in a way that takes the same time whatever was given.
            return kind == "Basic" and hmac.compare_digest(given.encode(), password.encode())

        def _answer(self, status: int, body: str, headers=None, kind="text/plain; charset=utf-8"):
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            # The page is for one reader at a time, and is never kept by anything in between.
            self.send_header("Cache-Control", "no-store")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            # A HEAD asks for the headers alone.
            if self.command != "HEAD":
                self.wfile.write(data)

        def log_message(self, *args):
            # A request line could hold what was typed as a password. Nothing is logged.
            pass

    return ThreadingHTTPServer(("0.0.0.0", port), Handler)
