"""The press: GDELT's index of articles, a file every 15 minutes, and each kept article read from its outlet.

An article is kept when it names a lab or a person we follow, or a company a case names, as press.kept says.
Its owner is the press: it is about what it names, never by it, and the names are in its record. The article is read
under its outlet's robots rules, only from a host that resolves to public addresses. One that can't be read keeps
GDELT's title, with the reason. Its time is the one the article states, else the time GDELT first saw it, which the
item's record keeps as the date its listing gave."""

import dataclasses
from datetime import datetime, timedelta, timezone

from labrador.core.keys import web_key
from labrador.fetch import press
from labrador.fetch.article import Listed, read_articles
from labrador.fetch.http import Failed, HostLeft, Skipped
from labrador.fetch.poll import Poll, Result

HOSTS = ("data.gdeltproject.org",)
ROBOTS = True
KEY = None
# A kept article is on its outlet's own host, which a poll may ask once the host is found to be public.
ANY_HOST = True
QUARTER = timedelta(minutes=15)


def _quarters(start: datetime, end: datetime, most: int) -> list[datetime]:
    """The index files' times from start to end, each a quarter hour, the first at or after start."""
    first = start.replace(second=0, microsecond=0, minute=start.minute - start.minute % 15)
    if first < start:
        first += QUARTER
    out = []
    while first <= end and len(out) < most:
        out.append(first)
        first += QUARTER
    return out


def poll(poll: Poll) -> Result:
    memory = poll.channel["memory"]
    if poll.until is not None:
        # A reading of the past by hand reads its window.
        start = poll.since
    elif memory.get("next") and not poll.first:
        start = datetime.fromisoformat(memory["next"])
    else:
        # A first poll reaches back only press_first_poll: from further back, eight files an hour never catch up.
        start = max(poll.since, poll.started - poll.settings.press_first_poll)
    # GDELT writes a file some minutes after its quarter hour: a regular poll asks only for those surely written.
    end = poll.until or poll.started - poll.settings.press_lag
    times = _quarters(start.astimezone(timezone.utc), end, poll.settings.press_files_per_poll)
    listed: dict[str, Listed] = {}
    missing, read_to = [], start
    for at in times:
        address = press.INDEX.format(at)
        try:
            page = poll.get(address, zipped=True)
        except Failed as failure:
            if failure.status == 404:
                # GDELT has gaps: a quarter hour with no file is passed over and named.
                missing.append(f"{at:%Y%m%d%H%M}")
                read_to = at + QUARTER
                continue
            raise
        for row in press.rows(page.body):
            hits = press.kept(row, poll.names or {})
            if not hits:
                continue
            try:
                key = web_key(row["address"])
            except ValueError:
                # An address that can't be read as one has no key, and is left out.
                continue
            listed.setdefault(key, Listed(
                address=row["address"], title=row["title"],
                record={"gdelt": {"id": row["id"], "seen": row["seen_at"].isoformat(), "outlet": row["outlet"],
                                  "names": [{"why": why, "name": name} for why, name in hits]}}))
        read_to = at + QUARTER
    def one_outlet(address, **how):
        """An outlet that won't give its page, with a 429, a 451 or any other failure, costs one try and only its own
        article, which keeps GDELT's title and the reason. The press's articles sit on many hosts, so one host's
        refusal must not hold up the others, and a by-hand read has no later poll to try again."""
        try:
            return poll.get(address, **how)
        except (HostLeft, Failed) as refused:
            raise Skipped(str(refused)) from None

    result = read_articles(dataclasses.replace(poll, get=one_outlet), listed)
    result.memory = {**(result.memory or {}), "next": read_to.isoformat()}
    # A poll that read less than the time to its end leaves the rest to the next poll.
    result.left = result.left or (bool(times) and read_to <= end - QUARTER)
    if missing:
        result.error = "GDELT had no file for " + ", ".join(missing)
    return result
