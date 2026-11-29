"""Problems: one thing that needs a person. One is open at a time for a channel or a connector."""

CHANNEL_FAILING = "channel_failing"
KEY_REFUSED = "key_refused"
# X has spent its cap for the day, or its budget for first polls.
X_DAILY_CAP = "x_daily_cap"
X_FIRST_POLL_BUDGET = "x_first_poll_budget"


def opened(conn, kind, *, what, since, to_try, channel_id=None, connector=None, times=None):
    """Open a problem, or update the one that is open. With no times given, it counts one more."""
    conn.execute(
        "INSERT INTO problem (kind, channel_id, connector, what, since, times, try)"
        " VALUES (%(kind)s, %(channel_id)s, %(connector)s, %(what)s, %(since)s,"
        "         coalesce(%(times)s::int, 1), %(to_try)s)"
        " ON CONFLICT (kind, coalesce(channel_id, 0), coalesce(connector, '')) WHERE cleared_at IS NULL"
        " DO UPDATE SET what = EXCLUDED.what, times = coalesce(%(times)s::int, problem.times + 1)",
        {
            "kind": kind,
            "channel_id": channel_id,
            "connector": connector,
            "what": what,
            "since": since,
            "times": times,
            "to_try": to_try,
        },
    )


def cleared(conn, kind, when, *, channel_id=None, connector=None):
    """The cause is gone, so the problem closes by itself."""
    conn.execute(
        "UPDATE problem SET cleared_at = %s WHERE kind = %s AND cleared_at IS NULL"
        " AND channel_id IS NOT DISTINCT FROM %s AND connector IS NOT DISTINCT FROM %s",
        (when, kind, channel_id, connector),
    )
