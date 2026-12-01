"""The daily run of step 3: one session of the lead agent, as of a time T, in a scope.

A live run's T is the time it starts. A simulated day's T is its date at the run's hour. Only one run
goes at a time, under a lock, so the agent's role never sees another run's views.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime

import psycopg
from psycopg.rows import dict_row

from labrador import sight
from labrador.clock import Clock
from labrador.settings import Settings

LOCK = 3_060_611

# The settings that decide what a run does, kept with the run.
RUN_SETTINGS = (
    "day_run_hour", "day_budget_usd", "day_tool_calls", "query_rows", "query_seconds", "query_value_chars",
    "page_chars", "screen_items", "quote_refusals", "sec_per_second", "sec_hits", "day_web_search", "day_zones",
)


class Busy(Exception):
    """Another run of the day holds the lock."""


class RunExists(Exception):
    """A run of this time in this scope is there already."""


@dataclass
class Run:
    id: int
    at: datetime
    simulation_id: int | None
    settings: Settings
    dsn: str
    agents: dict
    agent_dsn: str
    _lock: psycopg.Connection
    # Quote refusals so far, by thread. A thread with as many as the setting gets no reading today.
    quote_refusals: dict = field(default_factory=dict)

    def close(self) -> None:
        """Drop the run's views, stop the agent's role logging in, and let the next run start."""
        try:
            sight.close_views(self.dsn)
        finally:
            self._lock.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def new_simulation(dsn: str, starts: date, ends: date, agents: dict, clock=Clock()) -> int:
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            "INSERT INTO simulation (starts_on, ends_on, agents, created_at) VALUES (%s, %s, %s, %s) RETURNING id",
            (starts, ends, json.dumps(agents), clock.now()),
        ).fetchone()[0]


def begin(dsn: str, at: datetime, simulation_id: int | None, settings: Settings, agents: dict, clock=Clock()) -> Run:
    """Record a run as going, write each item's time, and make the run's views."""
    lock = psycopg.connect(dsn, autocommit=True)
    try:
        if not lock.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
            raise Busy("Another run of the day is going.")
        kept = settings.model_dump(include=set(RUN_SETTINGS))
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            try:
                run_id = conn.execute(
                    "INSERT INTO day_run (at, simulation_id, agents, settings, started_at, status)"
                    " VALUES (%s, %s, %s, %s, %s, 'running') RETURNING id",
                    (at, simulation_id, json.dumps(agents), json.dumps(kept), clock.now()),
                ).fetchone()["id"]
            except psycopg.errors.UniqueViolation:
                scope = f"simulation {simulation_id}" if simulation_id is not None else "live"
                raise RunExists(f"A run of {at:%Y-%m-%d %H:%M} UTC in {scope} is there already.") from None
            conn.commit()
            sight.write_item_times(conn, settings.day_zones)
        agent_dsn = sight.open_views(dsn, run_id, at, simulation_id)
    except BaseException:
        lock.close()
        raise
    return Run(run_id, at, simulation_id, settings, dsn, agents, agent_dsn, lock)
