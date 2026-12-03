"""The evaluation of fetch: the numbers a person reads. It changes nothing in the database."""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row

from labrador.fetch.article import as_read
from labrador.fetch.cases import DONE, TIMED, Pair, Window, given_by, item_time, pairs, period_pairs, window_of
from labrador.core.clock import Clock
from labrador.fetch.connectors import web, web_feed
from labrador.fetch.connectors.x import POST_KEY
from labrador.fetch.http import FetchError, Fetcher
from labrador.core.keys import forms, item_key
from labrador.fetch.poll import NothingFound, Poll
from labrador.ops.status import numbered, plain

# The hosts of the addresses that a connector's items have. A channel of these connectors
# is a name at its source, and not an address.
READS = {
    "openalex": ("arxiv.org", "doi.org", "openalex.org"),
    "github": ("github.com",),
    "huggingface": ("huggingface.co",),
    "x": ("x.com", "twitter.com"),
}
# Keys that GitHub and Hugging Face spell in their own case, while their addresses read in any.
ANY_CASE = ("gh:", "hf:")
# Keys of things dated by when they were made, which can be long before they were made public.
DATED_BY_MAKING = ("gh:repo:", "hf:")
# The world's time zones reach from 12 hours behind UTC to 14 hours ahead of it.
BEHIND, AHEAD = timedelta(hours=12), timedelta(hours=14)


def report(dsn: str, settings, *, clock=None, transport=None) -> str:
    """The numbers of the evaluation as text, each with a line that says what it tells us.

    The feeds are read now, under the request rules.
    """
    clock = clock or Clock()
    now = clock.now()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.read_only = True
        conn.execute("SET TIME ZONE 'UTC'")
        known_lines, known_facts = _known(conn, settings, now)
        case_blocks, case_facts = _cases(conn, settings)
        sections = [
            _canonical(known_facts, case_facts),
            known_lines,
            _feeds(conn, settings, now, Fetcher(settings, clock, transport)),
            _second_polls(conn, settings),
            _gaps(conn, settings),
            _failed_polls(conn, settings),
            _parsed(conn, settings),
            _runs(conn, settings, now),
            _x_spend(conn),
            *([periods] if (periods := _periods(conn, settings)) else []),
            *case_blocks,
        ]
    return "\n\n".join("\n".join(plain(line) for line in lines) for lines in sections)


def _when(time) -> str:
    return f"{time:%Y-%m-%d %H:%M} UTC"


def _hours(time: timedelta) -> str:
    return f"{time.total_seconds() / 3600:.1f} hours"


def _site(address: str) -> str:
    """The host of an address. As in the request rules, www.lab.example and lab.example are one host."""
    return (urlsplit(address).hostname or "").removeprefix("www.")


def _entries(n: int) -> str:
    return "1 entry" if n == 1 else f"{n} entries"


def _starts(day: date) -> datetime:
    """The first moment of a date of the list, in the zone furthest ahead."""
    return datetime.combine(day, time(), timezone.utc) - AHEAD


def _ends(day: date) -> datetime:
    """The first moment after a date of the list, in the zone furthest behind."""
    return datetime.combine(day, time(), timezone.utc) + timedelta(days=1) + BEHIND


def _on(published: datetime, date_only: bool, day: date) -> bool:
    """Whether a published time falls on a date of the list.

    The list's dates name no time zone, so the date in any zone counts. A published date
    with no time has no zone either, and must be the same date.
    """
    if date_only:
        return published.date() == day
    return _starts(day) <= published < _ends(day)


def _stored(conn, keys: list[str]):
    """The stored item of the first of these keys that has one, in the order of the keys."""
    loose = [key.lower() for key in keys if key.startswith(ANY_CASE)]
    rows = conn.execute(
        TIMED + " WHERE i.key = ANY(%s) OR lower(i.key) = ANY(%s)",
        ([form for key in keys for form in forms(key)], loose),
    ).fetchall()
    as_stored = {row["key"]: row for row in rows}
    in_any_case = {row["key"].lower(): row for row in rows if row["key"].startswith(ANY_CASE)}
    for key in keys:
        for form in forms(key):
            if form in as_stored:
                return as_stored[form]
        if key.lower() in in_any_case:
            return in_any_case[key.lower()]
    return None


