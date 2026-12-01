"""One run of fetch."""

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta, timezone
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from labrador import problems
from labrador.cases import TIMED, Window, not_stored_yet, window_of
from labrador.clock import Clock, utc_day, waited
from labrador.connectors import CONNECTORS
from labrador.connectors.x import handle_and_id, id_time
from labrador.http import FetchError, Fetcher, HostLeft, KeyRefused
from labrador.poll import NothingFound, OutOfMoney, Poll, Purse, Result, usd


log = logging.getLogger("labrador")

# The database lock that one run holds. It is a name, not a limit.
LOCK = 1_260_611
# The database lock held by whatever spends X's money: a run that polls X, or a look-up of
# held posts by the deletion service. So the two never spend the same money.
X_MONEY = 1_260_612

# X is the one source that costs money. A first poll pays from the budget for first polls,
# and every other poll from the cap of the day. Each opens its own problem when it runs out.
X_PROBLEMS = {True: problems.X_FIRST_POLL_BUDGET, False: problems.X_DAILY_CAP}


def _not_for_a_case(channel, on) -> str | None:
    """Why a poll for a case leaves this channel alone, or None when it reads it.

    A watched page and a listing page have no past to read. And what such a poll stored
    of them would be the next regular poll's to find: a change to the page, or a new post.
    """
    if channel["connector"] == "page":
        return "a watched page has no past to read"
    if channel["via"] == "listing":
        return "a listing page has no past to read"
    if channel["paused"]:
        return "it is paused"
    if channel["connector"] not in on:
        return f"it reads {channel['connector']}, which is switched off in the settings"
    if channel["connector"] == "x" and "user_id" not in channel["memory"]:
        # The deletion service subscribes by the account's id, which the first poll finds.
        return "its first poll has not found its account on X yet, so the deletion service would not watch what it stored"
    return None


def _lookups(conn, addresses, on, most) -> dict[int, list[str]]:
    """The ids of the posts to look up, by the X channel of each post's account."""
    wanted = {}
    for address in addresses:
        named = handle_and_id(address)
        if named is None:
            raise CantPoll(f"{address} is not a post on X.")
        handle, post_id = named
        channel = conn.execute(
            "SELECT id, connector, via, address, paused, memory FROM channel"
            " WHERE connector = 'x' AND lower(address) = lower(%s)",
            (handle,),
        ).fetchone()
        if channel is None:
            raise CantPoll(f"No X channel follows {handle}.")
        if why := _not_for_a_case(channel, on):
            raise CantPoll(f"Channel {channel['id']} {channel['address']} can't look up its posts: {why}.")
        ids = wanted.setdefault(channel["id"], [])
        if post_id not in ids:
            ids.append(post_id)
        # X answers at most a page of posts at once.
        if len(ids) > most:
            raise CantPoll(f"X looks up at most {most} posts at once, and {handle} has more.")
    return wanted


def _case(conn, number, on, zones) -> tuple[Window, list[int]]:
    """A case's window, and the channels a poll for the case reads: those of its events that it can read."""
    case = conn.execute('SELECT * FROM "case" WHERE id = %s', (number,)).fetchone()
    if case is None:
        raise CantPoll(f"There is no case {number}.")
    if case["starts_at"] is None:
        raise CantPoll(
            f"Case {number} has no start, so its window begins at the oldest item we hold."
            " There is nothing to reach back for."
        )
    events = conn.execute("SELECT * FROM case_event WHERE case_id = %s", (number,)).fetchall()
    channels = conn.execute(
        "SELECT id, connector, via, address, paused, memory FROM channel WHERE id = ANY(%s) ORDER BY id",
        ([event["channel_id"] for event in events if event["channel_id"]],),
    ).fetchall()
    if not channels:
        raise CantPoll(f"Case {number} has no channel.")
    reads = []
    for channel in channels:
        if why := _not_for_a_case(channel, on):
            log.info("channel %s %s: left alone, %s", channel["id"], channel["address"], why)
        else:
            reads.append(channel["id"])
    if not reads:
        raise CantPoll(f"Case {number} has no channel that a poll for a case can read.")
    return window_of(case, events, zones), reads


class CantPoll(Exception):
    """The one channel a run was asked for can't be polled. The message says why."""


