"""What a run of step 3 sees: the database as of its time T, in its scope.

The views of a run are a schema of their own, made when the run starts and dropped when it ends. They
hold T and the scope as written values. The agent's SQL runs on a connection of its own, as the role
labrador_agent, which can read those views and nothing else. The role logs in only while a run is
going, with a password made for that run. A role switched to inside a connection of the program's
would not hold: SQL can call set_config('role', ...) and switch back.
"""

import json
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from labrador.core.keys import forms, item_key
from labrador.fetch.cases import TIMED, dated, given_by

ROLE = "labrador_agent"
PREFIX = "run_"


def write_item_times(conn, zones) -> int:
    """Write each item's time, and whether it is a date with no time, in place of what item_time held. Returns how
    many have one.

    A case gives the time of an event that fetch could not date. The agent sees the time and not the case.
    """
    named = {}
    for event in conn.execute(
        "SELECT public_at, date_only, time_from, address FROM case_event WHERE address IS NOT NULL ORDER BY public_at"
    ).fetchall():
        given = given_by(event)
        if given:
            for key in forms(item_key(event["address"])):
                named.setdefault(key, given)
    times = []
    for item in conn.execute(TIMED).fetchall():
        timed = dated(item, named.get(item["key"]), tuple(zones))
        if timed:
            times.append((item["id"], *timed))
    with conn.transaction():
        conn.execute("DELETE FROM item_time")
        with conn.cursor().copy("COPY item_time (item_id, at, from_what, date_only) FROM STDIN") as copy:
            for row in times:
                copy.write_row(row)
    return len(times)


def day_start(conn, at: datetime, simulation_id: int | None) -> datetime:
    """Where the day's items start: the time of the scope's run before this one. A live run counts only a
    finished one. With none, a day before T."""
    if simulation_id is not None:
        found = conn.execute("SELECT max(at) AS at FROM day_run WHERE simulation_id = %s AND at < %s",
                             (simulation_id, at)).fetchone()["at"]
    else:
        found = conn.execute("SELECT max(at) AS at FROM day_run WHERE simulation_id IS NULL AND at < %s"
                             " AND status = 'finished'", (at,)).fetchone()["at"]
    return found or at - timedelta(days=1)


# Which items are the day's. A simulated day takes what was published since the day before, as if it had been seen
# then. A live run takes what was first seen since, except what a channel's first poll found: that is old news we
# only just read. Nor what a channel shows only now but was published long before: it is not news either. An item
# dated with no time counts by when the regular poll first saw it, if that was at most late_date_days after its date: a
# page can carry the day it was written and go up days later.
NEW_IN_A_SIMULATION = "v.time > {since}"
NEW_LIVE = ("i.first_seen_at > {since} AND (v.time > {fresh} OR t.date_only AND i.first_seen_at - v.time <= {late})"
            " AND EXISTS (SELECT 1 FROM public.sighting s"
            " WHERE s.item_id = i.id AND s.seen_at = i.first_seen_at AND NOT s.first_poll)")

