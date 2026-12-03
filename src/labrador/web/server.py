"""The server of the status page and the app, behind a password.

It answers the reports of the days (/, /day/<run>, /days), the simulations (/sims, /sim/<n>), the live calls
(/calls), the records (/status, /cases, /register, /contributors, step 3's /day, /threads, /readings, /items and
/sources) and the same data under /api/ as JSON, with one method, and only to a request that carries the
password. The only writes are a simulation asked for and a decision on a change proposed to the register, each
from a form of the site's own.
"""

import base64
import hmac
import re
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from labrador.insights import calls
from labrador.web import app, board, cases, insights, simulations
from labrador.web import calls as calls_page
from labrador.web.status import status_page

HTML = "text/html; charset=utf-8"
TEXT = "text/plain; charset=utf-8"


@dataclass(frozen=True)
class Answer:
    status: int
    body: str
    kind: str = TEXT
    headers: dict = field(default_factory=dict)


def _html(body: str) -> Answer:
    return Answer(200, body, HTML)


def _after_form(status: int, said: str, done: str, kind: str = TEXT) -> Answer:
    """A form that worked sends the reader back where said names. One that was refused says why."""
    return Answer(303, done, headers={"Location": said}) if status == 303 else Answer(status, said, kind)


def answer(dsn, settings, *, commit: str, password: str, now, path: str, headers, prices=None) -> Answer | None:
    """The answer to a request for path that carries the password, or None when nothing is there."""
    if decided := re.fullmatch(r"/register/changes/(\d{1,9})/(accept|refuse)\?(.{0,500})", path):
        # A change the register agent proposed, accepted or refused from its button.
        status, said = app.decide(dsn, password, int(decided[1]), decided[2], decided[3], headers, now())
        return _after_form(status, said, "Done.")
    if path.startswith("/sims/new?"):
        # A simulation asked from the form. The worker runs it; the page only stores it.
        status, said = simulations.start(dsn, settings, password, path.partition("?")[2][:2000], headers, now())
        return _after_form(status, said, "Asked.", HTML)
    if acted := re.fullmatch(r"/sim/(\d{1,9})/(stop|again)\?(.{0,500})", path):
        status, said = simulations.act(dsn, password, int(acted[1]), acted[2], acted[3], headers, now())
        return _after_form(status, said, "Done.")
    if path == "/sims":
        return _html(simulations.listing_page(simulations.listing(dsn), password, settings))
    if (one := re.fullmatch(r"/sim/(\d{1,9})", path)) and (found := simulations.one(dsn, int(one[1]))):
        return _html(simulations.one_page(found, password))
    if path == "/":
        # Today is today's reports. Before they are written, it says when they come and leads to the last day.
        newest = board.newest_live(dsn)
        found = board.data(dsn, newest, settings) if newest else None
        if found and found["run"]["at"].date() == now().date():
            return _html(board.day_page(found))
        return _html(board.today_page(found, settings))
    if (shown := re.fullmatch(r"/day/(\d{1,9})", path)) and (found := board.data(dsn, int(shown[1]), settings)):
        return _html(board.day_page(found))
    if path == "/days":
        return _html(board.days_page(board.days(dsn)))
    if path == "/calls":
        return _html(calls_page.calls_page(calls.record(dsn, settings, prices), settings))
    if path == "/status":
        return _html(status_page(dsn, settings, commit, now()))
    if found := app.answer(dsn, path, password):
        kind, body = found
        return Answer(200, body, kind)
    if path == "/cases":
        return _html(cases.listing(dsn, settings))
    # A case's number is short. A longer one is no case, and int() would refuse it.
    if (shown := re.fullmatch(r"/cases/(\d{1,9})", path)) and (body := cases.one(dsn, settings, int(shown[1]))):
        return _html(body.replace("</body>", app.case_section(dsn, settings, int(shown[1])) + "</body>", 1))
    if found := insights.answer(dsn, path):
        kind, body = found
        return Answer(200, body, kind)
    return None


def make_server(dsn, settings, *, commit: str, password: str, port: int, now, prices=None) -> ThreadingHTTPServer:
    """The server of the page. now() gives the time, for the late-run line. prices gives the closes of /calls, and keeps
    them across requests."""
    if not password:
        raise ValueError("The status page does not start without a password.")
    prices = prices or calls.Yahoo(settings)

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
                self._send(Answer(401, "The status page needs its password.", headers={"WWW-Authenticate": 'Basic realm="labrador"'}))
                return
            found = answer(dsn, settings, commit=commit, password=password, now=now, path=self.path, headers=self.headers,
                           prices=prices)
            self._send(found or Answer(404, "Nothing here."))

        def _has_the_password(self) -> bool:
            kind, _, packed = self.headers.get("Authorization", "").partition(" ")
            try:
                given = base64.b64decode(packed, validate=True).decode().partition(":")[2]
            except ValueError:
                return False
            # Compared in a way that takes the same time whatever was given.
            return kind == "Basic" and hmac.compare_digest(given.encode(), password.encode())

        def _send(self, answered: Answer):
            data = answered.body.encode()
            self.send_response(answered.status)
            self.send_header("Content-Type", answered.kind)
            self.send_header("Content-Length", str(len(data)))
            # The page is for one reader at a time, and is never kept by anything in between.
            self.send_header("Cache-Control", "no-store")
            # A link out to a source does not tell the source which page of ours it came from.
            self.send_header("Referrer-Policy", "no-referrer")
            for name, value in answered.headers.items():
                self.send_header(name, value)
            self.end_headers()
            # A HEAD asks for the headers alone.
            if self.command != "HEAD":
                self.wfile.write(data)

        def log_message(self, *args):
            # A request line could hold what was typed as a password. Nothing is logged.
            pass

    return ThreadingHTTPServer(("0.0.0.0", port), Handler)
