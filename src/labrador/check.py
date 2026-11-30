"""What check dev and check prod look at. It reads the environment and changes nothing."""

from datetime import timedelta

import psycopg
from psycopg.rows import dict_row

from labrador import filter as labrador_filter
from labrador.questions import load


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
        # Every item has one result of the filter, but for those seen since the last run could take them.
        unfiltered = (
            labrador_filter.waiting(conn, settings, load(), seen_before=now - timedelta(hours=settings.late_run_hours))
            if settings.filter_on else []
        )
        never = conn.execute(
            "SELECT connector, address FROM channel"
            " WHERE NOT paused AND connector = ANY(%s) AND last_polled_at IS NULL ORDER BY id",
            (settings.connectors_on,),
        ).fetchall()
    if unfiltered:
        before = now - timedelta(hours=settings.late_run_hours)
        reasons.append(
            f"{len(unfiltered)} item{'s' if len(unfiltered) > 1 else ''} seen before {before:%Y-%m-%d %H:%M UTC}"
            f" {'have' if len(unfiltered) > 1 else 'has'} no result of the filter under the current versions."
        )
    if never:
        names = ", ".join(f"{c['connector']} {c['address']}" for c in never)
        reasons.append(
            f"{len(never)} channel{'s' if len(never) > 1 else ''} that {'are' if len(never) > 1 else 'is'} on"
            f" {'have' if len(never) > 1 else 'has'} never been polled: {names}"
        )
    return reasons
