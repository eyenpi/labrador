"""A web channel read by its feed: which articles the feed lists."""

from calendar import timegm
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin

import feedparser

from labrador.fetch.article import Listed, as_written, stated
from labrador.core.keys import web_key
from labrador.fetch.poll import NothingFound, Poll


def listed(poll: Poll) -> tuple[dict[str, Listed], dict]:
    """The feed's entries inside the window, by key, and what to remember: the keys it lists now.

    A feed sometimes puts up an entry dated before the last poll that read it. Such an entry is
    named under "late", when the last listing is known and did not hold it, so that a later step
    does not take it for one that poll missed.
    """
    listing = poll.get(poll.channel["address"])
    entries = feedparser.parse(listing.body).entries
    if not entries:
        raise NothingFound(listing)
    before = poll.channel["memory"].get("listed")
    last_ok = poll.channel.get("last_ok_at")
    found, late = {}, []
    for entry in entries:
        # An entry with no address of its own has no key, so it is left out.
        if not entry.get("link"):
            continue
        # The window goes by the published time. An entry that gives only its last change
        # is dropped when even that is too old, because a change never comes before publication.
        published = _time(entry, "published")
        # A feed's date with no time has no colon in it. A time of exactly midnight or noon,
        # as the feed wrote it, is a date with no time too.
        date_only = ":" not in entry.get("published", "")
        if published:
            day, only_a_day = stated(as_written(entry["published"]) or published, poll.settings.day_zones)
            if only_a_day:
                published, date_only = day, True
        when = published or _time(entry, "updated")
        if when and when < poll.since:
            continue
        try:
            # A link with no host is read from where the feed was found, after any redirect.
            address = urljoin(listing.address, entry["link"])
            key = web_key(address)
        except ValueError:
            # An address that can't be read as one has no key either.
            continue
        found.setdefault(
            key,
            Listed(
                address=address,
                record={"feed": _as_it_came(entry)},
                title=entry.get("title"),
                summary=_summary(entry),
                published=published,
                date_only=date_only,
            ),
        )
        # A date with no time says nothing about the hour it came, so it is never late.
        if before is not None and last_ok and key not in before and published and not date_only and published < last_ok:
            late.append(key)
    return found, {"listed": sorted(found), "late": late}


def _time(entry, name) -> datetime | None:
    # Asked with "in", because feedparser answers a missing updated time with the published one.
    parsed = entry[name + "_parsed"] if name + "_parsed" in entry else None
    try:
        return datetime.fromtimestamp(timegm(parsed), timezone.utc) if parsed else None
    except (OverflowError, ValueError, OSError):
        # A time past the end of the calendar is no time. The entry then gives none.
        return None


def _as_it_came(entry) -> dict:
    """The feed's entry without the dates feedparser worked out itself."""
    return {name: value for name, value in entry.items() if not name.endswith("_parsed")}


# Tags that sit inside a line of words. Any other tag ends a line.
INLINE = {"a", "abbr", "b", "cite", "code", "em", "i", "mark", "q", "s", "small", "span", "strong", "sub", "sup", "u"}


class _Words(HTMLParser):
    """Collects the words of a piece of HTML, with a space where a tag ended a line."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag not in INLINE:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        self.handle_starttag(tag, [])

    def handle_data(self, data):
        self.parts.append(data)


def _summary(entry) -> str | None:
    """The feed's own text for the entry, without its markup."""
    content = entry.get("content")
    parser = _Words()
    parser.feed(content[0].get("value", "") if content else entry.get("summary", ""))
    return " ".join("".join(parser.parts).split()) or None
