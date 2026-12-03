"""What a connector is given for one poll, and what it gives back."""

import threading
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Callable

from labrador.core.settings import Settings
from labrador.fetch.http import Page


@dataclass
class Found:
    """One published thing that is not stored yet."""

    key: str
    address: str
    # The source's own record, as it came.
    record: dict
    title: str | None = None
    text: str | None = None
    # From the source only, in UTC. None when the source gives none.
    published_at: datetime | None = None
    # The source gave a date with no time.
    published_date_only: bool = False
    raw_page: bytes | None = None
    # Why the text is missing, or is only a summary.
    error: str | None = None
    # Whether it counts as found on a first poll. None means as the poll itself.
    first_poll: bool | None = None


@dataclass
class Result:
    found: list[Found] = field(default_factory=list)
    # Keys the poll listed that were stored before. The channel gets a sighting of each.
    seen: list[str] = field(default_factory=list)
    # Those of them that this channel first listed on its first poll.
    seen_on_first_poll: list[str] = field(default_factory=list)
    # A failed poll counts against its channel. It may still have found things.
    failed: bool = False
    # The poll tried nothing that shows whether the channel works, since all it had waits for a
    # later try. The channel's count of failures, and its problems, stay as they were.
    untried: bool = False
    # The poll left things it found to a later poll: things that failed and wait for another
    # try, or that a 429 cut off. The channel remembers them, and a poll for a case, which
    # remembers nothing, has not read its window whole.
    left: bool = False
    error: str | None = None
    # A page that loaded and gave the parser nothing, kept for inspection.
    kept_page: bytes | None = None
    # What the channel remembers for its next poll. None leaves it as it was.
    memory: dict | None = None
    # What the poll cost, in dollars.
    cost: float = 0
    # A poll for a case that X's money cut short: the oldest time it read back to. What lies
    # between the window's start and it is still to read.
    reached: datetime | None = None


class NothingFound(Exception):
    """The page loaded and the parser found nothing in it."""

    def __init__(self, page: Page):
        super().__init__(f"the parser found nothing in {page.address}")
        self.page = page


def usd(setting: float) -> Decimal:
    """A sum of dollars from the settings, as an exact number."""
    return Decimal(str(setting))


class OutOfMoney(Exception):
    """The money left can't pay for a poll's first request, so the poll asked nothing."""


class Purse:
    """The money a paid connector may still spend in this run. One poll at a time spends from it."""

    def __init__(self, limit: Decimal, spent: Decimal, name: str = "The money"):
        self.limit = limit
        self.left = limit - spent
        # What the money is, as a poll's note names it.
        self.name = name
        # Whether a poll stopped because the money left could not pay for its next request.
        self.ran_out = False
        self._lock = threading.Lock()

    def __enter__(self):
        self._lock.acquire()
        return self

    def __exit__(self, *_):
        self._lock.release()


@dataclass
class Poll:
    # The channel's row. channel["memory"] is what it remembered from its last poll.
    channel: dict
    settings: Settings
    # When the poll started.
    started: datetime
    # How far back a first poll reaches. For a poll for a case, where the case's window starts.
    since: datetime
    # Whether the channel has had no poll that worked yet.
    first: bool
    # The connector's key, from the environment. None when it has none.
    key: str | None
    # get(address, *, bearer=None, pause=0) reads one address under the request rules.
    get: Callable[..., Page]
    # known(keys) says which of these keys are stored already.
    known: Callable[[list[str]], set[str]]
    # What a paid connector may spend. None for a connector that costs nothing.
    purse: Purse | None = None
    # For a poll for a case, where the case's window ends. None for every other poll.
    until: datetime | None = None
    # For a lookup, the ids of the posts it looks up. None for every other poll.
    ids: list[str] | None = None
    # For the press, the names we follow, as press.watchlist gives them. None for every other connector.
    names: dict | None = None
