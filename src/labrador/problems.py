"""Problems: one thing that needs a person. One is open at a time for a channel or a connector."""

from datetime import timedelta

CHANNEL_FAILING = "channel_failing"
KEY_REFUSED = "key_refused"
SITE_QUIET = "site_quiet"
# X has spent its cap for the day, or its budget for first polls.
X_DAILY_CAP = "x_daily_cap"
X_FIRST_POLL_BUDGET = "x_first_poll_budget"
# The filter: Jev refuses the key, has answered nothing for too long, or has had its items for the day.
JEV_KEY_REFUSED = "jev_key_refused"
JEV_FAILING = "jev_failing"
JEV_DAILY_CAP = "jev_daily_cap"
# Held posts wait to be looked up again on X for want of money, and the deletion stream is away.
X_RECHECK_WAITS = "x_recheck_waits"
X_STREAM_AWAY = "x_stream_away"
# The day's live run of step 3 has written no brief by an hour after its hour.
DAY_BRIEF_LATE = "day_brief_late"
# Where a problem that has no channel and no connector is, for a person to read.
PLACES = {
    DAY_BRIEF_LATE: "the day's run",
    X_RECHECK_WAITS: "X's deletion service",
    X_STREAM_AWAY: "X's deletion service",
    JEV_KEY_REFUSED: "the filter",
    JEV_FAILING: "the filter",
    JEV_DAILY_CAP: "the filter",
}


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
    """Open a problem for each site that has been quiet for too long, and close the ones that are not.

    Only sites are judged, the web channels: a parser can break without an error, and an
    API's times, such as the day a repository was made, say nothing about a gap. A channel
    with a failing problem of its own is not quiet too.

    How quiet a site is, is known as of its last poll that worked. A poll that failed, or
    a time when the channel was paused, found nothing out, so the answer stays as it was.

    A channel's usual gap is the gap that most of the gaps between the published times of
    what it found stay under (the setting quiet_usual_share). A gap shorter than the time
    between two reads counts as that time, since we would not see it sooner. And it is never
    less than quiet_least_gap_days, so a site read every hour is not quiet after a weekend. A published
    time later than the time we saw the item is taken as the time we saw it.

    An item with no published time shows that the site is alive at the time we first saw
    it, unless a first poll or a poll for a case found it. Such a poll reads the past, so
    the item may be from any time.

    What a poll for a case brought is left out. It is a reading of the past by hand, and
    the regular polls go on as if it had not happened.

    The silence that counts as quiet is quiet_factor times the usual gap. A site is judged
    only once we have known it for quiet_factor times that silence, so that a short
    history, such as a first week before a holiday, does not raise an alarm.
    """
    channels = conn.execute(
        """
        WITH found AS (
            SELECT s.channel_id, CASE WHEN NOT s.first_poll THEN i.first_seen_at END AS seen_new,
                   -- least() alone would give an item with no published time the time we saw it.
                   CASE WHEN i.published_at IS NOT NULL THEN least(i.published_at, i.first_seen_at) END AS at
            FROM sighting s JOIN item i ON i.id = s.item_id
            -- A poll writes its sightings with the time its own row ends at.
            WHERE NOT EXISTS (SELECT 1 FROM "fetch" f WHERE f.channel_id = s.channel_id
                              AND f.ended_at = s.seen_at AND f.case_from IS NOT NULL)
        ), dated AS (
            SELECT channel_id, at, at - lag(at) OVER (PARTITION BY channel_id ORDER BY at) AS gap
            FROM found WHERE at IS NOT NULL
        )
        SELECT c.id, c.connector, c.last_ok_at, count(*) AS items, min(d.at) AS earliest,
               percentile_cont(%s) WITHIN GROUP (ORDER BY d.gap) AS usual,
               (SELECT max(coalesce(f.at, f.seen_new)) FROM found f WHERE f.channel_id = c.id) AS latest
        FROM channel c JOIN dated d ON d.channel_id = c.id
        WHERE NOT c.paused AND c.connector = 'web' AND c.connector = ANY(%s)
          AND NOT EXISTS (SELECT 1 FROM problem p
                          WHERE p.channel_id = c.id AND p.kind = %s AND p.cleared_at IS NULL)
        GROUP BY c.id, c.connector, c.last_ok_at
        """,
        (settings.quiet_usual_share, settings.connectors_on, CHANNEL_FAILING),
    ).fetchall()
    quiet = []
    for channel in channels:
        read_every = timedelta(days=getattr(settings.read_every_days, channel["connector"]))
        usual = max(channel["usual"] or read_every, read_every, timedelta(days=settings.quiet_least_gap_days))
        silence = settings.quiet_factor * usual
        if (
            channel["items"] >= settings.quiet_needs_items
            and now - channel["earliest"] >= settings.quiet_factor * silence
            and channel["last_ok_at"] - channel["latest"] > silence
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
    # Every other channel is not quiet, or has a failing problem, so its quiet problem closes by itself.
    conn.execute(
        "UPDATE problem SET cleared_at = %s WHERE kind = %s AND cleared_at IS NULL AND NOT channel_id = ANY(%s)",
        (now, SITE_QUIET, quiet),
    )


def nobody_left(conn, settings, now) -> None:
    """Close the problems that nothing would ever close: those of a channel that is paused
    or whose connector is switched off, and those of a connector, such as a refused key or
    money that ran out, when no channel of that connector is polled any more."""
    conn.execute(
        "UPDATE problem SET cleared_at = %s WHERE cleared_at IS NULL"
        " AND channel_id IN (SELECT id FROM channel WHERE paused OR NOT connector = ANY(%s))",
        (now, settings.connectors_on),
    )
    conn.execute(
        "UPDATE problem SET cleared_at = %s WHERE cleared_at IS NULL"
        " AND NOT connector IN (SELECT connector FROM channel WHERE NOT paused AND connector = ANY(%s))",
        (now, settings.connectors_on),
    )


def deletions_away(conn, settings, now) -> None:
    """While posts on X are held, the deletion service must keep X's stream open. When its last line
    is older than the setting, one problem opens, whatever kept it away, such as a crash or no key.
    The service closes it when the stream is back. A version from before the service does not ask.

    Before the stream was ever open, the time it is away from is when the first post was stored.
    With the service off, nothing of it is a problem, and its problems close.
    """
    if not settings.x_deletions_on:
        for kind in (X_STREAM_AWAY, X_RECHECK_WAITS):
            cleared(conn, kind, now)
        return
    away = conn.execute(
        "SELECT coalesce((SELECT max(alive_at) FROM x_stream),"
        " (SELECT min(first_seen_at) FROM item WHERE key LIKE 'x:post:%')) AS since"
    ).fetchone()["since"]
    if away is None or now - away < timedelta(minutes=settings.x_stream_down_minutes):
        return
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM item WHERE key LIKE 'x:post:%') AS held").fetchone()["held"]:
        return
    opened(
        conn,
        X_STREAM_AWAY,
        what=f"Posts on X are held, and X's stream of deleted posts has been away since {away:%Y-%m-%d %H:%M} UTC."
        " A post deleted on X meanwhile stays held.",
        since=away,
        to_try="Look at labrador-deletions on the server: systemctl status labrador-deletions, and its log."
        " When the stream is back, the service looks up again every held post it did not watch.",
    )
