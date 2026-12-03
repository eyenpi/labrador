import re
from datetime import date, datetime, timezone

import pytest

from labrador.register.seed import SeedError, cases, known, seed
from tests.made_up import count

def rows(db, sql):
    return [tuple(r.values()) for r in db.execute(sql).fetchall()]


def test_seed_fills_the_four_tables(db, dsn, seed_folder):
    seed(dsn, seed_folder)

    assert rows(db, "SELECT name, kind FROM org ORDER BY id") == [
        ("Lab One", "lab"),
        ("Check Co", "evaluator"),
    ]
    assert rows(db, "SELECT name FROM person ORDER BY id") == [("Ada Example",), ("Bo Sample",)]
    assert rows(
        db,
        "SELECT p.name AS person, o.name AS org, a.from_date, a.until_date, a.source FROM affiliation a"
        " JOIN person p ON p.id = a.person_id JOIN org o ON o.id = a.org_id ORDER BY a.id",
    ) == [
        ("Ada Example", "Lab One", None, None, "from memory"),
        ("Bo Sample", "Lab One", "2026-03", "2026-11-03", "the events list"),
        ("Bo Sample", "Check Co", "2026-11-05", None, "the events list"),
    ]
    assert rows(
        db,
        "SELECT o.name AS org, p.name AS person, c.connector, c.address, c.via, c.only_paths, c.paused FROM channel c"
        " LEFT JOIN org o ON o.id = c.org_id LEFT JOIN person p ON p.id = c.person_id ORDER BY c.id",
    ) == [
        ("Lab One", None, "web", "https://lab.example/feed.xml", "feed", None, False),
        ("Lab One", None, "web", "https://lab.example/sitemap.xml", "sitemap", ["/news/", "/research/"], False),
        ("Lab One", None, "github", "org/lab-one", None, None, True),
        # An X channel is seeded as paused, whatever its row says.
        ("Lab One", None, "x", "LabOne", None, None, True),
        (None, "Ada Example", "openalex", "A123", None, None, False),
    ]


def test_a_second_seed_is_refused_and_changes_nothing(db, dsn, seed_folder):
    seed(dsn, seed_folder)
    with pytest.raises(SeedError):
        seed(dsn, seed_folder)
    assert (count(db, "channel"), count(db, "org")) == (5, 2)


def test_a_row_with_an_unknown_owner_stops_the_seed_and_nothing_is_written(db, dsn, seed_folder):
    with open(seed_folder / "channels.csv", "a") as f:
        f.write("person,Nobody Known,github,user/nobody,,,no,,\n")
    with pytest.raises(SeedError, match="Nobody Known"):
        seed(dsn, seed_folder)
    assert (count(db, "channel"), count(db, "org")) == (0, 0)


def test_a_row_with_too_many_fields_stops_the_seed_and_names_the_file(db, dsn, seed_folder):
    with open(seed_folder / "orgs.csv", "a") as f:
        f.write("Comma Lab,lab,made up,a note, with a comma and no quotes\n")
    with pytest.raises(SeedError, match="orgs.csv"):
        seed(dsn, seed_folder)
    assert count(db, "org") == 0


KNOWN = (
    "SELECT list, event, title, date, primary_address, other_addresses FROM known_item ORDER BY id"
)


def test_known_fills_the_known_items_from_their_file(db, dsn, seed_folder):
    assert known(dsn, seed_folder) == 3

    assert rows(db, KNOWN) == [
        ("investment", "1", "Lab One opens an office", date(2026, 11, 20), "https://lab.example/news/office", []),
        (
            "investment",
            "2",
            "Lab One raises money, again",
            date(2026, 11, 2),
            "https://news.example/lab-one-raises",
            ["https://lab.example/news/funding", "https://x.example/LabOne/status/1"],
        ),
        # A row with no date and no address is kept, with neither.
        ("engineering", "E1", "Lab One ships a coding tool", None, None, []),
    ]


def test_known_again_replaces_what_the_table_held(db, dsn, seed_folder):
    known(dsn, seed_folder)
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "investment,1,Lab One opens its first office,2026-11-21,https://lab.example/news/first-office,\n"
    )

    assert known(dsn, seed_folder) == 1

    assert rows(db, KNOWN) == [
        ("investment", "1", "Lab One opens its first office", date(2026, 11, 21), "https://lab.example/news/first-office", []),
    ]


