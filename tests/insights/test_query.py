"""The query tool: the agent's own SQL, read-only, over views of the database as of the run's time T,
under a role that can read those views and nothing else."""

from datetime import timedelta

import pytest

from labrador.core.settings import Settings
from labrador.insights.tools import answer
from tests.made_up import add_case
from tests.made_up.day import HOUR, T, item, live_run, rows, sim_run


def query(run, sql):
    return answer(run, "lead", "query", {"sql": sql})


def test_a_simulated_day_sees_what_was_public_by_its_time_and_nothing_later(db, dsn):
    before = item(db, "https://lab.example/before", published=T - HOUR)
    at_t = item(db, "https://lab.example/at-t", published=T)
    item(db, "https://lab.example/after", published=T + timedelta(minutes=1))
    # Found on a first poll with no date: it may be from any day, so it is in no simulation.
    item(db, "https://lab.example/undated")

    with sim_run(dsn) as run:
        assert rows(query(run, "SELECT id FROM item ORDER BY id")) == [[before], [at_t]]


def test_an_event_a_case_dates_by_hand_is_seen_from_that_time_and_the_case_is_not(db, dsn):
    essay = item(db, "https://person.example/essay")
    add_case(db, 1, T - 48 * HOUR, T, (None, "https://person.example/essay", T - 2 * HOUR))

    with sim_run(dsn) as run:
        assert rows(query(run, "SELECT id, time FROM item")) == [[essay, "2026-09-28T11:00:00+00:00"]]
        assert query(run, 'SELECT * FROM "case"').is_error


def test_a_live_run_sees_what_we_held_at_its_time(db, dsn):
    held = item(db, "https://lab.example/held", seen=T - HOUR, first_poll=False)
    old_news = item(db, "https://lab.example/old", seen=T - HOUR)
    item(db, "https://lab.example/later", seen=T + HOUR, first_poll=False)

    with live_run(dsn) as run:
        assert rows(query(run, "SELECT id FROM item ORDER BY id")) == [[held], [old_news]]


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT * FROM "case"', "SELECT * FROM case_event", "SELECT * FROM known_item", "SELECT * FROM label",
        # The tables behind the views, which hold what lies after T.
        "SELECT * FROM public.item", "SELECT * FROM public.day_run", "SELECT * FROM public.thread_state",
        # A role switched to could switch back, and read as the program.
        "SELECT set_config('role', session_user, true), (SELECT count(*) FROM public.item)",
        "SELECT set_config('role', 'postgres', true)",
    ],
)
def test_the_agent_can_not_read_the_cases_or_past_its_views(db, dsn, sql):
    item(db, "https://lab.example/after", published=T + HOUR)

    with sim_run(dsn) as run:
        refused = query(run, sql)

    assert refused.is_error
    assert "permission denied" in refused.text


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; SELECT 2",
        "DELETE FROM item",
        "UPDATE item SET title = 'x'",
        "CREATE TABLE note (x int)",
        "WITH gone AS (DELETE FROM item RETURNING id) SELECT * FROM gone",
    ],
)
def test_the_agent_can_only_read_one_select(db, dsn, sql):
    kept = item(db, "https://lab.example/a", published=T - HOUR)

    with sim_run(dsn) as run:
        assert query(run, sql).is_error
        assert rows(query(run, "SELECT id FROM item")) == [[kept]]


def test_a_query_gives_at_most_the_rows_of_the_setting_and_says_it_was_cut(db, dsn):
    for n in range(3):
        item(db, f"https://lab.example/{n}", published=T - HOUR, text="word " * 50)

    with sim_run(dsn, settings=Settings(query_rows=2, query_value_chars=20)) as run:
        found = query(run, "SELECT text FROM item")

    assert rows(found) == [["word word word word …"], ["word word word word …"]]
    assert '"cut": "2 rows of more' in found.text


def test_a_query_that_takes_too_long_is_stopped_and_the_agent_is_told(db, dsn):
    with sim_run(dsn, settings=Settings(query_seconds=0.2)) as run:
        slow = query(run, "SELECT pg_sleep(2)")
        # The run goes on: the next query is answered.
        assert rows(query(run, "SELECT 1")) == [[1]]

    assert slow.is_error
    assert "0.2 seconds" in slow.text


def test_the_holdings_of_a_document_not_yet_public_are_not_seen(db, dsn):
    for public in (T - HOUR, T + HOUR):
        db.execute(
            "INSERT INTO holding (fund, document, kind, data_as_of, public_at, public_from, name, ticker, weight_pct, address)"
            " VALUES ('Fund One', 'Report', 'full', '2026-06-30', %s, 'made up', 'Chip Maker Inc', 'CHIP', 4.1, 'https://funds.example/r.pdf')",
            (public,),
        )

    with sim_run(dsn) as run:
        assert rows(query(run, "SELECT public_at FROM holding")) == [["2026-09-28T12:00:00+00:00"]]
