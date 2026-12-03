"""The AI team's run: a session of its own agent on a run of the day, after the investment team's session of
the same T and scope. It keeps its own threads and writes its own readings and brief. It reads the investment
team's threads and can't change them. Its design is docs/prompts/3-ai-team.md."""

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from labrador.insights import day, views
from labrador.core.clock import Clock
from labrador.core.settings import Settings

# The agent's name, as its file gives it. The tools know the AI team's agent by it.
AGENT = "ai-team"
# The platform the AI team writes for, in one file. It opens the first message of each session.
PLATFORM = Path(__file__).with_name("platform.md")
AGENT_FILE = "./agents/ai-team.md"
logger = logging.getLogger(__name__)


def platform_text() -> str:
    return PLATFORM.read_text()


# The AI team's agent has a lock of its own, so its ant apply never touches the investment team's agents.
LOCK_FILE = day.LOCK_FILE.with_name("ai-team-lock.json")


def agents_now(lock_file: Path = LOCK_FILE) -> dict:
    """The AI team's agent at the version its lock names, the main lock's environment, and the platform file's
    hash. The lock is committed with the code, so a changed prompt runs on dev when its lock is pushed."""
    named = json.loads(lock_file.read_text())["resources"][AGENT_FILE]
    environment = json.loads(day.LOCK_FILE.read_text())["resources"]["./environments/run.yaml"]["id"]
    return {"ai": {"id": named["id"], "version": int(named["version"])}, "environment": environment,
            "platform": hashlib.sha256(PLATFORM.read_bytes()).hexdigest()[:12]}


def ai_views(dsn: str, run_id: int, settings: Settings = Settings()) -> day.Run:
    """A run of the day opened again for the AI team: the lock, each item's time, and the views of the AI team's
    reader, at the run's T and in its scope."""
    lock = day._lock(dsn)
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            found = conn.execute("SELECT at, simulation_id, agents FROM day_run WHERE id = %s", (run_id,)).fetchone()
            if not found:
                raise ValueError(f"There is no run {run_id}.")
            views.write_item_times(conn, settings.day_zones)
        agent_dsn = views.open_views(dsn, run_id, found["at"], found["simulation_id"], reader="ai")
    except BaseException:
        lock.close()
        raise
    return day.Run(run_id, found["at"], found["simulation_id"], settings, dsn, found["agents"], agent_dsn, lock)


class Driver(day.Driver):
    """The investment run's driver, with the AI team's agent as the session's own and its brief as the end."""

    def _agent(self, thread):
        return AGENT if not thread else super()._agent(thread)

    def _brief_written(self) -> bool:
        with psycopg.connect(self.run.dsn) as conn:
            return conn.execute("SELECT 1 FROM ai_brief WHERE run_id = %s", (self.run.id,)).fetchone() is not None


def _remove(conn, run_id: int) -> None:
    """Remove what an AI session wrote on a run: its threads, their changes, its readings, its brief and its calls.
    An item it took out of one of its threads goes back."""
    ai_threads = "SELECT id FROM thread WHERE reader = 'ai'"
    conn.execute("DELETE FROM ai_brief WHERE run_id = %s", (run_id,))
    conn.execute("DELETE FROM ai_reading WHERE run_id = %s", (run_id,))
    conn.execute(f"DELETE FROM thread_item WHERE added_by = %s AND thread_id IN ({ai_threads})", (run_id,))
    conn.execute(f"UPDATE thread_item SET removed_by = NULL WHERE removed_by = %s AND thread_id IN ({ai_threads})", (run_id,))
    conn.execute(f"DELETE FROM thread_state WHERE run_id = %s AND thread_id IN ({ai_threads})", (run_id,))
    conn.execute("DELETE FROM thread WHERE reader = 'ai' AND opened_by = %s", (run_id,))
    conn.execute("DELETE FROM agent_call WHERE run_id = %s AND agent = %s", (run_id, AGENT))


