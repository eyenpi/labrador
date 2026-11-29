"""Problems: one thing that needs a person. One is open at a time for a channel or a connector."""

from datetime import timedelta

CHANNEL_FAILING = "channel_failing"
KEY_REFUSED = "key_refused"
SITE_QUIET = "site_quiet"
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


def quiet_sites(conn, settings, now) -> None:
    """Open a problem for each channel that has been quiet for too long, and close the ones that are not.

    Only sites are judged, the web channels: a parser can break without an error, and an
    API's times, such as the day a repository was made, say nothing about a gap.

    A channel's usual gap is the gap that most of the
    gaps between the published times of what it found stay under (the setting
    quiet_usual_share). A gap shorter than the time between two reads counts as that time,
    since we would not see it sooner. A site is judged only when we have seen it for at
    least as long as the silence that would count as quiet.
    """
    channels = conn.execute(
        """
        WITH found AS (
            SELECT s.channel_id, i.published_at,
                   i.published_at - lag(i.published_at) OVER (PARTITION BY s.channel_id ORDER BY i.published_at) AS gap
            FROM sighting s JOIN item i ON i.id = s.item_id
            WHERE i.published_at IS NOT NULL
        )
        SELECT c.id, c.connector, count(*) AS items, max(f.published_at) AS latest,
               max(f.published_at) - min(f.published_at) AS seen_for,
               percentile_cont(%s) WITHIN GROUP (ORDER BY f.gap) AS usual
        FROM channel c JOIN found f ON f.channel_id = c.id
        WHERE NOT c.paused AND c.connector = 'web' AND c.connector = ANY(%s)
        GROUP BY c.id, c.connector
        """,
        (settings.quiet_usual_share, settings.connectors_on),
    ).fetchall()
    quiet = []
    for channel in channels:
        read_every = timedelta(days=getattr(settings.read_every_days, channel["connector"]))
        usual = max(channel["usual"] or read_every, read_every)
        silence = settings.quiet_factor * usual
        if (
            channel["items"] >= settings.quiet_needs_items
            and channel["seen_for"] >= silence
            and now - channel["latest"] > silence
        ):
            quiet.append(channel["id"])
            opened(
                conn,
                SITE_QUIET,
                channel_id=channel["id"],
                what=f"Nothing new since {channel['latest']:%Y-%m-%d %H:%M UTC}."
                f" Its usual gap is {usual.total_seconds() / 86400:.1f} days.",
                since=now,
                times=1,
                to_try="Look at the listing by hand. If it shows something newer, the parser has stopped reading it.",
            )
    # Every other channel is not quiet, or is not judged, so its problem closes by itself.
    conn.execute(
        "UPDATE problem SET cleared_at = %s WHERE kind = %s AND cleared_at IS NULL AND NOT channel_id = ANY(%s)",
        (now, SITE_QUIET, quiet),
    )
