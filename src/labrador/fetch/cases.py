"""The cases: what a case may read, and an item's time for its window.

A case is a test with a known answer. A step that runs on a case is given the items its
channels published inside its window, and this says when an item counts as published.
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from itertools import takewhile

from labrador.core.clock import waited
from labrador.core.keys import forms, item_key
from labrador.fetch.article import DAY_ZONES, as_read, as_written, stated

# What item_time reads of a stored item, for one item or for many.
TIMED = (
    "SELECT i.id, i.key, i.published_at, i.published_date_only, coalesce(length(i.text), 0) AS text_chars,"
    # An error beside a text says the text is only what the listing gave.
    " i.error IS NOT NULL AS in_place_of_text,"
    # The date its source's listing gave: a sitemap's, or a feed's date of the last change.
    " coalesce(i.record->'sitemap'->>'lastmod', i.record->'feed'->>'updated') AS listing_date, i.first_seen_at,"
    # The time GDELT first saw a press article, to the quarter hour, which is never before it was public.
    " i.record->'gdelt'->>'seen' AS index_seen,"
    # The feed's own words for the published time, when it came from a feed.
    " i.record->'feed'->>'published' AS feed_published,"
    # Whether the poll that stored it was not a first poll.
    " EXISTS (SELECT 1 FROM sighting s WHERE s.item_id = i.id AND s.seen_at = i.first_seen_at AND NOT s.first_poll)"
    " AS seen_live FROM item i"
)


def not_stored_yet(found) -> dict:
    """A thing a poll found and has not stored, as item_time reads a stored item. Nobody saw it before."""
    record = found.record or {}
    return {
        "key": found.key,
        "published_at": found.published_at,
        "published_date_only": found.published_date_only,
        "listing_date": (record.get("sitemap") or {}).get("lastmod") or (record.get("feed") or {}).get("updated"),
        "index_seen": (record.get("gdelt") or {}).get("seen"),
        "feed_published": (record.get("feed") or {}).get("published"),
        "first_seen_at": None,
        "seen_live": False,
    }


def item_time(item, given=None, zones=DAY_ZONES) -> tuple[datetime, str] | None:
    """An item's time for a window, and where it comes from. None when it has no time. See dated."""
    timed = dated(item, given, zones)
    return timed and timed[:2]


def dated(item, given=None, zones=DAY_ZONES) -> tuple[datetime, str, bool] | None:
    """An item's time for a window, where it comes from, and whether it is a date with no time. None when it has none.

    It is the first of these that the item has:
    1. The time the case itself gives for the event, as (time, whether it is a date alone).
    2. Its published time.
    3. For a press article, the time GDELT first saw it, which is never before it was public.
       Else the date its source's listing gave, such as a sitemap's. It is the day of the
       last change, so it can be later than the day the page went up, and never earlier.
    4. The time we first saw it, when the poll that stored it was not a first poll.

    A date with no time counts as the end of that day, so a window never holds an item
    before it was public.

    item has published_at, published_date_only, listing_date as its listing wrote it,
    first_seen_at, and seen_live.
    """
    if given:
        return end_of_day(*given), "given by the case", given[1]
    if item["published_at"]:
        # An item stored before today's rules on dates is read by them, from its feed's own words.
        published = as_read(item["published_at"], item["published_date_only"], item.get("feed_published"), zones)
        return end_of_day(*published), "its published time", published[1]
    # A press article that states no time of its own has the time GDELT first saw it, exact to its quarter hour.
    if item.get("index_seen"):
        return datetime.fromisoformat(item["index_seen"]), "the time GDELT first saw it", False
    listed = as_written(item["listing_date"] or "")
    if listed:
        try:
            listed_at = stated(listed, zones)
            return end_of_day(*listed_at), "the date its listing gave", listed_at[1]
        except OverflowError:
            # A date no calendar holds is no date.
            pass
    if item["seen_live"]:
        return item["first_seen_at"], "the time we first saw it", False
    return None


def end_of_day(time: datetime, date_only: bool) -> datetime:
    """A date with no time is kept as the first moment of its day. It counts as the last one.

    So an item dated the day before a window starts is outside it, and one dated the day
    a window ends is outside it too, unless the window runs to the end of that day.
    """
    return time + timedelta(days=1, microseconds=-1) if date_only else time


def given_by(event) -> tuple[datetime, bool] | None:
    """The time a case gives for an event's item, when fetch could not date it. None when the item's own time counts."""
    return (event["public_at"], event["date_only"]) if event["time_from"].lower().startswith("by hand") else None