def _known(conn, settings, now) -> tuple[list[str], dict]:
    """Known events found, and for each miss what the data shows.

    Also what the canonical test reads: the events found and missed among those a source we
    follow lists, why a found one's date is not the list's, and what fetch can't reach.
    """
    facts = {"found": [], "missed": [], "cant": [], "why_not": [], "looked_up": []}
    # The first-poll window reaches back from the first poll this environment made.
    first = conn.execute('SELECT min(started_at) AS at FROM "fetch"').fetchone()["at"] or now
    window = (first - timedelta(days=settings.first_poll_days)).date()
    # X's first poll reaches back as far as its own setting, from the first regular poll of X made here.
    x_first = conn.execute(
        'SELECT min(f.started_at) AS at FROM "fetch" f JOIN channel c ON c.id = f.channel_id'
        " WHERE c.connector = 'x' AND f.case_from IS NULL"
    ).fetchone()["at"]
    x_window = x_first and (x_first - timedelta(days=settings.x_first_poll_days)).date()
    sites = Counter()
    for channel in conn.execute(
        "SELECT connector, address FROM channel WHERE NOT paused AND connector = ANY(%s)", (settings.connectors_on,)
    ):
        sites.update(READS.get(channel["connector"]) or [_site(channel["address"])])
    events = conn.execute("SELECT * FROM known_item ORDER BY id").fetchall()
    right, missed, other_date, no_date = 0, [], [], []
    for event in events:
        addresses = [a for a in [event["primary_address"], *event["other_addresses"]] if a]
        # The key the item has, whichever connector finds it. The primary source comes
        # first, then the other addresses in their order.
        keys = [item_key(address) for address in addresses]
        day = event["date"]
        name = f'{event["list"]} {event["event"]}, {day or "no date"}, "{event["title"]}".'
        item = _stored(conn, keys)
        if not item and event["out_of_reach"]:
            # A person decided that fetch can't reach it, and the list says why.
            missed.append(f"{name} {event['out_of_reach'].rstrip('.')}.")
            facts["cant"].append(missed[-1])
            continue
        if item:
            facts["found"].append(name)
            if _looked_up(conn, item["id"]):
                facts["looked_up"].append(f'{event["list"]} {event["event"]}')
            # An item stored before today's rules on dates is read by them, from its feed's own words.
            published, date_only = as_read(
                item["published_at"], item["published_date_only"], item["feed_published"], settings.day_zones
            )
            if not day:
                no_date.append(f"{name} The list gives no date.")
                facts["why_not"].append(no_date[-1])
            elif not published:
                no_date.append(f"{name} Stored with no published time.")
                facts["why_not"].append(f"{no_date[-1]} {_why_no_time(item)}")
            elif _on(published, date_only, day):
                right += 1
            else:
                stated = published.date() if date_only else _when(published)
                other_date.append(f"{name} Stored as published {stated}.")
                facts["why_not"].append(f"{name} Stored as published {stated}, {_stated_by(conn, item, date_only)}.")
            continue
        # A watched page's items are keyed by the page and the time we saw each change.
        # Its first poll stores the page as it stood, which is no find of any event.
        changes = conn.execute(
            "SELECT i.first_seen_at,"
            " EXISTS (SELECT 1 FROM sighting s WHERE s.item_id = i.id AND s.first_poll) AS first_poll"
            " FROM item i WHERE split_part(i.key, '#', 1) = ANY(%s) AND i.key LIKE '%%#%%' ORDER BY i.first_seen_at",
            ([form for key in keys for form in forms(key)],),
        ).fetchall()
        if changes:
            polled = changes[0]["first_seen_at"].date()
            # The first change we saw on or after the event's date. It is the event's when it
            # came within one read of the page after that date. A later one is another change.
            later = [
                c["first_seen_at"]
                for c in changes
                if not c["first_poll"] and (not day or c["first_seen_at"] >= _starts(day))
            ]
            if not day:
                why = "The list gives no date, so no change to it can be told to be the event."
            elif _ends(day) <= changes[0]["first_seen_at"]:
                # The date had ended everywhere before the page was first read.
                why = "A watched page has no past before its first poll."
            elif later and later[0] < _ends(day) + timedelta(days=settings.read_every_days.page):
                no_date.append(
                    f"{name} A change to a watched page, first seen {later[0].date()}."
                    " A watched page gives no published time."
                )
                facts["found"].append(name)
                facts["why_not"].append(no_date[-1])
                continue
            elif later:
                why = (
                    f"The first change stored after the event's date was seen on {later[0].date()},"
                    " more than one read interval after it."
                )
            else:
                why = "No change to it was stored on or after the event's date."
            missed.append(f"{name} Its address is a watched page, first polled {polled}. {why}")
            facts["cant" if why == "A watched page has no past before its first poll." else "missed"].append(missed[-1])
        elif not addresses:
            missed.append(f"{name} The list gives no address.")
            facts["cant"].append(missed[-1])
        else:
            hosts = dict.fromkeys(_site(address) for address in addresses)
            on = ", ".join(f"{sites[host] or 'none'} on {host}" for host in hosts)
            line = f"{name} Channels that are on: {on}."
            on_x = [key for key in keys if key.startswith(POST_KEY)]
            if day:
                if len(on_x) < len(keys):
                    where = "Older than" if day < window else "Inside"
                    line += f" {where} the first-poll window, which reaches back to {window} from the first poll made here."
                if on_x and not x_window:
                    line += " X has not been polled here."
                elif on_x:
                    where = "Older than" if day < x_window else "Inside"
                    line += f" {where} X's first poll, which reaches back to {x_window} from the first poll of X made here."
            missed.append(line)
            if any(sites[host] for host in hosts):
                facts["missed"].append(line)
            else:
                facts["cant"].append(f"{name} On no source we follow: {', '.join(hosts)}.")
    lines = [
        f"Known events found: {right + len(other_date) + len(no_date)} of {len(events)},"
        f" {right} with the right published date",
        "  Whether we catch what we know matters. Every miss gets a reason.",
        "  A published time is right when it falls on the list's date in some time zone.",
    ]
    for title, group in (
        ("Missed", missed),
        ("Found with another published date", other_date),
        ("Found with no date to compare", no_date),
    ):
        if group:
            lines += [f"  {title}:", *(f"    {line}" for line in group)]
    return lines, facts


