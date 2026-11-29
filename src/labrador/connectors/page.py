"""Watched pages: release notes, changelogs, deprecation and pricing pages, lists of model cards.

The page is read again on each poll. A change in its text is a new item that holds
the lines added and removed.
"""

import re
from datetime import timedelta, timezone
from difflib import SequenceMatcher
from html.parser import HTMLParser
from urllib.parse import urlsplit

from labrador.keys import web_key
from labrador.poll import Found, NothingFound, Poll, Result

# A page is read under the site's robots rules, on the channel's own host, with no key.
HOSTS = ()
ROBOTS = True
KEY = None


def poll(poll: Poll) -> Result:
    address = poll.channel["address"]
    page = poll.get(address)
    title, lines = read(address, page.body)
    if not lines:
        raise NothingFound(page)
    # The channel remembers the page's last text. Unchanged text is no new item.
    text = "\n".join(lines)
    last = poll.channel["memory"].get("text")
    if text == last:
        return Result()
    # The time we saw it: the poll's start, which since is the first-poll reach before.
    seen = (poll.since + timedelta(days=poll.settings.first_poll_days)).astimezone(timezone.utc)
    return Result(
        found=[
            Found(
                key=f"{web_key(address)}#{seen:%Y-%m-%dT%H:%M:%SZ}",
                address=address,
                record={},
                title=title,
                text=changes(last.split("\n") if last else [], lines),
            )
        ],
        memory={"text": text},
    )


def changes(old: list[str], new: list[str]) -> str:
    """The lines removed and the lines added, in the page's order."""
    out = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            out += ["- " + line for line in old[i1:i2]]
            out += ["+ " + line for line in new[j1:j2]]
    return "\n".join(out)


# Tags whose text a reader does not see, or that hold the site's own navigation.
SKIP = {"script", "style", "noscript", "template", "svg", "nav", "footer"}
# Tags that sit inside a line of words. Any other tag ends a line.
INLINE = {"a", "abbr", "b", "cite", "code", "em", "i", "kbd", "mark", "q", "s", "small", "span", "strong", "sub", "sup", "time", "u"}


class _Lines(HTMLParser):
    """The lines of a page's text, and its title.

    When the page has a main, only the text in it counts. A table row is one line,
    with its cells between bars.
    """

    def __init__(self):
        super().__init__()
        self.title = ""
        self.everything, self.main = [], []
        self.saw_main = False
        self._in_main = 0
        self._in_title = False
        self._in_cell = False
        # The skipped tag we are inside, and how deep in it.
        self._skipping, self._depth = None, 0

    def handle_starttag(self, tag, attrs):
        if self._skipping:
            self._depth += tag == self._skipping
        elif tag in SKIP:
            self._skipping, self._depth = tag, 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("td", "th"):
            self._in_cell = True
            self._add(" | ")
        else:
            if tag == "main":
                self._in_main += 1
                self.saw_main = True
            elif tag == "tr":
                self._in_cell = False
            if tag not in INLINE:
                self._add(" " if self._in_cell else "\n")

    def handle_endtag(self, tag):
        if self._skipping:
            self._depth -= tag == self._skipping
            if not self._depth:
                self._skipping = None
        elif tag == "title":
            self._in_title = False
        elif tag in ("td", "th"):
            self._in_cell = False
        else:
            if tag == "main":
                self._in_main = max(self._in_main - 1, 0)
            elif tag == "tr":
                self._in_cell = False
            if tag not in INLINE:
                self._add(" " if self._in_cell else "\n")

    def handle_data(self, data):
        if self._in_title and not self._skipping:
            self.title += data
        elif not self._skipping:
            # In HTML a line break in the source is a space.
            self._add(re.sub(r"\s+", " ", data))

    def _add(self, text):
        self.everything.append(text)
        if self._in_main:
            self.main.append(text)


def read(address: str, body: bytes) -> tuple[str | None, list[str]]:
    """The page's title and the lines of its text."""
    text = body.decode("utf-8", "replace")
    # An address that ends in .md is Markdown, which is read as it is.
    if urlsplit(address).path.endswith(".md"):
        lines = _tidy(text.split("\n"))
        return next((line[2:] for line in lines if line.startswith("# ")), None), lines
    parser = _Lines()
    parser.feed(text)
    parser.close()
    parts = parser.main if parser.saw_main else parser.everything
    return " ".join(parser.title.split()) or None, _tidy("".join(parts).split("\n"))


def _tidy(lines: list[str]) -> list[str]:
    """Each line with its spaces made single, without the bars at its ends. Empty lines go."""
    lines = (" ".join(line.split()).strip(" |") for line in lines)
    return [line for line in lines if line]
