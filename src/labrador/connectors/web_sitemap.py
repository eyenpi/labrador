"""A web channel read by its sitemap: the addresses it lists under the paths that count."""

from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from labrador.article import Listed
from labrador.http import Page
from labrador.keys import web_key
from labrador.poll import NothingFound, Poll


def listed(poll: Poll) -> dict[str, Listed]:
    """The sitemap's addresses under the paths that count, by key."""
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
    found = {}
    for address, fields in urls:
        # A sitemap's date is the last change, which never comes before publication.
        # An address with no date may be new, so it is read.
        changed = _time(fields.get("lastmod"))
        if changed and changed < poll.since:
            continue
        try:
            key = web_key(address)
        except ValueError:
            # An address that can't be read as one has no key.
            continue
        found.setdefault(key, Listed(address=address, record={"sitemap": fields}))
    return found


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
    """Under one of the paths, and not the section's own page."""
    path = urlsplit(address).path
    return any(path.startswith(p) and path.rstrip("/") != p.rstrip("/") for p in paths)