# The views, by name. {t} is the run's time, {scope} its simulation or NULL for live, {seen} the rule for an item
# the run can see, {schema} the run's own views, and {new} the rule for an item of the day, from {since}.
VIEWS = {
    "item": """
        SELECT i.id, i.address, i.title, i.text, coalesce(t.at, i.first_seen_at) AS time, length(i.text) AS chars,
               c.connector, coalesce(o.name, p.name) AS owner
        FROM public.item i
        LEFT JOIN public.item_time t ON t.item_id = i.id
        LEFT JOIN LATERAL (SELECT s.channel_id FROM public.sighting s WHERE s.item_id = i.id
                           ORDER BY s.seen_at, s.channel_id LIMIT 1) first ON true
        LEFT JOIN public.channel c ON c.id = first.channel_id
        LEFT JOIN public.org o ON o.id = c.org_id
        LEFT JOIN public.person p ON p.id = c.person_id
        WHERE {seen}""",
    # The words of each item, for full-text search with @@.
    "item_words": """
        SELECT i.id, to_tsvector('english', coalesce(i.title, '') || ' ' || coalesce(i.text, '')) AS words
        FROM public.item i LEFT JOIN public.item_time t ON t.item_id = i.id
        WHERE {seen}""",
    "sighting": """
        SELECT s.item_id, s.channel_id, s.first_poll FROM public.sighting s
        JOIN public.item i ON i.id = s.item_id LEFT JOIN public.item_time t ON t.item_id = i.id
        WHERE {seen}""",
    "channel": "SELECT id, connector, address, via, org_id, person_id, paused FROM public.channel",
    "org": "SELECT id, name, kind FROM public.org",
    "person": "SELECT id, name FROM public.person",
    # The register as it stood at T: a tie learnt after T is not there, and an end learnt after T is not either.
    "affiliation": """
        SELECT person_id, org_id, from_date,
               CASE WHEN ended_public_at IS NULL OR ended_public_at <= {t} THEN until_date END AS until_date
        FROM public.affiliation WHERE public_at IS NULL OR public_at <= {t}""",
    # The newest result of the filter for each item. A result is the item's, decided once, so a
    # simulated day sees it whatever day it was decided.
    "filter_result": """
        SELECT DISTINCT ON (f.item_id) f.item_id, f.result, f.reason, f.total
        FROM public.filter_result f JOIN public.item i ON i.id = f.item_id
        LEFT JOIN public.item_time t ON t.item_id = i.id
        WHERE {seen}
        ORDER BY f.item_id, f.decided_at DESC, f.id DESC""",
    # The day's items, each with the filter's result as a hint. Every agent reads them here, so all go by one rule.
    "day_item": """
        SELECT v.id, v.time, v.owner, v.connector, v.title, f.result AS filter, f.reason AS filter_reason
        FROM {schema}.item v JOIN public.item i ON i.id = v.id
        LEFT JOIN public.item_time t ON t.item_id = v.id
        LEFT JOIN {schema}.filter_result f ON f.item_id = v.id
        WHERE {new}""",
    "holding": """
        SELECT id, fund, document, kind, data_as_of, public_at, rank, name, isin, ticker, exchange, security_type,
               weight_pct, address
        FROM public.holding WHERE public_at <= {t}""",
    "source": "SELECT id, kind, address, title, text, public_at, record FROM public.source WHERE public_at <= {t}",
    "thread": """
        SELECT th.id, st.title, st.summary, st.state, st.final_line, st.merged_into, th.split_from,
               opened.at AS opened_at,
               (SELECT max(r.at) FROM public.thread_item ti JOIN public.day_run r ON r.id = ti.added_by
                WHERE ti.thread_id = th.id AND r.at <= {t}) AS last_news
        FROM public.thread th
        JOIN public.day_run opened ON opened.id = th.opened_by
        JOIN LATERAL (SELECT s.* FROM public.thread_state s JOIN public.day_run r ON r.id = s.run_id
                      WHERE s.thread_id = th.id AND r.at <= {t} ORDER BY s.id DESC LIMIT 1) st ON true
        WHERE th.simulation_id IS NOT DISTINCT FROM {scope} AND opened.at <= {t} AND th.reader = {reader}""",
    "thread_item": """
        SELECT ti.thread_id, ti.item_id, added.at AS added_at, ti.why
        FROM public.thread_item ti
        JOIN public.thread th ON th.id = ti.thread_id
        JOIN public.day_run added ON added.id = ti.added_by
        LEFT JOIN public.day_run removed ON removed.id = ti.removed_by
        WHERE th.simulation_id IS NOT DISTINCT FROM {scope} AND added.at <= {t} AND th.reader = {reader}
          AND (removed.id IS NULL OR removed.at > {t})""",
    "reading": """
        SELECT rd.id, rd.thread_id, r.at AS written_at, rd.agent, rd.what_changed, rd.shown_by, rd.chain_link,
               rd.companies, rd.claims, rd.objection, rd.confidence, rd.not_known, rd.alert, rd.alert_why
        FROM public.reading rd
        JOIN public.thread th ON th.id = rd.thread_id
        JOIN public.day_run r ON r.id = rd.run_id
        WHERE th.simulation_id IS NOT DISTINCT FROM {scope} AND r.at <= {t} AND rd.run_id IS DISTINCT FROM {hidden}""",
}

# The AI team's run sees its own threads as thread and thread_item, its own readings, and the investment team's
# threads and readings under other names, which it reads and can't change.
AI_VIEWS = {
    "ai_reading": """
        SELECT rd.id, rd.thread_id, r.at AS written_at, rd.agent, rd.kind, rd.what_it_is, rd.made_by, rd.what_changed,
               rd.shown_by, rd.evidence, rd.platform_part, rd.for_platform, rd.what_to_do, rd.first_step, rd.claims,
               rd.objection, rd.confidence, rd.alert, rd.alert_why
        FROM public.ai_reading rd
        JOIN public.thread th ON th.id = rd.thread_id
        JOIN public.day_run r ON r.id = rd.run_id
        WHERE th.simulation_id IS NOT DISTINCT FROM {scope} AND r.at <= {t}""",
    "team_thread": VIEWS["thread"].replace("{reader}", "'investment'"),
    "team_thread_item": VIEWS["thread_item"].replace("{reader}", "'investment'"),
    "team_reading": VIEWS["reading"],
}


