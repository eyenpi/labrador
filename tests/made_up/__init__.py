"""A made-up network, a made-up clock and made-up pages, in the shape of the real things."""

import threading
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

import httpx

from labrador.core.settings import Settings

# The repository, for the files the tests read from it.
ROOT = Path(__file__).resolve().parents[2]
UTC = timezone.utc
NOON = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
# The status page's password in the tests.
PASSWORD = "a-made-up-password"


class Net:
    """Answers by address and records every request. An address it does not know is a 404."""

    def __init__(self):
        self.answers = {}
        self.requests = []
        # What each address was last sent as its Authorization header.
        self.sent_key = {}
        self._lock = threading.Lock()

    def put(self, address, body="", **how):
        """One answer for the address, every time it is asked."""
        self.answers[address] = answer(body, **how)

    def put_all(self, address, answers):
        """A list of answers given in turn. The last one repeats."""
        self.answers[address] = list(answers)

    def asked(self, address):
        return self.requests.count(address)

    def _handle(self, request):
        address = str(request.url)
        with self._lock:
            self.requests.append(address)
            self.sent_key[address] = request.headers.get("authorization")
            answer = self.answers.get(address, httpx.Response(404))
            if isinstance(answer, list):
                answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        try:
            return httpx.Response(answer.status_code, content=answer.content, headers=answer.headers)
        except httpx.ResponseNotRead:
            # An answer made with a stream of its own, for a body that must reach the program as it is.
            return answer

    @property
    def transport(self):
        return httpx.MockTransport(self._handle)


def answer(body="", *, status=200, type="text/html; charset=utf-8", headers=None):
    return httpx.Response(status, content=body, headers={"content-type": type, **(headers or {})})


class Clock:
    def __init__(self, now=NOON):
        self.time = now
        self.sleeps = []
        self._lock = threading.Lock()

    def now(self):
        return self.time

    def sleep(self, seconds):
        with self._lock:
            self.sleeps.append(seconds)
            self.time += timedelta(seconds=seconds)

    def forward(self, **how_long):
        self.time += timedelta(**how_long)


def rss(*entries):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
        "<title>Lab One news</title><link>https://lab.example/news</link>"
        "<description>News from a made-up lab</description>"
        + "".join(entries)
        + "</channel></rss>"
    )


def entry(link, title, published=None, summary="<p>Short summary.</p>"):
    """published is a datetime, or a string to put in pubDate as it is, or None for no date."""
    if isinstance(published, datetime):
        published = format_datetime(published)
    date = f"<pubDate>{published}</pubDate>" if published else ""
    return (
        f"<item><title>{escape(title)}</title><link>{escape(link)}</link>{date}"
        f"<description>{escape(summary)}</description></item>"
    )


PARAGRAPHS = (
    "Lab One today released Model Seven, its largest model so far, to all paying customers.",
    "The model scores 71 percent on the lab's own coding benchmark, up from 64 percent "
    "for Model Six, and it costs the same to run.",
    "A smaller version for phones will follow in January, the lab said in its announcement.",
)


def article(title="A new model", paragraphs=PARAGRAPHS, head=""):
    body = "".join(f"<p>{escape(p)}</p>" for p in paragraphs)
    return (
        "<!doctype html><html><head><title>" + escape(title) + f" | Lab One</title>{head}</head><body>"
        '<nav><a href="/">Home</a> <a href="/careers">Careers</a></nav>'
        f"<main><article><h1>{escape(title)}</h1>{body}</article></main>"
        "<footer>Cookie settings. Copyright Lab One.</footer></body></html>"
    )


def add_channel(db, connector, address, via=None, org="Lab One"):
    org_id = db.execute(
        "INSERT INTO org (name, kind) VALUES (%s, 'lab') ON CONFLICT (name) DO UPDATE SET name = org.name"
        " RETURNING id",
        (org,),
    ).fetchone()["id"]
    return db.execute(
        "INSERT INTO channel (org_id, connector, address, via) VALUES (%s, %s, %s, %s) RETURNING id",
        (org_id, connector, address, via),
    ).fetchone()["id"]


def add_web_channel(db, address="https://lab.example/feed.xml", via="feed", org="Lab One"):
    return add_channel(db, "web", address, via, org)


FEED = "https://lab.example/feed.xml"
POST = "https://lab.example/news/new-model"


def add_case(db, number, start, end, *events):
    """A case with its window. Each event is its channel, its address, and the time the case gives by hand, if any."""
    db.execute(
        'INSERT INTO "case" (id, title, fact, fact_at, starts_at, ends_at, kind, sure)'
        " VALUES (%s, %s, 'A fact.', %s, %s, %s, 'came from', 'solid')",
        (number, f"Case {number}", end, start, end),
    )
    for channel, address, *by_hand in events:
        db.execute(
            "INSERT INTO case_event (case_id, public_at, time_from, address, channel_id, what)"
            " VALUES (%s, %s, %s, %s, %s, 'An event')",
            (number, by_hand[0] if by_hand else end, "by hand: made up" if by_hand else "the page", address, channel),
        )


def one(db, sql, *args):
    rows = db.execute(sql, args).fetchall()
    assert len(rows) == 1, rows
    return rows[0]


def count(db, table):
    return db.execute(f'SELECT count(*) AS n FROM "{table}"').fetchone()["n"]


def lab(net, *entries):
    """Lab One's feed with these entries. post() makes an entry and its article page."""
    net.put(FEED, rss(*entries), type="application/rss+xml")


def post(net, path, title="A new model", published="Fri, 27 Nov 2026 09:30:00 +0100", head="", **kw):
    address = "https://lab.example" + path
    net.put(address, article(title, head=head))
    return entry(address, title, published, **kw)


def atom(*entries):
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">'
        "<title>Lab One research</title><id>https://lab.example/</id><updated>2026-11-29T00:00:00Z</updated>"
        + "".join(entries)
        + "</feed>"
    )


def atom_entry(link, title, published=None, updated=None):
    """published and updated are written as given, for example 2026-11-27T09:30:00Z."""
    return (
        f"<entry><title>{escape(title)}</title><id>{escape(link)}</id>"
        f'<link rel="alternate" href="{escape(link)}"/>'
        + (f"<published>{published}</published>" if published else "")
        + (f"<updated>{updated}</updated>" if updated else "")
        + "<summary>Short summary.</summary></entry>"
    )


# No tries inside a run, so each poll asks for an address once.
ONE_TRY = Settings(retry_waits_seconds=[])
# The same, with web articles read every hour, as on prod.
HOURLY = Settings(retry_waits_seconds=[], read_every_days={"web": 1 / 24})


def keys(db):
    return sorted(r["key"] for r in db.execute("SELECT key FROM item"))


def polls(db):
    """Each poll's status and new items, in the order they ran."""
    return [(p["status"], p["new_items"]) for p in db.execute('SELECT status, new_items FROM "fetch" ORDER BY id')]
