"""What check dev and check prod look at. It reads the environment and changes nothing."""

from datetime import timedelta

import psycopg
from psycopg.rows import dict_row

from labrador.insights import day
from labrador.filter import run as filter_run
from labrador.filter.questions import load


def wrong(dsn, settings, *, running: str, expected: str, now) -> list[str]:
    """Everything that is wrong, one line each. An empty list means the check passes."""
    reasons = []
    if running != expected:
        reasons.append(f"The program runs {running}, and the commit that was pushed or shipped is {expected}.")
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.execute("SET TIME ZONE 'UTC'")
        # Only a run of the commit that was pushed or shipped shows that this commit runs.
        last = conn.execute(
            "SELECT max(ended_at) AS at FROM run WHERE started_by = 'timer' AND commit = %s", (expected,)
        ).fetchone()["at"]
        if last is None:
            reasons.append(f"No run started by the timer has finished on {expected} yet.")
        elif now - last > timedelta(hours=settings.late_run_hours):
            reasons.append(
                f"The last run started by the timer finished at {last:%Y-%m-%d %H:%M UTC},"
                f" which is more than {settings.late_run_hours:g} hours ago."
            )
        # Items that wait for the filter are wrong only when Jev has answered none of them lately.
        # A backlog that shrinks, as after a change to the questions, is shown on the status page.
        limit = now - timedelta(hours=settings.late_run_hours)
        last_answer = filter_run.last_answer(conn)
        recent = last_answer is not None and last_answer >= limit
        unfiltered = filter_run.waiting(conn, settings, load(), seen_before=limit) if settings.filter_on and not recent else []
        # When a run gathers only what the cases need, a channel that no case reads only waits.
        never = conn.execute(
            "SELECT connector, address FROM channel"
            " WHERE NOT paused AND connector = ANY(%s) AND last_polled_at IS NULL ORDER BY id",
            (settings.connectors_on,),
        ).fetchall() if settings.run_polls == "regular" else []
    brief = day.late(dsn, now, settings)
    if brief:
        reasons.append(brief)
    if unfiltered:
        since = f"since {last_answer:%Y-%m-%d %H:%M UTC}" if last_answer else "yet"
        reasons.append(
            f"{len(unfiltered)} item{'s' if len(unfiltered) > 1 else ''} seen before {limit:%Y-%m-%d %H:%M UTC}"
            f" wait{'' if len(unfiltered) > 1 else 's'} for the filter, and Jev has answered no item {since}."
        )
    if never:
        names = ", ".join(f"{c['connector']} {c['address']}" for c in never)
        reasons.append(
            f"{len(never)} channel{'s' if len(never) > 1 else ''} that {'are' if len(never) > 1 else 'is'} on"
            f" {'have' if len(never) > 1 else 'has'} never been polled: {names}"
        )
    return reasons
