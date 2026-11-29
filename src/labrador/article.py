"""Reading an article page: its text, its title and the date it gives."""

from dataclasses import dataclass
from datetime import datetime, timezone

import trafilatura


@dataclass
class Article:
    title: str | None
    text: str | None
    # The page's own published date. Pages give a date with no time.
    published: datetime | None


def read_article(body: bytes, address: str) -> Article:
    doc = trafilatura.bare_extraction(
        body,
        url=address,
        include_links=True,
        with_metadata=True,
        # Only a date the page states as its own, not one guessed from its text.
        date_extraction_params={"extensive_search": False, "original_date": True},
    )
    if doc is None:
        return Article(None, None, None)
    published = None
    if doc.date:
        published = datetime.strptime(doc.date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return Article(doc.title, doc.text or None, published)
