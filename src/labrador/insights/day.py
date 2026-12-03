"""The daily run of step 3: one session of the lead agent, as of a time T, in a scope.

A live run's T is the time it starts. A simulated day's T is its date at the run's hour. Only one run
goes at a time, under a lock, so the agent's role never sees another run's views.
"""

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import anthropic
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from labrador.core import problems
from labrador.core.clock import Clock
from labrador.core.settings import Settings
from labrador.core.text import when
from labrador.insights import tools, views

LOCK = 3_060_611
# The ids ant apply gave the agents and the environment, committed with the code.
LOCK_FILE = Path(__file__).resolve().parents[3] / "claude-lock.json"
log = logging.getLogger(__name__)

# The settings that decide what a run does, kept with the run.
RUN_SETTINGS = (
    "day_run_hour", "day_budget_usd", "day_tool_calls", "query_rows", "query_seconds", "query_value_chars",
    "page_chars", "screen_items", "quote_refusals", "alert_probability", "sec_per_second", "sec_retry_seconds", "sec_hits",
    "find_passages", "find_chars", "day_zones",
)


def _since(conn, run) -> datetime:
    """Where the day's items start: the time of the scope's run before this one. A live run counts only a
    finished one. With none, a day before T."""
    if run.simulation_id is not None:
        found = conn.execute("SELECT max(at) AS at FROM day_run WHERE simulation_id = %s AND at < %s",
                             (run.simulation_id, run.at)).fetchone()["at"]
    else:
        found = conn.execute("SELECT max(at) AS at FROM day_run WHERE simulation_id IS NULL AND at < %s"
                             " AND status = 'finished'", (run.at,)).fetchone()["at"]
    return found or run.at - timedelta(days=1)


def day_items(conn, run) -> list[str]:
    """The day's items as a first message lists them, from the scope's run before to T, with the filter's result as
    a hint."""
    view = lambda name: sql.Identifier(views.schema_of(run.id), name)  # noqa: E731
    since = _since(conn, run)
    if run.simulation_id is not None:
        # A simulated day takes what was published since the day before, as if it had been seen then.
        new = sql.SQL("v.time > %(since)s")
    else:
        # A live run takes what was first seen since, except what a channel's first poll found: that is
        # old news we only just read. It can still be searched.
        # Nor what a channel shows only now but was published long before: it is not news either.
        new = sql.SQL("i.first_seen_at > %(since)s AND v.time > %(fresh)s AND EXISTS (SELECT 1 FROM sighting s"
                      " WHERE s.item_id = i.id AND s.seen_at = i.first_seen_at AND NOT s.first_poll)")
    items = conn.execute(sql.SQL(
        "SELECT v.id, v.time, v.owner, v.connector, coalesce(v.title, left(v.text, %(chars)s)) AS title, f.result,"
        " f.reason FROM {item} v"
        " JOIN item i ON i.id = v.id LEFT JOIN {filter} f ON f.item_id = v.id WHERE {new} ORDER BY v.time, v.id"
    ).format(item=view("item"), filter=view("filter_result"), new=new),
        {"since": since, "fresh": run.at - timedelta(days=run.settings.report_fresh_days),
         "chars": run.settings.first_message_title_chars * 2}).fetchall()
    lines = [f"The day's items, {len(items)}, from {when(since)} to T. The filter's result is a hint only:"]
    for i in items:
        hint = f"filter: {i['result']} ({i['reason']})" if i["result"] else "filter: none"
        title = " ".join((i["title"] or "(no title)").split())[: run.settings.first_message_title_chars]
        lines.append(f"[{i['id']}] {when(i['time'])} | {i['owner']}, {i['connector']} | {title} | {hint}")
    return lines


def could_not_before(conn, run, briefs: str) -> list[str]:
    """What the scope's run before this one said in its brief it could not do, so this run can take it up."""
    before = conn.execute(sql.SQL(
        "SELECT r.at, b.could_not FROM day_run r JOIN {} b ON b.run_id = r.id"
        " WHERE r.simulation_id IS NOT DISTINCT FROM %s AND r.at < %s ORDER BY r.at DESC LIMIT 1").format(
        sql.Identifier(briefs)), (run.simulation_id, run.at)).fetchone()
    if before and before["could_not"].strip() != "Nothing.":
        return ["", f"What the run of {when(before['at'])} could not do: {before['could_not']}"]
    return []


