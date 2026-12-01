"""The cases: what a case may read, and an item's time for its window.

A case is a test with a known answer. A step that runs on a case is given the items its
channels published inside its window, and this says when an item counts as published.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from labrador.article import DAY_ZONES, as_read, as_written, stated
from labrador.keys import forms, item_key

# What item_time reads of a stored item, for one item or for many.
TIMED = (
    "SELECT i.id, i.key, i.published_at, i.published_date_only, coalesce(length(i.text), 0) AS text_chars,"
    # An error beside a text says the text is only what the listing gave.
    " i.error IS NOT NULL AS in_place_of_text,"
    # The date its source's listing gave: a sitemap's, or a feed's date of the last change.
    " coalesce(i.record->'sitemap'->>'lastmod', i.record->'feed'->>'updated') AS listing_date, i.first_seen_at,"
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
        "feed_published": (record.get("feed") or {}).get("published"),
        "first_seen_at": None,
        "seen_live": False,
    }


def item_time(item, given=None, zones=DAY_ZONES) -> tuple[datetime, str] | None:
    """An item's time for a window, and where it comes from. None when it has no time.

    It is the first of these that the item has:
    1. The time the case itself gives for the event, as (time, whether it is a date alone).
    2. Its published time.
    3. The date its source's listing gave, such as a sitemap's. It is the day of the
       last change, so it can be later than the day the page went up, and never earlier.
    4. The time we first saw it, when the poll that stored it was not a first poll.

    A date with no time counts as the end of that day, so a window never holds an item
    before it was public.

    item has published_at, published_date_only, listing_date as its listing wrote it,
    first_seen_at, and seen_live.
    """
    if given:
        return end_of_day(*given), "given by the case"
    if item["published_at"]:
        # An item stored before today's rules on dates is read by them, from its feed's own words.
        published = as_read(item["published_at"], item["published_date_only"], item.get("feed_published"), zones)
        return end_of_day(*published), "its published time"
    listed = as_written(item["listing_date"] or "")
    if listed:
        try:
            return end_of_day(*stated(listed, zones)), "the date its listing gave"
        except OverflowError:
            # A date no calendar holds is no date.
            pass
    if item["seen_live"]:
        return item["first_seen_at"], "the time we first saw it"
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
