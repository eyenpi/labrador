"""OpenAlex: papers by lab and by followed author.

A channel's address is an OpenAlex id. I... is an institution and A... is an author.
When OpenAlex has no abstract, the connector asks arXiv for it by the paper's id.
"""

import json
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode

import feedparser

from labrador.fetch.article import read_each
from labrador.fetch.http import Failed
from labrador.fetch.poll import Found, Poll, Result

# APIs are used under their own terms, so no robots rules. The key is optional, and it goes to OpenAlex only.
HOSTS = ("api.openalex.org", "export.arxiv.org")
ROBOTS = False
KEY = "OPENALEX_KEY"

# The works of an institution, with the units under it, or of an author.
FILTERS = {"I": "authorships.institutions.lineage", "A": "authorships.author.id"}


def poll(poll: Poll) -> Result:
    owner = poll.channel["address"]
    if not re.fullmatch(r"[IA]\d+", owner):
        raise Failed(f"{owner} is not an OpenAlex institution or author id")
    listing = f"https://api.openalex.org/works?filter={FILTERS[owner[0]]}:{owner},from_publication_date:{_since(poll)}"
    works, page, size = {}, 1, poll.settings.openalex_page_size
    while True:
        results = json.loads(poll.get(f"{listing}&per_page={size}&page={page}", bearer=poll.key).body)["results"]
        for work in results:
            key, address = _key(work)
            works.setdefault(key, (address, work))
        if len(results) < size:
            break
        page += 1
    # OpenAlex adds ids to a work over time, and its key follows the best one. A work
    # stored under another of its keys is the same work: a sighting, and nothing more.
    others = {other: key for key, (_, work) in works.items() for other in _keys(work) if other != key}
    same = {others[other] for other in poll.known(list(others))}
    stored_as = sorted(other for other in poll.known(list(others)))
    # Works that need nothing from arXiv come first, so a 429 from arXiv holds back only those that do.
    new = {key: one for key, one in works.items() if key not in same}
    ordered = dict(sorted(new.items(), key=lambda entry: _needs_arxiv(entry[0], entry[1][1])))
    # A paper whose abstract arXiv can't give now is not written, and the next poll tries
    # again, also when the shorter window of a later poll no longer lists it.
    result = read_each(
        poll,
        ordered,
        lambda key, one: _found(poll, key, *one),
        lambda key, one, error, cause: _found(poll, key, *one, error=error),
        "papers",
        remember=list,
        recall=tuple,
    )
    result.seen = sorted({*result.seen, *stored_as})
    return result


def _needs_arxiv(key: str, work: dict) -> bool:
    return key.startswith("arxiv:") and not work["abstract_inverted_index"]


def _since(poll: Poll) -> date:
    """The first day of the window.

    A first poll reaches back first_poll_days. A later poll reads the OpenAlex window
    again, and never further back than a first poll reaches.
    """
    settings = poll.settings
    # poll.since is first_poll_days before the poll started. A shorter window starts later.
    later = 0 if poll.first else max(0, settings.first_poll_days - settings.openalex_window_days)
    return (poll.since + timedelta(days=later)).date()


def _found(poll: Poll, key: str, address: str, work: dict, error: str | None = None) -> Found:
    """The work as an item. With an error given, arXiv is not asked and the abstract stays empty."""
    record = {"openalex": work}
    text = _abstract(work["abstract_inverted_index"])
    asks_arxiv = _needs_arxiv(key, work) and not error
    if asks_arxiv:
        entry = _arxiv(poll, key.removeprefix("arxiv:"))
        record["arxiv"] = entry
        text = " ".join(entry["summary"].split())
    return Found(
        key=key,
        address=address,
        record=record,
        title=work["title"],
        text=text,
        # OpenAlex gives the day only.
        published_at=datetime.fromisoformat(work["publication_date"]).replace(tzinfo=timezone.utc),
        published_date_only=True,
        # An item with no text says why.
        error=error or (None if text else _why_no_text(asks_arxiv)),
    )


def _keys(work: dict) -> list[str]:
    """Every key the work could have, the best first: arxiv:<id>, doi:<doi>, openalex:<id>."""
    return [key for key, _ in _keys_with_addresses(work)]


def _keys_with_addresses(work: dict) -> list[tuple[str, str]]:
    found = []
    arxiv = work["ids"].get("arxiv")
    if arxiv:
        found.append(("arxiv:" + arxiv.split("/abs/", 1)[1], arxiv))
    if work["doi"]:
        found.append(("doi:" + work["doi"].removeprefix("https://doi.org/"), work["doi"]))
    found.append(("openalex:" + work["id"].removeprefix("https://openalex.org/"), work["id"]))
    return found


def _key(work: dict) -> tuple[str, str]:
    """arxiv:<id> if the work has one, else doi:<doi>, else openalex:<id>. With the address each stands for."""
    return _keys_with_addresses(work)[0]


def _why_no_text(asked_arxiv: bool) -> str:
    if asked_arxiv:
        return "Neither OpenAlex nor arXiv gives an abstract of it."
    return "OpenAlex has no abstract of it, and it has no arXiv id to ask arXiv by."


def _abstract(index: dict | None) -> str | None:
    """OpenAlex keeps an abstract as each word with the places it stands in."""
    if not index:
        return None
    return " ".join(word for _, word in sorted((at, word) for word, ats in index.items() for at in ats))


def _arxiv(poll: Poll, arxiv_id: str) -> dict:
    """arXiv's own record of the paper.

    arXiv answers an id it does not have, or does not have yet, with no entry. That is a
    failure: the paper is tried again, and after the tries it is stored with the reason.
    """
    page = poll.get(
        "https://export.arxiv.org/api/query?" + urlencode({"id_list": arxiv_id}),
        pause=poll.settings.arxiv_pause_seconds,
    )
    entries = feedparser.parse(page.body).entries
    if not entries:
        raise Failed(f"arXiv has no paper {arxiv_id}")
    # Without the times feedparser worked out itself, which are not part of the record.
    return {name: value for name, value in entries[0].items() if not name.endswith("_parsed")}
