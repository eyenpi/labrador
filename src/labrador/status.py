"""The status command: the version that is running, the open problems, and a few counts."""

import psycopg
from psycopg.rows import dict_row


def _when(time) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC")


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def report(dsn: str, settings, commit: str) -> str:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.execute("SET TIME ZONE 'UTC'")
        problems = conn.execute(
            "SELECT p.*, c.connector AS channel_connector, c.address FROM problem p"
            " LEFT JOIN channel c ON c.id = p.channel_id WHERE p.cleared_at IS NULL ORDER BY p.since"
        ).fetchall()
        channels = conn.execute(
            "SELECT count(*) AS total,"
            " count(*) FILTER (WHERE is_on) AS is_on,"
            " count(*) FILTER (WHERE is_on AND last_polled_at IS NULL) AS never"
            " FROM (SELECT *, NOT paused AND connector = ANY(%s) AS is_on FROM channel) c",
            (settings.connectors_on,),
        ).fetchone()
        items = conn.execute("SELECT count(*) AS n FROM item").fetchone()["n"]
        last = conn.execute('SELECT max(started_at) AS at FROM "fetch"').fetchone()["at"]

    lines = [f"labrador {commit}", ""]
    if problems:
        lines.append(_count(len(problems), "open problem"))
        for p in problems:
            where = f"{p['channel_connector']} {p['address']}" if p["channel_id"] else f"connector {p['connector']}"
            lines += [
                "",
                f"  {where}",
                f"    {p['what']}",
                f"    since {_when(p['since'])}, {_count(p['times'], 'time')}",
                f"    Try: {p['try']}",
            ]
    else:
        lines.append("No open problems.")
    lines += [
        "",
        f"{_count(channels['total'], 'channel')}: {channels['is_on']} on, {channels['never']} never polled",
        _count(items, "item"),
        f"Last poll {_when(last)}" if last else "No poll yet",
    ]
    return "\n".join(lines)
