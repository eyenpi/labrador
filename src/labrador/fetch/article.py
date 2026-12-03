"""Reading article pages: the text, the title and the date a page gives, and the tries."""

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import trafilatura

from labrador.core.clock import waited
from labrador.core.settings import Settings
from labrador.fetch.http import Failed, HostLeft, Skipped
from labrador.fetch.poll import Found, Poll, Result

# The zones of the setting day_zones, by default, for a reader that is given no settings.
DAY_ZONES = tuple(Settings.model_fields["day_zones"].default)


@dataclass
class Article:
    title: str | None = None
    text: str | None = None
    # The page's own published time, in UTC.
    published: datetime | None = None
    # The page gave a date with no time.
    date_only: bool = False


def stated(time: datetime, zones=DAY_ZONES) -> tuple[datetime, bool]:
    """A time as a source wrote it, in UTC, and whether it is a date with no time.

    A time of exactly midnight or exactly noon, in the zone it was written in, is a date with
    no time: a source that knows only the day writes it so. It is kept as that day, like a
    date written with no time. So is a time of exactly midnight in one of zones: see as_a_day.
    A time with no zone is taken as UTC, since the source says no more.
    """
    # First as a moment in UTC, also for a midnight or a noon. A time that no calendar holds once it
    # is moved to UTC is no time at all, and this raises OverflowError for it.
    in_utc = time.replace(tzinfo=timezone.utc) if time.tzinfo is None else time.astimezone(timezone.utc)
    if (time.minute, time.second, time.microsecond) == (0, 0, 0) and time.hour in (0, 12):
        return datetime(time.year, time.month, time.day, tzinfo=timezone.utc), True
    # A midnight in one of zones counts only when the source gave the time in UTC or GMT. In any
    # other zone the hour is the source's own.
    if not time.utcoffset():
        return as_a_day(in_utc, False, zones)
    return in_utc, False


def as_read(published, date_only, feed_published, zones=DAY_ZONES) -> tuple[datetime, bool]:
    """An item's published time read by the rules of today, for an item stored before them.

    An item is never changed. When its record keeps its feed's own words for the time, the
    rules apply to those words, as they would at fetch. Otherwise the time stays as stored.
    """
    written = as_written(feed_published or "") if published and not date_only else None
    if written:
        try:
            return stated(written, zones)
        except OverflowError:
            pass
    return published, date_only


def as_a_day(time: datetime, date_only: bool, zones=DAY_ZONES) -> tuple[datetime, bool]:
    """A time, and whether it is a date with no time, once a midnight in one of zones counts as its day.

    Some sources write a day as midnight where they are and give it in UTC or GMT, as 07:00 or
    08:00 for Los Angeles. An item stored before this rule keeps its time, and a reader applies
    the rule to it here.
    """
    if date_only:
        return time, True
    for zone in zones:
        there = time.astimezone(ZoneInfo(zone))
        if (there.hour, there.minute, there.second, there.microsecond) == (0, 0, 0, 0):
            return datetime(there.year, there.month, there.day, tzinfo=timezone.utc), True
    return time, False


def as_written(text: str) -> datetime | None:
    """A time with the hour and the zone it was written in, in the two usual forms: the
    one feeds use and the one sitemaps and pages use. None for any other form."""
    for read in (datetime.fromisoformat, parsedate_to_datetime):
        try:
            return read(text.strip())
        except (TypeError, ValueError):
            continue
    return None


def read_article(body: bytes, address: str, zones=DAY_ZONES) -> Article:
    doc = trafilatura.bare_extraction(body, url=address, include_links=True, with_metadata=True)
    if doc is None:
        return Article()
    # Only a time the page states as its published one. The library's own date is a guess:
    # it takes the day of the last change, or a date in a menu, when it finds no other.
    published, date_only = _stated_time(body, zones) or (None, False)
    return Article(doc.title, doc.text or None, published, date_only)


# Where a page states when it was published, in the order they are tried.
STATED = (
    '//meta[@property="article:published_time"]/@content',
    '//meta[@name="article:published_time"]/@content',
    '//meta[@itemprop="datePublished"]/@content',
    '//time[@itemprop="datePublished"]/@datetime',
)