def run_ai(dsn: str, run_id: int, settings: Settings, client, agents: dict, clock=Clock()) -> str:
    """The AI team's session on a run whose investment session has finished, followed to its end and recorded.
    A session that does not finish keeps its record, and what it wrote is removed. Returns its status."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        found = conn.execute("SELECT status FROM day_run WHERE id = %s", (run_id,)).fetchone()
        if not found:
            raise ValueError(f"There is no run {run_id}.")
        if found["status"] != "finished":
            raise ValueError(f"Run {run_id} is {found['status']}, not finished: the AI team reads after it.")
        if conn.execute("SELECT 1 FROM ai_session WHERE run_id = %s AND status IN ('running', 'finished')",
                        (run_id,)).fetchone():
            raise ValueError(f"Run {run_id} has its AI team session already.")
    run = ai_views(dsn, run_id, settings)
    status, note = "unfinished", "The AI session stopped before it ended."
    try:
        with psycopg.connect(dsn) as conn:
            session_row = conn.execute(
                "INSERT INTO ai_session (run_id, agents, started_at, status) VALUES (%s, %s, %s, 'running') RETURNING id",
                (run_id, json.dumps(agents), clock.now())).fetchone()[0]
        message = platform_text() + "\n\n" + day.first_message(run, briefs="ai_brief")
        scope = f"simulation {run.simulation_id}" if run.simulation_id is not None else "live"
        session = client.beta.sessions.create(
            agent={"type": "agent", "id": agents["ai"]["id"], "version": agents["ai"]["version"]},
            environment_id=agents["environment"],
            budget={"type": "limit", "max_list_cost": {"amount": str(round(settings.ai_budget_usd * 100)), "currency": "USD"}},
            title=f"labrador AI team {run.at:%Y-%m-%d %H:%M} UTC, {scope}",
            metadata={"run": str(run_id), "scope": scope, "reader": "ai"},
        )
        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE ai_session SET session_id = %s WHERE id = %s", (session.id, session_row))
        logger.info("Run %s, AI team: session %s", run_id, session.id)
        status, note = Driver(client, run, session.id, clock).go(message)
        usage = client.beta.sessions.retrieve(session_id=session.id).usage
        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE ai_session SET tokens = %s, list_cost = %s, active_seconds = %s WHERE id = %s",
                         (json.dumps({"session": day._usage(usage)}),
                          Decimal(usage.list_cost.amount) / 100 if usage.list_cost else None, usage.active_seconds,
                          session_row))
    finally:
        with psycopg.connect(dsn) as conn:
            if status != "finished":
                _remove(conn, run_id)
            conn.execute("UPDATE ai_session SET status = %s, note = %s, ended_at = %s WHERE run_id = %s AND status = 'running'",
                         (status, note, clock.now(), run_id))
        run.close()
    return status


def simulate(dsn: str, simulation_id: int, settings: Settings, client, agents: dict, clock=Clock()) -> bool:
    """The AI team's sessions on a simulation's finished days, in order, from the first without a finished one.
    It stops at a session that does not finish, and a later call goes on from there. Returns whether every
    finished day has its AI session."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        waiting = [r["id"] for r in conn.execute(
            "SELECT r.id FROM day_run r WHERE r.simulation_id = %s AND r.status = 'finished' AND NOT EXISTS"
            " (SELECT 1 FROM ai_session a WHERE a.run_id = r.id AND a.status = 'finished') ORDER BY r.at",
            (simulation_id,))]
    for run_id in waiting:
        status = run_ai(dsn, run_id, settings, client, agents, clock)
        logger.info("Simulation %s, run %s, AI team: %s", simulation_id, run_id, status)
        if status != "finished":
            return False
    return True


def due(dsn: str, now: datetime, settings: Settings) -> int | None:
    """The live run of today whose AI session the timer starts now: on, finished, and with no AI session that is
    going, finished or stopped at its budget. None when there is none."""
    if not settings.ai_run_on:
        return None
    hour = day.day_time(now.astimezone(timezone.utc).date(), settings)
    with psycopg.connect(dsn) as conn:
        found = conn.execute(
            "SELECT r.id FROM day_run r WHERE r.simulation_id IS NULL AND r.status = 'finished' AND r.at >= %s"
            " AND NOT EXISTS (SELECT 1 FROM ai_session a WHERE a.run_id = r.id"
            " AND a.status IN ('running', 'finished', 'stopped at budget')) ORDER BY r.at DESC LIMIT 1",
            (hour,)).fetchone()
    return found[0] if found else None


def alerts_sample(dsn: str) -> list[dict]:
    """Every AI team alert, for a person to judge in a private file: would the AI team want it? The person writes yes
    or no in useful."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT x.id, r.id AS run, r.simulation_id, r.at, x.what_it_is, x.what_to_do, x.confidence, x.alert_why"
            " FROM ai_reading x JOIN day_run r ON r.id = x.run_id WHERE x.alert ORDER BY r.at, x.id").fetchall()
    return [{"reading": r["id"], "run": r["run"], "scope": f"simulation {r['simulation_id']}" if r["simulation_id"] else "live",
             "at": f"{r['at']:%Y-%m-%d %H:%M}", "what_it_is": r["what_it_is"], "what_to_do": r["what_to_do"],
             "confidence": str(r["confidence"]), "why": r["alert_why"], "useful": ""} for r in rows]
