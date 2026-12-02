"""Status: the version that is running, a late run, the open problems, and a few counts.

The status command prints it as text and the status page shows the same list.
"""

from dataclasses import dataclass
from datetime import timedelta
from html import escape

import psycopg
from psycopg.rows import dict_row

from labrador import filter as labrador_filter
from labrador.questions import load
from labrador.problems import PLACES


@dataclass
class Status:
    # The line that says no run has finished in time, or None.
    late: str | None
    # The open problems, oldest first, each as its lines: where, what, since when and how often, what to try.
    problems: list[list[str]]
    # Channels, items, the last poll and the last run.
    counts: list[str]


# The filter's results, in the order the status counts them.
RESULTS = ["kept", "routine", "repeat", "not information"]


def _when(time) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC")


def plain(text: str) -> str:
    """Text from a source may hold control characters, which could drive a terminal. They become spaces."""
    return "".join(c if c.isprintable() else " " for c in text)


def numbered(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# Each open problem with its channel, as problem_lines reads it.
OPEN_PROBLEMS = (
    "SELECT p.*, c.connector AS channel_connector, c.address FROM problem p"
    " LEFT JOIN channel c ON c.id = p.channel_id WHERE p.cleared_at IS NULL"
)


def problem_lines(p: dict) -> list[str]:
    """A problem as a person reads it: where, what, since when and how often, what to try."""
    return [
        plain(
            f"{p['channel_connector']} {p['address']}" if p["channel_id"]
            else f"connector {p['connector']}" if p["connector"]
            else PLACES.get(p["kind"], p["kind"])
        ),
        plain(p["what"]),
        f"since {_when(p['since'])}, {numbered(p['times'], 'time')}",
        plain(f"Try: {p['try']}"),
    ]


def read(dsn: str, settings, now) -> Status:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.execute("SET TIME ZONE 'UTC'")
        last_run = conn.execute(
            "SELECT ended_at, started_by FROM run WHERE ended_at IS NOT NULL ORDER BY ended_at DESC LIMIT 1"
        ).fetchone()
        # Only a run the timer started shows that the timer works. A run a person starts must not hide a stopped timer.
        by_timer = conn.execute(
            "SELECT max(ended_at) AS at FROM run WHERE started_by = 'timer'"
        ).fetchone()["at"]
        problems = conn.execute(OPEN_PROBLEMS + " ORDER BY p.since").fetchall()
        channels = conn.execute(
            "SELECT count(*) AS total,"
            " count(*) FILTER (WHERE is_on) AS is_on,"
            " count(*) FILTER (WHERE is_on AND last_polled_at IS NULL) AS never"
            " FROM (SELECT *, NOT paused AND connector = ANY(%s) AS is_on FROM channel) c",
            (settings.connectors_on,),
        ).fetchone()
        items = conn.execute("SELECT count(*) AS n FROM item").fetchone()["n"]
        # A poll for a case is a reading by hand, and says nothing about the regular polls.
        last_poll = conn.execute('SELECT max(started_at) AS at FROM "fetch" WHERE case_from IS NULL').fetchone()["at"]
        # The filter's last run that wrote results: each result, counted by the connector that found the item.
        filtered = conn.execute(
            f"SELECT r.run_at, {labrador_filter.connector_of('r.item_id')} AS connector, r.result, count(*) AS n"
            " FROM filter_result r WHERE r.run_at = (SELECT max(run_at) FROM filter_result)"
            " GROUP BY 1, 2, 3"
        ).fetchall()
        backlog = len(labrador_filter.waiting(conn, settings, load())) if settings.filter_on else 0
        # Step 3's day: the last run started, live or simulated.
        day_run = conn.execute(
            "SELECT id, at, simulation_id, status, list_cost, note FROM day_run ORDER BY started_at DESC, id DESC LIMIT 1"
        ).fetchone()

    # No run started by the timer has finished for the late-run limit.
    late = None
    if by_timer is None:
        late = "LATE: no run started by the timer has finished yet."
    elif now - by_timer > timedelta(hours=settings.late_run_hours):
        late = (
            f"LATE: no run started by the timer has finished since {_when(by_timer)}."
            f" A run is late after {settings.late_run_hours:g} hours."
        )
    counts = [
        f"{numbered(channels['total'], 'channel')}: {channels['is_on']} on, {channels['never']} never polled",
        numbered(items, "item"),
        f"Last poll {_when(last_poll)}" if last_poll else "No poll yet",
    ]
    if last_run:
        by = "the timer" if last_run["started_by"] == "timer" else "a person"
        counts.append(f"Last run finished {_when(last_run['ended_at'])}, started by {by}")
    if day_run:
        scope = f"simulation {day_run['simulation_id']}" if day_run["simulation_id"] else "live"
        cost = f", ${day_run['list_cost']:.2f}" if day_run["list_cost"] is not None else ""
        note = f" {plain(day_run['note'])}" if day_run["note"] else ""
        counts.append(f"The day's last run: run {day_run['id']}, {scope}, T {_when(day_run['at'])},"
                      f" {day_run['status']}{cost}.{note}")
    else:
        counts.append("The day's run has not run yet.")
    if backlog:
        counts.append(f"{numbered(backlog, 'item')} wait{'s' if backlog == 1 else ''} for the filter")
    if filtered:
        by_connector = {}
        for row in sorted(filtered, key=lambda r: (r["connector"] or "~", RESULTS.index(r["result"]))):
            by_connector.setdefault(row["connector"] or "no channel", []).append(f"{row['n']} {row['result']}")
        counts.append(
            f"Filter's last run, {_when(filtered[0]['run_at'])}: "
            + "; ".join(f"{connector} {', '.join(each)}" for connector, each in by_connector.items())
        )
    return Status(
        late=late,
        problems=[problem_lines(p) for p in problems],
        counts=counts,
    )


def report(dsn: str, settings, commit: str, now) -> str:
    """The status as text. A late run stands first, then the open problems."""
    status = read(dsn, settings, now)
    lines = [f"labrador {commit}", ""]
    if status.late:
        lines += [status.late, ""]
    if status.problems:
        lines.append(numbered(len(status.problems), "open problem"))
        for where, *rest in status.problems:
            lines += ["", f"  {where}", *(f"    {line}" for line in rest)]
    else:
        lines.append("No open problems.")
    return "\n".join([*lines, "", *status.counts])


STYLE = "body{font:16px/1.5 system-ui,sans-serif;max-width:50em;margin:2em auto;padding:0 1em}.red{color:#b00020}"


def page(dsn: str, settings, commit: str, now) -> str:
    """The status as a page. What is wrong is in red, at the top.

    Every piece of text is escaped: an error may hold words that came from a source.
    """
    status = read(dsn, settings, now)
    parts = [
        "<!doctype html>",
        f'<html lang="en"><head><meta charset="utf-8"><title>labrador status</title><style>{STYLE}</style></head><body>',
        f"<h1>labrador {escape(commit)}</h1>",
        '<p><a href="/">The front page</a> · <a href="/day">The days of step 3</a> · <a href="/cases">The cases</a></p>',
    ]
    if status.late:
        parts.append(f'<section class="red">{escape(status.late)}</section>')
    if status.problems:
        parts.append(f'<section class="red"><h2>{numbered(len(status.problems), "open problem")}</h2>')
        for where, *rest in status.problems:
            parts.append(f"<article><h3>{escape(where)}</h3>" + "".join(f"<p>{escape(line)}</p>" for line in rest) + "</article>")
        parts.append("</section>")
    else:
        parts.append("<p>No open problems.</p>")
    parts.append("<ul>" + "".join(f"<li>{escape(line)}</li>" for line in status.counts) + "</ul>")
    return "\n".join([*parts, "</body></html>"])