def run(
    dsn, settings, *, transport=None, clock=None, started_by="person", commit="unknown", every=False, only=None,
    case=None, posts=None,
) -> bool:
    """One run of fetch. False when another run holds the lock, and then nothing is done.

    started_by is timer or person, and commit is the commit the program was built from.
    The run leaves both in its row, with its start and its end.

    A run polls the channels that are due. With every, it polls each channel that is on,
    due or not. With only, the numbers of channels, it polls those channels, due or not,
    and no other.

    With case, the number of a case, it is a poll for that case: each channel of the
    case's events is read again, as a first poll that starts where the case's window
    starts. It takes only what lies inside the window, marked as found on a first poll.
    It leaves each channel as it was, so the channel's regular polls go on as if it had
    not happened, and it opens and closes no problem.

    With posts, addresses of posts on X, it looks those posts up by their ids, each through the
    X channel of its account, paid from the budget for first polls. Like a poll for a case it reads
    the past by hand: what it stores is marked as found on a first poll, and the channels and the
    problems are left as they were.
    """
    clock = clock or Clock()
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        # The lock is the session's, so it goes when the run ends, however it ends.
        if not conn.execute("SELECT pg_try_advisory_lock(%s) AS mine", (LOCK,)).fetchone()["mine"]:
            return False
        on = [name for name in settings.connectors_on if name in CONNECTORS]
        window, lookups = None, {}
        if case is not None:
            window, only = _case(conn, case, on, settings.day_zones)
        elif posts is not None:
            lookups = _lookups(conn, posts, on, settings.x_page_size)
            only = list(lookups)
        elif only is not None:
            # Said before the run starts, so that a channel that can't be polled leaves no run.
            asked_for = {
                row["id"]: row
                for row in conn.execute(
                    "SELECT id, connector, via, address, paused FROM channel WHERE id = ANY(%s)", (list(only),)
                )
            }
            chosen, only = only, []
            for number in chosen:
                channel = asked_for.get(number)
                if channel is None:
                    raise CantPoll(f"There is no channel {number}.")
                connector = channel["connector"]
                if channel["paused"]:
                    raise CantPoll(f"Channel {number} is paused. Resume it first.")
                if connector not in on:
                    raise CantPoll(f"Channel {number} reads {connector}, which is switched off in the settings.")
                only.append(number)
        now = clock.now()
        this_run = conn.execute(
            "INSERT INTO run (started_at, started_by, commit) VALUES (%s, %s, %s) RETURNING id",
            (now, started_by, commit),
        ).fetchone()["id"]
        paused = {
            row["connector"]
            for row in conn.execute(
                "SELECT connector FROM problem WHERE kind = %s AND cleared_at IS NULL",
                (problems.KEY_REFUSED,),
            )
        }
        channels = []
        for channel in conn.execute(
            "SELECT * FROM channel WHERE NOT paused AND connector = ANY(%s)"
            " AND (%s::int[] IS NULL OR id = ANY(%s)) ORDER BY id",
            (on, only, only),
        ):
            if not every and only is None and not due(channel, now, settings):
                continue
            # A connector whose key was refused stays paused. One channel tries the key.
            if channel["connector"] in paused and any(c["connector"] == channel["connector"] for c in channels):
                continue
            channels.append(channel)
        fetcher = Fetcher(settings, clock, transport)
        x_is_on = "x" in settings.connectors_on and "x" in CONNECTORS
        x_purses = {}
        if any(c["connector"] == "x" for c in channels):
            # Held until the run ends, with the connection.
            conn.execute("SELECT pg_advisory_lock(%s)", (X_MONEY,))
            x_purses = x_money(conn, settings, now)
        # The connectors whose key was refused in this run, and a lock so one poll says so.
        refused, saying_so = set(), threading.Lock()
        with ThreadPoolExecutor(max_workers=settings.polls_at_once) as pool:
            polls = [
                pool.submit(
                    _poll, dsn, channel, settings, clock, fetcher, refused, saying_so, x_purses, window,
                    lookups.get(channel["id"]),
                )
                for channel in channels
            ]
            for poll in polls:
                poll.result()
        conn.execute("SET TIME ZONE 'UTC'")
        # A poll for a case and a lookup are readings of the past, by hand. They open and close no problem.
        if window is None and not lookups:
            problems.quiet_sites(conn, settings, clock.now())
            # A money problem is open while a channel waits for that money. A channel that waits
            # stays due, so each run sees it. When none does, the cause is gone and the problem closes.
            # A run of chosen channels asks no other channel, so it can't know whether one waits.
            for first, kind in X_PROBLEMS.items() if x_is_on and only is None else ():
                if first in x_purses and x_purses[first].ran_out:
                    _write_out_of_money(conn, first, x_purses[first], now)
                else:
                    problems.cleared(conn, kind, now, connector="x")
            problems.nobody_left(conn, settings, clock.now())
            problems.deletions_away(conn, settings, clock.now())
        conn.execute("UPDATE run SET ended_at = %s WHERE id = %s", (clock.now(), this_run))
    return True


