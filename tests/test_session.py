"""Our side of a session: each custom tool call answered once and only once, wherever it comes from, and
the run recorded as the session ended. The session is made up; the database and the tools are real."""

import json
from decimal import Decimal

import pytest

from labrador.insights import day
from labrador.core.clock import Clock
from labrador.core.settings import Settings
from tests.made_up_day import HOUR, T, item, simulation
from tests.made_up_session import Dropped, call, client, idle, thread_created

AGENTS = {"lead": {"id": "agent_lead", "version": 3}, "analyst": {"id": "agent_analyst", "version": 2},
          "environment": "env_made_up"}
BRIEF = {"alerts": [], "moved": [], "closed": [], "instructions": [], "could_not": "Nothing."}


class NoWait(Clock):
    def sleep(self, seconds):
        pass


def go(dsn, made_up, settings=Settings(), at=T):
    return day.run_day(dsn, at, simulation(dsn), settings, made_up, AGENTS, clock=NoWait())


def calls(db):
    return [tuple(r.values()) for r in db.execute(
        "SELECT event_id, agent, tool, is_error FROM agent_call ORDER BY id").fetchall()]


def test_a_run_answers_each_call_and_is_finished_when_the_brief_is_written(db, dsn):
    item(db, "https://lab.example/a", published=T - HOUR)
    made_up = client([
        call(1, "query", {"sql": "SELECT count(*) FROM item"}),
        idle(1, "requires_action", "sevt_call1"),
        call(2, "write_brief", BRIEF),
        idle(2, "end_turn"),
    ])

    run_id = go(dsn, made_up)

    sessions = made_up.beta.sessions
    assert sessions.results() == [("sevt_call1", False), ("sevt_call2", False)]
    assert calls(db) == [("sevt_call1", "lead", "query", False), ("sevt_call2", "lead", "write_brief", False)]
    run = db.execute("SELECT status, session_id, list_cost, active_seconds FROM day_run WHERE id = %s", (run_id,)).fetchone()
    assert tuple(run.values()) == ("finished", "sesn_made_up_1", Decimal("2.10"), Decimal("90"))
    # The session is pinned to the lead's version, with the budget of the setting in cents.
    created = sessions.created[0]
    assert created["agent"] == {"type": "agent", "id": "agent_lead", "version": 3}
    assert created["budget"] == {"type": "limit", "max_list_cost": {"amount": "500", "currency": "USD"}}


def test_a_call_from_an_analysts_thread_is_answered_as_the_analysts(db, dsn):
    post = item(db, "https://lab.example/a", published=T - HOUR)
    made_up = client([
        thread_created("sthr_analyst"),
        call(1, "read_item", {"item": post}, thread="sthr_analyst"),
        call(2, "thread", {"action": "close", "thread": 1, "final_line": "x", "reason": "r"}, thread="sthr_analyst"),
        call(3, "write_brief", BRIEF),
        idle(1, "end_turn"),
    ])

    go(dsn, made_up)

    # The analyst has no thread tool, as the lead does.
    assert calls(db) == [("sevt_call1", "analyst", "read_item", False), ("sevt_call2", "analyst", "thread", True),
                         ("sevt_call3", "lead", "write_brief", False)]


def test_a_dropped_stream_is_opened_again_and_no_call_is_lost_or_answered_twice(db, dsn):
    made_up = client([
        call(1, "query", {"sql": "SELECT 1"}),
        Dropped,
        # While the stream is down, the session asks again.
        call(2, "query", {"sql": "SELECT 2"}),
        idle(1, "requires_action", "sevt_call2"),
        call(3, "write_brief", BRIEF),
        idle(2, "end_turn"),
    ])

    run_id = go(dsn, made_up)

    assert made_up.beta.sessions.results() == [("sevt_call1", False), ("sevt_call2", False), ("sevt_call3", False)]
    assert db.execute("SELECT status FROM day_run WHERE id = %s", (run_id,)).fetchone()["status"] == "finished"


def test_a_call_seen_twice_is_answered_once(db, dsn):
    once = call(1, "query", {"sql": "SELECT 1"})
    made_up = client([once, Dropped, call(2, "write_brief", BRIEF), idle(1, "end_turn")])
    # The history the run reads after the drop holds the first call again.

    go(dsn, made_up)

    assert [r[0] for r in made_up.beta.sessions.results()].count("sevt_call1") == 1


def test_a_session_at_its_budget_is_recorded_as_stopped_there(db, dsn):
    made_up = client([call(1, "query", {"sql": "SELECT 1"}), idle(1, "budget_reached")])

    run_id = go(dsn, made_up)

    run = db.execute("SELECT status FROM day_run WHERE id = %s", (run_id,)).fetchone()
    assert run["status"] == "stopped at budget"


def test_a_session_that_ends_without_a_brief_is_reminded_once_then_unfinished(db, dsn):
    made_up = client([idle(1, "end_turn"), idle(2, "end_turn")])

    run_id = go(dsn, made_up)

    run = db.execute("SELECT status, note FROM day_run WHERE id = %s", (run_id,)).fetchone()
    assert (run["status"], run["note"]) == ("unfinished", "The session ended without a brief.")
    reminders = [e for e in made_up.beta.sessions.sent if e["type"] == "user.message"]
    assert len(reminders) == 2   # the first message, and one reminder


def test_past_the_cap_on_calls_only_the_brief_is_answered(db, dsn):
    made_up = client([
        call(1, "query", {"sql": "SELECT 1"}),
        call(2, "query", {"sql": "SELECT 2"}),
        call(3, "write_brief", BRIEF),
        idle(1, "end_turn"),
    ])

    go(dsn, made_up, settings=Settings(day_tool_calls=1))

    assert made_up.beta.sessions.results() == [("sevt_call1", False), ("sevt_call2", True), ("sevt_call3", False)]
    told = [e for e in made_up.beta.sessions.sent if e.get("custom_tool_use_id") == "sevt_call2"][0]
    assert "write the brief" in told["content"][0]["text"]


def test_a_second_run_of_the_same_time_in_the_same_scope_is_refused(db, dsn):
    scope = simulation(dsn)
    day.begin(dsn, T, scope, Settings(), AGENTS).close()

    with pytest.raises(day.RunExists):
        day.begin(dsn, T, scope, Settings(), AGENTS)
    # Another scope may run the same day.
    day.begin(dsn, T, None, Settings(), AGENTS).close()


def test_a_long_session_that_drops_now_and_then_is_followed_to_its_end(db, dsn):
    # The waits of the setting allow one drop in a row. Drops apart, with events between, are each a new first.
    made_up = client([
        call(1, "query", {"sql": "SELECT 1"}), Dropped,
        call(2, "query", {"sql": "SELECT 2"}), Dropped,
        call(3, "write_brief", BRIEF), idle(1, "end_turn"),
    ])

    run_id = go(dsn, made_up, settings=Settings(retry_waits_seconds=[1]))

    assert db.execute("SELECT status FROM day_run WHERE id = %s", (run_id,)).fetchone()["status"] == "finished"
