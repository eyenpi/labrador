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

from labrador.core import problems
from labrador.core.clock import Clock, utc_day, waited
from labrador.fetch.cases import TIMED, WAITING, Window, not_stored_yet, pairs, period_pairs, why_not_read, window_of
from labrador.fetch.connectors import CONNECTORS
from labrador.fetch.connectors.x import handle_and_id, id_time
from labrador.fetch.http import FetchError, Fetcher, HostLeft, KeyRefused, Skipped, public
from labrador.fetch.poll import NothingFound, OutOfMoney, Poll, Purse, Result, usd
from labrador.fetch.press import watchlist as press_names


log = logging.getLogger(__name__)

# The database lock that one run holds. It is a name, not a limit.
LOCK = 1_260_611
# The database lock held by whatever spends X's money: a run that polls X, or a look-up of
# held posts by the deletion service. So the two never spend the same money.
X_MONEY = 1_260_612

# X is the one source that costs money. A first poll pays from the budget for first polls,
# and every other poll from the cap of the day. Each opens its own problem when it runs out.
X_PROBLEMS = {True: problems.X_FIRST_POLL_BUDGET, False: problems.X_DAILY_CAP}
# The purse of the reads over step 3's periods, which pay from a budget of their own. When it runs
# out it opens no problem: each pair that waits says why.
PERIODS = "periods"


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
        if why := why_not_read(channel, on):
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
        if why := why_not_read(channel, on):
            log.info("channel %s %s: left alone, %s", channel["id"], channel["address"], why)
        else:
            reads.append(channel["id"])
    if not reads:
        raise CantPoll(f"Case {number} has no channel that a poll for a case can read.")
    return window_of(case, events, zones), reads


# The org that owns the press's one channel. An article is about what it names, never by it.
PRESS_ORG = "The press"


class CantPoll(Exception):
    """The one channel a run was asked for can't be polled. The message says why."""