@dataclass
class Window:
    """What a case may read: what its channels published from its start to its end."""

    # None when the window begins at the oldest item we hold.
    start: datetime | None
    end: datetime
    # The keys of the events the case names, each with the time the case gives for it, if it gives one.
    named: dict[str, tuple[datetime, bool] | None] = field(default_factory=dict)
    # The setting day_zones.
    zones: tuple[str, ...] = DAY_ZONES

    def holds(self, time: datetime) -> bool:
        return (self.start is None or time >= self.start) and time <= self.end

    def takes(self, key: str, item) -> bool:
        """Whether a poll for the case takes an item.

        It takes what lies inside the window. An item dated after the end is left to the
        regular polls. An item with no time may be from any day, so it is taken only when
        the case names it as an event. So the poll can't take a fresh find away from a
        regular poll, which alone can say that it saw the thing come out.
        """
        timed = item_time(item, self.named.get(key), self.zones)
        return self.holds(timed[0]) if timed else key in self.named


def window_of(case, events, zones=DAY_ZONES) -> Window:
    """The window of a case's row, with the events it names."""
    named = {}
    for event in events:
        for key in forms(item_key(event["address"])) if event["address"] else ():
            named[key] = given_by(event)
    return Window(case["starts_at"], case["ends_at"] or case["fact_at"], named, tuple(zones))


# What a pair of a case and a channel of its events is: polled over the case's whole window, still
# to read, or out of reach of a poll for a case.
DONE, WAITING, CANT = "done", "waiting", "can't"


