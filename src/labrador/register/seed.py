"""The seed command fills org, person, affiliation and channel once. The known command
fills known_item, which only the evaluation reads, and the cases command fills case and
case_event. Both can run again.

They read orgs.csv, people.csv, affiliations.csv, channels.csv, known_items.csv,
cases.csv and case_events.csv from a folder. The files are never in the repository.
"""

import csv
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg

from labrador.core.keys import item_key

TABLES = ("org", "person", "affiliation", "channel")


class SeedError(Exception):
    pass


def _rows(folder: Path, name: str) -> list[dict]:
    try:
        with open(folder / name, newline="") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        raise SeedError(f"there is no {name} in {folder}") from None
    for number, row in enumerate(rows, start=2):
        # The csv reader marks a row with too many or too few fields with a None.
        if None in row or None in row.values():
            raise SeedError(f"{name}, line {number}: the row does not have the header's fields")
    return [{k: v.strip() for k, v in row.items()} for row in rows]


def _reason(refused: Exception) -> str:
    """Why a row was refused, in the database's own words when it was the database."""
    if isinstance(refused, KeyError):
        return f"no column {refused}"
    return getattr(getattr(refused, "diag", None), "message_primary", None) or str(refused)


def seed(dsn: str, folder: Path) -> dict[str, int]:
    """Write every row or none. Returns the number of rows in each table."""
    with psycopg.connect(dsn) as conn:
        for table in TABLES:
            if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise SeedError(f"{table} already has rows. The seed runs once.")

        ids = {"org": {}, "person": {}}

        def owner(kind: str, name: str, file: str) -> int:
            if name not in ids.get(kind, {}):
                raise SeedError(f"{file}: no {kind} named {name}")
            return ids[kind][name]

        file = "orgs.csv"
        try:
            for row in _rows(folder, file):
                ids["org"][row["name"]] = conn.execute(
                    "INSERT INTO org (name, kind) VALUES (%s, %s) RETURNING id",
                    (row["name"], row["kind"]),
                ).fetchone()[0]
            file = "people.csv"
            for row in _rows(folder, file):
                ids["person"][row["name"]] = conn.execute(
                    "INSERT INTO person (name) VALUES (%s) RETURNING id", (row["name"],)
                ).fetchone()[0]
            file = "affiliations.csv"
            for row in _rows(folder, file):
                conn.execute(
                    "INSERT INTO affiliation (person_id, org_id, from_date, until_date, source)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    (
                        owner("person", row["person"], "affiliations.csv"),
                        owner("org", row["org"], "affiliations.csv"),
                        row["from"] or None,
                        row["until"] or None,
                        row["source"],
                    ),
                )
            file = "channels.csv"
            for row in _rows(folder, file):
                owner_id = owner(row["owner_kind"], row["owner"], "channels.csv")
                conn.execute(
                    "INSERT INTO channel (org_id, person_id, connector, address, via, only_paths, paused)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        owner_id if row["owner_kind"] == "org" else None,
                        owner_id if row["owner_kind"] == "person" else None,
                        row["connector"],
                        row["address"],
                        row["via"] or None,
                        row["only"].split() or None,
                        # X channels are seeded as paused. X costs money, so a person resumes each one.
                        row["paused"] == "yes" or row["connector"] == "x",
                    ),
                )
        except (psycopg.Error, KeyError) as refused:
            # A value the tables do not take, or a column the file lacks.
            raise SeedError(f"{file}: {_reason(refused)}") from None
        return {
            table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLES
        }


def _time(text: str) -> tuple[datetime, bool]:
    """A time of a case file, in UTC, and whether it is a date alone."""
    time = datetime.fromisoformat(text)
    try:
        date.fromisoformat(text)
        alone = True
    except ValueError:
        alone = False
    return (time if time.tzinfo else time.replace(tzinfo=timezone.utc)), alone


def _names(text: str) -> list[str]:
    """What a case's inference must name, or must not, split by |."""
    return [name.strip() for name in text.split("|") if name.strip()]


# The files of each reader's cases. The AI team's are loaded apart, so neither load touches the other's rows.
CASE_FILES = {"investment": ("cases.csv", "case_events.csv"), "ai": ("ai_cases.csv", "ai_case_events.csv")}