def _stated_time(body: bytes, zones=DAY_ZONES) -> tuple[datetime, bool] | None:
    """The published time in the page's own markup, in UTC, and whether it is a date with no time."""
    tree = trafilatura.load_html(body)
    if tree is None:
        return None
    candidates = [value for path in STATED for value in tree.xpath(path)]
    for block in tree.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            waiting = [json.loads(block)]
        except ValueError:
            continue
        while waiting:
            node = waiting.pop()
            if isinstance(node, dict):
                if isinstance(node.get("datePublished"), str):
                    candidates.append(node["datePublished"])
                waiting.extend(node.values())
            elif isinstance(node, list):
                waiting.extend(node)
    # Last, a page that dates itself only with one <time> in its main text, as some labs' model
    # pages do. Two or more say nothing about which one is the publication.
    in_main = tree.xpath("//main//time/@datetime | //article//time/@datetime")
    if len(set(in_main)) == 1:
        candidates.append(in_main[0])
    for value in candidates:
        try:
            # A date written with no time reads as midnight, so it is marked like one.
            return stated(datetime.fromisoformat(value.strip()), zones)
        except (ValueError, OverflowError):
            # Not a time, or one no calendar holds. The page then states none.
            continue
    return None


@dataclass
class Listed:
    """One article as the listing gives it, before its page is read."""

    address: str
    # The listing's own record of it, as it came.
    record: dict
    title: str | None = None
    # The listing's own text for it, which stands in when the page can't be had.
    summary: str | None = None
    published: datetime | None = None
    date_only: bool = False
    # Whether the poll's window applies. A listing page is taken whole, whatever the age of what it lists.
    window: bool = True


class NotNews(Exception):
    """The thing was published before the poll's window. It is not stored, and it is not read again."""


class NoText(Failed):
    """The page loaded and no text was found in it. The page is kept."""

    def __init__(self, page, article: Article):
        super().__init__(f"no text found in {page.address}")
        self.page, self.article = page, article


def read_articles(poll: Poll, listed: dict[str, Listed]) -> Result:
    """Read the page of each listed article that is not stored yet.

    An article that can't be fetched is not written, and the next poll tries again.
    After the tries it is stored with the listing's own title and summary.
    """

    def item(key, one: Listed, article: Article, page, error=None) -> Found:
        return Found(
            key=key,
            address=one.address,
            record=one.record,
            title=one.title or article.title,
            # Without the page's text, the listing's own summary stands in for it.
            text=one.summary if error else article.text,
            published_at=one.published or article.published,
            published_date_only=one.date_only if one.published else article.date_only,
            raw_page=page.body if page else None,
            error=error,
        )

    def read(key, one: Listed) -> Found:
        page = poll.get(one.address)
        article = read_article(page.body, one.address, poll.settings.day_zones)
        # The listing gave no published time, and the page states one before the window:
        # an old page that was only changed, or that an undated listing still carries.
        if one.window and not one.published and article.published and article.published < poll.since:
            raise NotNews()
        if not article.text:
            raise NoText(page, article)
        return item(key, one, article, page)

    def without(key, one: Listed, error: str, cause: Exception) -> Found:
        return item(key, one, getattr(cause, "article", Article()), getattr(cause, "page", None), error)

    def remember(one: Listed) -> dict:
        return {**asdict(one), "published": one.published.isoformat() if one.published else None}

    def recall(kept: dict) -> Listed:
        return Listed(**{**kept, "published": kept["published"] and datetime.fromisoformat(kept["published"])})

    return read_each(poll, listed, read, without, "articles", remember, recall)


