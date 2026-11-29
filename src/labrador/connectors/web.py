"""Web articles, found through a site's feed."""

from calendar import timegm
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin

import feedparser

from labrador.article import Article, read_article
from labrador.http import Failed, HostLeft, Skipped
from labrador.keys import web_key
from labrador.poll import Found, NothingFound, Poll, Result

# Web pages are read under the site's robots rules, and only on the channel's own host.
HOSTS = ()
ROBOTS = True


def poll(poll: Poll) -> Result:
    if poll.channel["via"] != "feed":
        raise Failed(f"reading a web channel by {poll.channel['via']} is not built yet")
    listing = poll.get(poll.channel["address"])
    entries = feedparser.parse(listing.body).entries
    if not entries:
        raise NothingFound(listing)
    listed = {}
    for entry in entries:
        # The window goes by the published time. An entry that gives only its last change
        # is dropped when even that is too old, because a change never comes before publication.
        when = _time(entry, "published") or _time(entry, "updated")
        if when and when < poll.since:
            continue
        # An entry with no address of its own has no key, so it is left out.
        if not entry.get("link"):
            continue
        address = urljoin(poll.channel["address"], entry["link"])
        listed.setdefault(web_key(address), (address, entry))
    known = poll.known(list(listed))
    result = Result(seen=sorted(known))
    # The articles that failed before, with a count for each.
    failed = {
        key: before for key, before in poll.memory.get("failed", {}).items()
        if key in listed and key not in known
    }
    worked, failures = 0, []
    for key, (address, entry) in listed.items():
        if key in known:
            continue
        before = failed.get(key) or {"tries": 0, "first_poll": poll.first}
        page, article, error = None, Article(None, None, None), None
        try:
            page = poll.get(address)
            article = read_article(page.body, address)
            if not article.text:
                raise Failed(f"no text found in {address}")
            worked += 1
        except Skipped as skipped:
            error = str(skipped)
        except HostLeft as left:
            # The articles not read yet wait for the next run, with no try used up.
            result.failed, result.error = True, str(left)
            break
        except Failed as failure:
            failures.append(str(failure))
            tries = before["tries"] + 1
            if tries < poll.settings.article_tries:
                failed[key] = {"tries": tries, "first_poll": before["first_poll"]}
                continue
            error = f"{failure}, on try {tries} of this article"
        failed.pop(key, None)
        published = _time(entry, "published")
        result.found.append(
            Found(
                key=key,
                address=address,
                record={"feed": _as_it_came(entry)},
                title=entry.get("title") or article.title,
                # Without the page's text, the feed's own summary stands in for it.
                text=_summary(entry) if error else article.text,
                published_at=published or article.published,
                # A feed's date with no time has no colon in it. A page's date never has a time.
                published_date_only=":" not in entry.get("published", "") if published else bool(article.published),
                raw_page=page.body if page else None,
                error=error,
                first_poll=before["first_poll"],
            )
        )
    if failures and not result.failed:
        # A failed article counts against the channel only when every article failed.
        result.failed = not worked
        result.error = f"{len(failures)} of {len(failures) + worked} articles failed, the first: {failures[0]}"
    result.memory = {"failed": failed} if failed else {}
    return result


def _time(entry, name) -> datetime | None:
    # Asked with "in", because feedparser answers a missing updated time with the published one.
    parsed = entry[name + "_parsed"] if name + "_parsed" in entry else None
    return datetime.fromtimestamp(timegm(parsed), timezone.utc) if parsed else None


def _as_it_came(entry) -> dict:
    """The feed's entry without the dates feedparser worked out itself."""
    return {name: value for name, value in entry.items() if not name.endswith("_parsed")}


class _Words(HTMLParser):
    def __init__(self):
        super().__init__()
        self.words = []

    def handle_data(self, data):
        self.words.append(data)


def _summary(entry) -> str | None:
    """The feed's own text for the entry, without its markup."""
    content = entry.get("content")
    parser = _Words()
    parser.feed(content[0].get("value", "") if content else entry.get("summary", ""))
    return " ".join("".join(parser.words).split()) or None
