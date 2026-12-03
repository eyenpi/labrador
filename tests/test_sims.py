"""Simulations asked from the page: each is a past period run day by day, as if the system had gone live on its
first day, by a worker that runs one day at a time, the investment team's session and then the AI team's."""

import json
from datetime import date, datetime, timezone

import pytest

from labrador.insights import day, simulations
from labrador.core.settings import Settings
from tests.made_up_session import call, client, idle
from tests.test_ai_team import AI_AGENTS, NoWait
from tests.test_session import AGENTS, BRIEF

# As on dev, which runs the simulations: its live run is off.
ON = Settings(simulations_from_page=True, day_run_hour=13, day_run_on=False)
NOW = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)


def test_a_simulation_asked_from_the_page_is_stored_with_its_title_and_period_and_waits_for_the_worker(db, dsn):
    asked = simulations.ask(dsn, "Case 2: MongoDB's CEO", date(2026, 9, 27), date(2026, 9, 29), NOW, ON)

    row = db.execute("SELECT * FROM simulation WHERE id = %s", (asked,)).fetchone()
    assert (row["title"], row["starts_on"], row["ends_on"], row["asked_at"], row["agents"], row["stop_asked_at"],
            row["ended_at"]) == ("Case 2: MongoDB's CEO", date(2026, 9, 27), date(2026, 9, 29), NOW, {}, None, None)


@pytest.mark.parametrize("settings, starts, ends, said", [
    (Settings(), date(2026, 9, 27), date(2026, 9, 29), "not started from the page here"),
    (ON, date(2026, 9, 29), date(2026, 9, 27), "ends before it starts"),
    # Today's run hour, 13:00, has passed at 16:00, so today can be simulated; tomorrow can't.
    (ON, date(2026, 12, 2), date(2026, 12, 3), "2026-12-03 13:00 UTC has not come yet"),
    (ON, date(2026, 1, 1), date(2026, 9, 1), "at most 92 days"),
])
def test_a_simulation_is_refused_with_the_reason_when_it_cant_run(dsn, settings, starts, ends, said):
    with pytest.raises(ValueError) as refused:
        simulations.ask(dsn, "A period", starts, ends, NOW, settings)

    assert said in str(refused.value)


def days_of(n):
    """The scripts of n simulated days: each day the investment team's session, then the AI team's."""
    script = []
    for d in range(n):
        script += [call(100 + 2 * d, "write_brief", BRIEF), idle(100 + 2 * d, "end_turn"),
                   call(101 + 2 * d, "write_brief", BRIEF), idle(101 + 2 * d, "end_turn")]
    return client(script)


def test_the_worker_runs_one_day_at_a_time_both_teams_in_turn_then_ends_the_simulation(db, dsn):
    asked = simulations.ask(dsn, "Two days", date(2026, 9, 28), date(2026, 9, 29), NOW, ON)
    made_up = days_of(2)

    did = [simulations.step(dsn, NOW, ON, made_up, AGENTS, AI_AGENTS, clock=NoWait()) for _ in range(3)]

    assert did[2] is None and all(did[:2])
    runs = db.execute("SELECT r.at, r.status, a.status AS ai FROM day_run r JOIN ai_session a ON a.run_id = r.id"
                      " WHERE r.simulation_id = %s ORDER BY r.at", (asked,)).fetchall()
    assert [(r["at"], r["status"], r["ai"]) for r in runs] == [
        (datetime(2026, 9, 28, 13, 0, tzinfo=timezone.utc), "finished", "finished"),
        (datetime(2026, 9, 29, 13, 0, tzinfo=timezone.utc), "finished", "finished")]
    row = db.execute("SELECT agents, ended_at FROM simulation WHERE id = %s", (asked,)).fetchone()
    # The day's agents are kept with the simulation, as one made by the command line keeps them.
    assert (row["agents"], row["ended_at"]) == (AGENTS, NOW)


def test_a_day_that_cant_finish_is_set_aside_and_stops_the_simulation_with_why_until_a_reader_runs_it_again(db, dsn):
    asked = simulations.ask(dsn, "One day", date(2026, 9, 28), date(2026, 9, 28), NOW, ON)
    made_up = client([idle(200, "retries_exhausted")])

    did = simulations.step(dsn, NOW, ON, made_up, AGENTS, AI_AGENTS, clock=NoWait())
    stopped = db.execute("SELECT stopped_why, ended_at FROM simulation WHERE id = %s", (asked,)).fetchone()
    waiting = simulations.step(dsn, NOW, ON, made_up, AGENTS, AI_AGENTS, clock=NoWait())
    simulations.again(dsn, asked)
    made_up.beta.sessions.script += days_of(1).beta.sessions.script
    again = simulations.step(dsn, NOW, ON, made_up, AGENTS, AI_AGENTS, clock=NoWait())

    assert "could not finish" in did and stopped["stopped_why"] and stopped["ended_at"] is None and waiting is None
    assert db.execute("SELECT count(*) AS n FROM removed_run WHERE simulation_id = %s", (asked,)).fetchone()["n"] == 1
    assert again and db.execute("SELECT status FROM day_run WHERE simulation_id = %s", (asked,)).fetchone()["status"] == "finished"