def test_known_takes_why_fetch_cant_reach_an_item_when_the_file_says_so(db, dsn, seed_folder):
    # The column is optional: a file without it loads as before, with no reason.
    known(dsn, seed_folder)
    assert {row[0] for row in rows(db, "SELECT out_of_reach FROM known_item")} == {None}

    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses,out_of_reach\n"
        "engineering,B1,A paper,2026-11-19,https://arxiv.org/abs/2611.00001,,Filed under an institute the register leaves out\n"
        "engineering,B2,Another paper,2026-11-20,https://arxiv.org/abs/2611.00002,,\n"
    )
    known(dsn, seed_folder)
    assert rows(db, "SELECT event, out_of_reach FROM known_item ORDER BY id") == [
        ("B1", "Filed under an institute the register leaves out"),
        ("B2", None),
    ]


KNOWN_HEADER = "list,event,title,date,primary_address,other_addresses\n"
# Each file that can't be loaded, with what the error names.
REFUSED_KNOWN_FILES = {
    "a list the table does not take": (
        KNOWN_HEADER + "marketing,1,Lab One hires a marketer,2026-11-21,https://lab.example/news/marketer,\n",
        "known_items.csv, line 2",
    ),
    "a date that is not a date": (
        KNOWN_HEADER
        + "investment,1,Lab One opens an office,2026-11-21,https://lab.example/news/office,\n"
        + "investment,2,Lab One hires a marketer,2026-11,https://lab.example/news/marketer,\n",
        "known_items.csv, line 3",
    ),
    "an address that can't be read as one": (
        KNOWN_HEADER + "investment,1,Lab One opens an office,2026-11-21,https://lab.example:99999/news/office,\n",
        "known_items.csv, line 2",
    ),
    "the same event twice": (
        KNOWN_HEADER
        + "investment,1,Lab One opens an office,2026-11-21,https://lab.example/news/office,\n"
        + "investment,1,Lab One opens an office again,2026-11-22,https://lab.example/news/office-2,\n",
        "known_items.csv, line 3",
    ),
    "a column that is missing": (
        "list,event,title,date,primary_address\n"
        "investment,1,Lab One opens an office,2026-11-21,https://lab.example/news/office\n",
        "known_items.csv, line 2: no column 'other_addresses'",
    ),
}


@pytest.mark.parametrize("what", REFUSED_KNOWN_FILES)
def test_a_known_file_that_cant_be_loaded_names_its_line_and_leaves_the_known_items_as_they_were(
    db, dsn, seed_folder, what
):
    known(dsn, seed_folder)
    text, named = REFUSED_KNOWN_FILES[what]
    (seed_folder / "known_items.csv").write_text(text)

    with pytest.raises(SeedError, match=re.escape(named)):
        known(dsn, seed_folder)

    assert count(db, "known_item") == 3


def test_a_value_the_database_refuses_stops_the_seed_and_names_the_file(db, dsn, seed_folder):
    with open(seed_folder / "orgs.csv", "a") as f:
        f.write("Corner Shop,shop,made up,\n")
    with pytest.raises(SeedError, match="orgs.csv"):
        seed(dsn, seed_folder)
    assert count(db, "org") == 0


def at(month, day, hour=0, minute=0, second=0):
    return datetime(2026, month, day, hour, minute, second, tzinfo=timezone.utc)