def first_message(run, briefs: str = "brief") -> str:
    """The first message of the session, written from the database as of the run's time. The briefs are the
    table whose run before says what it could not do: the AI team's session reads its own, ai_brief."""
    view = lambda name: sql.Identifier(views.schema_of(run.id), name)  # noqa: E731
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        items = day_items(conn, run)
        threads = conn.execute(sql.SQL(
            "SELECT t.id, t.title, t.summary, t.opened_at, t.last_news,"
            " (SELECT count(*) FROM {members} m WHERE m.thread_id = t.id) AS items"
            " FROM {thread} t WHERE t.state = 'open' AND t.last_news > %s ORDER BY t.last_news DESC NULLS LAST, t.id"
        ).format(members=view("thread_item"), thread=view("thread")),
            (run.at - timedelta(days=run.settings.thread_days),)).fetchall()
        before = could_not_before(conn, run, briefs)
        held = conn.execute(sql.SQL(
            "SELECT fund, document, data_as_of, public_at, name, ticker, exchange, weight_pct FROM {h}"
            " WHERE (fund, public_at) IN (SELECT fund, max(public_at) FROM {h} GROUP BY fund)"
            " ORDER BY fund, document, weight_pct DESC, name"
        ).format(h=view("holding"))).fetchall()
    lines = [f"The run's time T is {when(run.at)}. Every tool answers as of T.", "", *items]
    lines += ["", f"Open threads, {len(threads)}:"]
    for t in threads:
        last = f"{t['last_news']:%Y-%m-%d}" if t["last_news"] else "none"
        lines.append(f"[{t['id']}] {t['title']} | {t['summary']} | opened {t['opened_at']:%Y-%m-%d},"
                     f" last news {last}, {t['items']} item{'s' if t['items'] != 1 else ''}")
    lines += before
    lines += ["", "The holdings: each fund's positions in its newest document public by T."]
    documents: dict[tuple, list[str]] = {}
    for h in held:
        where = f"{h['ticker']}, {h['exchange']}" if h["ticker"] else "no ticker"
        documents.setdefault((h["fund"], h["document"], h["data_as_of"], h["public_at"]), []).append(
            f"{h['name']} ({where}) {h['weight_pct']:g}%")
    for (fund, document, as_of, public), positions in documents.items():
        lines.append(f"{fund}, {document} of {as_of}, public {public:%Y-%m-%d}: {'; '.join(positions)}")
    return "\n".join(lines)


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
    # The SEC's client of this run, made when a tool first needs it, and the way to Jev.
    sec: object = None
    jev_transport: object = None
    # False when a past run is asked a question: then a reading is checked and not stored.
    writes: bool = True

    def close(self) -> None:
        """Drop the run's views, stop the agent's role logging in, and let the next run start."""
        try:
            views.close_views(self.dsn)
        finally:
            self._lock.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def agents_now(client, lock_file: Path = LOCK_FILE) -> dict:
    """The agents a run uses now: the lead at the version its lock names, the analyst's version that lead's
    roster names, and the environment. The lock is committed with the code, so a changed prompt runs on dev
    when its lock is pushed, and on prod when it is shipped.

    A trial lock holds a second pair of agents and no environment: it runs in the main lock's."""
    lock = json.loads(lock_file.read_text())
    resources = lock["resources"]
    environment = resources.get("./environments/run.yaml") or json.loads(LOCK_FILE.read_text())["resources"][
        "./environments/run.yaml"]
    named = resources["./agents/lead.md"]
    lead = client.beta.agents.retrieve(agent_id=named["id"], version=int(named["version"]))
    analyst_id = resources["./agents/analyst.md"]["id"]
    roster = lead.multiagent.subagents.predefined_agents
    analyst = next(a for a in roster if getattr(a, "id", None) == analyst_id)
    return {"lead": {"id": lead.id, "version": lead.version}, "analyst": {"id": analyst.id, "version": analyst.version},
            "environment": environment["id"]}


