"""Deletions on X: a post deleted on X leaves our store within the day, as X's terms ask.

X's Activity API sends a post.delete event for each account we subscribe to, on a stream that
stays open. This service, `labrador deletions`, keeps one subscription for each X account
whose id we know, keeps the stream open, and removes a held post with its sightings when X
says it was deleted. Each line of the stream says the stream is alive.

Coming back after a gap, the stream asks X for what came since it was last alive. Whether X
then sends what came is not shown yet, so after a gap longer than a few minutes a post may
have been deleted unseen. Then every held post that went unwatched is looked up again on X,
which costs money, and those X no longer gives are removed. The look-ups pay from X's cap for the
day, and what the money can't cover waits for the next day.
"""

import json
import logging
import os
from datetime import timedelta

import httpx
import psycopg
from psycopg.rows import dict_row

from labrador import problems
from labrador.clock import Clock, utc_day
from labrador.connectors.x import API, KEY, POST_KEY, iso, remove
from labrador.poll import usd
from labrador.run import X_MONEY, x_money

log = logging.getLogger("labrador")

# The name our subscriptions carry, among any others the app has.
TAG = "labrador"


class Away(Exception):
    """The stream could not be opened, or it ended."""


def serve(dsn, settings, *, transport=None, clock=None, stop=lambda: False) -> None:
    """Keep the stream open, and open it again when it ends. Runs until stop() says so."""
    clock = clock or Clock()
    key = os.environ.get(KEY)
    headers = {"Authorization": f"Bearer {key}", "User-Agent": settings.client_name}
    timeout = httpx.Timeout(settings.request_seconds, read=settings.x_stream_silence_seconds)
    wait = settings.x_stream_first_wait_seconds
    started = clock.now()
    with (
        psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn,
        httpx.Client(transport=transport, headers=headers, timeout=timeout) as client,
    ):
        while True:
            try:
                # What X holds is read again at each connection.
                subscribed = set()
                subscribe(client, conn, subscribed)
                _connection(client, conn, settings, clock, subscribed)
                wait = settings.x_stream_first_wait_seconds
            except (Away, httpx.HTTPError) as away:
                log.warning("deletions: the stream is away: %s", away)
                _say_away(conn, settings, clock.now(), started, str(away))
            if stop():
                return
            clock.sleep(wait)
            wait = min(wait * 2, settings.x_stream_longest_wait_seconds)


def _say_away(conn, settings, now, started, why) -> None:
    """A stream away for longer than the setting opens a problem. It closes when the stream is back."""
    last = conn.execute("SELECT max(alive_at) AS at FROM x_stream").fetchone()["at"] or started
    if now - last < timedelta(minutes=settings.x_stream_down_minutes):
        return
    problems.opened(
        conn,
        problems.X_STREAM_AWAY,
        what=f"X's stream of deleted posts has been away since {last:%Y-%m-%d %H:%M} UTC. Its last answer: {why}",
        since=last,
        to_try="Read the log of labrador-deletions on the server. The service connects again by itself,"
        " and when it is back it looks up again every held post, so that what was deleted meanwhile goes.",
    )


def subscribe(client, conn, subscribed: set) -> None:
    """Each X account whose id we know gets one post.delete subscription.

    subscribed holds the accounts known to have theirs. X is asked only when an account is not
    among them. A paused channel keeps its subscription: its posts stay held, and X's terms
    still hold for them.
    """
    wanted = {
        row["user_id"]
        for row in conn.execute(
            "SELECT memory->>'user_id' AS user_id FROM channel WHERE connector = 'x' AND memory ? 'user_id'"
        )
    }
    if wanted <= subscribed:
        return
    answer = client.get(f"{API}/activity/subscriptions")
    if answer.status_code != 200:
        raise Away(f"the subscriptions could not be listed: {answer.status_code} {answer.text[:300]}")
    subscribed |= {
        sub["filter"].get("user_id")
        for sub in answer.json().get("data", [])
        if sub.get("event_type") == "post.delete" and sub.get("tag") == TAG
    }
    for user_id in sorted(wanted - subscribed):
        made = client.post(
            f"{API}/activity/subscriptions",
            json={"event_type": "post.delete", "filter": {"user_id": user_id}, "tag": TAG},
        )
        if made.status_code != 200:
            raise Away(f"a subscription could not be made: {made.status_code} {made.text[:300]}")
        subscribed.add(user_id)


