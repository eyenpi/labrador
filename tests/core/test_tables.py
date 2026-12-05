import re
from importlib import resources

import psycopg
import pytest

from labrador.core import db as labrador_db
from tests.made_up import count

# The eight tables of the page, run, which records each run of fetch, the known items,
# which only the evaluation reads, the cases, how deletions on X are learnt, and the two
# tables of the filter.
TABLES = {
    "org", "person", "affiliation", "channel", "item", "sighting", "fetch", "problem", "run", "known_item",
    "case", "case_event", "x_stream", "x_recheck", "x_lookup", "filter_result", "label", "holding",
    "item_time", "simulation", "day_run", "thread", "thread_state", "thread_item", "reading", "brief", "source", "agent_call", "removed_run",
    "ai_session", "ai_reading", "ai_brief", "mark", "contributor_run", "contribution", "contributor",
    "register_session", "register_change", "register_brief",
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
        "0005_x_deletions.sql", "0006_filter.sql", "0007_cases_and_lookups.sql", "0008_label_sent.sql",
        "0009_pairs.sql", "0010_left_later.sql", "0011_insights.sql", "0012_periods.sql", "0013_removed_run.sql",
        "0014_ai_team.sql", "0015_marks.sql", "0016_contributors.sql", "0017_press.sql", "0018_simulations_from_the_page.sql", "0019_report.sql", "0020_register_agent.sql", "0021_item_time_date_only.sql",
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


# Going back is shipping the version before again, and the database changes only go forward. So
# a migration may not take away what the version before it reads, nor refuse what it writes.
# This reads the SQL of each change. It does not run the version before on the new tables.
# A unique index or a constraint dropped can break what the version before relies on, such as an
# ON CONFLICT, so those count too.
DROPS_A_THING = re.compile(
    r"\bDROP (TABLE|VIEW|MATERIALIZED VIEW|TYPE|SCHEMA|FUNCTION|SEQUENCE|INDEX)\b", re.IGNORECASE
)
ALTERS_A_TABLE = re.compile(r"\bALTER TABLE (IF EXISTS )?(ONLY )?\S+ (.*)", re.IGNORECASE | re.DOTALL)
UNSAFE_ACTIONS = re.compile(
    # A column or a constraint dropped.
    r"^DROP "
    # A column's type changed, made NOT NULL, or left without the default the version before relies on.
    r"|^ALTER .*\b(TYPE|SET NOT NULL|DROP DEFAULT)\b"
    # A new rule can refuse a row the version before writes.
    r"|^ADD (CONSTRAINT|PRIMARY KEY|UNIQUE|CHECK|FOREIGN KEY|EXCLUDE)\b"
    # A new column the version before does not write must have a value without it.
    r"|^ADD (?!.*\bDEFAULT\b).*\bNOT NULL\b",
    re.IGNORECASE,
)


def actions(text: str) -> list[str]:
    """The parts of an ALTER TABLE, split at the commas that are not inside brackets."""
    parts, depth, part = [], 0, ""
    for char in text:
        depth += {"(": 1, ")": -1}.get(char, 0)
        if char == "," and depth == 0:
            parts.append(part.strip())
            part = ""
        else:
            part += char
    return parts + [part.strip()]


def takes_away(sql: str) -> list[str]:
    # Comments say what a file does, and may name what it must not do.
    code = re.sub(r"--[^\n]*|/\*.*?\*/", "", sql, flags=re.DOTALL)
    found = []
    # A statement inside a block such as DO $$ ... $$ is read as one of its own.
    for statement in (" ".join(one.split()) for one in code.split(";")):
        if DROPS_A_THING.search(statement) or re.search(r"\bRENAME\b", statement, re.IGNORECASE):
            found.append(statement)
        elif altered := ALTERS_A_TABLE.search(statement):
            found += [action for action in actions(altered.group(3)) if UNSAFE_ACTIONS.search(action)]
    return found


# Changes the rule above sees, read by a person and found safe for the version before, each with why.
SEEN_SAFE = {
    "0007_cases_and_lookups.sql": {
        # The rule on case.kind is widened: the version before writes only the kinds it knows.
        "DROP CONSTRAINT case_kind_check",
        "ADD CONSTRAINT case_kind_check CHECK (kind IN ('came from', 'came next', 'story', 'map', 'control'))",
    },
    "0011_insights.sql": {
        # The rule on org.kind is widened: the version before writes only the kinds it knows.
        "DROP CONSTRAINT org_kind_check",
        "ADD CONSTRAINT org_kind_check CHECK (kind IN ('lab', 'evaluator', 'company'))",
    },
    "0017_press.sql": {
        # The rules on org.kind and channel.connector are widened: the version before writes only what it knows.
        "DROP CONSTRAINT org_kind_check",
        "ADD CONSTRAINT org_kind_check CHECK (kind IN ('lab', 'evaluator', 'company', 'press'))",
        "DROP CONSTRAINT channel_connector_check",
        "ADD CONSTRAINT channel_connector_check CHECK (connector IN ('web', 'page', 'openalex', 'github', 'huggingface', 'x', 'press'))",
    },
}


def test_no_migration_takes_away_what_the_version_before_it_reads_or_refuses_what_it_writes():
    for f in resources.files("labrador.migrations").iterdir():
        if f.name.endswith(".sql"):
            assert [found for found in takes_away(f.read_text()) if found not in SEEN_SAFE.get(f.name, set())] == [], f.name


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE known_item;",
        'ALTER TABLE "fetch" DROP COLUMN case_from;',
        "ALTER TABLE item RENAME COLUMN text TO body;",
        "ALTER TABLE item RENAME TO thing;",
        "ALTER TABLE item ALTER COLUMN title TYPE varchar(80);",
        "ALTER TABLE item ALTER COLUMN title SET DATA TYPE varchar(80);",
        "ALTER TABLE item ALTER COLUMN title SET NOT NULL;",
        "ALTER TABLE item ADD COLUMN lang text NOT NULL;",
        "ALTER TABLE item ADD lang text NOT NULL REFERENCES org;",
        "ALTER TABLE item DROP title;",
        "ALTER TABLE item ALTER title TYPE varchar(80);",
        "ALTER TABLE item ADD COLUMN price numeric(10,2) NOT NULL;",
        "ALTER TABLE item ADD COLUMN lang text, ADD COLUMN size int NOT NULL;",
        "ALTER TABLE item ADD CONSTRAINT short CHECK (length(title) < 80);",
        "ALTER TABLE item ALTER COLUMN title DROP DEFAULT;",
        "/* made up */ ALTER TABLE item DROP COLUMN title;",
        "DO $$ BEGIN ALTER TABLE item DROP COLUMN title; END $$;",
        # The version before relies on a unique index for ON CONFLICT, and on its constraints.
        "DROP INDEX problem_one_open;",
        "ALTER TABLE item DROP CONSTRAINT item_key_key;",
    ],
)
def test_a_change_the_version_before_could_not_run_on_is_seen(sql):
    assert takes_away(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE note (id bigint NOT NULL, text text NOT NULL);",
        "ALTER TABLE item ADD COLUMN lang text;",
        "ALTER TABLE item ADD COLUMN checked boolean NOT NULL DEFAULT false;",
        "-- Never DROP TABLE item here.\nCREATE INDEX ON item (published_at);",
        "ALTER TABLE item ADD COLUMN price numeric(10,2), ADD COLUMN size int NOT NULL DEFAULT 0;",
        "ALTER TABLE item ALTER COLUMN title DROP NOT NULL;",
    ],
)
def test_a_change_the_version_before_still_runs_on_passes(sql):
    assert takes_away(sql) == []