def new_simulation(dsn: str, starts: date, ends: date, agents: dict, clock=Clock()) -> int:
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            "INSERT INTO simulation (starts_on, ends_on, agents, created_at) VALUES (%s, %s, %s, %s) RETURNING id",
            (starts, ends, json.dumps(agents), clock.now()),
        ).fetchone()[0]


def _lock(dsn: str) -> psycopg.Connection:
    """The lock that lets one run of the day, or one question to a past run, go at a time. It holds until the
    connection closes."""
    lock = psycopg.connect(dsn, autocommit=True)
    if not lock.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
        lock.close()
        raise Busy("Another run of the day is going.")
    return lock


def begin(dsn: str, at: datetime, simulation_id: int | None, settings: Settings, agents: dict, clock=Clock()) -> Run:
    """Record a run as going, write each item's time, and make the run's views."""
    lock = _lock(dsn)
    try:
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
            views.write_item_times(conn, settings.day_zones)
        agent_dsn = views.open_views(dsn, run_id, at, simulation_id)
    except BaseException:
        lock.close()
        raise
    return Run(run_id, at, simulation_id, settings, dsn, agents, agent_dsn, lock)


def reopen(dsn: str, run_id: int, settings: Settings, reader: str) -> Run:
    """A run of the day opened again for another reader: the lock, each item's time, and that reader's views, at
    the run's T and in its scope."""
    lock = _lock(dsn)
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            found = conn.execute("SELECT at, simulation_id, agents FROM day_run WHERE id = %s", (run_id,)).fetchone()
            if not found:
                raise ValueError(f"There is no run {run_id}.")
            views.write_item_times(conn, settings.day_zones)
        agent_dsn = views.open_views(dsn, run_id, found["at"], found["simulation_id"], reader=reader)
    except BaseException:
        lock.close()
        raise
    return Run(run_id, found["at"], found["simulation_id"], settings, dsn, found["agents"], agent_dsn, lock)


# What the program says to the lead, besides the first message.
REMINDER = "The run is not finished: write the day's report with write_brief, with what you have."
AT_CAP = ("This run has used its {cap} tool calls. Stop here: write the report now with write_brief, with what you"
          " have, and say in it what you could not do.")
# Errors of the connection to the session. The stream is opened again and the history read.
DROPS = (anthropic.APIConnectionError, anthropic.APITimeoutError, anthropic.InternalServerError)


