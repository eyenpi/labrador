import psycopg
import pytest

from labrador import db as labrador_db
from tests.made_up import count

# The eight tables of the page, run, which records each run of fetch, the known items,
# which only the evaluation reads, the cases, how deletions on X are learnt, and the two
# tables of the filter.
TABLES = {
    "org", "person", "affiliation", "channel", "item", "sighting", "fetch", "problem", "run", "known_item",
    "case", "case_event", "x_stream", "x_recheck", "x_lookup", "filter_result", "label",
}


def test_the_tables_exist(db):
    rows = db.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
    ).fetchall()
    assert {r["table_name"] for r in rows} - {"migration"} == TABLES


def test_migrate_applies_each_file_once(blank):
    # The table that keeps count of the files is itself made by the first file.
    assert labrador_db.migrate(blank) == [
        "0000_migration.sql", "0001_tables.sql", "0002_run.sql", "0003_known_item.sql", "0004_case.sql",
        "0005_x_deletions.sql", "0006_filter.sql",
    ]
    assert labrador_db.migrate(blank) == []


SETUP = """
INSERT INTO org (name, kind) VALUES ('Lab One', 'lab');
INSERT INTO person (name) VALUES ('Ada Example');
INSERT INTO channel (org_id, connector, address, via)
    VALUES (1, 'web', 'https://lab.example/feed.xml', 'feed');
INSERT INTO item (key, address, first_seen_at, record)
    VALUES ('https://lab.example/a', 'https://lab.example/a', now(), '{}');
INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (1, 1, now(), true);
INSERT INTO problem (kind, channel_id, what, since, try)
    VALUES ('channel_failing', 1, 'it broke', now(), 'look at it');
INSERT INTO known_item (list, event, title, date) VALUES ('investment', '1', 'Lab One opens an office', '2026-11-20');
INSERT INTO item (key, address, first_seen_at, record)
    VALUES ('https://lab.example/b', 'https://lab.example/b', now(), '{}');
INSERT INTO filter_result (item_id, questions, model, settings, result, reason, run_at, decided_at)
    VALUES (1, 1, 'jev-1.14.0', '{"keep_from": 2}', 'routine', 'routine: first hand', now(), now());
INSERT INTO label (item_id, source, item_set, labelled_at) VALUES (1, 'claude opus', 'tuning', now());
"""

RESULT = "INSERT INTO filter_result (item_id, questions, model, settings, result, reason, first_item_id, run_at, decided_at)"

REFUSED = {
    "a second org of the same name": "INSERT INTO org (name, kind) VALUES ('Lab One', 'lab')",
    "an org of an unknown kind": "INSERT INTO org (name, kind) VALUES ('Lab Two', 'shop')",
    "a second person of the same name": "INSERT INTO person (name) VALUES ('Ada Example')",
    "a channel with no owner": "INSERT INTO channel (connector, address) VALUES ('github', 'org/one')",
    "a channel with two owners": "INSERT INTO channel (org_id, person_id, connector, address)"
    " VALUES (1, 1, 'github', 'org/one')",
    "a second channel for the same address": "INSERT INTO channel (person_id, connector, address, via)"
    " VALUES (1, 'web', 'https://lab.example/feed.xml', 'feed')",
    "a channel of an unknown connector": "INSERT INTO channel (org_id, connector, address)"
    " VALUES (1, 'gopher', 'x')",
    "a web channel that does not say how it is read": "INSERT INTO channel (org_id, connector, address)"
    " VALUES (1, 'web', 'https://lab.example/blog')",
    "a channel that is not web and says how it is read": "INSERT INTO channel (org_id, connector, address, via)"
    " VALUES (1, 'github', 'org/one', 'feed')",
    "a second copy of an item": "INSERT INTO item (key, address, first_seen_at, record)"
    " VALUES ('https://lab.example/a', 'https://lab.example/a?x=1', now(), '{}')",
    "a second sighting of an item by one channel": "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll)"
    " VALUES (1, 1, now(), false)",
    "a sighting of an item that does not exist": "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll)"
    " VALUES (99, 1, now(), false)",
    "a poll of a channel that does not exist": 'INSERT INTO "fetch" (channel_id, started_at, ended_at, status)'
    " VALUES (99, now(), now(), 'ok')",
    "a second open problem of one kind for one channel": "INSERT INTO problem (kind, channel_id, what, since, try)"
    " VALUES ('channel_failing', 1, 'again', now(), 'look')",
    "an affiliation with a date in another form": "INSERT INTO affiliation (person_id, org_id, from_date, source)"
    " VALUES (1, 1, '5 Nov 2026', 'made up')",
    "a known item on a list that is not one of the two": "INSERT INTO known_item (list, event, title)"
    " VALUES ('marketing', '2', 'A made-up event')",
    "a second known item for the same event on one list": "INSERT INTO known_item (list, event, title)"
    " VALUES ('investment', '1', 'Again')",
    "a result that is not one of the four": RESULT
    + " VALUES (2, 1, 'jev-1.14.0', '{}', 'interesting', 'a guess', NULL, now(), now())",
    "a second result for an item under the same versions": RESULT
    + " VALUES (1, 1, 'jev-1.14.0', '{\"keep_from\": 2}', 'kept', 'kept again', NULL, now(), now())",
    "a repeat that names no first item": RESULT + " VALUES (2, 1, 'jev-1.14.0', '{}', 'repeat', 'r', NULL, now(), now())",
    "a result that is no repeat and names a first item": RESULT
    + " VALUES (2, 1, 'jev-1.14.0', '{}', 'kept', 'k', 1, now(), now())",
    "a repeat of itself": RESULT + " VALUES (2, 1, 'jev-1.14.0', '{}', 'repeat', 'r', 2, now(), now())",
    "a result for an item that does not exist": RESULT
    + " VALUES (99, 1, 'jev-1.14.0', '{}', 'kept', 'k', NULL, now(), now())",
    "a label from a source that is not one of the four": "INSERT INTO label (item_id, source, labelled_at)"
    " VALUES (1, 'a friend', now())",
    "a label in a set that is not one of the four": "INSERT INTO label (item_id, source, item_set, labelled_at)"
    " VALUES (1, 'claude sonnet', 'favourites', now())",
    "a second label of an item by one source in one set": "INSERT INTO label (item_id, source, item_set, labelled_at)"
    " VALUES (1, 'claude opus', 'tuning', now())",
}


@pytest.mark.parametrize("what", REFUSED)
def test_the_database_refuses(db, what):
    db.execute(SETUP)
    with pytest.raises(psycopg.errors.IntegrityError):
        db.execute(REFUSED[what])


def test_a_problem_can_open_again_after_it_cleared(db):
    db.execute(SETUP)
    db.execute("UPDATE problem SET cleared_at = now()")
    db.execute(
        "INSERT INTO problem (kind, channel_id, what, since, try)"
        " VALUES ('channel_failing', 1, 'again', now(), 'look')"
    )
    assert count(db, "problem") == 2