# How a poll's note names the entries its feed listed only after the date they carry.
LATE = " the feed lists only after the date"


def _late_in(note) -> list[str]:
    """The addresses a poll's note names as listed only after the date they carry."""
    for part in (note or "").split(". "):
        if LATE in part:
            return part.split(": ", 1)[1].split(", ")
    return []


def _waits(note) -> bool:
    """Whether a poll's note says things failed or wait. A note that only names late entries does not."""
    return any(part and LATE not in part for part in (note or "").split(". "))


def _looked_up(conn, item_id) -> bool:
    """Whether a lookup of posts by their ids stored the item."""
    return conn.execute(
        'SELECT EXISTS (SELECT 1 FROM sighting s JOIN "fetch" f ON f.channel_id = s.channel_id AND f.ended_at = s.seen_at'
        " WHERE s.item_id = %s AND f.looked_up) AS by_lookup",
        (item_id,),
    ).fetchone()["by_lookup"]


def _stated_by(conn, item, date_only) -> str:
    """Where an item's published time comes from, in words."""
    what = "date" if date_only else "time"
    key = item["key"]
    for start, source in ((POST_KEY, "X"), ("gh:", "GitHub"), ("hf:", "Hugging Face")):
        if key.startswith(start):
            return f"the {what} {source} gives"
    if not key.startswith("http"):
        return f"the {what} OpenAlex gives"
    record = conn.execute("SELECT record FROM item WHERE id = %s", (item["id"],)).fetchone()["record"]
    return f"the {what} its feed gives" if (record.get("feed") or {}).get("published") else f"the {what} its page states"


def _why_no_time(item) -> str:
    """Why a stored item has no published time, from what fetch stored of it."""
    if item["in_place_of_text"]:
        none = "Its page could not be read, and its listing gave no published time"
    else:
        none = "Fetch found none in its feed or in its page's markup"
    if item["listing_date"]:
        return f"{none}. Its listing gives only its last change, {item['listing_date']}."
    return f"{none}."


def _wrong_time(conn, event, held, by_hand, settings) -> str | None:
    """Why a held event's item has another time than the case gives for it, or None when it has the right one.

    A time the case gives by hand is the item's. A date is right in any time zone, as for the known
    items. A time is right to the minute.
    """
    if by_hand:
        return None
    published, date_only = as_read(
        held["published_at"], held["published_date_only"], held["feed_published"], settings.day_zones
    )
    if not published:
        return f"Its item has no published time. {_why_no_time(held)}"
    if event["date_only"] or date_only:
        right = _on(published, date_only, event["public_at"].date())
    else:
        right = abs(published - event["public_at"]) <= timedelta(minutes=1)
    if right:
        return None
    stated = published.date() if date_only else _when(published)
    return f"Its item's time is {stated}, {_stated_by(conn, held, date_only)}."


