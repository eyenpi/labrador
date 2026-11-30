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

from labrador.cases import end_of_day
from labrador.keys import item_key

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
                        # X channels are seeded as paused, until the one-dollar test.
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
    return (time if time.tzinfo else time.replace(tzinfo=timezone.utc)), "T" not in text and ":" not in text


def cases(dsn: str, folder: Path) -> dict[str, int]:
    """Fill case and case_event from cases.csv and case_events.csv, in place of what they held.

    Returns the number of rows in each table.
    """
    files = {name: _rows(folder, name) for name in ("cases.csv", "case_events.csv")}
    with psycopg.connect(dsn) as conn:
        # The events go with their cases.
        conn.execute('DELETE FROM "case"')
        for file, rows in files.items():
            for number, row in enumerate(rows, start=2):
                try:
                    if file == "cases.csv":
                        conn.execute(
                            'INSERT INTO "case" (id, title, fact, fact_at, starts_at, ends_at, must_name, kind, sure)'
                            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            (
                                int(row["case"]),
                                row["title"],
                                row["fact"],
                                # A window written in dates alone runs from the start of its
                                # first day to the end of its last. So does the day of a fact.
                                end_of_day(*_time(row["fact_time"])),
                                _time(row["start"])[0] if row["start"] else None,
                                end_of_day(*_time(row["end"])) if row["end"] else None,
                                [name.strip() for name in row["must_name"].split("|") if name.strip()],
                                row["kind"],
                                row["sure"],
                            ),
                        )
                    else:
                        # An address that can't be read as one is refused here, with its line.
                        if row["address"]:
                            item_key(row["address"])
                        conn.execute(
                            "INSERT INTO case_event"
                            " (case_id, public_at, date_only, time_from, address, connector, channel, what)"
                            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                            (
                                int(row["case"]),
                                *_time(row["time"]),
                                row["time_from"],
                                row["address"] or None,
                                row["connector"] or None,
                                row["channel"] or None,
                                row["what"],
                            ),
                        )
                except (psycopg.Error, KeyError, ValueError) as refused:
                    # A value the table does not take, a column the file lacks, or a time that is not one.
                    raise SeedError(f"{file}, line {number}: {_reason(refused)}") from None
        return {
            "case": conn.execute('SELECT count(*) FROM "case"').fetchone()[0],
            "case_event": conn.execute("SELECT count(*) FROM case_event").fetchone()[0],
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
                    "INSERT INTO known_item (list, event, title, date, primary_address, other_addresses)"
                    " VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        row["list"],
                        row["event"],
                        row["title"],
                        date.fromisoformat(row["date"]) if row["date"] else None,
                        row["primary_address"] or None,
                        row["other_addresses"].split(),
                    ),
                )
            except (psycopg.Error, KeyError, ValueError) as refused:
                # A value the table does not take, a column the file lacks, or a date that is not one.
                raise SeedError(f"{file}, line {number}: {_reason(refused)}") from None
    return len(rows)
