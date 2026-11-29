"""The request rules. Every request fetch makes goes through here."""

from dataclasses import dataclass

import httpx


class FetchError(Exception):
    """A request that gave no answer we can use."""


@dataclass(frozen=True)
class Page:
    address: str
    body: bytes
    type: str


class Fetcher:
    """Makes the requests of one run."""

    def __init__(self, settings, clock, transport=None):
        self.settings = settings
        self.clock = clock
        self.client = httpx.Client(
            transport=transport,
            headers={"User-Agent": settings.client_name},
            timeout=settings.request_seconds,
        )

    def get(self, address: str) -> Page:
        response = self.client.get(address)
        return Page(address, response.content, response.headers.get("content-type", ""))