def _canonical(known, cases) -> list[str]:
    """The canonical test of cases.md, one line each, with the misses named, and what fetch can't reach."""
    on_a_source = cases["ready"] + len(cases["not"])
    reachable = len(known["found"]) + len(known["missed"])
    right = len(known["found"]) - len(known["why_not"])
    lines = [
        f"Pairs of a case and a channel of its events, polled over the case's whole window:"
        f" {cases['pairs'] - len(cases['pairs_not'])} of {cases['pairs']}",
        *(["  Not done:", *(f"    {line}" for line in cases["pairs_not"])] if cases["pairs_not"] else []),
        f"Events of the cases on a source we follow, held with their text and a time inside their window:"
        f" {cases['ready']} of {on_a_source}",
        *(["  Not held:", *(f"    {line}" for line in cases["not"])] if cases["not"] else []),
        f"Their items with the right time: {cases['ready'] - len(cases['time_why'])} of {cases['ready']}",
        *(["  Why not:", *(f"    {line}" for line in cases["time_why"])] if cases["time_why"] else []),
        f"Known items that a source we follow lists, found: {len(known['found'])} of {reachable}",
        *(["  Missed:", *(f"    {line}" for line in known["missed"])] if known["missed"] else []),
        *([f"  Found by a lookup of their ids on X: {', '.join(known['looked_up'])}."] if known["looked_up"] else []),
        f"Found known items with the right date: {right} of {len(known['found'])}",
        *(["  Why not:", *(f"    {line}" for line in known["why_not"])] if known["why_not"] else []),
    ]
    if cases["cant"] or known["cant"]:
        lines += ["What fetch can't reach, by name. It is no failure:", *(f"    {line}" for line in cases["cant"] + known["cant"])]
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
            entries, _ = web_feed.listed(poll)
        except (FetchError, NothingFound) as error:
            lines.append(f"  {channel['address']}: could not be read. {error}")
            continue
        last_ok = channel["last_ok_at"]
        if not last_ok:
            n = len(entries)
            lines.append(
                f"  {channel['address']}: no poll of it has worked yet,"
                f" so its {_entries(n)} {'is' if n == 1 else 'are'} not counted"
            )
            continue
        # An entry with no published time can't be said to be of the last hours.
        dated = {key: one for key, one in entries.items() if one.published}
        stored = {row["key"] for row in conn.execute("SELECT key FROM item WHERE key = ANY(%s)", (list(dated),))}
        waiting = channel["memory"].get("failed", {})
        missing, since = [], 0
        for key, one in dated.items():
            if key in stored:
                continue
            # No poll has had the chance to find it yet. A date with no time may be any hour
            # of its day in any zone, so it counts until that day has ended everywhere.
            if (_ends(one.published.date()) if one.date_only else one.published) > last_ok:
                since += 1
                continue
            waits = ". It waits for another try" if key in waiting else ""
            missing.append(f"    Missing {one.address}, published {_when(one.published)}{waits}")
        published = len(dated) - since
        total_published += published
        total_stored += len(stored)
        lines += [f"  {channel['address']}: {published} published, {len(stored)} stored", *missing]
        left_out = [
            f"{n} {what}"
            for n, what in (
                (since, "published since the last poll that worked"),
                (len(entries) - len(dated), "with no published time"),
            )
            if n
        ]
        if left_out:
            lines.append(f"    Not counted: {', '.join(left_out)}")
    return [
        f"Feeds over the last {hours:g} hours: {_entries(total_published)} published, {total_stored} stored",
        "  Gaps. Any difference is a bug.",
        *lines,
    ]