def run(
    dsn, settings, *, transport=None, clock=None, started_by="person", commit="unknown", every=False, only=None,
    case=None, posts=None, between=None,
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

    With between, a start and an end, and only, it reads those channels over that past window by hand, as a poll for
    a case reads one, with no case: the press reads the days of a case's articles so.

    With posts, addresses of posts on X, it looks those posts up by their ids, each through the
    X channel of its account, paid from the budget for first polls. Like a poll for a case it reads
    the past by hand: what it stores is marked as found on a first poll, and the channels and the
    problems are left as they were.

    When the setting run_polls is cases, a run polls no channel the regular way. It makes a poll
    for a case for each pair of a case and a channel that waits and is due, through the same code,
    until the pair is done: see cases.pairs. With every, each pair that waits, due or not. It reads
    each pair of a period and an X account the same way, from the budget of the periods: see
    cases.period_pairs. Those polls run one after another, in the order of their pairs.
    """
    clock = clock or Clock()
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        # The lock is the session's, so it goes when the run ends, however it ends.
        if not conn.execute("SELECT pg_try_advisory_lock(%s) AS mine", (LOCK,)).fetchone()["mine"]:
            return False
        on = [name for name in settings.connectors_on if name in CONNECTORS]
        if "press" in on:
            _make_the_press_channel(conn)
        # A poll for a case and a lookup are readings of the past by hand.
        by_hand = case is not None or posts is not None or between is not None
        asks = _asks(conn, settings, clock, on, every=every, only=only, case=case, posts=posts, between=between)
        now = clock.now()
        this_run = conn.execute(
            "INSERT INTO run (started_at, started_by, commit) VALUES (%s, %s, %s) RETURNING id",
            (now, started_by, commit),
        ).fetchone()["id"]
        jobs = _jobs(conn, settings, on, asks, every, now)
        x_purses = {}
        if any(c["connector"] == "x" for c, _ in jobs):
            # Held until the run ends, with the connection.
            conn.execute("SELECT pg_advisory_lock(%s)", (X_MONEY,))
            x_purses = x_money(conn, settings, now)
        _poll_all(dsn, settings, clock, Fetcher(settings, clock, transport), jobs, x_purses)
        conn.execute("SET TIME ZONE 'UTC'")
        # A poll for a case and a lookup by hand open and close no problem. A run of the cases does,
        # as the regular runs do: it is the timer's own work.
        if not by_hand:
            _settle_problems(conn, settings, clock, x_purses, now, chosen=only is not None)
        conn.execute("UPDATE run SET ended_at = %s WHERE id = %s", (clock.now(), this_run))
    return True


def _make_the_press_channel(conn):
    """The press has one channel, of an org of its own kind. Turning the press on makes them."""
    conn.execute("INSERT INTO org (name, kind) VALUES (%s, 'press') ON CONFLICT (name) DO NOTHING", (PRESS_ORG,))
    conn.execute(
        "INSERT INTO channel (org_id, connector, address) SELECT id, 'press', 'gdelt' FROM org WHERE name = %s"
        " ON CONFLICT (connector, address) DO NOTHING", (PRESS_ORG,))


def _asks(conn, settings, clock, on, *, every, only, case, posts, between) -> list[tuple[int, dict]] | None:
    """What the run polls: each channel's number with what it reads of it. None polls each channel that is
    due, the regular way."""
    if case is not None:
        window, chosen = _case(conn, case, on, settings.day_zones)
        return [(number, {"window": window, "case": case, "until": window.end}) for number in chosen]
    if posts is not None:
        return [(number, {"ids": ids}) for number, ids in _lookups(conn, posts, on, settings.x_page_size).items()]
    if only is not None:
        chosen = _chosen(conn, only, on)
        if between:
            window = Window(between[0], between[1], zones=tuple(settings.day_zones))
            return [(number, {"window": window, "until": between[1]}) for number in chosen]
        return [(number, {}) for number in chosen]
    if settings.run_polls == "cases":
        return [
            (pair.channel["id"], {"window": pair.window, "case": pair.case, "until": pair.until,
                                  "for_period": pair.period is not None})
            for pair in pairs(conn, settings) + period_pairs(conn, settings)
            if pair.state == WAITING and (every or _pair_due(pair, clock.now(), settings))
        ]
    return None


def _chosen(conn, only, on) -> list[int]:
    """The channels a person chose, each checked before the run starts, so that a channel that can't be polled
    leaves no run."""
    asked_for = {
        row["id"]: row
        for row in conn.execute("SELECT id, connector, via, address, paused FROM channel WHERE id = ANY(%s)", (list(only),))
    }
    for number in only:
        channel = asked_for.get(number)
        if channel is None:
            raise CantPoll(f"There is no channel {number}.")
        connector = channel["connector"]
        if channel["paused"]:
            raise CantPoll(f"Channel {number} is paused. Resume it first.")
        if connector not in on:
            raise CantPoll(f"Channel {number} reads {connector}, which is switched off in the settings.")
    return list(only)


def _jobs(conn, settings, on, asks, every, now) -> list[tuple[dict, dict]]:
    """Each channel to poll, as its row, with what the poll reads of it. With no asks, each channel that is due."""
    paused = {
        row["connector"]
        for row in conn.execute(
            "SELECT connector FROM problem WHERE kind = %s AND cleared_at IS NULL",
            (problems.KEY_REFUSED,),
        )
    }
    numbers = None if asks is None else [number for number, _ in asks]
    on_now = {
        channel["id"]: channel
        for channel in conn.execute(
            "SELECT * FROM channel WHERE NOT paused AND connector = ANY(%s)"
            " AND (%s::int[] IS NULL OR id = ANY(%s)) ORDER BY id",
            (on, numbers, numbers),
        )
    }
    if asks is None:
        asks = [(number, {}) for number, channel in on_now.items() if every or due(channel, now, settings)]
    jobs = []
    for number, how in asks:
        channel = on_now.get(number)
        if channel is None:
            continue
        # A connector whose key was refused stays paused. One channel tries the key.
        if channel["connector"] in paused and any(c["connector"] == channel["connector"] for c, _ in jobs):
            continue
        jobs.append((channel, how))
    return jobs


def _poll_all(dsn, settings, clock, fetcher, jobs, x_purses):
    """Each poll, settings.polls_at_once at a time."""
    # The connectors whose key was refused in this run, and a lock so one poll says so.
    refused, saying_so = set(), threading.Lock()

    def poll(channel, how):
        _poll(dsn, channel, settings, clock, fetcher, refused, saying_so, x_purses, **how)

    with ThreadPoolExecutor(max_workers=settings.polls_at_once) as pool:
        polls = [pool.submit(poll, channel, how) for channel, how in jobs if not how.get("for_period")]
        # The polls for the periods share one purse, so they run in their pairs' order: the busiest account last.
        in_order = [job for job in jobs if job[1].get("for_period")]
        polls.append(pool.submit(lambda: [poll(channel, how) for channel, how in in_order]))
        for each in polls:
            each.result()


def _settle_problems(conn, settings, clock, x_purses, now, *, chosen: bool):
    """Open and close the problems a regular run sees: quiet sites, X's money, and those nothing would close."""
    problems.quiet_sites(conn, settings, clock.now())
    # A money problem is open while a channel waits for that money. A channel that waits
    # stays due, so each run sees it. When none does, the cause is gone and the problem closes.
    # A run of chosen channels asks no other channel, so it can't know whether one waits.
    x_is_on = "x" in settings.connectors_on and "x" in CONNECTORS
    for first, kind in X_PROBLEMS.items() if x_is_on and not chosen else ():
        if first in x_purses and x_purses[first].ran_out:
            _write_out_of_money(conn, first, x_purses[first], now)
        else:
            problems.cleared(conn, kind, now, connector="x")
    problems.nobody_left(conn, settings, clock.now())
    problems.deletions_away(conn, settings, clock.now())


def x_money(conn, settings, now) -> dict[bool, Purse]:
    """What X may still spend now, by whether a poll is a first poll, and for the periods.

    A poll was a first poll when its channel had no regular poll that worked before it. A poll
    for a case is a first poll too, whenever it runs. Every other poll, and the deletion
    service's look-ups of held posts, pay from the cap of the day. The day is the UTC day,
    which is also the day X counts in. The polls for the periods pay from their own budget alone.
    """
    day = utc_day(now)
    spent = conn.execute(
        "SELECT coalesce(sum(f.cost) FILTER (WHERE NOT f.for_period AND (f.case_from IS NOT NULL"
        "                                     OR f.started_at <= coalesce(w.first_ok, 'infinity'))), 0) AS first,"
        "       coalesce(sum(f.cost) FILTER (WHERE f.case_from IS NULL AND f.started_at > w.first_ok"
        "                                     AND f.started_at >= %s), 0)"
        "       + (SELECT coalesce(sum(cost), 0) FROM x_lookup WHERE at >= %s) AS day,"
        "       coalesce(sum(f.cost) FILTER (WHERE f.for_period), 0) AS periods"
        ' FROM "fetch" f JOIN channel c ON c.id = f.channel_id'
        ' LEFT JOIN (SELECT channel_id, min(started_at) AS first_ok FROM "fetch" WHERE status = %s'
        "            AND case_from IS NULL GROUP BY channel_id) w USING (channel_id)"
        " WHERE c.connector = 'x'",
        (day, day, "ok"),
    ).fetchone()
    return {
        True: Purse(usd(settings.x_first_poll_budget_usd), spent["first"], "The money for first polls"),
        False: Purse(usd(settings.x_daily_cap_usd), spent["day"], "The day's cap"),
        PERIODS: Purse(usd(settings.x_periods_budget_usd), spent["periods"], "The money for the periods"),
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
    """A channel is due when its connector's interval has passed. X is due when it has not been read since
    its hour last came.

    A channel that failed is tried again at the next run, and each further
    failure in a row doubles the wait, up to the longest wait.
    """
    last = channel["last_polled_at"]
    if last is None:
        return True
    if channel["failures"]:
        wait = _retry_wait(channel["failures"], settings)
    elif channel["connector"] == "x" and settings.x_read_hour is not None:
        hour = now.astimezone(timezone.utc).replace(hour=settings.x_read_hour, minute=0, second=0, microsecond=0)
        return last < (hour if hour <= now else hour - timedelta(days=1))
    else:
        wait = timedelta(days=getattr(settings.read_every_days, channel["connector"]))
    return waited(last, now, wait, settings.run_every_hours)


def _pair_due(pair, now, settings) -> bool:
    """A pair that waits for its first poll, or for the rest that X's money cut short, is due at every
    run. A run with no money left asks X nothing. A pair whose poll failed waits as a channel that failed
    does. One whose poll left things to a later try waits as long as a channel waits to try an article again."""
    if pair.left_in_a_row:
        wait = timedelta(hours=settings.article_try_every_hours)
    elif pair.failures:
        wait = _retry_wait(pair.failures, settings)
    else:
        return True
    return waited(pair.last_at, now, wait, settings.run_every_hours)


def _retry_wait(failures: int, settings) -> timedelta:
    """The wait after this many failures in a row: one run, doubled after each further one, up to the longest wait."""
    longest = timedelta(hours=settings.longest_wait_hours)
    wait = timedelta(hours=settings.run_every_hours)
    for _ in range(failures - 1):
        if wait >= longest:
            break
        wait *= 2
    return min(wait, longest)


def _only_the_window(conn, result: Result, window: Window) -> None:
    """Leave in a poll's result only what a poll for a case takes: see Window.takes."""
    result.found = [found for found in result.found if window.takes(found.key, not_stored_yet(found))]
    # What we hold already gets a sighting through this channel by the same rule.
    held = {row["key"]: row for row in conn.execute(TIMED + " WHERE i.key = ANY(%s)", (result.seen,))}
    result.seen = [key for key in result.seen if key in held and window.takes(key, held[key])]


def _poll(
    dsn, channel, settings, clock, fetcher, refused, saying_so, x_purses, window=None, ids=None, case=None, until=None,
    for_period=False,
) -> None:
    """One poll of one channel: all its requests first, then one short transaction.

    With window, it is a poll for the case numbered case: a first poll that starts where the
    case's window starts, reads to until, and takes only what lies inside the window. With
    for_period it is such a poll for a period, paid from the periods' purse. With ids, it is a
    lookup of those posts on X.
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
    purse = x_purses[PERIODS if for_period else first] if channel["connector"] == "x" else None
    # How far back a first poll reaches. X has a reach of its own.
    reach = settings.x_first_poll_days if channel["connector"] == "x" else settings.first_poll_days
    # A request may go only to the channel's own host and the connector's short list.
    hosts = {urlsplit(channel["address"]).hostname, *connector.HOSTS} - {None}
    asked = False

    def get(address, **how):
        """One request of this poll. It notes whether the poll has asked a source for anything."""
        nonlocal asked
        allowed = hosts
        if getattr(connector, "ANY_HOST", False):
            # A connector such as the press asks hosts we don't know: each only when it resolves to public addresses.
            host = urlsplit(address).hostname
            if host and host not in hosts:
                if not public(host):
                    raise Skipped(f"{host} does not resolve to public addresses only, so {address} is not asked")
                allowed = hosts | {host}
        try:
            page = fetcher.get(address, hosts=allowed, robots=connector.ROBOTS, **how)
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
                until=until,
                ids=ids,
                names=press_names(conn) if channel["connector"] == "press" else None,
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
                        case=case,
                        until=until,
                        for_period=for_period,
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
        # A poll for a case that X's money cut short read back only to the oldest post it reached.
        read_from = result.reached or case_from
        try:
            new = _write(
                conn, channel, result, started, clock.now(), first, settings, read_from, looking_up, case, until, for_period
            )
        except Exception as error:
            # What could not be stored fails its own poll, and the transaction took nothing.
            # So what the channel remembers stays as it was, and the next poll reads the same
            # things again. Only the cost is kept: a paid source was paid all the same.
            result = Result(failed=True, error=f"the poll could not be stored: {error}", cost=result.cost)
            new = _write(
                conn, channel, result, started, clock.now(), first, settings, case_from, looking_up, case, until, for_period
            )
    log.info(
        "channel %s %s: %s, %s new%s",
        channel["id"],
        channel["address"],
        "failed" if result.failed else "ok",
        new,
        f", {result.error}" if result.error else "",
    )


def _write_refused(
    conn, channel, key_name, error, started, ended, cost, opens_problem=True, case_from=None, case=None, until=None,
    for_period=False,
):
    """A refused key is the connector's problem. The channel's own count is left alone."""
    with conn.transaction():
        conn.execute(
            'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, error, cost, case_from, case_id, case_until,'
            " for_period) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (channel["id"], started, ended, "refused", error, cost, case_from, case, until, for_period),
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


def _write(
    conn, channel, result: Result, started, ended, first, settings, case_from=None, looked_up=False, case=None,
    until=None, for_period=False,
) -> int:
    """The items, the sightings and the poll's own row, in one short transaction.

    Returns the number of new items. A poll for a case, which has the time it read from
    in case_from, its case and the end it read to, stops there: its row says what it was,
    and the channel is left as it was, with its failures in a row and its own problems.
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
            " case_from, looked_up, case_id, case_until, left_later, for_period)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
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
                case,
                until,
                result.left,
                for_period,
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