def test_cases_fills_the_cases_and_their_events_from_their_two_files(db, dsn, seed_folder):
    seed(dsn, seed_folder)

    assert cases(dsn, seed_folder) == {"case": 2, "case_event": 4}

    assert rows(db, 'SELECT id, title, fact_at, starts_at, ends_at, must_name, kind FROM "case" ORDER BY id') == [
        (1, "Lab One's essay moves two groups of shares", at(11, 16, 14, 30), at(11, 9), at(11, 16, 14, 30),
         ["widget makers, up", "gadget makers, down"], "came from"),
        # A window may be left open at either end, and what must be named may be left to a person.
        (2, "Check Co's model and a made-up share", at(11, 20, 14, 30), None, None, [], "came next"),
    ]
    # An event's channel is the register's own row, found by its connector and address.
    events = (
        "SELECT e.case_id, e.public_at, e.date_only, left(e.time_from, 7), e.address, c.connector, c.address AS channel"
        " FROM case_event e LEFT JOIN channel c ON c.id = e.channel_id ORDER BY e.id"
    )
    assert rows(db, events) == [
        (1, at(11, 14, 16, 20, 7), False, "by hand", "https://lab.example/news/essay", "web", "https://lab.example/sitemap.xml"),
        # A date alone, when no time is known. The event was on X, so it has a channel and no address.
        (1, at(11, 14), True, "the pre", None, "x", "LabOne"),
        (1, at(11, 13, 9), False, "the fee", "https://lab.example/news/office", "web", "https://lab.example/feed.xml"),
        # Not on a channel we follow: an address, and no channel.
        (2, at(11, 19), True, "the pre", "https://investor.example/news/model", None, None),
    ]
    assert rows(db, 'SELECT fact, sure FROM "case" WHERE id = 2') == [
        ("On 20 November 2026 a made-up share rose 12%.", "the move is solid. No channel yet"),
    ]


CASES_HEADER = "case,title,fact,fact_time,start,end,must_name,kind,sure\n"
EVENTS_HEADER = "case,time,time_from,address,connector,channel,what\n"
# Each pair of files that can't be loaded, with what the error names.
REFUSED_CASE_FILES = {
    "a time that is not a time": (
        CASES_HEADER + "1,A case,A fact.,the 16th of November,,,,came from,solid\n",
        EVENTS_HEADER,
        "cases.csv, line 2",
    ),
    "a kind the table does not take": (
        CASES_HEADER + "1,A case,A fact.,2026-11-16T14:30:00Z,,,,came first,solid\n",
        EVENTS_HEADER,
        "cases.csv, line 2",
    ),
    "a window that ends before it starts": (
        CASES_HEADER + "1,A case,A fact.,2026-11-16T14:30:00Z,2026-11-16T00:00:00Z,2026-11-09T00:00:00Z,,came from,solid\n",
        EVENTS_HEADER,
        "cases.csv, line 2",
    ),
    "an event of a case that is not in the file": (
        CASES_HEADER + "1,A case,A fact.,2026-11-16T14:30:00Z,,,,came from,solid\n",
        EVENTS_HEADER + "1,2026-11-14,the press,,,,An event\n" + "7,2026-11-14,the press,,,,An event of no case\n",
        "case_events.csv, line 3",
    ),
    "an event at an address that can't be read as one": (
        CASES_HEADER + "1,A case,A fact.,2026-11-16T14:30:00Z,,,,came from,solid\n",
        EVENTS_HEADER + "1,2026-11-14,the press,https://lab.example:99999/news/x,,,An event\n",
        "case_events.csv, line 2",
    ),
    "an event with a connector and no channel": (
        CASES_HEADER + "1,A case,A fact.,2026-11-16T14:30:00Z,,,,came from,solid\n",
        EVENTS_HEADER + "1,2026-11-14,the press,,web,,An event\n",
        "case_events.csv, line 2",
    ),
    # Its address has a slash too many. Left in, the event would be no part of its case, without a word.
    "an event on a channel the register does not know": (
        CASES_HEADER + "1,A case,A fact.,2026-11-16T14:30:00Z,,,,came from,solid\n",
        EVENTS_HEADER + "1,2026-11-14,the press,,web,https://lab.example/feed.xml/,An event\n",
        "case_events.csv, line 2: the register has no channel web https://lab.example/feed.xml/",
    ),
}


@pytest.mark.parametrize("what", REFUSED_CASE_FILES)
def test_case_files_that_cant_be_loaded_name_the_file_and_line_and_leave_the_cases_as_they_were(db, dsn, seed_folder, what):
    seed(dsn, seed_folder)
    cases(dsn, seed_folder)
    case_rows, event_rows, named = REFUSED_CASE_FILES[what]
    (seed_folder / "cases.csv").write_text(case_rows)
    (seed_folder / "case_events.csv").write_text(event_rows)

    with pytest.raises(SeedError, match=re.escape(named)):
        cases(dsn, seed_folder)

    assert (count(db, "case"), count(db, "case_event")) == (2, 4)


