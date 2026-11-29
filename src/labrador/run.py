"""One run of fetch."""

from datetime import timedelta
from functools import partial
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from labrador import problems
from labrador.clock import Clock
from labrador.connectors import CONNECTORS
from labrador.http import FetchError, Fetcher
from labrador.poll import NothingFound, Poll, Result


def run(dsn, settings, *, transport=None, clock=None):
    clock = clock or Clock()
    fetcher = Fetcher(settings, clock, transport)
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        now = clock.now()
        channels = conn.execute(
            "SELECT * FROM channel WHERE NOT paused AND connector = ANY(%s) ORDER BY id",
            ([name for name in settings.connectors_on if name in CONNECTORS],),
        ).fetchall()
        for channel in channels:
            if due(channel, now, settings):
                _poll(conn, channel, settings, clock, fetcher)


def due(channel, now, settings) -> bool:
    """A channel is due when its connector's interval has passed.

    A channel that failed is tried again at the next run, and each further
    failure in a row doubles the wait, up to the longest wait.
    """
    last = channel["last_polled_at"]
    if last is None:
        return True
    run_every = timedelta(hours=settings.run_every_hours)
    if channel["failures"]:
        wait = min(
            run_every * 2 ** (channel["failures"] - 1),
            timedelta(hours=settings.longest_wait_hours),
        )
    else:
        wait = timedelta(days=getattr(settings.read_every_days, channel["connector"]))
    # The timer starts a run a little before or after the hour. Half a run of
    # slack keeps a channel from slipping to the run after.
    return now - last >= wait - run_every / 2


def _poll(conn, channel, settings, clock, fetcher):
    started = clock.now()
    connector = CONNECTORS[channel["connector"]]
    # A request may go only to the channel's own host and the connector's short list.
    hosts = {urlsplit(channel["address"]).hostname, *connector.HOSTS} - {None}
    poll = Poll(
        channel=channel,
        settings=settings,
        now=started,
        since=started - timedelta(days=settings.first_poll_days),
        first=channel["last_ok_at"] is None,
        memory=channel["memory"],
        get=partial(fetcher.get, hosts=hosts, robots=connector.ROBOTS),
        known=lambda keys: {
            row["key"]
            for row in conn.execute("SELECT key FROM item WHERE key = ANY(%s)", (list(keys),))
        },
    )
    try:
        result = connector.poll(poll)
    except FetchError as error:
        result = Result(failed=True, error=str(error))
    except NothingFound as error:
        result = Result(failed=True, error=str(error), kept_page=error.page.body)
    _write(conn, channel, result, started, clock.now(), poll.first, settings)


def _write(conn, channel, result: Result, started, ended, first, settings):
    """The items, the sightings and the poll's own row, in one short transaction."""
    failures = channel["failures"] + 1 if result.failed else 0
    with conn.transaction():
        new = 0
        for found in result.found:
            row = conn.execute(
                "INSERT INTO item (key, address, title, text, published_at, published_date_only,"
                " first_seen_at, record, raw_page, error)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (key) DO NOTHING RETURNING id",
                (
                    found.key,
                    found.address,
                    found.title,
                    found.text,
                    found.published_at,
                    found.published_date_only,
                    ended,
                    Jsonb(found.record),
                    found.raw_page,
                    found.error,
                ),
            ).fetchone()
            new += row is not None
        sightings = [(f.key, first if f.first_poll is None else f.first_poll) for f in result.found]
        sightings += [(key, first) for key in result.seen]
        for key, first_poll in sightings:
            conn.execute(
                "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll)"
                " SELECT id, %s, %s, %s FROM item WHERE key = %s ON CONFLICT DO NOTHING",
                (channel["id"], ended, first_poll, key),
            )
        conn.execute(
            'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, new_items, error, kept_page)'
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                channel["id"],
                started,
                ended,
                "failed" if result.failed else "ok",
                new,
                result.error,
                result.kept_page,
            ),
        )
        conn.execute(
            "UPDATE channel SET last_polled_at = %s, last_ok_at = %s, failures = %s, memory = %s"
            " WHERE id = %s",
            (
                started,
                channel["last_ok_at"] if result.failed else started,
                failures,
                Jsonb(channel["memory"] if result.memory is None else result.memory),
                channel["id"],
            ),
        )
        if not result.failed:
            problems.cleared(conn, problems.CHANNEL_FAILING, ended, channel_id=channel["id"])
        elif failures >= settings.failures_before_problem:
            first_failure = conn.execute(
                'SELECT min(started_at) AS at FROM "fetch" WHERE channel_id = %s AND status = %s'
                " AND started_at > coalesce(%s::timestamptz, '-infinity')",
                (channel["id"], "failed", channel["last_ok_at"]),
            ).fetchone()["at"]
            problems.opened(
                conn,
                problems.CHANNEL_FAILING,
                channel_id=channel["id"],
                what=result.error,
                since=first_failure,
                times=failures,
                to_try="Open the address in a browser. If it has moved, change the channel's address."
                " If the page has changed shape, the last poll's kept page shows what the parser got.",
            )