class Driver:
    """Reads a session's events and answers each custom tool call once, until the session ends."""

    def __init__(self, client, run: Run, session_id: str, clock, probe: bool = False):
        self.client, self.run, self.session_id, self.clock = client, run, session_id, clock
        self.sessions = client.beta.sessions
        self.seen: set[str] = set()
        self.answered: set[str] = set()
        self.agents: dict[str, str] = {}
        self.calls = 0
        self.reminded = False
        # A probe is the analyst alone, reading a thread again: it records no call and ends with its turn.
        self.probe = probe
        self.kept: dict[str, tools.Answer] = {}
        self.readings: list[dict] = []

    def go(self, message: str) -> tuple[str, str | None]:
        """Send the first message and follow the session. Returns the run's status and a note."""
        drops, sent = 0, False
        while True:
            try:
                with self.sessions.events.stream(session_id=self.session_id) as stream:
                    if not sent:
                        self._say(message)
                        sent = True
                    else:
                        before = len(self.seen)
                        ended = self._catch_up()
                        # Drops that come apart, with news between them, are not a broken connection.
                        drops = 0 if len(self.seen) > before else drops
                        if ended:
                            outcome = self._ended(ended)
                            if outcome:
                                return outcome
                    for event in stream:
                        drops = 0
                        ended = self._handle(event)
                        if ended:
                            outcome = self._ended(ended)
                            if outcome:
                                return outcome
                return "unfinished", "The session's stream ended before the session did."
            except DROPS as error:
                waits = self.run.settings.retry_waits_seconds
                if drops >= len(waits):
                    return "unfinished", f"The stream dropped {drops + 1} times: {type(error).__name__}."
                log.info("The stream of %s dropped (%s). Opening it again.", self.session_id, type(error).__name__)
                self.clock.sleep(waits[drops])
                drops += 1

    def _say(self, text: str) -> None:
        self.sessions.events.send(
            session_id=self.session_id, events=[{"type": "user.message", "content": [{"type": "text", "text": text}]}])

    def _catch_up(self) -> str | None:
        """Read the session's history after a drop: answer what is waiting, and say whether it ended meanwhile."""
        last, answered_now = None, False
        for event in self.sessions.events.list(session_id=self.session_id):
            before = len(self.answered)
            ended = self._handle(event)
            answered_now = answered_now or len(self.answered) > before and event.type == "agent.custom_tool_use"
            if event.type in ("session.status_idle", "session.status_terminated"):
                last = ended
        return None if answered_now else last

    def _ended(self, why: str) -> tuple[str, str | None] | None:
        if why == "end_turn" and self.probe:
            return "finished", None
        if why == "end_turn":
            if self._brief_written():
                return "finished", None
            if not self.reminded:
                self.reminded = True
                self._say(REMINDER)
                return None
            return "unfinished", "The session ended without a brief."
        if why == "budget_reached":
            return "stopped at budget", None
        return "unfinished", f"The session stopped: {why}."

    def _brief_written(self) -> bool:
        with psycopg.connect(self.run.dsn) as conn:
            return conn.execute("SELECT 1 FROM brief WHERE run_id = %s", (self.run.id,)).fetchone() is not None

    def _handle(self, event) -> str | None:
        if event.id in self.seen:
            return None
        self.seen.add(event.id)
        if event.type == "session.thread_created":
            self.agents[event.session_thread_id] = event.agent_name
        elif event.type == "user.custom_tool_result":
            self.answered.add(event.custom_tool_use_id)
        elif event.type == "agent.custom_tool_use":
            if event.id not in self.answered:
                self._answer(event)
        elif event.type == "session.status_idle":
            if event.stop_reason.type != "requires_action":
                return event.stop_reason.type
        elif event.type == "session.status_terminated":
            return "terminated"
        elif event.type == "session.error":
            log.warning("The session reported an error: %s", event)
        return None

    def _agent(self, thread: str | None) -> str:
        if not thread:
            return "analyst" if self.probe else "lead"
        if thread not in self.agents:
            found = self.sessions.threads.retrieve(thread, session_id=self.session_id)
            self.agents[thread] = found.agent.name
        return self.agents[thread]

    def _answer(self, event) -> None:
        if self.probe:
            return self._probe_answer(event)
        agent = self._agent(event.session_thread_id)
        started = time.monotonic()
        with psycopg.connect(self.run.dsn, row_factory=dict_row) as conn:
            stored = conn.execute(
                "INSERT INTO agent_call (run_id, event_id, session_thread, agent, tool, input, called_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING RETURNING id",
                (self.run.id, event.id, event.session_thread_id, agent, event.name, json.dumps(event.input),
                 self.clock.now()),
            ).fetchone()
            if stored is None:
                # Answered before the stream dropped, and the answer did not arrive: send the same one again.
                kept = conn.execute(
                    "SELECT output, is_error FROM agent_call WHERE event_id = %s", (event.id,)).fetchone()
                found = tools.Answer(kept["output"], kept["is_error"]) if kept["output"] is not None else None
            else:
                found = None
        if found is None:
            self.calls += 1
            if self.calls > self.run.settings.day_tool_calls and event.name != "write_brief":
                found = tools.Answer(AT_CAP.format(cap=self.run.settings.day_tool_calls), True)
            else:
                try:
                    found = tools.answer(self.run, agent, event.name, event.input)
                except Exception as error:  # a fault of ours: the session must still get an answer
                    log.exception("The tool %s failed", event.name)
                    found = tools.Answer(f"The tool failed: {type(error).__name__}. Try again, or go on without it.", True)
            with psycopg.connect(self.run.dsn) as conn:
                conn.execute(
                    "UPDATE agent_call SET output = %s, is_error = %s, took_ms = %s, answered_at = %s WHERE event_id = %s",
                    (found.text, found.is_error, round((time.monotonic() - started) * 1000), self.clock.now(), event.id),
                )
        self._send(event, found)

    def _probe_answer(self, event) -> None:
        found = self.kept.get(event.id)
        if found is None:
            try:
                found = tools.answer(self.run, self._agent(event.session_thread_id), event.name, event.input)
            except Exception as error:  # a fault of ours: the session must still get an answer
                log.exception("The tool %s failed", event.name)
                found = tools.Answer(f"The tool failed: {type(error).__name__}. Try again, or go on without it.", True)
            self.kept[event.id] = found
            if event.name == "write_reading" and not found.is_error:
                self.readings.append(dict(event.input) | {"companies": json.loads(found.text)["companies"]})
        self._send(event, found)

    def _send(self, event, found: tools.Answer) -> None:
        self.sessions.events.send(session_id=self.session_id, events=[{
            "type": "user.custom_tool_result", "custom_tool_use_id": event.id,
            "content": [{"type": "text", "text": found.text}], "is_error": found.is_error,
        }])
        self.answered.add(event.id)