def test_cases_again_replaces_what_the_two_tables_held(db, dsn, seed_folder):
    seed(dsn, seed_folder)
    cases(dsn, seed_folder)
    (seed_folder / "cases.csv").write_text(CASES_HEADER + "3,Another case,Another fact.,2026-11-21T14:30:00Z,,,,came from,weak\n")
    (seed_folder / "case_events.csv").write_text(EVENTS_HEADER + "3,2026-11-20,the press,,,,Its one event\n")

    assert cases(dsn, seed_folder) == {"case": 1, "case_event": 1}

    assert rows(db, "SELECT c.id, e.what FROM \"case\" c JOIN case_event e ON e.case_id = c.id") == [(3, "Its one event")]


def test_a_window_written_in_dates_alone_runs_from_the_start_of_its_first_day_to_the_start_of_its_last(db, dsn, seed_folder):
    (seed_folder / "cases.csv").write_text(
        CASES_HEADER
        + "1,A case in days,A fact.,2026-11-17,2026-11-09,2026-11-16,,came from,solid\n"
        + "2,A case with no end,A fact.,2026-11-17,,,,came from,solid\n"
    )
    (seed_folder / "case_events.csv").write_text(EVENTS_HEADER)

    cases(dsn, seed_folder)

    # An end written as a date alone means the start of that day, and so does a fact's day.
    # Nothing that came out later that day may get into the window.
    assert rows(db, 'SELECT id, starts_at, ends_at, fact_at FROM "case" ORDER BY id') == [
        (1, at(11, 9), at(11, 16), at(11, 17)),
        (2, None, None, at(11, 17)),
    ]


def test_a_case_file_that_is_not_there_is_said_plainly(db, dsn, seed_folder):
    (seed_folder / "case_events.csv").unlink()

    with pytest.raises(SeedError, match="case_events.csv"):
        cases(dsn, seed_folder)


def test_a_time_written_with_a_space_is_a_time_and_not_a_date_alone(db, dsn, seed_folder):
    (seed_folder / "cases.csv").write_text(CASES_HEADER + "1,A case,A fact.,2026-11-16 14:30,,,,came from,solid\n")
    (seed_folder / "case_events.csv").write_text(EVENTS_HEADER + "1,2026-11-14 10,the press,,,,An event at ten\n")

    cases(dsn, seed_folder)

    assert rows(db, "SELECT public_at, date_only FROM case_event") == [(at(11, 14, 10), False)]
    assert rows(db, 'SELECT fact_at FROM "case"') == [(at(11, 16, 14, 30),)]


def test_cases_of_the_second_set_load_with_their_kinds_and_what_they_must_not_name(db, dsn, seed_folder):
    # The second set of cases adds stories, ties for the map and controls, and a column for what an
    # inference must not name. A file of the first set, with no such column, still loads.
    seed(dsn, seed_folder)
    (seed_folder / "cases.csv").write_text(
        "case,title,fact,fact_time,start,end,must_name,must_not_name,kind,sure\n"
        "1,A made-up control,Nothing moved.,2026-11-20T21:00:00Z,2026-11-13T00:00:00Z,,,"
        '"Widget Co, down | Gadget Co, down",control,solid\n'
        "2,A made-up story,A made-up partner answered.,2026-11-20T21:00:00Z,,,one story from five publishers,,story,solid\n"
        "3,A made-up filing,A made-up tie.,2026-11-20T21:00:00Z,,,the tie Lab One to Widget Co,an alert,map,solid\n"
    )
    (seed_folder / "case_events.csv").write_text(EVENTS_HEADER)

    assert cases(dsn, seed_folder) == {"case": 3, "case_event": 0}

    assert rows(db, 'SELECT id, kind, must_name, must_not_name FROM "case" ORDER BY id') == [
        (1, "control", [], ["Widget Co, down", "Gadget Co, down"]),
        (2, "story", ["one story from five publishers"], []),
        (3, "map", ["the tie Lab One to Widget Co"], ["an alert"]),
    ]
