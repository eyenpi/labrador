"""The evaluation of fetch: the numbers a person reads. It changes nothing in the database."""

from collections import Counter
from datetime import timedelta
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row

from labrador.clock import Clock
from labrador.connectors import web, web_feed
from labrador.http import FetchError, Fetcher
from labrador.keys import item_key
from labrador.poll import NothingFound, Poll
from labrador.status import numbered, plain


def report(dsn: str, settings, *, clock=None, transport=None) -> str:
    """The numbers of the evaluation as text, each with a line that says what it tells us.

    The feeds are read now, under the request rules.
    """
    clock = clock or Clock()
    now = clock.now()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.read_only = True
        conn.execute("SET TIME ZONE 'UTC'")
        sections = [
            _known(conn, settings, now),
            _feeds(conn, settings, now, Fetcher(settings, clock, transport)),
            _second_polls(conn),
            _gaps(conn, settings),
            _failed_polls(conn, settings),
            _parsed(conn, settings),
        ]
    return "\n\n".join("\n".join(plain(line) for line in lines) for lines in sections)


def _when(time) -> str:
    return f"{time:%Y-%m-%d %H:%M} UTC"


def _hours(time: timedelta) -> str:
    return f"{time.total_seconds() / 3600:.1f} hours"


def _site(address: str) -> str:
    """The host of an address. As in the request rules, www.lab.example and lab.example are one host."""
    return (urlsplit(address).hostname or "").removeprefix("www.")


def _known(conn, settings, now) -> list[str]:
    """Known events found, and for each miss what the data shows."""
    # The first-poll window reaches back from the first poll this environment made.
    first = conn.execute('SELECT min(started_at) AS at FROM "fetch"').fetchone()["at"] or now
    window = (first - timedelta(days=settings.first_poll_days)).date()
    sites = Counter(
        _site(row["address"])
        for row in conn.execute(
            "SELECT address FROM channel WHERE NOT paused AND connector = ANY(%s)", (settings.connectors_on,)
        )
    )
    events = conn.execute("SELECT * FROM known_item ORDER BY id").fetchall()
    found, right, missed, other_date = 0, 0, [], []
    for event in events:
        addresses = [a for a in [event["primary_address"], *event["other_addresses"]] if a]
        # The key the item has, whichever connector finds it. A watched page's items are
        # keyed by the page and the time we saw each change, so the page itself counts too.
        keys = [item_key(address) for address in addresses]
        stored = {
            row["key"].split("#")[0] if row["key"] not in keys else row["key"]: row["published_at"]
            for row in conn.execute(
                "SELECT key, published_at FROM item WHERE key = ANY(%s) OR split_part(key, '#', 1) = ANY(%s)"
                " ORDER BY first_seen_at DESC",
                (keys, keys),
            )
        }
        name = f'{event["list"]} {event["event"]}, {event["date"] or "no date"}, "{event["title"]}".'
        # The primary source first, then the other addresses in their order.
        key = next((key for key in keys if key in stored), None)
        if key is None:
            if not addresses:
                missed.append(f"{name} The list gives no address.")
                continue
            hosts = dict.fromkeys(_site(address) for address in addresses)
            on = ", ".join(f"{sites[host] or 'none'} on {host}" for host in hosts)
            line = f"{name} Channels that are on: {on}."
            if event["date"]:
                where = "Older than" if event["date"] < window else "Inside"
                line += f" {where} the first-poll window, which reaches back to {window}."
            missed.append(line)
            continue
        found += 1
        published = stored[key]
        if event["date"] and published and published.date() == event["date"]:
            right += 1
        else:
            stated = f"Stored as published {published.date()}." if published else "Stored with no published time."
            other_date.append(f"{name} {stated}")
    lines = [
        f"Known events found: {found} of {len(events)}, {right} with the right published date",
        "  Whether we catch what we know matters. Every miss gets a reason.",
    ]
    if missed:
        lines += ["  Missed:", *(f"    {line}" for line in missed)]
    if other_date:
        lines += ["  Found with another published date:", *(f"    {line}" for line in other_date)]
    return lines


def _feeds(conn, settings, now, fetcher) -> list[str]:
    """Each feed that is on, read now: its entries of the last hours against those stored."""
    hours = settings.evaluate_feed_hours
    channels = conn.execute(
        "SELECT * FROM channel WHERE via = 'feed' AND NOT paused AND connector = ANY(%s) ORDER BY id",
        (settings.connectors_on,),
    ).fetchall()
    total_published, total_stored, lines = 0, 0, []
    for channel in channels:
        hosts = {urlsplit(channel["address"]).hostname, *web.HOSTS} - {None}
        poll = Poll(
            channel=channel,
            settings=settings,
            started=now,
            since=now - timedelta(hours=hours),
            first=False,
            key=None,
            get=lambda address, **how: fetcher.get(address, hosts=hosts, robots=web.ROBOTS, **how),
            # Listing a feed does not ask which keys are stored.
            known=None,
        )
        try:
            entries = web_feed.listed(poll)
        except (FetchError, NothingFound) as error:
            lines.append(f"  {channel['address']}: could not be read. {error}")
            continue
        # An entry with no published time can't be said to be of the last hours.
        published = {key: one for key, one in entries.items() if one.published}
        stored = {row["key"] for row in conn.execute("SELECT key FROM item WHERE key = ANY(%s)", (list(published),))}
        total_published += len(published)
        total_stored += len(stored)
        lines.append(f"  {channel['address']}: {len(published)} published, {len(stored)} stored")
        last_ok = channel["last_ok_at"]
        for key, one in published.items():
            if key not in stored:
                after = ", after the last poll that worked" if last_ok and one.published > last_ok else ""
                lines.append(f"    Missing {one.address}, published {_when(one.published)}{after}")
    return [
        f"Feeds over the last {hours:g} hours: {total_published} entries published, {total_stored} stored",
        "  Gaps. Any difference is a bug.",
        *lines,
    ]


