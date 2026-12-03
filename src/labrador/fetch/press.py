"""The press, read through GDELT's index of articles. Its design is the section "The next step: the press" of
docs/steps/3-insights.md, and docs/prompts/4-press.md.

GDELT writes a file every 15 minutes, with a row for each article it saw: its address, its outlet, its title, and the
people and organisations it names, in lower case. An article is kept when it names a lab or a person we follow, or a
company a case names. A company we follow or a holding of the fund is named beside those, and keeps no article alone.
An article is about them, never by them."""

import collections
import csv
import html
import io
import random
import re
import time
import zipfile
from datetime import date, datetime, timedelta, timezone

import psycopg
from psycopg.rows import tuple_row

from labrador.core.clock import Clock
from labrador.fetch.http import Fetcher

INDEX = "https://data.gdeltproject.org/gdeltv2/{:%Y%m%d%H%M%S}.gkg.csv.zip"
# Words that a company's name carries in one place and not in another, such as Inc and Class A.
SUFFIXES = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "sa", "ag", "nv",
            "se", "llc", "lp", "holdings", "holding", "group", "class", "a", "b", "c", "adr", "the", "reg", "shs"}
TITLE = re.compile(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", re.S)


def files(day: date) -> list[str]:
    """The addresses of a day's index files, one every quarter hour, in UTC."""
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return [INDEX.format(start + timedelta(minutes=15 * n)) for n in range(96)]


def rows(data: bytes) -> list[dict]:
    """The articles of one zipped index file."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        text = z.read(z.namelist()[0]).decode("utf-8", errors="replace")
    csv.field_size_limit(1 << 30)
    out = []
    for cols in csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE):
        if len(cols) < 27 or not cols[4].startswith(("http://", "https://")):
            continue
        title = TITLE.search(cols[26])
        out.append({
            "id": cols[0], "seen_at": datetime.strptime(cols[1], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc),
            "outlet": cols[3], "address": cols[4], "title": html.unescape(title[1].strip()) if title else None,
            "persons": [p for p in cols[11].split(";") if p], "orgs": [o for o in cols[13].split(";") if o],
        })
    return out


def normal(name: str) -> str:
    """A name as both sides can be compared: lower case, letters and digits only, without the words a company's
    legal name adds."""
    words = re.sub(r"[^a-z0-9]+", " ", name.lower()).split()
    while words and words[-1] in SUFFIXES:
        words.pop()
    return " ".join(w for w in words if w != "the")


def watchlist_of(names: list[tuple[str, str]]) -> dict[str, tuple[str, str]]:
    """Each name we follow, as a normal name, with why it is followed. The first reason given for a name wins."""
    watch: dict[str, tuple[str, str]] = {}
    for reason, name in names:
        key = normal(name)
        if key:
            watch.setdefault(key, (reason, name))
    return watch


def watchlist(conn) -> dict[str, tuple[str, str]]:
    """From the register, the holdings and the cases: labs and evaluators, people, companies we follow, the fund's
    holdings, and each company a case must or must not name, the words before its first comma."""
    rows_of = conn.cursor(row_factory=tuple_row).execute
    names = [("lab" if r[1] != "company" else "company", r[0])
             for r in rows_of("SELECT name, kind FROM org WHERE kind <> 'press'")]
    names += [("person", r[0]) for r in rows_of("SELECT name FROM person")]
    names += [("holding", r[0]) for r in rows_of("SELECT DISTINCT name FROM holding")]
    for row in rows_of('SELECT must_name, must_not_name FROM "case"'):
        names += [("case", n.split(",")[0]) for n in (row[0] or []) + (row[1] or [])]
    return watchlist_of(names)


def matched(row: dict, watch: dict[str, tuple[str, str]]) -> list[tuple[str, str]]:
    """What an article names that we follow, people first, each once."""
    found: list[tuple[str, str]] = []
    for name in row["persons"] + row["orgs"]:
        hit = watch.get(normal(name))
        if hit and hit not in found:
            found.append(hit)
    return found


# What keeps an article by itself. A holding or a company is named beside one of these, never enough alone: on the
# day measured, 5 August 2026, 14 of 20 articles kept for a holding alone were not about it.
KEEPS = ("lab", "person", "case")


def kept(row: dict, watch: dict[str, tuple[str, str]]) -> list[tuple[str, str]]:
    """What an article names that we follow, when one of them keeps it by itself. Else nothing."""
    hits = matched(row, watch)
    return hits if any(why in KEEPS for why, _ in hits) else []


def measure(day: date, read, watch: dict[str, tuple[str, str]], sample: int = 20) -> dict:
    """Read a day of the index and count what the keep rule keeps and why. read(address) gives a file's bytes. It
    stores nothing. Returns the counts, the time and bytes it took, and a sample of kept rows."""
    started = time.monotonic()
    counts = {"files": 0, "failed": [], "bytes": 0, "rows": 0, "kept": 0}
    reasons, names, outlets, kept_rows = collections.Counter(), collections.Counter(), collections.Counter(), []
    seen = set()
    for address in files(day):
        try:
            data = read(address)
        except Exception as error:  # a missing quarter hour is counted, and the day goes on
            counts["failed"].append(f"{address.rsplit('/', 1)[1]}: {type(error).__name__}")
            continue
        counts["files"] += 1
        counts["bytes"] += len(data)
        for row in rows(data):
            if row["address"] in seen:
                continue
            seen.add(row["address"])
            counts["rows"] += 1
            hits = kept(row, watch)
            if hits:
                counts["kept"] += 1
                reasons.update({reason for reason, _ in hits})
                names.update(name for _, name in hits)
                outlets[row["outlet"]] += 1
                kept_rows.append(row | {"names": "; ".join(name for _, name in hits)})
    counts |= {"by_reason": dict(reasons.most_common()), "top_names": names.most_common(25),
               "top_outlets": outlets.most_common(15), "outlets": len(outlets),
               "sample": random.Random(day.toordinal()).sample(kept_rows, min(sample, len(kept_rows)))}
    counts["seconds"] = round(time.monotonic() - started, 1)
    return counts


def measure_index(dsn: str, settings, day: date) -> dict:
    """measure for a day of the index as GDELT serves it, under the request rules, with the watchlist we hold now."""
    fetcher = Fetcher(settings, Clock())
    with psycopg.connect(dsn) as conn:
        watch = watchlist(conn)
    found = measure(day, lambda address: fetcher.get(address, hosts={"data.gdeltproject.org"}, zipped=True).body, watch)
    found["watchlist"] = len(watch)
    return found