def why_not_read(channel, on) -> str | None:
    """Why a poll for a case leaves this channel alone, or None when it reads it. on is the connectors that are on.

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


@dataclass
class Pair:
    """A case and one channel of its events, or a period and an X account: how far the polls for it
    have read the channel over its window."""

    # The case's number. None for a period's pair.
    case: int | None
    channel: dict
    window: Window
    # DONE, WAITING or CANT.
    state: str
    # Why it can't be done, or what it waits for. None when it is done.
    why: str | None = None
    # For a pair that waits: the end its next poll reads to. The window's end, or the oldest post
    # that a poll cut short by X's money reached.
    until: datetime | None = None
    # Its polls that failed since the last one that worked, its last polls in a row that worked and
    # left things to a later try, and when its last poll started.
    failures: int = 0
    left_in_a_row: int = 0
    last_at: datetime | None = None
    # A period's first and last day. None for a case's pair.
    period: tuple[date, date] | None = None


# What a pair reads of its polls.
POLLS = 'SELECT started_at, status, error, case_from, case_until, left_later FROM "fetch"'


def pairs(conn, settings) -> list[Pair]:
    """Each pair of a loaded case and a channel of its events, in the order of the cases and the channels.

    A pair is done when its polls for the case that worked have read the whole window. A poll
    reads from the window's end back to its start. One that X's money cut short read back to the
    oldest post it reached, and the next one reads on from there. A poll that failed read
    nothing. A poll that left things to a later try, such as an article whose page failed, read
    its window but not whole: the pair tries again, and after article_tries such polls in a row it
    gives up what is left, as a channel stores such an article without its text. A pair can't be
    done when a poll for a case can't read its channel, or when the case's window has no start.

    It is read from the polls' own rows, so a case loaded again, or a window that grew, is
    judged by what was read of the window it has now.

    A pair on X whose window lies inside a period that the polls for the periods read whole is
    done without a read: those polls hold every post of the account in it.
    """
    read_whole = {}
    for period in period_pairs(conn, settings) if settings.periods else []:
        if period.state == DONE and period.why is None:
            read_whole.setdefault(period.channel["id"], []).append(period)
    found = []
    for case in conn.execute('SELECT * FROM "case" ORDER BY id').fetchall():
        events = conn.execute("SELECT * FROM case_event WHERE case_id = %s ORDER BY id", (case["id"],)).fetchall()
        window = window_of(case, events, settings.day_zones)
        channels = conn.execute(
            "SELECT id, connector, via, address, paused, memory FROM channel WHERE id = ANY(%s) ORDER BY id",
            ([event["channel_id"] for event in events if event["channel_id"]],),
        ).fetchall()
        for channel in channels:
            why = why_not_read(channel, settings.connectors_on)
            if why is None and window.start is None:
                why = "the case's window has no start, so it begins at the oldest item we hold"
            if why:
                found.append(Pair(case["id"], channel, window, CANT, why))
                continue
            inside = [p for p in read_whole.get(channel["id"], []) if p.window.start <= window.start and window.end <= p.window.end]
            if inside:
                first, last = inside[0].period
                why = f"its window lies inside the period {first} to {last}, which the polls for the periods read whole"
                found.append(Pair(case["id"], channel, window, DONE, why))
                continue
            polls = conn.execute(
                POLLS + " WHERE case_id = %s AND channel_id = %s ORDER BY started_at", (case["id"], channel["id"])
            ).fetchall()
            found.append(_judged(Pair(case["id"], channel, window, WAITING), polls, settings))
    return found


def period_pairs(conn, settings) -> list[Pair]:
    """Each pair of a period in the setting periods and an X account we follow, the busiest account last.

    A pair is judged as a case's pair is, from the polls for the periods that read any of its
    period: see pairs. So a period that grows is read only where it grew. A listed company's
    account is left out, since step 3 follows it for its cases. The accounts that hold the fewest
    posts come first, so when the money runs short the busiest account is the one that waits.
    """
    channels = conn.execute(
        "SELECT c.id, c.connector, c.via, c.address, c.paused, c.memory FROM channel c"
        " LEFT JOIN org o ON o.id = c.org_id WHERE c.connector = 'x' AND o.kind IS DISTINCT FROM 'company'"
        " ORDER BY (SELECT count(*) FROM sighting s WHERE s.channel_id = c.id), c.id"
    ).fetchall()
    found = []
    for channel in channels:
        why = why_not_read(channel, settings.connectors_on)
        polls = conn.execute(POLLS + " WHERE for_period AND channel_id = %s ORDER BY started_at", (channel["id"],)).fetchall()
        for first, last in settings.periods:
            start = datetime.combine(first, time(), timezone.utc)
            window = Window(start, end_of_day(datetime.combine(last, time(), timezone.utc), True), zones=tuple(settings.day_zones))
            if why:
                found.append(Pair(None, channel, window, CANT, why, period=(first, last)))
                continue
            mine = [p for p in polls if p["case_from"] <= window.end and p["case_until"] >= window.start]
            found.append(_judged(Pair(None, channel, window, WAITING, period=(first, last)), mine, settings))
    return found


def _judged(pair: Pair, polls, settings) -> Pair:
    """The pair as its polls left it, oldest poll first: see pairs."""
    window = pair.window
    # How far back from the window's end the polls that worked whole have read it, with no gap.
    reached = window.end
    whole = (p for p in polls if p["status"] == "ok" and not p["left_later"])
    for poll in sorted(whole, key=lambda p: p["case_until"], reverse=True):
        if poll["case_until"] < reached:
            break
        reached = min(reached, poll["case_from"])
    if reached <= window.start:
        return replace(pair, state=DONE)
    # A poll whose new things all failed is failed too, and it left them as well.
    left = list(takewhile(lambda p: p["left_later"], reversed(polls)))
    if (tries := _tries(left, settings)) >= settings.article_tries:
        return replace(pair, state=DONE, why=f"its last {tries} polls each left things to a later try, the last: {left[0]['error']}")
    failed = list(takewhile(lambda p: p["status"] != "ok" and not p["left_later"], reversed(polls)))
    if left:
        why = f"its last poll left things to a later try: {left[0]['error']}"
    elif failed:
        why = f"its last poll failed: {failed[0]['error']}"
    elif reached < window.end:
        why = f"X's money ran out, and its polls have read back to {reached:%Y-%m-%d %H:%M UTC}"
    elif polls:
        why = "its window reaches further than its polls read"
    else:
        why = "not polled yet"
    last = polls[-1]["started_at"] if polls else None
    return replace(pair, state=WAITING, why=why, until=reached, failures=len(failed), left_in_a_row=len(left), last_at=last)


def _tries(left, settings) -> int:
    """How many tries polls that left things to a later try made, newest first in left. As for a
    channel's article, a poll counts as a try only when article_try_every_hours have passed since the
    last one that counted, so runs by hand can't use the tries up in an afternoon."""
    tries, last = 0, None
    for poll in reversed(left):
        if last is None or waited(last, poll["started_at"], timedelta(hours=settings.article_try_every_hours), settings.run_every_hours):
            tries, last = tries + 1, poll["started_at"]
    return tries
