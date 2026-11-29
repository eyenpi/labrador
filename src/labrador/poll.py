"""What a connector is given for one poll, and what it gives back."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from labrador.http import Page
from labrador.settings import Settings


@dataclass
class Found:
    """One published thing that is not stored yet."""

    key: str
    address: str
    record: dict
    title: str | None = None
    text: str | None = None
    published_at: datetime | None = None
    published_date_only: bool = False
    raw_page: bytes | None = None
    error: str | None = None
    # Whether it counts as found on a first poll. None means as the poll itself.
    first_poll: bool | None = None


@dataclass
class Result:
    found: list[Found] = field(default_factory=list)
    # Keys the poll listed that were stored before.
    seen: list[str] = field(default_factory=list)
    # A failed poll counts against its channel. It may still have found things.
    failed: bool = False
    error: str | None = None
    # A page that loaded and gave the parser nothing, kept for inspection.
    kept_page: bytes | None = None
    # What the channel remembers for its next poll. None leaves it as it was.
    memory: dict | None = None


class NothingFound(Exception):
    """The page loaded and the parser found nothing in it."""

    def __init__(self, page: Page):
        super().__init__(f"the parser found nothing in {page.address}")
        self.page = page


@dataclass
class Poll:
    channel: dict
    settings: Settings
    now: datetime
    # How far back a first poll reaches.
    since: datetime
    # Whether the channel has had no poll that worked yet.
    first: bool
    # What the channel remembered from its last poll.
    memory: dict
    get: Callable[..., Page]
    # Which of these keys are stored already.
    known: Callable[[list[str]], set[str]]
