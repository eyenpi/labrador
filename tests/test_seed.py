import re
from datetime import date

import pytest

from labrador.seed import SeedError, known, seed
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
