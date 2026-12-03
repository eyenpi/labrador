"""The register agent: once a day, after the day's live run, its own agent reads the day's news for people who
joined, left or founded an org, people and orgs to follow, and their channels. It proposes each change with quotes
that code finds in its items. A person accepts or refuses each one on the register page, and the register changes
only then. The README's section on it says why and how."""

import json
import logging
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from labrador.core.clock import Clock
from labrador.core.settings import Settings
from labrador.core.text import when
from labrador.insights import day, views as run_views
from labrador.register.edit import change_line

# The agent's name, as its file gives it. The tools know the register agent by it.
AGENT = "register"
AGENT_FILE = "./agents/register.md"
# The register agent has a lock of its own, so its ant apply never touches the other agents.
LOCK_FILE = day.LOCK_FILE.with_name("register-lock.json")
log = logging.getLogger(__name__)


def agents_now(lock_file: Path = LOCK_FILE) -> dict:
    """The register agent at the version its lock names, and the main lock's environment."""
    named = json.loads(lock_file.read_text())["resources"][AGENT_FILE]
    environment = json.loads(day.LOCK_FILE.read_text())["resources"]["./environments/run.yaml"]["id"]
    return {"register": {"id": named["id"], "version": int(named["version"])}, "environment": environment}


def views(dsn: str, run_id: int, settings: Settings = Settings()) -> day.Run:
    """A run of the day opened again for the register agent, at the run's T and in its scope."""
    return day.reopen(dsn, run_id, settings, reader="register")


def first_message(run) -> str:
    """T, how many items the day has and where they are, the register as it stood at T, and the changes proposed
    before that still wait for a person."""
    view = lambda name: sql.Identifier(run_views.schema_of(run.id), name)  # noqa: E731
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        items = day.day_items(conn, run, listed=False)
        orgs = conn.execute(sql.SQL("SELECT name, kind FROM {} ORDER BY kind, name").format(view("org"))).fetchall()
        people = conn.execute(sql.SQL(
            "SELECT p.name, string_agg(o.name, ', ' ORDER BY o.name) FILTER (WHERE a.until_date IS NULL) AS now_at"
            " FROM {p} p LEFT JOIN {a} a ON a.person_id = p.id LEFT JOIN {o} o ON o.id = a.org_id"
            " GROUP BY p.name ORDER BY p.name").format(p=view("person"), a=view("affiliation"), o=view("org"))).fetchall()
        waiting = conn.execute(sql.SQL("SELECT * FROM {} WHERE status = 'proposed' ORDER BY id").format(
            view("register_change"))).fetchall()
        before = day.could_not_before(conn, run, "register_brief")
    lines = [f"The run's time T is {when(run.at)}. Every tool answers as of T.", "", *items, "",
             f"The register at T, {len(orgs)} orgs and {len(people)} people.",
             "Orgs: " + "; ".join(f"{o['name']} ({o['kind']})" for o in orgs) + ".",
             "People, each with the orgs they are at: "
             + "; ".join(f"{p['name']} ({p['now_at'] or 'no open tie'})" for p in people) + ".",
             "", f"Changes proposed before that wait for a person, {len(waiting)}:"]
    lines += [f"[{w['id']}] {change_line(w)} | proposed {w['proposed_at']:%Y-%m-%d}" for w in waiting]
    return "\n".join(lines + before)


class Driver(day.Driver):
    """The investment run's driver, with the register agent as the session's own and its brief as the end."""

    def _agent(self, thread):
        return AGENT if not thread else super()._agent(thread)

    def _brief_written(self) -> bool:
        with psycopg.connect(self.run.dsn) as conn:
            return conn.execute("SELECT 1 FROM register_brief WHERE run_id = %s", (self.run.id,)).fetchone() is not None


def _remove(conn, run_id: int) -> None:
    """Remove what a register session wrote on a run: its proposals, its brief and its calls."""
    conn.execute("DELETE FROM register_brief WHERE run_id = %s", (run_id,))
    conn.execute("DELETE FROM register_change WHERE run_id = %s", (run_id,))
    conn.execute("DELETE FROM agent_call WHERE run_id = %s AND agent = %s", (run_id, AGENT))