def _second_polls(conn, settings) -> list[str]:
    """What a later poll added though the poll before it could have seen it.

    Every poll after a channel's first reads the channel's window again. So an item such
    a poll adds, published before the last poll before it that worked started, is one that
    poll should have found. A poll that failed read nothing, so it does not count.
    """
    again = conn.execute(
        # A poll for a case is no part of a channel's regular polls, here and below.
        'SELECT count(*) AS n FROM "fetch" f WHERE f.status = \'ok\' AND f.case_from IS NULL AND EXISTS'
        ' (SELECT 1 FROM "fetch" b WHERE b.channel_id = f.channel_id AND b.status = \'ok\' AND b.case_from IS NULL'
        " AND b.id < f.id)"
    ).fetchone()["n"]
    added = conn.execute(
        "SELECT c.connector, c.address AS channel, i.address, i.published_at, i.first_seen_at,"
        " before.started_at, before.error AS note, i.record->'feed'->>'published' AS feed_published,"
        # The note of the poll that stored it.
        ' (SELECT error FROM "fetch" WHERE channel_id = s.channel_id AND ended_at = s.seen_at LIMIT 1) AS stored_note'
        " FROM item i"
        # The sighting made by the poll that added the item.
        " JOIN sighting s ON s.item_id = i.id AND s.seen_at = i.first_seen_at"
        " JOIN channel c ON c.id = s.channel_id"
        ' CROSS JOIN LATERAL (SELECT started_at, error FROM "fetch"'
        "     WHERE channel_id = s.channel_id AND status = 'ok' AND case_from IS NULL AND ended_at < i.first_seen_at"
        "     ORDER BY started_at DESC LIMIT 1) before"
        # An item that waited since a first poll was found on that poll.
        " WHERE NOT s.first_poll AND i.published_at < before.started_at"
        " AND NOT i.published_date_only AND NOT i.key LIKE ANY(%s)"
        " ORDER BY i.first_seen_at, i.key",
        ([f"{start}%" for start in DATED_BY_MAKING],),
    ).fetchall()
    # A poll that worked and left a note had things that failed or wait. What the next
    # poll adds then may be what it read on a later try. The note says how many waited,
    # and not which, so these are shown with it and a person compares the two.
    # An item stored before today's rules on dates is read by them, from its feed's own words. A
    # date with no time does not say when a poll could first see it.
    added = [row for row in added if not as_read(row["published_at"], False, row["feed_published"], settings.day_zones)[1]]
    # A feed can put up an entry dated before the poll that last read it. The poll that stored it
    # says so in its note, and such an item is no poll's miss.
    late = [row for row in added if row["address"] in _late_in(row["stored_note"])]
    counted = [row for row in added if not _waits(row["note"]) and row not in late]
    waited = [row for row in added if _waits(row["note"]) and row not in late]
    channels = conn.execute(
        "SELECT count(*) AS is_on, count(*) FILTER (WHERE worked = 0) AS none,"
        " count(*) FILTER (WHERE worked < 2) AS no_second"
        ' FROM (SELECT (SELECT count(*) FROM "fetch" f WHERE f.channel_id = c.id AND f.status = \'ok\''
        "        AND f.case_from IS NULL) AS worked"
        "       FROM channel c WHERE NOT c.paused AND c.connector = ANY(%s)) c",
        (settings.connectors_on,),
    ).fetchone()
    pairs = conn.execute(
        "SELECT a.key AS with_www, b.key AS without FROM item a"
        " JOIN item b ON b.key = 'https://' || substr(a.key, length('https://www.') + 1)"
        " WHERE a.key LIKE 'https://www.%' ORDER BY a.key"
    ).fetchall()

    def line(row) -> str:
        return (
            f"    {row['connector']} {row['channel']}: {row['address']}, published {_when(row['published_at'])},"
            f" first seen {_when(row['first_seen_at'])}."
            f" The last poll before it that worked started {_when(row['started_at'])}."
            + (f" Its note: {row['note']}" if row["note"] else "")
        )

    lines = [
        f"Items added by a second poll of the same window: {len(counted)}",
        "  Duplicates. Anything above zero is a bug.",
        f"  Channels that are on: {channels['is_on']}. With no poll that worked yet: {channels['none']}."
        f" With no second poll that worked yet: {channels['no_second']}.",
    ]
    if again:
        lines += [
            f"  Every poll after a channel's first reads its window again. There have been {again}.",
            "  Counted is what such a poll added though it was published before the last poll before it"
            " that worked started.",
            *map(line, counted),
        ]
        if waited:
            lines += [
                f"  Not counted, {numbered(len(waited), 'item')} added after a poll that left things failing"
                " or waiting. That poll's note says how many:",
                *map(line, waited),
            ]
        if late:
            one = len(late) == 1
            lines += [
                f"  Not counted, {numbered(len(late), 'item')} {'its' if one else 'their'} feed listed only after"
                f" the date {'it carries' if one else 'they carry'}:",
                *map(line, late),
            ]
        lines.append(
            "  Not counted either: an item whose date does not say when a poll could first see it. That is a date"
            " with no time, a repository or a model, which is dated by when it was made, and an item with no date."
        )
    else:
        lines.append("  No channel has had a second poll that worked yet, so the zero says nothing so far.")
    return [
        *lines,
        f"  Stored under two keys that differ only by www.: {len(pairs)}",
        *(f"    {pair['with_www']} and {pair['without']}" for pair in pairs),
    ]


def _by_connector(conn, settings, sql: str, nothing: str, line) -> list[str]:
    """One line for each connector that is on: line(row) from its row of the query, or nothing."""
    found = {row["connector"]: row for row in conn.execute(sql)}
    return [f"  {c}: {line(found[c]) if c in found else nothing}" for c in settings.connectors_on]


