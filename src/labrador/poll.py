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


@dataclass
class Result:
    found: list[Found] = field(default_factory=list)
    # Keys the poll listed that were stored before.
    seen: list[str] = field(default_factory=list)


@dataclass
class Poll:
    channel: dict
    settings: Settings
    now: datetime
    # How far back a first poll reaches.
    since: datetime
    get: Callable[..., Page]
    # Which of these keys are stored already.
    known: Callable[[list[str]], set[str]]
