"""A web channel read by its sitemap: which addresses under the paths that count it lists."""

from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from labrador.article import Listed
from labrador.keys import web_key
from labrador.poll import Poll


def listed(poll: Poll) -> dict[str, Listed]:
    """The sitemap's addresses under the paths that count, by key."""
    page = poll.get(poll.channel["address"])
    found = {}
    for entry in ElementTree.fromstring(page.body):
        fields = {_name(child.tag): child.text.strip() for child in entry if child.text and child.text.strip()}
        if "loc" not in fields:
            continue
        address = urljoin(page.address, fields["loc"])
        if not _counts(address, poll.channel["only_paths"]):
            continue
        found.setdefault(web_key(address), Listed(address=address, record={"sitemap": fields}))
    return found


def _name(tag: str) -> str:
    """A tag without its namespace."""
    return tag.rsplit("}", 1)[-1]


def _counts(address: str, paths: list[str]) -> bool:
    """Under one of the paths, and not the section's own page."""
    path = urlsplit(address).path
    return any(path.startswith(p) and path.rstrip("/") != p.rstrip("/") for p in paths)