def x_money(conn, settings, now) -> dict[bool, Purse]:
    """What X may still spend now, by whether a poll is a first poll.

    A poll was a first poll when its channel had no regular poll that worked before it. A poll
    for a case is a first poll too, whenever it runs. Every other poll, and the deletion
    service's look-ups of held posts, pay from the cap of the day. The day is the UTC day,
    which is also the day X counts in.
    """
    day = utc_day(now)
    spent = conn.execute(
        "SELECT coalesce(sum(f.cost) FILTER (WHERE f.case_from IS NOT NULL"
        "                                     OR f.started_at <= coalesce(w.first_ok, 'infinity')), 0) AS first,"
        "       coalesce(sum(f.cost) FILTER (WHERE f.case_from IS NULL AND f.started_at > w.first_ok"
        "                                     AND f.started_at >= %s), 0)"
        "       + (SELECT coalesce(sum(cost), 0) FROM x_lookup WHERE at >= %s) AS day"
        ' FROM "fetch" f JOIN channel c ON c.id = f.channel_id'
        ' LEFT JOIN (SELECT channel_id, min(started_at) AS first_ok FROM "fetch" WHERE status = %s'
        "            AND case_from IS NULL GROUP BY channel_id) w USING (channel_id)"
        " WHERE c.connector = 'x'",
        (day, day, "ok"),
    ).fetchone()
    return {
        True: Purse(usd(settings.x_first_poll_budget_usd), spent["first"]),
        False: Purse(usd(settings.x_daily_cap_usd), spent["day"]),
    }


def _write_out_of_money(conn, first, purse, now):
    """X stopped a poll for want of money. One problem says so."""
    spent = f"X has spent ${purse.limit - purse.left:.3f} of its ${purse.limit:.3f}"
    if first:
        what = f"{spent} budget for first polls."
        to_try = (
            "Raise x_first_poll_budget_usd. Until then X channels that have had no first poll wait,"
            " and a first poll that was cut short keeps the history it read."
        )
    else:
        what = f"{spent} cap for {now:%Y-%m-%d}, UTC."
        to_try = (
            "Nothing: X channels wait and start again by themselves the next day, UTC."
            " If X reaches its cap often, raise x_daily_cap_usd."
        )
    problems.opened(conn, X_PROBLEMS[first], connector="x", what=what, since=now, to_try=to_try)


def due(channel, now, settings) -> bool:
    """A channel is due when its connector's interval has passed.

    A channel that failed is tried again at the next run, and each further
    failure in a row doubles the wait, up to the longest wait.
    """
    last = channel["last_polled_at"]
    if last is None:
        return True
    run_every = timedelta(hours=settings.run_every_hours)
    if channel["failures"]:
        longest = timedelta(hours=settings.longest_wait_hours)
        wait = run_every
        for _ in range(channel["failures"] - 1):
            if wait >= longest:
                break
            wait *= 2
        wait = min(wait, longest)
    else:
        wait = timedelta(days=getattr(settings.read_every_days, channel["connector"]))
    return waited(last, now, wait, settings.run_every_hours)


def _only_the_window(conn, result: Result, window: Window) -> None:
    """Leave in a poll's result only what a poll for a case takes: see Window.takes."""
    result.found = [found for found in result.found if window.takes(found.key, not_stored_yet(found))]
    # What we hold already gets a sighting through this channel by the same rule.
    held = {row["key"]: row for row in conn.execute(TIMED + " WHERE i.key = ANY(%s)", (result.seen,))}
    result.seen = [key for key in result.seen if key in held and window.takes(key, held[key])]