def _second_polls(conn) -> list[str]:
    """Items a poll added after its channel's first poll that worked, though they were
    published before the last poll before it that worked started. That poll should have
    found them. A poll that failed read nothing, so it does not count.
    """
    added = conn.execute(
        "SELECT c.connector, c.address AS channel, i.address, i.published_at, i.first_seen_at, before.started_at"
        " FROM item i"
        # The sighting made by the poll that added the item.
        " JOIN sighting s ON s.item_id = i.id AND s.seen_at = i.first_seen_at"
        " JOIN channel c ON c.id = s.channel_id"
        ' CROSS JOIN LATERAL (SELECT max(started_at) AS started_at FROM "fetch"'
        "     WHERE channel_id = s.channel_id AND status = 'ok' AND ended_at < i.first_seen_at) before"
        " WHERE i.published_at < before.started_at"
        " ORDER BY i.first_seen_at, i.key"
    ).fetchall()
    return [
        f"Items added by a second poll of the same window: {len(added)}",
        "  Duplicates. Anything above zero is a bug.",
        *(
            f"    {row['connector']} {row['channel']}: {row['address']}, published {_when(row['published_at'])},"
            f" first seen {_when(row['first_seen_at'])}."
            f" The last poll before it that worked started {_when(row['started_at'])}."
            for row in added
        ),
    ]


def _by_connector(conn, settings, sql: str, nothing: str, line) -> list[str]:
    """One line for each connector that is on: line(row) from its row of the query, or nothing."""
    found = {row["connector"]: row for row in conn.execute(sql)}
    return [f"  {c}: {line(found[c]) if c in found else nothing}" for c in settings.connectors_on]


def _gaps(conn, settings) -> list[str]:
    """How late we are, for each connector that is on, on items found after a first poll.

    An item counts when the poll that added it was not a first poll, and it has a published
    time that is not a date with no time.
    """

    def line(gap) -> str:
        text = f"{numbered(gap['n'], 'item')}, median {_hours(gap['median'])}, largest {_hours(gap['largest'])}"
        interval = timedelta(days=getattr(settings.read_every_days, gap["connector"]))
        if gap["median"] > interval:
            text += f". The median is over the read interval of {_hours(interval)}"
        return text

    return [
        "Gap from published to first seen, on live items",
        "  How late we are. A median over one read interval gets looked at.",
        *_by_connector(
            conn,
            settings,
            "SELECT c.connector, count(*) AS n,"
            " percentile_cont(0.5) WITHIN GROUP (ORDER BY i.first_seen_at - i.published_at) AS median,"
            " max(i.first_seen_at - i.published_at) AS largest"
            " FROM item i"
            # The sighting made by the poll that added the item.
            " JOIN sighting s ON s.item_id = i.id AND s.seen_at = i.first_seen_at"
            " JOIN channel c ON c.id = s.channel_id"
            " WHERE NOT s.first_poll AND i.published_at IS NOT NULL AND NOT i.published_date_only"
            " GROUP BY c.connector",
            "no live items",
            line,
        ),
    ]


def _failed_polls(conn, settings) -> list[str]:
    """The share of polls that did not work, for each connector that is on."""
    return [
        "Polls that failed",
        "  Health. A connector that fails often gets looked at.",
        *_by_connector(
            conn,
            settings,
            "SELECT c.connector, count(*) AS polls, count(*) FILTER (WHERE f.status <> 'ok') AS failed"
            ' FROM "fetch" f JOIN channel c ON c.id = f.channel_id GROUP BY c.connector',
            "no polls",
            lambda row: f"{row['failed']} of {row['polls']} ({row['failed'] / row['polls']:.1%})",
        ),
    ]


def _parsed(conn, settings) -> list[str]:
    """Items with no text and items with no published time, for each connector that is on."""
    return [
        "Items with no text, and items with no published time",
        "  How well the parsers read.",
        *_by_connector(
            conn,
            settings,
            "SELECT c.connector, count(DISTINCT i.id) AS items,"
            " count(DISTINCT i.id) FILTER (WHERE i.text IS NULL) AS no_text,"
            " count(DISTINCT i.id) FILTER (WHERE i.published_at IS NULL) AS no_time"
            " FROM item i JOIN sighting s ON s.item_id = i.id JOIN channel c ON c.id = s.channel_id"
            " GROUP BY c.connector",
            "no items",
            lambda row: f"{numbered(row['items'], 'item')}, {row['no_text']} with no text,"
            f" {row['no_time']} with no published time",
        ),
    ]