@pytest.mark.parametrize("why", ["a reader stopped it", "the command line made it", "the live run is due"])
def test_the_worker_runs_nothing_for_a_simulation_it_must_leave_or_while_the_live_run_is_due(db, dsn, why):
    settings = ON
    if why == "the command line made it":
        day.new_simulation(dsn, date(2026, 9, 28), date(2026, 9, 28), AGENTS)
    else:
        asked = simulations.ask(dsn, "One day", date(2026, 9, 28), date(2026, 9, 28), NOW, ON)
    if why == "a reader stopped it":
        simulations.stop(dsn, asked, NOW)
    if why == "the live run is due":
        # The live run's hour has come today and no live run has finished: it goes first.
        settings = ON.model_copy(update={"day_run_on": True})
    made_up = days_of(1)

    assert simulations.step(dsn, NOW, settings, made_up, AGENTS, AI_AGENTS, clock=NoWait()) is None
    assert made_up.beta.sessions.created == []


def test_a_day_cut_off_by_a_restart_is_set_aside_and_run_again(db, dsn):
    asked = simulations.ask(dsn, "One day", date(2026, 9, 28), date(2026, 9, 28), NOW, ON)
    db.execute("UPDATE simulation SET agents = %s WHERE id = %s", (json.dumps(AGENTS), asked))
    # The worker was stopped in the middle of the day: its run is still marked as going.
    cut = day.begin(dsn, datetime(2026, 9, 28, 13, 0, tzinfo=timezone.utc), asked, ON, AGENTS)
    cut.close()

    did = simulations.step(dsn, NOW, ON, days_of(1), AGENTS, AI_AGENTS, clock=NoWait())

    assert did
    assert [r["status"] for r in db.execute("SELECT status FROM day_run WHERE simulation_id = %s", (asked,))] == ["finished"]
    assert [r["id"] for r in db.execute("SELECT id FROM removed_run WHERE simulation_id = %s", (asked,))] == [cut.id]


def test_while_another_run_holds_the_days_lock_the_worker_waits(dsn):
    simulations.ask(dsn, "One day", date(2026, 9, 28), date(2026, 9, 28), NOW, ON)
    made_up = days_of(1)
    held = day._lock(dsn)
    try:
        did = simulations.step(dsn, NOW, ON, made_up, AGENTS, AI_AGENTS, clock=NoWait())
    finally:
        held.close()

    assert did is None and made_up.beta.sessions.created == []


class Enough(Exception):
    pass


class SleepsOnce(NoWait):
    """A clock that ends the worker's loop the first time it would wait for new work."""

    def sleep(self, seconds):
        self.slept = seconds
        raise Enough


def test_the_worker_runs_days_while_any_wait_and_sleeps_when_none_does(db, dsn):
    asked = simulations.ask(dsn, "Two days", date(2026, 9, 28), date(2026, 9, 29), NOW, ON)
    clock = SleepsOnce()

    with pytest.raises(Enough):
        simulations.serve(dsn, ON, days_of(2), AGENTS, AI_AGENTS, clock=clock, now=lambda: NOW)

    assert db.execute("SELECT count(*) AS n FROM day_run WHERE simulation_id = %s AND status = 'finished'",
                      (asked,)).fetchone()["n"] == 2
    assert clock.slept == ON.simulation_wait_seconds


def test_a_day_that_raises_an_error_stops_its_simulation_with_the_error_so_it_is_not_tried_again_and_again(db, dsn):
    asked = simulations.ask(dsn, "One day", date(2026, 9, 28), date(2026, 9, 28), NOW, ON)
    broken = days_of(1)

    def refuse(**given):
        raise RuntimeError("Anthropic refused the session")

    broken.beta.sessions.create = refuse

    with pytest.raises(Enough):
        simulations.serve(dsn, ON, broken, AGENTS, AI_AGENTS, clock=SleepsOnce(), now=lambda: NOW)

    why = db.execute("SELECT stopped_why FROM simulation WHERE id = %s", (asked,)).fetchone()["stopped_why"]
    assert "Anthropic refused the session" in why
