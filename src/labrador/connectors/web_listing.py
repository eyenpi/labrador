"""A web channel read by a small parser for its listing page: the articles the page links to.

An article is a link one step below the listing's own address, on its host: /blog/a-post
under /blog. The page shows what it shows, so there is no window and no next page.
"""

from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from labrador.article import Listed
from labrador.keys import web_key
from labrador.poll import NothingFound, Poll


def listed(poll: Poll) -> dict[str, Listed]:
    """The articles the listing page links to, by key."""
    page = poll.get(poll.channel["address"])
    links = _Links()
    links.feed(page.body.decode("utf-8", "replace"))
    listing = urlsplit(web_key(page.address))
    found = {}
    for href, words in links.links:
        address = urljoin(page.address, href)
        key = web_key(address)
        parts = urlsplit(key)
        # Not /blog/topic/models, and not /blog?page=2.
        if parts.netloc != listing.netloc or parts.path.rsplit("/", 1)[0] != listing.path:
            continue
        one = found.setdefault(key, Listed(address=address, record={"listing": []}))
        one.record["listing"].append({"href": href, "text": " ".join(" ".join(words).split())})
    if not found:
        raise NothingFound(page)
    return found


class _Links(HTMLParser):
    """Each link on a page: its address as written, and its words."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, list[str]]] = []
        self._words: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            self._words = [] if href else None
            if href:
                self.links.append((href, self._words))

    def handle_endtag(self, tag):
        if tag == "a":
            self._words = None

    def handle_data(self, data):
        if self._words is not None:
            self._words.append(data)