def run_register(dsn: str, run_id: int, settings: Settings, client, agents: dict, clock=Clock()) -> str:
    """The register agent's session on a run whose investment session has finished, followed to its end and
    recorded. A session that does not finish keeps its record, and what it wrote is removed. Returns its status."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        found = conn.execute("SELECT status FROM day_run WHERE id = %s", (run_id,)).fetchone()
        if not found:
            raise ValueError(f"There is no run {run_id}.")
        if found["status"] != "finished":
            raise ValueError(f"Run {run_id} is {found['status']}, not finished: the register agent reads after it.")
        if conn.execute("SELECT 1 FROM register_session WHERE run_id = %s AND status IN ('running', 'finished')",
                        (run_id,)).fetchone():
            raise ValueError(f"Run {run_id} has its register session already.")
    run = views(dsn, run_id, settings)
    status, note = "unfinished", "The register session stopped before it ended."
    try:
        with psycopg.connect(dsn) as conn:
            session_row = conn.execute(
                "INSERT INTO register_session (run_id, agents, started_at, status) VALUES (%s, %s, %s, 'running')"
                " RETURNING id", (run_id, json.dumps(agents), clock.now())).fetchone()[0]
        message = first_message(run)
        scope = f"simulation {run.simulation_id}" if run.simulation_id is not None else "live"
        session = client.beta.sessions.create(
            agent={"type": "agent", "id": agents["register"]["id"], "version": agents["register"]["version"]},
            environment_id=agents["environment"],
            budget={"type": "limit", "max_list_cost": {"amount": str(round(settings.register_budget_usd * 100)),
                                                        "currency": "USD"}},
            title=f"labrador register {run.at:%Y-%m-%d %H:%M} UTC, {scope}",
            metadata={"run": str(run_id), "scope": scope, "reader": "register"},
        )
        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE register_session SET session_id = %s WHERE id = %s", (session.id, session_row))
        log.info("Run %s, register: session %s", run_id, session.id)
        status, note = Driver(client, run, session.id, clock).go(message)
        usage = client.beta.sessions.retrieve(session_id=session.id).usage
        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE register_session SET tokens = %s, list_cost = %s, active_seconds = %s WHERE id = %s",
                         (json.dumps({"session": day._usage(usage)}),
                          Decimal(usage.list_cost.amount) / 100 if usage.list_cost else None, usage.active_seconds,
                          session_row))
    finally:
        with psycopg.connect(dsn) as conn:
            if status != "finished":
                _remove(conn, run_id)
            conn.execute("UPDATE register_session SET status = %s, note = %s, ended_at = %s"
                         " WHERE run_id = %s AND status = 'running'", (status, note, clock.now(), run_id))
        run.close()
    return status


def simulate(dsn: str, simulation_id: int, settings: Settings, client, agents: dict, clock=Clock()) -> bool:
    """The register sessions on a simulation's finished days, in order, from the first without a finished one. It
    stops at a session that does not finish. Returns whether every finished day has its register session."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        waiting = [r["id"] for r in conn.execute(
            "SELECT r.id FROM day_run r WHERE r.simulation_id = %s AND r.status = 'finished' AND NOT EXISTS"
            " (SELECT 1 FROM register_session s WHERE s.run_id = r.id AND s.status = 'finished') ORDER BY r.at",
            (simulation_id,))]
    for run_id in waiting:
        status = run_register(dsn, run_id, settings, client, agents, clock)
        log.info("Simulation %s, run %s, register: %s", simulation_id, run_id, status)
        if status != "finished":
            return False
    return True


def due(dsn: str, now: datetime, settings: Settings) -> int | None:
    """The live run of today whose register session the timer starts now: on, finished, and with no register session
    that is going, finished or stopped at its budget. None when there is none."""
    if not settings.register_run_on:
        return None
    hour = day.day_time(now.astimezone(timezone.utc).date(), settings)
    with psycopg.connect(dsn) as conn:
        found = conn.execute(
            "SELECT r.id FROM day_run r WHERE r.simulation_id IS NULL AND r.status = 'finished' AND r.at >= %s"
            " AND NOT EXISTS (SELECT 1 FROM register_session s WHERE s.run_id = r.id"
            " AND s.status IN ('running', 'finished', 'stopped at budget')) ORDER BY r.at DESC LIMIT 1",
            (hour,)).fetchone()
    return found[0] if found else None
