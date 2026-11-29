"""Web articles, found through a site's feed."""

from calendar import timegm
from datetime import datetime, timezone
from urllib.parse import urljoin

import feedparser

from labrador.article import read_article
from labrador.keys import web_key
from labrador.poll import Found, Poll, Result


def poll(poll: Poll) -> Result:
    listing = poll.get(poll.channel["address"])
    listed = {}
    for entry in feedparser.parse(listing.body).entries:
        # An entry's last change is never before its publication, so it is safe to drop by.
        latest = _time(entry, "updated") or _time(entry, "published")
        if latest and latest < poll.since:
            continue
        address = urljoin(poll.channel["address"], entry["link"])
        listed.setdefault(web_key(address), (address, entry))
    known = poll.known(list(listed))
    result = Result(seen=sorted(known))
    for key, (address, entry) in listed.items():
        if key in known:
            continue
        page = poll.get(address)
        article = read_article(page.body, address)
        published = _time(entry, "published")
        result.found.append(
            Found(
                key=key,
                address=address,
                record={"feed": _as_it_came(entry)},
                title=entry.get("title") or article.title,
                text=article.text,
                published_at=published or article.published,
                # A feed's date with no time has no colon in it. A page's date never has a time.
                published_date_only=":" not in entry.get("published", "") if published else bool(article.published),
                raw_page=page.body,
            )
        )
    return result


def _time(entry, name) -> datetime | None:
    # Asked with "in", because feedparser answers a missing updated time with the published one.
    parsed = entry[name + "_parsed"] if name + "_parsed" in entry else None
    return datetime.fromtimestamp(timegm(parsed), timezone.utc) if parsed else None


def _as_it_came(entry) -> dict:
    """The feed's entry without the dates feedparser worked out itself."""
    return {name: value for name, value in entry.items() if not name.endswith("_parsed")}
