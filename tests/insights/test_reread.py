"""A thread read again as a past run had it: the analyst at the run's T, in its scope, with the thread's
items at the end of that run and without the reading that run wrote, and nothing stored. Two versions of
the prompts are compared this way on the same inputs. The session is made up; the database and the tools
are real."""

import json

import pytest

from labrador.insights import day
from labrador.core.settings import Settings
from tests.made_up.day import HOUR, T, item, sim_run
from tests.made_up.session import call, client, idle
from tests.made_up.readings import LEANING, claim, open_thread, reading, setup
from tests.made_up.session import AGENTS, NoWait
def stored(db):
    return db.execute("SELECT (SELECT count(*) FROM agent_call) AS calls, (SELECT count(*) FROM reading) AS readings,"
                      " (SELECT count(*) FROM thread_state) AS states").fetchone()


def answered(made_up, event_id):
    return next(e for e in made_up.beta.sessions.sent if e.get("custom_tool_use_id") == event_id)


def test_a_thread_is_read_again_at_the_runs_time_and_nothing_is_stored(db, dsn):
    post = setup(db)
    later = item(db, "https://lab.example/later", published=T + HOUR)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
    good = reading(thread_id, post, claim({"item": post}, "who joins us from Data Store Inc"), companies=[LEANING])
    made_up = client([
        call(1, "query", {"sql": "SELECT id FROM item ORDER BY id"}),
        idle(1, "requires_action", "sevt_call1"),
        call(2, "write_reading", good),
        idle(2, "requires_action", "sevt_call2"),
        idle(3, "end_turn"),
    ])
    before = stored(db)

    got = day.reread(dsn, run.id, thread_id, Settings(), made_up, AGENTS, clock=NoWait())

    # The analyst at the version the lead's roster names, told the thread and its items.
    sessions = made_up.beta.sessions
    assert sessions.created[0]["agent"] == {"type": "agent", "id": "agent_analyst", "version": 2}
    told = sessions.sent[0]["content"][0]["text"]
    assert f"Thread {thread_id}" in told and f"Its items: {post}." in told and later != post
    # It is told T, to judge whether a company's market has traded on the news yet.
    assert told.startswith("The run's time T is 2026-09-28 13:00 UTC.")
    # Its tools answer at the run's T: the item published after T is not there.
    assert json.loads(answered(made_up, "sevt_call1")["content"][0]["text"])["rows"] == [[post]]
    assert got["status"] == "finished"
    assert [r["companies"] for r in got["readings"]] == [[LEANING | {"holding": False}]]
    assert got["cost"] == 2.10
    assert stored(db) == before
    assert db.execute("SELECT count(*) AS n FROM pg_namespace WHERE nspname LIKE 'run\\_%'").fetchone()["n"] == 0


def test_the_reading_the_run_wrote_is_hidden_and_an_earlier_runs_is_seen(db, dsn):
    post = setup(db)
    good = claim({"item": post}, "who joins us from Data Store Inc")
    with sim_run(dsn, at=T - HOUR / 2) as earlier:
        thread_id = open_thread(earlier, post)
        seen = json.loads(day.tools.answer(earlier, "lead", "write_reading", reading(thread_id, post, good)).text)["reading"]
    with sim_run(dsn, simulation_id=earlier.simulation_id) as run:
        assert not day.tools.answer(run, "lead", "write_reading", reading(thread_id, post, good)).is_error
    made_up = client([call(1, "query", {"sql": "SELECT id FROM reading ORDER BY id"}), idle(1, "requires_action", "sevt_call1"),
                      idle(2, "end_turn")])

    got = day.reread(dsn, run.id, thread_id, Settings(), made_up, AGENTS, clock=NoWait())

    assert json.loads(answered(made_up, "sevt_call1")["content"][0]["text"])["rows"] == [[seen]]
    # A session that ends with no reading is done, and says so: it is not reminded of a brief.
    assert (got["status"], got["readings"]) == ("finished", [])
    assert len(made_up.beta.sessions.sent) == 2


def test_a_thread_the_run_could_not_see_is_refused_before_any_session(db, dsn):
    with sim_run(dsn) as run:
        pass
    made_up = client([])

    with pytest.raises(ValueError, match="Thread 99"):
        day.reread(dsn, run.id, 99, Settings(), made_up, AGENTS, clock=NoWait())
    assert made_up.beta.sessions.created == []
    # The lock is let go, so another run can start.
    with sim_run(dsn, at=T + 24 * HOUR):
        pass


def test_a_reread_waits_for_no_run_and_is_refused_while_one_is_going(db, dsn):
    with sim_run(dsn) as finished:
        pass
    with sim_run(dsn, at=T + 24 * HOUR):
        with pytest.raises(day.Busy):
            day.reread(dsn, finished.id, 1, Settings(), client([]), AGENTS, clock=NoWait())