def _connection(client, conn, settings, clock, subscribed) -> None:
    """One connection of the stream, from its opening to its end.

    Coming back, it asks X for what came since a little before its last line. Our account may not
    use X's backfill_minutes, and X accepts start_time.
    """
    last = conn.execute("SELECT max(alive_at) AS at FROM x_stream").fetchone()["at"]
    address = f"{API}/activity/stream"
    if last and clock.now() - last <= timedelta(hours=settings.x_stream_reach_back_hours):
        address += "?start_time=" + iso(last - timedelta(seconds=settings.x_stream_silence_seconds))
    with client.stream("GET", address) as answer:
        if answer.status_code != 200:
            answer.read()
            raise Away(f"{answer.status_code} {answer.text[:300]}")
        now = clock.now()
        this = conn.execute(
            "INSERT INTO x_stream (connected_at, alive_at) VALUES (%s, %s) RETURNING id", (now, now)
        ).fetchone()["id"]
        # Before the first connection ever, the posts held were never watched at all.
        away_since = last or conn.execute(
            "SELECT min(first_seen_at) AS at FROM item WHERE key LIKE %s", (POST_KEY + "%",)
        ).fetchone()["at"]
        gap = timedelta(minutes=settings.x_stream_gap_minutes)
        if away_since and now - away_since > gap:
            # A post stored within the gap went unwatched for less than it, like the gap itself.
            conn.execute(
                "INSERT INTO x_recheck (item_id) SELECT id FROM item"
                " WHERE key LIKE %s AND first_seen_at <= %s ON CONFLICT DO NOTHING",
                (POST_KEY + "%", now - gap),
            )
        problems.cleared(conn, problems.X_STREAM_AWAY, now)
        look_up_again(client, conn, settings, now)
        # While the stream is open, new X accounts get their subscriptions, and posts that wait
        # for money are looked up when a new day brings it.
        upkeep = now + timedelta(minutes=settings.x_subscribe_every_minutes)
        # The time of the last line is written about once a minute, and when the stream ends.
        alive = written = now
        why = "it ended"
        try:
            for line in answer.iter_lines():
                alive = clock.now()
                if alive - written >= timedelta(seconds=settings.x_stream_silence_seconds):
                    conn.execute("UPDATE x_stream SET alive_at = %s WHERE id = %s", (alive, this))
                    written = alive
                done = handle(conn, line)
                if done:
                    log.info("deletions: %s", done)
                if alive >= upkeep:
                    subscribe(client, conn, subscribed)
                    look_up_again(client, conn, settings, alive)
                    upkeep = alive + timedelta(minutes=settings.x_subscribe_every_minutes)
        except httpx.HTTPError as error:
            why = f"{type(error).__name__}: {error}"
            raise Away(why) from error
        finally:
            conn.execute(
                "UPDATE x_stream SET alive_at = %s, ended_at = %s, why = %s WHERE id = %s",
                (alive, clock.now(), why, this),
            )


def handle(conn, line: str) -> str | None:
    """One line of the stream. Says what it did, or None for a line that asks nothing of us.

    An empty line is X's sign that the stream is alive. A line that can't be read is logged
    and left: what it was, the look-up after a long absence does not depend on.
    """
    if not line.strip():
        return None
    try:
        event = json.loads(line)["data"]
        if event.get("event_type") != "post.delete":
            return None
        post_id = event["payload"]["id"]
    except (ValueError, KeyError, TypeError) as fault:
        return f"a line that is not a post.delete event as X writes one ({type(fault).__name__})"
    with conn.transaction():
        if remove(conn, post_id):
            return "a post deleted on X was removed with its sightings"
    return "a post deleted on X that we do not hold"