def _usage(usage) -> dict:
    """Tokens by kind, as one usage object of the session or of a thread reports them."""
    written = getattr(usage, "cache_creation", None)
    return {
        "input": usage.input_tokens or 0, "output": usage.output_tokens or 0,
        "cache_read": usage.cache_read_input_tokens or 0,
        "cache_write_5m": (getattr(written, "ephemeral_5m_input_tokens", None) or 0) if written else 0,
        "cache_write_1h": (getattr(written, "ephemeral_1h_input_tokens", None) or 0) if written else 0,
        "list_cost": str(Decimal(usage.list_cost.amount) / 100) if usage.list_cost else None,
    }


def _record_usage(client, run: Run, session_id: str) -> None:
    session = client.beta.sessions.retrieve(session_id=session_id)
    threads = []
    for thread in client.beta.sessions.threads.list(session_id=session_id):
        if thread.usage:
            model = getattr(getattr(thread.agent, "model", None), "id", None)
            threads.append({"thread": thread.id, "agent": getattr(thread.agent, "name", None), "model": model}
                           | _usage(thread.usage))
    usage = session.usage
    with psycopg.connect(run.dsn) as conn:
        conn.execute(
            "UPDATE day_run SET tokens = %s, list_cost = %s, active_seconds = %s WHERE id = %s",
            (json.dumps({"session": _usage(usage), "threads": threads}),
             Decimal(usage.list_cost.amount) / 100 if usage.list_cost else None, usage.active_seconds, run.id),
        )


def _end(run: Run, status: str, note: str | None, clock) -> None:
    with psycopg.connect(run.dsn) as conn:
        conn.execute("UPDATE day_run SET status = %s, note = %s, ended_at = %s WHERE id = %s",
                     (status, note, clock.now(), run.id))


def run_day(dsn: str, at: datetime, simulation_id: int | None, settings: Settings, client, agents: dict,
            clock=Clock()) -> int:
    """One run: its session at Anthropic, followed to the end, and recorded. Returns the run's number."""
    run = begin(dsn, at, simulation_id, settings, agents, clock)
    status, note = "unfinished", "The run stopped before its session ended."
    try:
        message = first_message(run)
        scope = f"simulation {simulation_id}" if simulation_id is not None else "live"
        session = client.beta.sessions.create(
            agent={"type": "agent", "id": agents["lead"]["id"], "version": agents["lead"]["version"]},
            environment_id=agents["environment"],
            budget={"type": "limit", "max_list_cost": {"amount": str(round(settings.day_budget_usd * 100)), "currency": "USD"}},
            title=f"labrador {at:%Y-%m-%d %H:%M} UTC, {scope}",
            metadata={"run": str(run.id), "scope": scope},
        )
        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE day_run SET session_id = %s WHERE id = %s", (session.id, run.id))
        log.info("Run %s: session %s", run.id, session.id)
        status, note = Driver(client, run, session.id, clock).go(message)
        _record_usage(client, run, session.id)
    finally:
        _end(run, status, note, clock)
        run.close()
    return run.id


def day_time(on: date, settings: Settings) -> datetime:
    """A simulated day's T: its date at the run's hour, in UTC."""
    return datetime(on.year, on.month, on.day, settings.day_run_hour, tzinfo=timezone.utc)


def simulate(dsn: str, starts: date, ends: date, settings: Settings, client, agents: dict, clock=Clock()) -> int:
    """Make a simulation of a past period and run its days. Returns the simulation's number."""
    # Refused before the simulation is made while another run is going, so a refusal leaves no empty one.
    _lock(dsn).close()
    scope = new_simulation(dsn, starts, ends, agents, clock)
    log.info("Simulation %s, %s to %s", scope, starts, ends)
    resume(dsn, scope, settings, client, clock)
    return scope


