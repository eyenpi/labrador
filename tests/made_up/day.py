"""Made-up rows and helpers for the tests of step 3: items as fetch stores them, and a run of the day
opened without a session."""

import json
from datetime import date, datetime, timedelta, timezone

from labrador.core.settings import Settings
from labrador.insights import day

UTC = timezone.utc
# A simulated day's time: 28 September 2026 at the run's hour.
T = datetime(2026, 9, 28, 13, 0, tzinfo=UTC)


def item(db, address, *, title="A new model", text="Our new model is out today.", published=None,
         seen=datetime(2026, 12, 1, 9, 0, tzinfo=UTC), first_poll=True, channel=None, record=None):
    """An item as fetch stores it, with the sighting that found it. A first poll's find has no time of its own."""
    if channel is None:
        channel = db.execute(
            "INSERT INTO org (name, kind) VALUES ('Lab One', 'lab') ON CONFLICT (name) DO UPDATE SET name = org.name"
            " RETURNING id"
        ).fetchone()["id"]
        channel = db.execute(
            "INSERT INTO channel (org_id, connector, address, via) VALUES (%s, 'web', 'https://lab.example/feed.xml', 'feed')"
            " ON CONFLICT (connector, address) DO UPDATE SET via = channel.via RETURNING id",
            (channel,),
        ).fetchone()["id"]
    item_id = db.execute(
        "INSERT INTO item (key, address, title, text, published_at, first_seen_at, record)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (address, address, title, text, published, seen, json.dumps(record or {})),
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, %s)",
        (item_id, channel, seen, first_poll),
    )
    return item_id


def simulation(dsn, starts=date(2026, 9, 28), ends=date(2026, 9, 28)):
    return day.new_simulation(dsn, starts, ends, {"lead": {"id": "agent_made_up", "version": 1}})


def sim_run(dsn, at=T, settings=Settings(), simulation_id=None):
    """A run of a simulated day, opened as a session would find it, with no session."""
    return day.begin(dsn, at, simulation_id or simulation(dsn), settings, {"lead": {"id": "agent_made_up", "version": 1}})


def live_run(dsn, at=T, settings=Settings()):
    return day.begin(dsn, at, None, settings, {"lead": {"id": "agent_made_up", "version": 1}})


def rows(answer):
    """The rows a query answered, after making sure it was not an error."""
    assert not answer.is_error, answer.text
    return json.loads(answer.text)["rows"]


HOUR = timedelta(hours=1)
