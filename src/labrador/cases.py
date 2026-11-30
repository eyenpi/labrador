"""The cases: an item's time for a case's window.

A case is a test with a known answer. A step that runs on a case is given the items its
channels published inside its window, and this says when an item counts as published.
"""

from datetime import datetime, timedelta

from labrador.article import as_written, stated


def item_time(item, given=None) -> tuple[datetime, str] | None:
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
        return end_of_day(item["published_at"], item["published_date_only"]), "its published time"
    listed = as_written(item["listing_date"] or "")
    if listed:
        try:
            return end_of_day(*stated(listed)), "the date its listing gave"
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