def resume(dsn: str, simulation_id: int, settings: Settings, client, clock=Clock()) -> bool:
    """Run a simulation's days in order from the first one not finished. A day that fails is removed with
    what it wrote, and the simulation stops there. Returns whether every day is finished."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        found = conn.execute("SELECT starts_on, ends_on, agents FROM simulation WHERE id = %s", (simulation_id,)).fetchone()
        if found is None:
            raise ValueError(f"There is no simulation {simulation_id}.")
        done = {r["at"] for r in conn.execute(
            "SELECT at FROM day_run WHERE simulation_id = %s AND status = 'finished'", (simulation_id,))}
    on = found["starts_on"]
    while on <= found["ends_on"]:
        at = day_time(on, settings)
        if at not in done:
            run_id = run_day(dsn, at, simulation_id, settings, client, found["agents"], clock)
            with psycopg.connect(dsn, row_factory=dict_row) as conn:
                run = conn.execute("SELECT status, note, session_id, list_cost FROM day_run WHERE id = %s", (run_id,)).fetchone()
                log.info("Simulation %s, %s: %s, session %s, $%s", simulation_id, on, run["status"],
                            run["session_id"], run["list_cost"])
                if run["status"] != "finished":
                    set_aside(conn, run_id, clock.now())
                    log.warning("The day %s was removed with what it wrote (%s). Go on with simulate --resume %s.",
                                   on, run["note"] or run["status"], simulation_id)
                    return False
        on += timedelta(days=1)
    return True


def set_aside(conn, run_id: int, now: datetime) -> None:
    """Remove a simulated day that did not finish, with what it wrote, and keep its session and cost."""
    conn.execute(
        "INSERT INTO removed_run (id, at, simulation_id, session_id, agents, started_at, ended_at, status,"
        " note, tokens, list_cost, active_seconds, removed_at)"
        " SELECT id, at, simulation_id, session_id, agents, started_at, ended_at, status, note, tokens,"
        " list_cost, active_seconds, %s FROM day_run WHERE id = %s", (now, run_id))
    conn.execute("DELETE FROM day_run WHERE id = %s", (run_id,))


def due(dsn: str, now: datetime, settings: Settings) -> bool:
    """Whether the timer starts the day's live run now: it is on, the run's hour has come, and no live run
    has finished since. A run that did not finish leaves it due, so the next hour runs it again."""
    if not settings.day_run_on:
        return False
    hour = day_time(now.astimezone(timezone.utc).date(), settings)
    if now < hour:
        return False
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            # A run stopped at its budget is not run again: each try would spend the budget again.
            "SELECT 1 FROM day_run WHERE simulation_id IS NULL AND status IN ('finished', 'stopped at budget')"
            " AND at >= %s", (hour,),
        ).fetchone() is None


# The tools a question to a past run refuses: all they do is write.
ONLY_WRITE = ("thread", "write_brief")


def ask(dsn: str, run_id: int, tool: str, given: dict, settings: Settings) -> tools.Answer:
    """One tool call answered as a past run would have answered it, at its T and in its scope.

    A reading is checked and not stored. read_filing stores the filing it reads, as in a run."""
    if tool in ONLY_WRITE:
        return tools.Answer(f"A past run writes nothing, and {tool} only writes.", True)
    lock = _lock(dsn)
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            found = conn.execute("SELECT at, simulation_id, agents FROM day_run WHERE id = %s", (run_id,)).fetchone()
            if not found:
                raise ValueError(f"There is no run {run_id}.")
            views.write_item_times(conn, settings.day_zones)
        agent_dsn = views.open_views(dsn, run_id, found["at"], found["simulation_id"])
    except BaseException:
        lock.close()
        raise
    with Run(run_id, found["at"], found["simulation_id"], settings, dsn, found["agents"], agent_dsn, lock,
             writes=False) as run:
        return tools.answer(run, "lead", tool, given)


# What a reread asks when it is given no question: what the lead asks of a thread that matters.
QUESTION = "What does this thread's news mean for listed companies, and for the fund's holdings among them?"


def reread(dsn: str, run_id: int, thread_id: int, settings: Settings, client, agents: dict, question: str = QUESTION,
           clock=Clock()) -> dict:
    """The analyst reads a thread again as a past run would have had it read: at the run's T, in its scope, with the
    thread's items at the end of that run and without the reading that run wrote. Nothing is stored. Two versions of
    the prompts are compared this way on the same inputs.

    Returns the session's status and cost, and each reading the analyst wrote that passed its checks."""
    lock = _lock(dsn)
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            found = conn.execute("SELECT at, simulation_id FROM day_run WHERE id = %s", (run_id,)).fetchone()
            if not found:
                raise ValueError(f"There is no run {run_id}.")
            views.write_item_times(conn, settings.day_zones)
        agent_dsn = views.open_views(dsn, run_id, found["at"], found["simulation_id"], hide_readings_of=run_id)
    except BaseException:
        lock.close()
        raise
    with Run(run_id, found["at"], found["simulation_id"], settings, dsn, agents, agent_dsn, lock, writes=False) as run:
        view = lambda name: sql.Identifier(views.schema_of(run_id), name)  # noqa: E731
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            thread = conn.execute(sql.SQL("SELECT title FROM {} WHERE id = %s").format(view("thread")), (thread_id,)).fetchone()
            members = [r["item_id"] for r in conn.execute(sql.SQL(
                "SELECT item_id FROM {} WHERE thread_id = %s ORDER BY added_at, item_id").format(view("thread_item")), (thread_id,))]
        if thread is None:
            raise ValueError(f"Thread {thread_id} is not one run {run_id} could see.")
        session = client.beta.sessions.create(
            agent={"type": "agent", "id": agents["analyst"]["id"], "version": agents["analyst"]["version"]},
            environment_id=agents["environment"],
            budget={"type": "limit", "max_list_cost": {"amount": str(round(settings.reread_budget_usd * 100)), "currency": "USD"}},
            title=f"labrador reread of thread {thread_id} as run {run_id}",
            metadata={"reread_of_run": str(run_id), "thread": str(thread_id)},
        )
        log.info("Reread of thread %s as run %s: session %s", thread_id, run_id, session.id)
        driver = Driver(client, run, session.id, clock, probe=True)
        status, note = driver.go(f"The run's time T is {when(run.at)}. Thread {thread_id}, \"{thread['title']}\". Its items: "
                                 f"{', '.join(str(m) for m in members)}. The question: {question}")
        usage = client.beta.sessions.retrieve(session_id=session.id).usage
    cost = float(Decimal(usage.list_cost.amount) / 100) if usage.list_cost else None
    return {"session": session.id, "status": status, "note": note, "cost": cost, "readings": driver.readings}


