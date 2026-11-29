"""Reading article pages: the text, the title and the date a page gives, and the tries."""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import trafilatura

from labrador.http import Failed, HostLeft, Skipped
from labrador.poll import Found, Poll, Result


@dataclass
class Article:
    title: str | None = None
    text: str | None = None
    # The page's own published time, in UTC.
    published: datetime | None = None
    # The page gave a date with no time.
    date_only: bool = False


def read_article(body: bytes, address: str) -> Article:
    doc = trafilatura.bare_extraction(
        body,
        url=address,
        include_links=True,
        with_metadata=True,
        # Only a date the page states as its own, not one guessed from its text.
        date_extraction_params={"extensive_search": False, "original_date": True},
    )
    if doc is None:
        return Article()
    # A time the page states in its markup comes first. The library gives only a date.
    stated = _stated_time(body)
    if stated:
        published, date_only = stated
    elif doc.date:
        published, date_only = datetime.strptime(doc.date, "%Y-%m-%d").replace(tzinfo=timezone.utc), True
    else:
        published, date_only = None, False
    return Article(doc.title, doc.text or None, published, date_only)


# Where a page states when it was published, in the order they are tried.
STATED = (
    '//meta[@property="article:published_time"]/@content',
    '//meta[@name="article:published_time"]/@content',
    '//meta[@itemprop="datePublished"]/@content',
    '//time[@itemprop="datePublished"]/@datetime',
)


def _stated_time(body: bytes) -> tuple[datetime, bool] | None:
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
    for value in candidates:
        value = value.strip()
        try:
            time = datetime.fromisoformat(value)
        except ValueError:
            continue
        # A time with no zone is taken as UTC, since the page says no more.
        time = time.replace(tzinfo=timezone.utc) if time.tzinfo is None else time.astimezone(timezone.utc)
        return time, bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value))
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


def read_articles(poll: Poll, listed: dict[str, Listed]) -> Result:
    """Read the page of each listed article that is not stored yet.

    An article that can't be fetched is not written, and the next poll tries again.
    After the tries it is stored with the listing's own title and summary.
    """
    known = poll.known(list(listed))
    new = {key: one for key, one in listed.items() if key not in known}
    # The articles that failed before, with a count for each.
    failed = {key: before for key, before in poll.channel["memory"].get("failed", {}).items() if key in new}
    result = Result(seen=sorted(known))
    worked, failures, left = 0, [], None
    for position, (key, one) in enumerate(new.items()):
        before = failed.get(key) or {"tries": 0, "first_poll": poll.first}
        page, article, error = None, Article(), None
        try:
            page = poll.get(one.address)
            article = read_article(page.body, one.address)
            if not article.text:
                raise Failed(f"no text found in {one.address}")
            worked += 1
        except Skipped as skipped:
            # Skipped on purpose and stored. It is not an article that failed.
            error = str(skipped)
            worked += 1
        except HostLeft as host_left:
            # The listing was read, so the poll is fine and keeps what it read. The articles
            # not read wait for the next poll: no try used up, and still found on this poll.
            waiting = list(new)[position:]
            for later in waiting:
                failed.setdefault(later, {"tries": 0, "first_poll": poll.first})
            left = f"{host_left}, and {len(waiting)} articles wait for the next poll"
            break
        except Failed as failure:
            failures.append(str(failure))
            tries = before["tries"] + 1
            if tries < poll.settings.article_tries:
                failed[key] = {"tries": tries, "first_poll": before["first_poll"]}
                continue
            error = f"{failure}, on try {tries} of this article"
        failed.pop(key, None)
        result.found.append(
            Found(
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
                first_poll=before["first_poll"],
            )
        )
    notes = [left] if left else []
    if failures:
        # A failed article counts against the channel only when every article failed.
        result.failed = not worked
        notes.insert(0, f"{len(failures)} of {len(failures) + worked} articles failed, the first: {failures[0]}")
    result.error = ". ".join(notes) or None
    result.memory = {"failed": failed} if failed else {}
    return result