# The register agent's run sees the items and the register, and the changes proposed in its scope up to T, each as
# it stood at T: a change decided after T was still waiting then. It keeps no threads and reads no holdings.
REGISTER_VIEWS = {
    "register_change": """
        SELECT rc.id, r.at AS proposed_at, rc.kind, rc.person, rc.org, rc.org_kind, rc.left_org, rc.joined_org,
               rc.on_date, rc.connector, rc.address, rc.via, rc.why, rc.claims,
               CASE WHEN rc.decided_at <= {t} THEN rc.status ELSE 'proposed' END AS status
        FROM public.register_change rc JOIN public.day_run r ON r.id = rc.run_id
        WHERE r.simulation_id IS NOT DISTINCT FROM {scope} AND r.at <= {t}""",
}
NOT_FOR_THE_REGISTER = ("thread", "thread_item", "reading", "holding", "source")


def _views_of(reader: str) -> dict:
    if reader == "investment":
        return VIEWS
    if reader == "register":
        return {name: body for name, body in VIEWS.items() if name not in NOT_FOR_THE_REGISTER} | REGISTER_VIEWS
    return {name: body for name, body in (VIEWS | AI_VIEWS).items() if name != "reading"}


def schema_of(run_id: int) -> str:
    return f"{PREFIX}{run_id}"


def drop_all(conn) -> None:
    """Drop every run's views. Called under the lock of the day's runs, when no run is going."""
    for row in conn.execute(r"SELECT nspname FROM pg_namespace WHERE nspname LIKE 'run\_%'").fetchall():
        conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(row["nspname"])))
    conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(sql.Identifier(ROLE)))


def open_views(dsn: str, run_id: int, at: datetime, simulation_id: int | None, hide_readings_of: int | None = None,
               reader: str = "investment", *, fresh_days: float, late_date_days: float) -> str:
    """Make the run's views and let the agent's role log in. Returns the address the agent's SQL connects to.

    A thread read again as a past run had it hides the readings that run wrote, as they were not there yet. The
    reader is whose run it is: the investment team's, the AI team's, or the register agent's. A live day's item was
    published at most fresh_days before T, or dated with no time and first seen at most late_date_days after its date."""
    schema = schema_of(run_id)
    seen = "t.at <= {t}" if simulation_id is not None else "i.first_seen_at <= {t}"
    new = NEW_IN_A_SIMULATION if simulation_id is not None else NEW_LIVE
    values = {"t": sql.Literal(at), "scope": sql.Literal(simulation_id), "hidden": sql.Literal(hide_readings_of),
              "reader": sql.Literal(reader), "schema": sql.Identifier(schema),
              "fresh": sql.Literal(at - timedelta(days=fresh_days)), "late": sql.Literal(timedelta(days=late_date_days))}
    views = _views_of(reader)
    password = secrets.token_urlsafe(32)
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        drop_all(conn)
        values["since"] = sql.Literal(day_start(conn, at, simulation_id))
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        for name, body in views.items():
            query = sql.SQL(body.replace("{seen}", seen).replace("{new}", new)).format(**values)
            conn.execute(sql.SQL("CREATE VIEW {}.{} AS ").format(sql.Identifier(schema), sql.Identifier(name)) + query)
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(ROLE)))
        conn.execute(
            sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(ROLE))
        )
        conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(password)))
    return make_conninfo(dsn, user=ROLE, password=password)


def close_views(dsn: str) -> None:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        drop_all(conn)


def _value(value, longest: int):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, str) and len(value) > longest:
        return value[:longest] + "…"
    return value


def query(agent_dsn: str, run_id: int, text: str, settings) -> tuple[str, bool]:
    """Run the agent's SQL as one SELECT in a read-only transaction. Returns the answer and whether it is an error."""
    try:
        with psycopg.connect(agent_dsn, connect_timeout=max(1, round(settings.query_seconds))) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute(sql.SQL("SET LOCAL search_path = {}, public").format(sql.Identifier(schema_of(run_id))))
            conn.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(
                sql.Literal(max(1, round(settings.query_seconds * 1000)))))
            # A cursor on the server takes only a query, and only one: DECLARE refuses anything else.
            with conn.cursor(name="agent") as cursor:
                cursor.execute(text)
                got = cursor.fetchmany(settings.query_rows + 1)
                columns = [column.name for column in cursor.description]
            conn.rollback()
    except psycopg.errors.QueryCanceled:
        return f"The query took longer than {settings.query_seconds:g} seconds and was stopped.", True
    except psycopg.Error as error:
        said = error.diag.message_primary or str(error)
        return f"The query was refused: {said}", True
    answer = {
        "columns": columns,
        "rows": [[_value(v, settings.query_value_chars) for v in row] for row in got[: settings.query_rows]],
    }
    if len(got) > settings.query_rows:
        answer["cut"] = f"{settings.query_rows} rows of more. Narrow the query, or count."
    return json.dumps(answer, ensure_ascii=False), False
