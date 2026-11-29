"""One run of fetch."""

from datetime import timedelta

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from labrador.clock import Clock
from labrador.connectors import CONNECTORS
from labrador.http import Fetcher
from labrador.poll import Poll, Result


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
    poll = Poll(
        channel=channel,
        settings=settings,
        now=started,
        since=started - timedelta(days=settings.first_poll_days),
        get=fetcher.get,
        known=lambda keys: {
            row["key"]
            for row in conn.execute("SELECT key FROM item WHERE key = ANY(%s)", (list(keys),))
        },
    )
    result = CONNECTORS[channel["connector"]].poll(poll)
    _write(conn, channel, result, started, clock.now())


def _write(conn, channel, result: Result, started, ended):
    """The items, the sightings and the poll's own row, in one short transaction."""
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
        conn.execute(
            "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll)"
            " SELECT id, %s, %s, %s FROM item WHERE key = ANY(%s) ON CONFLICT DO NOTHING",
            (
                channel["id"],
                ended,
                channel["last_ok_at"] is None,
                [f.key for f in result.found] + result.seen,
            ),
        )
        conn.execute(
            'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, new_items)'
            " VALUES (%s, %s, %s, 'ok', %s)",
            (channel["id"], started, ended, new),
        )
        conn.execute(
            "UPDATE channel SET last_polled_at = %s, last_ok_at = %s, failures = 0 WHERE id = %s",
            (started, started, channel["id"]),
        )