# What X says about a post it no longer gives: deleted, from an account that is gone or
# protected now. Any other error, such as a failing server, removes nothing.
NO_LONGER_GIVEN = (
    "https://api.x.com/2/problems/resource-not-found",
    "https://api.x.com/2/problems/resource-unavailable",
    "https://api.x.com/2/problems/not-authorized-for-resource",
)


def look_up_again(client, conn, settings, now) -> None:
    """Look up again on X the held posts that wait for it, newest first, as far as the day's money goes.

    A post X still gives stays. A post X says it no longer gives is removed with its sightings.
    Each post given costs what a post read costs, from X's cap for the day. What the money
    can't cover waits, and a problem says so until it is done.
    """
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM x_recheck) AS waits").fetchone()["waits"]:
        problems.cleared(conn, problems.X_RECHECK_WAITS, now)
        return
    # One process spends X's money at a time. A run of fetch that is spending it now is not waited for.
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS mine", (X_MONEY,)).fetchone()["mine"]:
        return
    try:
        price = usd(settings.x_post_usd)
        left = x_money(conn, settings, now)[False].left
        # X charges for a post once in a UTC day, so a post first read today costs nothing more.
        today = utc_day(now)
        while True:
            waiting = conn.execute("SELECT count(*) AS n FROM x_recheck").fetchone()["n"]
            size = min(settings.x_lookup_ids, int(left // price))
            if not waiting:
                problems.cleared(conn, problems.X_RECHECK_WAITS, now)
                return
            if size < 1:
                problems.opened(
                    conn,
                    problems.X_RECHECK_WAITS,
                    what=f"{waiting} held posts on X wait to be looked up again, after the deletion stream"
                    f" was away. X's cap for {now:%Y-%m-%d}, UTC, is spent.",
                    since=now,
                    to_try="Nothing: they are looked up when the next day's cap allows. If this happens"
                    " often, raise x_daily_cap_usd. Until then a post deleted on X while the stream was"
                    " away may stay held.",
                )
                return
            rows = conn.execute(
                "SELECT i.id, substr(i.key, %s) AS post_id, i.first_seen_at FROM x_recheck r"
                " JOIN item i ON i.id = r.item_id ORDER BY i.id DESC LIMIT %s",
                (len(POST_KEY) + 1, size),
            ).fetchall()
            # Post ids are digits, so they go in the address as they are.
            answer = client.get(f"{API}/tweets?ids=" + ",".join(row["post_id"] for row in rows))
            if answer.status_code != 200:
                log.warning("deletions: the look-up failed: %s %s", answer.status_code, answer.text[:300])
                return
            body = answer.json()
            given = {post["id"] for post in body.get("data", [])}
            no_longer = {
                error.get("resource_id") or error.get("value")
                for error in body.get("errors", [])
                if error.get("type") in NO_LONGER_GIVEN and error.get("resource_type") == "tweet"
            }
            answered = given | no_longer
            gone = [row for row in rows if row["post_id"] in no_longer]
            cost = price * sum(row["post_id"] in given and row["first_seen_at"] < today for row in rows)
            with conn.transaction():
                for row in gone:
                    remove(conn, row["post_id"])
                conn.execute(
                    "DELETE FROM x_recheck WHERE item_id = ANY(%s)",
                    ([row["id"] for row in rows if row["post_id"] in answered],),
                )
                conn.execute(
                    "INSERT INTO x_lookup (at, asked, gone, cost) VALUES (%s, %s, %s, %s)",
                    (now, len(rows), len(gone), cost),
                )
            left -= cost
            log.info("deletions: looked up %s held posts again, %s no longer on X", len(rows), len(gone))
            if not answered & {row["post_id"] for row in rows}:
                # X answered about none of them. Asking again now would get the same.
                return
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (X_MONEY,))