def late(dsn: str, now: datetime, settings: Settings) -> str | None:
    """The line that says the day's brief is late, or None. It is late from brief_late_hours after the run's
    hour until a live run since that hour has written one."""
    if not settings.day_run_on:
        return None
    hour = day_time(now.astimezone(timezone.utc).date(), settings)
    by = hour + timedelta(hours=settings.brief_late_hours)
    if now < by:
        return None
    with psycopg.connect(dsn) as conn:
        written = conn.execute(
            "SELECT 1 FROM brief b JOIN day_run r ON r.id = b.run_id WHERE r.simulation_id IS NULL AND r.at >= %s",
            (hour,),
        ).fetchone()
    return None if written else f"The day's run of {hour:%Y-%m-%d} has written no brief by {by:%H:%M} UTC."


def brief_problem(dsn: str, now: datetime, settings: Settings) -> None:
    """Open the problem of a late brief, or close it once the brief is there. The timer does this each hour."""
    line = late(dsn, now, settings)
    with psycopg.connect(dsn) as conn:
        if line:
            since = day_time(now.astimezone(timezone.utc).date(), settings) + timedelta(hours=settings.brief_late_hours)
            problems.opened(conn, problems.DAY_BRIEF_LATE, what=line, since=since, to_try=(
                "Read the day's last run with labrador status: its note says why it did not finish. The timer runs"
                " it again each hour until it does."))
        else:
            problems.cleared(conn, problems.DAY_BRIEF_LATE, now)
