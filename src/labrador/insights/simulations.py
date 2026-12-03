"""Simulations asked from the page.

A reader asks for a past period with a title. A worker runs it one day at a time, in order, at the hour of the
day's run, as the live system would have: the investment team's session, then the AI team's on the same run. A
simulation is a scope of its own, so it starts as if the system had gone live on its first day: no open thread,
and the first day reads the day before it. The worker lets the live run go first, and a day cut off by a restart
is run again."""

import json
import logging
from datetime import date, datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from labrador.insights import ai, day
from labrador.core.clock import Clock
from labrador.core.settings import Settings

logger = logging.getLogger(__name__)


def ask(dsn: str, title: str, starts: date, ends: date, now: datetime, settings: Settings) -> int:
    """Store a simulation for the worker. Raises ValueError with the reason when it can't run."""
    if not settings.simulations_from_page:
        raise ValueError("Simulations are not started from the page here. Dev runs them.")
    if ends < starts:
        raise ValueError("The period ends before it starts.")
    last = day.day_time(ends, settings)
    if last > now:
        raise ValueError(f"The last day's run at {last:%Y-%m-%d %H:%M} UTC has not come yet.")
    if (ends - starts).days + 1 > settings.simulation_max_days:
        raise ValueError(f"A simulation is at most {settings.simulation_max_days} days.")
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            "INSERT INTO simulation (starts_on, ends_on, agents, created_at, title, asked_at)"
            " VALUES (%s, %s, '{}', %s, %s, %s) RETURNING id",
            (starts, ends, now, title.strip() or f"{starts} to {ends}", now)).fetchone()[0]


def _next(conn) -> dict | None:
    """The oldest simulation asked from the page that has days to run and was not stopped."""
    return conn.execute(
        "SELECT id, starts_on, ends_on, agents FROM simulation WHERE asked_at IS NOT NULL AND ended_at IS NULL"
        " AND stop_asked_at IS NULL AND stopped_why IS NULL ORDER BY asked_at, id LIMIT 1").fetchone()


def step(dsn: str, now: datetime, settings: Settings, client, agents: dict, ai_agents: dict, clock=Clock()) -> str | None:
    """Run the next day of the oldest simulation that waits: the investment team's session, then the AI team's.
    Returns what it did, or None when nothing waits."""
    if day.due(dsn, now, settings):
        # The live run goes first.
        return None
    try:
        # Refused while another run of the day is going, as the command line's simulate is.
        day._lock(dsn).close()
    except day.Busy:
        return None
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        found = _next(conn)
        if found is None:
            return None
        if not found["agents"]:
            # The agents the day runs under now, kept with the simulation, as the command line keeps them.
            conn.execute("UPDATE simulation SET agents = %s WHERE id = %s", (json.dumps(agents), found["id"]))
            found["agents"] = agents
        # No run is going, so a day of this simulation still marked as going was cut off by a restart.
        for cut in conn.execute("SELECT id FROM day_run WHERE simulation_id = %s AND status <> 'finished'",
                                (found["id"],)).fetchall():
            day.set_aside(conn, cut["id"], now)
        done = {r["at"] for r in conn.execute(
            "SELECT at FROM day_run WHERE simulation_id = %s AND status = 'finished'", (found["id"],))}
    on = found["starts_on"]
    while day.day_time(on, settings) in done:
        on += timedelta(days=1)
    run_id = day.run_day(dsn, day.day_time(on, settings), found["id"], settings, client, found["agents"], clock)
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        run = conn.execute("SELECT status, note FROM day_run WHERE id = %s", (run_id,)).fetchone()
        if run["status"] != "finished":
            # As a simulation from the command line does: the day goes with what it wrote, and the simulation
            # waits for a reader to run it again.
            why = f"{on} could not finish: {run['note'] or run['status']}"
            day.set_aside(conn, run_id, now)
            conn.execute("UPDATE simulation SET stopped_why = %s WHERE id = %s", (why, found["id"]))
            return f"Simulation {found['id']}, {why}"
    ai_status = ai.run_ai(dsn, run_id, settings, client, ai_agents, clock)
    if on >= found["ends_on"]:
        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE simulation SET ended_at = %s WHERE id = %s", (now, found["id"]))
    return f"Simulation {found['id']}, {on}: the investment team finished, the AI team {ai_status}."


def again(dsn: str, simulation_id: int) -> None:
    """Let the worker go on with a simulation that stopped, from its first day not finished."""
    with psycopg.connect(dsn) as conn:
        conn.execute("UPDATE simulation SET stopped_why = NULL, stop_asked_at = NULL WHERE id = %s AND asked_at IS NOT NULL",
                     (simulation_id,))


def stop(dsn: str, simulation_id: int, now: datetime) -> None:
    """Ask the worker to run no new day of a simulation. A day that is going ends first."""
    with psycopg.connect(dsn) as conn:
        conn.execute("UPDATE simulation SET stop_asked_at = %s WHERE id = %s AND asked_at IS NOT NULL"
                     " AND stop_asked_at IS NULL", (now, simulation_id))


def serve(dsn: str, settings: Settings, client, agents: dict, ai_agents: dict, clock=Clock(), now=None) -> None:
    """Run the waiting simulations' days, one after another, until stopped. When none waits, look again after
    simulation_wait_seconds. A day that fails in a way of its own is logged, and the loop goes on."""
    now = now or clock.now
    while True:
        try:
            did = step(dsn, now(), settings, client, agents, ai_agents, clock)
        except Exception as error:
            logger.exception("A simulated day failed")
            # The simulation stops with the error, so a fault of its own is not paid for again and again.
            with psycopg.connect(dsn, row_factory=dict_row) as conn:
                found = _next(conn)
                if found:
                    conn.execute("UPDATE simulation SET stopped_why = %s WHERE id = %s",
                                 (f"The worker failed: {type(error).__name__}: {error}"[:500], found["id"]))
            did = None
        if did:
            logger.info(did)
        else:
            clock.sleep(settings.simulation_wait_seconds)
