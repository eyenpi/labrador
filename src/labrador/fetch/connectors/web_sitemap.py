"""A web channel read by its sitemap: the addresses it lists under the paths that count."""

from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from labrador.fetch.article import Listed
from labrador.fetch.http import Page
from labrador.core.keys import web_key
from labrador.fetch.poll import NothingFound, Poll


def listed(poll: Poll) -> tuple[dict[str, Listed], dict]:
    """The sitemap's new addresses under the paths that count, by key, and what to remember.

    A first poll takes what changed inside its window. A later poll takes new addresses:
    the channel remembers every address the sitemap listed, and one it listed before is
    not new, whatever date the sitemap now gives it.
    """
    page = poll.get(poll.channel["address"])
    entries = _entries(page)
    # An index names sitemaps, and those name the addresses.
    for kind, fields in list(entries):
        if kind == "sitemap":
            entries += _entries(poll.get(urljoin(page.address, fields["loc"])))
    # A channel with no paths counts every address.
    paths = poll.channel["only_paths"] or ["/"]
    urls = [(urljoin(page.address, fields["loc"]), fields) for kind, fields in entries if kind == "url"]
    urls = [(address, fields) for address, fields in urls if _counts(address, paths)]
    # Nothing under the paths at all is a broken parse. Nothing changed inside the window is a quiet site.
    if not urls:
        raise NothingFound(page)
    before = set(poll.channel["memory"].get("listed", []))
    found, every = {}, set()
    for address, fields in urls:
        try:
            key = web_key(address)
        except ValueError:
            # An address that can't be read as one has no key.
            continue
        every.add(key)
        # An article that waits for another try was listed before too. The channel
        # remembers it with the rest of what waits, so it is still read.
        if key in before:
            continue
        # A sitemap's date is the last change, which never comes before publication.
        # An address with no date may be new, so it is read.
        changed = _time(fields.get("lastmod"))
        if changed and changed < poll.since:
            continue
        found.setdefault(key, Listed(address=address, record={"sitemap": fields}))
    # An address that drops out of the sitemap for a day is still one it listed before.
    return found, {"listed": sorted(before | every)}


def _entries(page: Page) -> list[tuple[str, dict]]:
    """Each url or sitemap a sitemap file names: its kind, and its fields as they came."""
    try:
        root = ElementTree.fromstring(page.body)
    except ElementTree.ParseError:
        raise NothingFound(page) from None
    entries = []
    for entry in root:
        fields = {_name(child.tag): child.text.strip() for child in entry if child.text and child.text.strip()}
        if "loc" in fields:
            entries.append((_name(entry.tag), fields))
    return entries


def _time(text: str | None) -> datetime | None:
    """A sitemap date, in UTC. A date with no zone is read as UTC. None when there is none."""
    try:
        when = datetime.fromisoformat(text or "")
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _name(tag: str) -> str:
    """A tag without its namespace."""
    return tag.rsplit("}", 1)[-1]


def _counts(address: str, paths: list[str]) -> bool:
    """Inside one of the paths, as a folder: /news holds /news/a and not /newsletter. The
    section's own page does not count. A path ending in * is the start of a name at its level:
    /model-* holds /model-seven and not /models or /model-seven/faq."""
    path = urlsplit(address).path.rstrip("/")
    return any(_holds(p, path) for p in paths)


def _holds(counted: str, path: str) -> bool:
    if counted.endswith("*"):
        start = counted[:-1]
        return path.startswith(start) and path != start.rstrip("/") and "/" not in path[len(start):]
    return path.startswith(counted.rstrip("/") + "/")