def cases(dsn: str, folder: Path, reader: str = "investment") -> dict[str, int]:
    """Fill case and case_event from cases.csv and case_events.csv, in place of the investment team's cases. With the
    reader ai, from ai_cases.csv and ai_case_events.csv, in place of the AI team's.

    Returns the number of the reader's rows in each table.
    """
    case_file, event_file = CASE_FILES[reader]
    files = {name: _rows(folder, name) for name in (case_file, event_file)}
    with psycopg.connect(dsn) as conn:
        # The events go with their cases.
        conn.execute('DELETE FROM "case" WHERE reader = %s', (reader,))
        for file, rows in files.items():
            for number, row in enumerate(rows, start=2):
                try:
                    if file == case_file:
                        # A date alone means the start of that day, for the start, the end and the
                        # fact alike. So nothing that came out later on the last day gets into the window.
                        fact_at = _time(row["fact_time"])[0]
                        starts_at = _time(row["start"])[0] if row["start"] else None
                        ends_at = _time(row["end"])[0] if row["end"] else None
                        if starts_at and starts_at > (ends_at or fact_at):
                            raise ValueError("the window ends before it starts")
                        conn.execute(
                            'INSERT INTO "case" (id, title, fact, fact_at, starts_at, ends_at, must_name, must_not_name,'
                            " kind, sure, reader) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            (
                                int(row["case"]),
                                row["title"],
                                row["fact"],
                                fact_at,
                                starts_at,
                                ends_at,
                                _names(row["must_name"]),
                                # A file of the first set of cases has no such column.
                                _names(row.get("must_not_name") or ""),
                                row["kind"],
                                row["sure"],
                                reader,
                            ),
                        )
                    else:
                        # An address that can't be read as one is refused here, with its line.
                        if row["address"]:
                            item_key(row["address"])
                        # A channel is named as in the register. One the register does not know is
                        # refused: left in, its event would be no part of the case, without a word.
                        channel = None
                        if row["connector"] or row["channel"]:
                            channel = conn.execute(
                                "SELECT id FROM channel WHERE connector = %s AND address = %s",
                                (row["connector"], row["channel"]),
                            ).fetchone()
                            if not channel:
                                raise ValueError(f"the register has no channel {row['connector']} {row['channel']}")
                        conn.execute(
                            "INSERT INTO case_event (case_id, public_at, date_only, time_from, address, channel_id, what)"
                            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (
                                int(row["case"]),
                                *_time(row["time"]),
                                row["time_from"],
                                row["address"] or None,
                                channel and channel[0],
                                row["what"],
                            ),
                        )
                except (psycopg.Error, KeyError, ValueError) as refused:
                    # A value the table does not take, a column the file lacks, or a time that is not one.
                    raise SeedError(f"{file}, line {number}: {_reason(refused)}") from None
        return {
            "case": conn.execute('SELECT count(*) FROM "case" WHERE reader = %s', (reader,)).fetchone()[0],
            "case_event": conn.execute('SELECT count(*) FROM case_event e JOIN "case" c ON c.id = e.case_id'
                                       " WHERE c.reader = %s", (reader,)).fetchone()[0],
        }


def known(dsn: str, folder: Path) -> int:
    """Fill known_item from known_items.csv, in place of what it held. Returns the number of rows."""
    file = "known_items.csv"
    rows = _rows(folder, file)
    with psycopg.connect(dsn) as conn:
        conn.execute("DELETE FROM known_item")
        for number, row in enumerate(rows, start=2):
            try:
                # An address that can't be read as one is refused here, with its line.
                for address in [row["primary_address"], *row["other_addresses"].split()]:
                    if address:
                        item_key(address)
                conn.execute(
                    "INSERT INTO known_item (list, event, title, date, primary_address, other_addresses, out_of_reach)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        row["list"],
                        row["event"],
                        row["title"],
                        date.fromisoformat(row["date"]) if row["date"] else None,
                        row["primary_address"] or None,
                        row["other_addresses"].split(),
                        # Optional: why fetch can't reach it, when a person decided so.
                        row.get("out_of_reach") or None,
                    ),
                )
            except (psycopg.Error, KeyError, ValueError) as refused:
                # A value the table does not take, a column the file lacks, or a date that is not one.
                raise SeedError(f"{file}, line {number}: {_reason(refused)}") from None
    return len(rows)


def _utc(text: str) -> datetime:
    """A time with its zone, such as 2026-08-04T15:07:24Z. A time with no zone could be any of them."""
    time = datetime.fromisoformat(text)
    if time.tzinfo is None:
        raise ValueError(f"{text} has no zone")
    return time.astimezone(timezone.utc)


def holdings(dsn: str, folder: Path) -> dict[tuple[str, str, date], int]:
    """Fill holding from holdings.csv, in place of what it held. Returns the positions of each document."""
    file = "holdings.csv"
    rows = _rows(folder, file)
    counts: dict[tuple[str, str, date], int] = {}
    with psycopg.connect(dsn) as conn:
        conn.execute("DELETE FROM holding")
        for number, row in enumerate(rows, start=2):
            try:
                as_of = date.fromisoformat(row["data_as_of"])
                conn.execute(
                    "INSERT INTO holding (fund, document, kind, data_as_of, public_at, public_from, rank, name, isin,"
                    " ticker, exchange, security_type, weight_pct, address)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        row["fund"], row["document"], row["kind"], as_of, _utc(row["public_from"]),
                        row["public_from_source"], int(row["rank"]) if row["rank"] else None, row["name"],
                        row["isin"] or None, row["ticker"] or None, row["exchange"] or None,
                        row["security_type"] or None, row["weight_pct"], row["source"],
                    ),
                )
            except (psycopg.Error, KeyError, ValueError) as refused:
                raise SeedError(f"{file}, line {number}: {_reason(refused)}") from None
            key = (row["fund"], row["document"], as_of)
            counts[key] = counts.get(key, 0) + 1
    return counts