def _poll(dsn, channel, settings, clock, fetcher, refused, saying_so, x_purses, window=None, ids=None) -> None:
    """One poll of one channel: all its requests first, then one short transaction.

    With window, it is a poll for a case: a first poll that starts where the case's window
    starts, and takes only what lies inside it. With ids, it is a lookup of those posts on X.
    """
    connector = CONNECTORS[channel["connector"]]
    if channel["connector"] in refused:
        return
    started = clock.now()
    for_a_case = window is not None
    looking_up = ids is not None
    # Its row says that it was a poll for a case or a lookup, with the time it read from.
    case_from = window.start if for_a_case else min(map(id_time, ids)) if looking_up else None
    first = for_a_case or looking_up or channel["last_ok_at"] is None
    # A paid poll spends from its purse alone, from its first request to its write.
    purse = x_purses[first] if channel["connector"] == "x" else None
    # How far back a first poll reaches. X has a reach of its own.
    reach = settings.x_first_poll_days if channel["connector"] == "x" else settings.first_poll_days
    # A request may go only to the channel's own host and the connector's short list.
    hosts = {urlsplit(channel["address"]).hostname, *connector.HOSTS} - {None}
    asked = False

    def get(address, **how):
        """One request of this poll. It notes whether the poll has asked a source for anything."""
        nonlocal asked
        try:
            page = fetcher.get(address, hosts=hosts, robots=connector.ROBOTS, **how)
        except HostLeft as left:
            # A host that was left earlier in the run is not asked.
            asked = asked or left.asked
            raise
        except Exception:
            asked = True
            raise
        asked = True
        return page

    # A poll that waits for the purse holds no connection while it waits.
    with purse or nullcontext(), psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        before = purse.left if purse else 0

        def cost():
            """What a paid poll paid from its purse, however it ended."""
            return before - purse.left if purse else 0

        try:
            poll = Poll(
                # A first poll finds a channel that remembers nothing. So does a poll for a
                # case: what the regular polls remember is theirs, and is not used here.
                channel={**channel, "memory": {}} if for_a_case else channel,
                settings=settings,
                started=started,
                since=case_from or started - timedelta(days=reach),
                first=first,
                key=os.environ.get(connector.KEY) if connector.KEY else None,
                get=get,
                known=lambda keys: {
                    row["key"]
                    for row in conn.execute("SELECT key FROM item WHERE key = ANY(%s)", (list(keys),))
                },
                purse=purse,
                until=window.end if for_a_case else None,
                ids=ids,
            )
            result = connector.poll(poll)
            if for_a_case:
                _only_the_window(conn, result, window)
        except OutOfMoney as out:
            # Nothing was asked. The channel is not marked, and waits until there is money.
            log.info("channel %s %s: not asked, %s", channel["id"], channel["address"], out)
            return
        except KeyRefused as refusal:
            # The whole connector pauses, and the first poll to be refused says so, once.
            with saying_so:
                first_to_say = channel["connector"] not in refused
                refused.add(channel["connector"])
                # What a poll paid before it was refused is on its row, whoever said so first.
                if first_to_say or cost():
                    _write_refused(
                        conn, channel, connector.KEY, str(refusal), started, clock.now(), cost(),
                        # A poll for a case or a lookup opens no problem.
                        opens_problem=first_to_say and case_from is None,
                        case_from=case_from,
                    )
                    log.warning("channel %s %s: refused, %s", channel["id"], channel["address"], refusal)
            return
        except HostLeft as left:
            if not asked:
                # The host was left before this channel asked it anything. The channel is
                # not marked at all, and stays due.
                log.info("channel %s %s: not asked, %s", channel["id"], channel["address"], left)
                return
            # A 429 that stopped the channel's own listing is a failure like any other.
            result = Result(failed=True, error=str(left))
        except FetchError as error:
            result = Result(failed=True, error=str(error))
        except NothingFound as error:
            result = Result(failed=True, error=str(error), kept_page=error.page.body)
        except Exception as error:
            # A fault in one connector fails its own poll and no other.
            log.exception("channel %s %s", channel["id"], channel["address"])
            result = Result(failed=True, error=f"{type(error).__name__}: {error}")
        if purse:
            result.cost = cost()
        try:
            new = _write(conn, channel, result, started, clock.now(), first, settings, case_from, looking_up)
        except Exception as error:
            # What could not be stored fails its own poll, and the transaction took nothing.
            # So what the channel remembers stays as it was, and the next poll reads the same
            # things again. Only the cost is kept: a paid source was paid all the same.
            result = Result(failed=True, error=f"the poll could not be stored: {error}", cost=result.cost)
            new = _write(conn, channel, result, started, clock.now(), first, settings, case_from, looking_up)
    log.info(
        "channel %s %s: %s, %s new%s",
        channel["id"],
        channel["address"],
        "failed" if result.failed else "ok",
        new,
        f", {result.error}" if result.error else "",
    )