def read_each(poll: Poll, listed: dict, read, without, what: str, remember=None, recall=None) -> Result:
    """Read each listed thing that is not stored yet, one request after the other.

    listed is {key: thing}. read(key, thing) gives its Found. It may raise Skipped, when
    the thing is left out on purpose, or Failed, when it could not be had now.
    without(key, thing, error, cause) gives the Found that is stored when the thing itself
    can't be had: at once when it was skipped, and after the tries when it failed.
    what names the things in the poll's error.

    The channel remembers the things that failed or wait, with a count for each and the time
    of the last try. A thing that failed is tried again at most once in article_try_every_hours,
    however often its channel is read, so its tries are not used up in a few hours. With
    remember(thing) and recall(kept), it also keeps what it takes to read the thing later,
    so a thing that waits is still found when the listing has stopped listing it.
    """
    memory = poll.channel["memory"].get("failed", {})
    # Keys that turned out to be older than the window. They are not read again.
    old = set(poll.channel["memory"].get("old", [])) & set(listed)
    if recall:
        left_the_listing = {k: recall(b["kept"]) for k, b in memory.items() if k not in listed and "kept" in b}
        listed = {**listed, **left_the_listing}
    known = poll.known(list(listed))
    new = {key: one for key, one in listed.items() if key not in known and key not in old}
    failed = {key: before for key, before in memory.items() if key in new}

    def waits(one, tries: int, first_poll: bool) -> dict:
        return {
            "tries": tries,
            "first_poll": first_poll,
            # What a 429 cut off used up no try, and is read at the next poll.
            **({"tried_at": poll.started.isoformat()} if tries else {}),
            **({"kept": remember(one)} if remember else {}),
        }

    def its_day_has_come(before: dict) -> bool:
        tried = before.get("tried_at")
        return not tried or waited(
            datetime.fromisoformat(tried),
            poll.started,
            timedelta(hours=poll.settings.article_try_every_hours),
            poll.settings.run_every_hours,
        )

    result = Result(
        seen=sorted(known),
        # A thing that waited since the channel's first poll, and that another channel
        # stored meanwhile, still counts as found on the first poll.
        seen_on_first_poll=[key for key in known if memory.get(key, {}).get("first_poll")],
    )
    worked, failures, left, not_due = 0, [], None, 0
    for position, (key, one) in enumerate(new.items()):
        before = failed.get(key) or {"tries": 0, "first_poll": poll.first}
        if not its_day_has_come(before):
            # It waits as it is, and neither works nor fails in this poll.
            not_due += 1
            continue
        try:
            found = read(key, one)
            worked += 1
        except NotNews:
            old.add(key)
            failed.pop(key, None)
            worked += 1
            continue
        except Skipped as skipped:
            # Skipped on purpose and stored. It is not a thing that failed.
            found = without(key, one, str(skipped), skipped)
            worked += 1
        except HostLeft as host_left:
            # The listing was read, so the poll is fine and keeps what it read. What was
            # not read waits for the next poll: no try used up, and still found on this poll.
            waiting = list(new)[position:]
            for later in waiting:
                failed.setdefault(later, waits(new[later], 0, poll.first))
            left = f"{host_left}, and {len(waiting)} {what} wait for the next poll"
            break
        except Exception as fault:
            # A fault nobody foresaw while reading one thing is that thing's failure. It must
            # not take the poll with it, or the same thing would stop its channel every time.
            failure = fault if isinstance(fault, Failed) else Failed(f"{type(fault).__name__}: {fault}")
            failures.append(str(failure))
            tries = before["tries"] + 1
            if tries < poll.settings.article_tries:
                failed[key] = waits(one, tries, before["first_poll"])
                continue
            found = without(key, one, f"{failure}, on try {tries}", failure)
        failed.pop(key, None)
        found.first_poll = before["first_poll"]
        result.found.append(found)
    notes = [left] if left else []
    if not_due:
        notes.append(
            f"1 {what.removesuffix('s')} waits for its next try"
            if not_due == 1
            else f"{not_due} {what} wait for their next try"
        )
    # A poll whose things all wait for their next try shows neither that the channel works nor
    # that it fails, so the channel's count of failures stays as it was.
    result.untried = bool(not_due) and not worked and not failures and left is None
    if failures:
        # A thing that failed counts against the channel only when every one failed.
        # What a 429 cut off did not fail, so then not every one did.
        result.failed = not worked and left is None
        notes.insert(0, f"{len(failures)} of {len(failures) + worked} {what} failed, the first: {failures[0]}")
    result.error = ". ".join(notes) or None
    result.memory = {name: kept for name, kept in (("failed", failed), ("old", sorted(old))) if kept}
    result.left = bool(failed)
    return result
