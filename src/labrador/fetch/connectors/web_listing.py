"""A web channel read by a small parser for its listing page: the articles the page links to.

An article is a link one step below the listing's own address, on its host: /blog/a-post
under /blog. The first poll takes every article the page links to, whatever its age. A
later poll leaves out a post whose own page dates it before the window. The next page is
not read.
"""

from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from labrador.fetch.article import Listed
from labrador.core.keys import web_key
from labrador.fetch.poll import NothingFound, Poll


def listed(poll: Poll) -> tuple[dict[str, Listed], dict]:
    """The articles the listing page links to, by key. A listing page needs nothing remembered."""
    page = poll.get(poll.channel["address"])
    links = _Links()
    links.feed(page.body.decode("utf-8", "replace"))
    listing = urlsplit(web_key(page.address))
    found = {}
    for href, words in links.links:
        try:
            address = urljoin(page.address, href)
            key = web_key(address)
        except ValueError:
            # A link that can't be read as an address has no key.
            continue
        parts = urlsplit(key)
        # Not /blog/topic/models, and not /blog?page=2. A listing at the top of a site has no
        # path of its own, so there the page itself and its next page are left out by name.
        if (
            parts.netloc != listing.netloc
            or parts.path.rsplit("/", 1)[0] != listing.path.rstrip("/")
            or parts.path.rstrip("/") == listing.path.rstrip("/")
        ):
            continue
        # A listing page starts on our first day: what it lists then is taken whatever its
        # age. An old post the page starts to link to later is not news.
        one = found.setdefault(key, Listed(address=address, record={"listing": []}, window=not poll.first))
        one.record["listing"].append({"href": href, "text": " ".join(" ".join(words).split())})
    if not found:
        raise NothingFound(page)
    return found, {}


class _Links(HTMLParser):
    """Each link on a page: its address as written, and its words."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, list[str]]] = []
        self._inside = False

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            self._inside = bool(href)
            if href:
                self.links.append((href, []))

    def handle_endtag(self, tag):
        if tag == "a":
            self._inside = False

    def handle_data(self, data):
        if self._inside:
            self.links[-1][1].append(data)