def _gaps(conn, settings) -> list[str]:
    """How late we are, for each connector that is on, on items found after a first poll.

    An item is live when the poll that added it was not a first poll. A published date
    with no time is counted from the start of that day in UTC, and by itself. A repository
    or a model is dated by when it was made, which says nothing of how late we are.
    """
    found = {
        (row["connector"], row["kind"]): row
        for row in conn.execute(
            "SELECT c.connector,"
            " CASE WHEN i.published_at IS NULL THEN 'undated' WHEN i.key LIKE ANY(%s) THEN 'made'"
            "      WHEN i.published_date_only THEN 'dated' ELSE 'timed' END AS kind,"
            " count(*) AS n,"
            " percentile_cont(0.5) WITHIN GROUP (ORDER BY i.first_seen_at - i.published_at) AS median,"
            " max(i.first_seen_at - i.published_at) AS largest"
            " FROM item i"
            # The sighting made by the poll that added the item.
            " JOIN sighting s ON s.item_id = i.id AND s.seen_at = i.first_seen_at"
            " JOIN channel c ON c.id = s.channel_id"
            " WHERE NOT s.first_poll"
            " GROUP BY 1, 2",
            ([f"{start}%" for start in DATED_BY_MAKING],),
        )
    }

    def gap(connector: str, kind: str, words: str) -> str | None:
        row = found.get((connector, kind))
        if not row:
            return None
        interval = timedelta(days=getattr(settings.read_every_days, connector))
        over = f", which is over the read interval of {_hours(interval)}" if row["median"] > interval else ""
        return (
            f"{numbered(row['n'], 'item')}{words} median {_hours(row['median'])}{over},"
            f" largest {_hours(row['largest'])}"
        )

    def line(connector: str) -> str:
        made, undated = found.get((connector, "made")), found.get((connector, "undated"))
        parts = [
            gap(connector, "timed", ","),
            gap(connector, "dated", " with a date and no time, from the start of that day"),
            made
            and f"{numbered(made['n'], 'item')} dated by when {'it was' if made['n'] == 1 else 'they were'} made,"
            " not published",
            undated and f"{numbered(undated['n'], 'item')} with no published time",
        ]
        return ". ".join(part for part in parts if part) or "no live items"

    return [
        "Gap from published to first seen, on live items",
        "  How late we are. A median over one read interval gets looked at.",
        *(f"  {connector}: {line(connector)}" for connector in settings.connectors_on),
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
            ' FROM "fetch" f JOIN channel c ON c.id = f.channel_id WHERE f.case_from IS NULL GROUP BY c.connector',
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
            " count(DISTINCT i.id) FILTER (WHERE i.text IS NULL OR i.text = '') AS no_text,"
            # An error beside a text says the text is only what the listing gave.
            " count(DISTINCT i.id) FILTER (WHERE i.text <> '' AND i.error IS NOT NULL) AS summary,"
            " count(DISTINCT i.id) FILTER (WHERE i.published_at IS NULL) AS no_time"
            " FROM item i JOIN sighting s ON s.item_id = i.id JOIN channel c ON c.id = s.channel_id"
            " GROUP BY c.connector",
            "no items",
            lambda row: f"{numbered(row['items'], 'item')}, {row['no_text']} with no text,"
            f" {row['summary']} with only its listing's summary, {row['no_time']} with no published time",
        ),
    ]


def _runs(conn, settings, now) -> list[str]:
    """The runs of the last hours: who started them, and the longest time the timer started none.

    That time ends at a start by the timer inside those hours, or now.
    """
    hours = settings.evaluate_feed_hours
    runs = conn.execute(
        "SELECT count(*) FILTER (WHERE started_by = 'timer') AS timer,"
        " count(*) FILTER (WHERE started_by = 'person') AS person,"
        " count(*) FILTER (WHERE ended_at IS NULL) AS unfinished,"
        " max(gap) FILTER (WHERE started_by = 'timer') AS longest,"
        " max(started_at) FILTER (WHERE started_by = 'timer') AS last"
        # The time before a run reaches back to the start before it, also when that one is older than the hours.
        " FROM (SELECT *, started_at - lag(started_at) OVER (PARTITION BY started_by ORDER BY started_at) AS gap"
        "       FROM run) r WHERE started_at >= %s",
        (now - timedelta(hours=hours),),
    ).fetchone()
    if runs["timer"]:
        longest = max(runs["longest"] or timedelta(0), now - runs["last"])
        between = f"The longest time with no start by the timer: {_hours(longest)}."
    else:
        between = "The timer has started no run in that time."
    unfinished = runs["unfinished"]
    not_done = f" {numbered(unfinished, 'run')} {'has' if unfinished == 1 else 'have'} not finished." if unfinished else ""
    return [
        f"Runs over the last {hours:g} hours: {runs['timer']} started by the timer, {runs['person']} by a person",
        f"  Whether the timer runs with no help. {between}{not_done}",
    ]