def _write_refused(conn, channel, key_name, error, started, ended, cost, opens_problem=True, case_from=None):
    """A refused key is the connector's problem. The channel's own count is left alone."""
    with conn.transaction():
        conn.execute(
            'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, error, cost, case_from)'
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (channel["id"], started, ended, "refused", error, cost, case_from),
        )
        if not opens_problem:
            return
        problems.opened(
            conn,
            problems.KEY_REFUSED,
            connector=channel["connector"],
            what=error,
            since=started,
            to_try=f"Put a working {key_name} in Parameter Store."
            " The connector starts again by itself when a poll works.",
        )


def _clean(value):
    """PostgreSQL holds no NUL character, in text or inside JSON, and no half of a character
    pair, which JSON can carry. The first is dropped and the second becomes the mark for a
    character that can't be shown. Everything else stays as it came."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "surrogatepass").decode("utf-8", "replace")
    if isinstance(value, dict):
        return {_clean(name): _clean(inner) for name, inner in value.items()}
    if isinstance(value, list):
        return [_clean(inner) for inner in value]
    return value


def _write(conn, channel, result: Result, started, ended, first, settings, case_from=None, looked_up=False) -> int:
    """The items, the sightings and the poll's own row, in one short transaction.

    Returns the number of new items. A poll for a case, which has the time it read from
    in case_from, stops there: its row says what it was, and the channel is left as it
    was, with its failures in a row and its own problems.
    """
    # A poll that tried nothing leaves the count as it was.
    if result.failed:
        failures = channel["failures"] + 1
    elif result.untried:
        failures = channel["failures"]
    else:
        failures = 0
    with conn.transaction():
        new = 0
        # In the order of their keys, so two polls that store the same new things at
        # the same time wait for each other in one order and can't lock each other out.
        for found in sorted(result.found, key=lambda found: found.key):
            row = conn.execute(
                "INSERT INTO item (key, address, title, text, published_at, published_date_only,"
                " first_seen_at, record, raw_page, error)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (key) DO NOTHING RETURNING id",
                (
                    _clean(found.key),
                    _clean(found.address),
                    _clean(found.title),
                    _clean(found.text),
                    found.published_at,
                    found.published_date_only,
                    ended,
                    Jsonb(_clean(found.record)),
                    found.raw_page,
                    _clean(found.error),
                ),
            ).fetchone()
            new += row is not None
        sightings = [(_clean(f.key), first if f.first_poll is None else f.first_poll) for f in result.found]
        sightings += [(key, first or key in result.seen_on_first_poll) for key in result.seen]
        conn.cursor().executemany(
            "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll)"
            " SELECT id, %s, %s, %s FROM item WHERE key = %s ON CONFLICT DO NOTHING",
            [(channel["id"], ended, first_poll, key) for key, first_poll in sightings],
        )
        conn.execute(
            'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, new_items, error, cost, kept_page,'
            " case_from, looked_up) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                channel["id"],
                started,
                ended,
                "failed" if result.failed else "ok",
                new,
                _clean(result.error),
                result.cost,
                result.kept_page,
                case_from,
                looked_up,
            ),
        )
        if case_from:
            return new
        conn.execute(
            "UPDATE channel SET last_polled_at = %s, last_ok_at = %s, failures = %s, memory = %s"
            " WHERE id = %s",
            (
                started,
                channel["last_ok_at"] if result.failed or result.untried else started,
                failures,
                Jsonb(_clean(channel["memory"] if result.memory is None else result.memory)),
                channel["id"],
            ),
        )
        if not result.failed and not result.untried:
            problems.cleared(conn, problems.CHANNEL_FAILING, ended, channel_id=channel["id"])
            problems.cleared(conn, problems.KEY_REFUSED, ended, connector=channel["connector"])
        elif result.failed and failures >= settings.failures_before_problem:
            # The first of the failures in a row. This poll's own row is written already.
            first_failure = conn.execute(
                'SELECT min(started_at) AS at FROM (SELECT started_at FROM "fetch"'
                " WHERE channel_id = %s AND status = %s AND case_from IS NULL"
                " ORDER BY started_at DESC LIMIT %s) in_a_row",
                (channel["id"], "failed", failures),
            ).fetchone()["at"]
            problems.opened(
                conn,
                problems.CHANNEL_FAILING,
                channel_id=channel["id"],
                what=_clean(result.error),
                since=first_failure,
                times=failures,
                to_try="Look at the address by hand. If it has moved, change the channel's address."
                + (" The last poll's kept page shows what the parser got." if result.kept_page else ""),
            )
    return new