@dataclass
class CaseView:
    """One case as the evaluation reads it. Its block of text, and the status page's view of it, come from here."""

    case: dict
    window: Window
    # Each event, with the line that says what we hold of it, and the id of its held item if there is one.
    events: list[tuple[dict, str, int | None]]
    # The items its window holds: each item's id, its time and where the time comes from, newest first.
    items: list[tuple[int, datetime, str]]
    pairs: list[Pair]
    # Its events on a source we follow, and those of them held with their text and a time inside the window.
    on_source: int
    held: int
    can_run: str
    # Its window, and what it must name, as the block says them.
    window_said: str
    must_said: str
    # The block of text in the evaluation.
    lines: list[str]


def _cases(conn, settings) -> tuple[list[list[str]], dict]:
    """One block for each case, and what the canonical test reads of them."""
    views, facts = case_views(conn, settings)
    return [view.lines for view in views], facts


def case_views(conn, settings) -> tuple[list[CaseView], dict]:
    """Each case: what we hold of its events, what its window holds, its pairs, and whether it can run.

    A case can run when it has an event on a channel that is on, and each such event is
    held through that channel, as an item with its text and a time inside the window.
    """
    views, facts = [], {"ready": 0, "not": [], "cant": [], "time_why": [], "pairs": 0, "pairs_not": []}
    # Each pair of a case and a channel of its events, by case: how far the polls for the case read it.
    by_case = {}
    for pair in pairs(conn, settings):
        by_case.setdefault(pair.case, []).append(pair)
    for case in conn.execute('SELECT * FROM "case" ORDER BY id').fetchall():
        not_before = len(facts["not"])
        events = conn.execute(
            "SELECT e.*, c.connector, c.address AS channel, c.paused FROM case_event e"
            " LEFT JOIN channel c ON c.id = e.channel_id WHERE e.case_id = %s ORDER BY e.id",
            (case["id"],),
        ).fetchall()
        # The channels of a case are the channels of its events.
        channels = sorted({event["channel_id"] for event in events if event["channel_id"]})
        window = window_of(case, events, settings.day_zones)
        start, inside = window.start, window.holds
        lines, ours, ready, given, seen = [], 0, 0, {}, []
        for event in events:
            when = f"{event['public_at']:%Y-%m-%d}" if event["date_only"] else _when(event["public_at"])
            lines.append(f"    {when}. {event['what']}")
            named = f'Case {case["id"]}, {when}, "{event["what"]}".'
            was_ready = ready
            held = _stored(conn, [item_key(event["address"])]) if event["address"] else None
            # The line that will say what we hold of it, and its held item.
            seen.append((event, len(lines), held["id"] if held else None))
            # The time the case gives is the one to use when fetch could not date the item.
            by_hand = given_by(event)
            if held and by_hand:
                given[held["id"]] = by_hand
            if not event["channel_id"]:
                lines.append("      No channel.")
                facts["cant"].append(f"{named} On no source we follow.")
                continue
            name = f"{event['connector']} {event['channel']}"
            if event["paused"]:
                off = f"Its channel, {name}, is paused."
            elif event["connector"] not in settings.connectors_on:
                off = f"Its channel, {name}, reads {event['connector']}, which is switched off in the settings."
            else:
                off = None
                ours += 1
            if not held:
                lines.append("      Not held." + (f" {off}" if off else ""))
                facts["not"].append(f"{named} {lines[-1].strip()}")
                continue
            # The system reads only what the case's channels published, so the channel must have found it.
            if not off and not conn.execute(
                "SELECT 1 FROM sighting WHERE item_id = %s AND channel_id = %s", (held["id"], event["channel_id"])
            ).fetchone():
                lines.append(f"      Held through another channel, not through its own, {name}.")
                facts["not"].append(f"{named} {lines[-1].strip()}")
                continue
            if not held["text_chars"]:
                text = "with no text"
            elif held["in_place_of_text"]:
                text = "with only its listing's summary"
            else:
                text = f"with {held['text_chars']:,} characters of text"
            timed = item_time(held, by_hand, settings.day_zones)
            if timed:
                where = "Inside the window." if inside(timed[0]) else "Outside the window."
                time = f"Its time is {_when(timed[0])}, {timed[1]}. {where}"
            else:
                time = "It has no time."
            lines.append(f"      Held, {text}. {time}" + (f" {off}" if off else ""))
            has_text = held["text_chars"] and not held["in_place_of_text"]
            ready += bool(not off and has_text and timed and inside(timed[0]))
            if ready > was_ready:
                facts["ready"] += 1
                if why := _wrong_time(conn, event, held, by_hand, settings):
                    facts["time_why"].append(f"{named} {why}")
            else:
                facts["not"].append(f"{named} {lines[-1].strip()}")
        in_window = sorted(
            (
                (item["id"], *timed)
                for item in conn.execute(
                    TIMED + " WHERE EXISTS (SELECT 1 FROM sighting s WHERE s.item_id = i.id AND s.channel_id = ANY(%s))",
                    (channels,),
                )
                if (timed := item_time(item, given.get(item["id"]), settings.day_zones)) and inside(timed[0])
            ),
            key=lambda found: (found[1], found[0]),
            reverse=True,
        )
        event_lines = [(event, lines[at].strip(), held_id) for event, at, held_id in seen]
        if not ours:
            can_run = "no. It has no channel." if not channels else "no. None of its channels is on."
        elif ready == ours:
            can_run = "yes."
        else:
            missing = ours - ready
            can_run = (
                f"no. {missing} of its {numbered(ours, 'event')} on channels that are on"
                f" {'is' if missing == 1 else 'are'} not ready."
            )
        mine = by_case.get(case["id"], [])
        done = sum(pair.state == DONE for pair in mine)
        states = [
            f"{pair.channel['connector']} {pair.channel['address']}: {pair.state}" + (f", {pair.why}." if pair.why else ".")
            for pair in mine
        ]
        facts["pairs"] += len(mine)
        facts["pairs_not"] += [f"Case {case['id']}, {said}" for pair, said in zip(mine, states) if pair.state != DONE]
        opens = "from the oldest item we hold" if start is None else _when(start)
        closes = _when(window.end) + ("" if case["ends_at"] else ", the time of the fact")
        must = f"It must name: {' | '.join(case['must_name'])}." if case["must_name"] else "What it must name is left to a person."
        on_source = ready + len(facts["not"]) - not_before
        block = [
            f"Case {case['id']}: {case['title']}",
            f"  The window: {opens} to {closes}. {must}",
            "  Its events:",
            *lines,
            f"  Items in the window: {len(in_window)}.",
            f"  Events on a source we follow, held: {ready} of {on_source}.",
            f"  Pairs of the case and a channel, polled over its whole window: {done} of {len(mine)}.",
            *(f"    {said}" for said in states),
            f"  Can run: {can_run}",
        ]
        views.append(
            CaseView(case, window, event_lines, in_window, mine, on_source, ready, can_run, f"{opens} to {closes}", must, block)
        )
    return views, facts


def _periods(conn, settings) -> list[str]:
    """How far the reads of X over step 3's periods have got, and the pairs not done or given up. Nothing
    when there is no period."""
    if not settings.periods:
        return []
    found = period_pairs(conn, settings)
    spent = conn.execute('SELECT coalesce(sum(cost), 0) AS usd FROM "fetch" WHERE for_period').fetchone()["usd"]
    lines = [
        f"X over the periods, each account read once over each: {sum(p.state == DONE for p in found)} of"
        f" {len(found)} pairs done. ${spent:.2f} of ${settings.x_periods_budget_usd:.2f} spent."
    ]
    for period in settings.periods:
        mine = [pair for pair in found if pair.period == period]
        lines.append(f"  {period[0]} to {period[1]}: {sum(p.state == DONE for p in mine)} of {len(mine)}.")
        lines += [
            f"    {pair.channel['connector']} {pair.channel['address']}: {pair.state}, {pair.why}."
            for pair in mine if pair.why
        ]
    return lines


def _x_spend(conn) -> list[str]:
    """What X cost, by the count each poll and each look-up of held posts kept."""
    spent = conn.execute(
        'SELECT coalesce(sum(f.cost), 0) AS usd, count(*) AS polls FROM "fetch" f'
        " JOIN channel c ON c.id = f.channel_id WHERE c.connector = 'x'"
    ).fetchone()
    looked = conn.execute("SELECT coalesce(sum(cost), 0) AS usd, count(*) AS n FROM x_lookup").fetchone()
    return [
        f"X spend, by our own count: ${spent['usd'] + looked['usd']:.2f}:"
        f" ${spent['usd']:.2f} over {numbered(spent['polls'], 'poll')}"
        f" and ${looked['usd']:.2f} over {numbered(looked['n'], 'look-up')} of held posts",
        "  What X cost. X's own count is in its console, and at /2/usage/credits.",
    ]
