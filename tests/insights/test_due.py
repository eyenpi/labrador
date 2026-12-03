"""When the timer starts the day's live run: on, past the run's hour, and no finished live run since then.
A run that did not finish is run again at the next hour."""

from datetime import datetime, timedelta, timezone

from labrador.core.settings import Settings
from labrador.insights import day

HOUR = timedelta(hours=1)
NOON = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
ON = Settings(day_run_hour=13)


def live(db, at, status):
    db.execute("INSERT INTO day_run (at, agents, settings, started_at, status) VALUES (%s, '{}', '{}', %s, %s)",
               (at, at, status))


def test_the_run_is_due_from_its_hour_until_one_finishes(db, dsn):
    assert not day.due(dsn, NOON, ON)
    assert day.due(dsn, NOON + HOUR, ON)
    live(db, NOON + HOUR, "unfinished")
    assert day.due(dsn, NOON + 2 * HOUR, ON)
    live(db, NOON + 2 * HOUR, "finished")
    assert not day.due(dsn, NOON + 3 * HOUR, ON)
    # The next day it is due again from its hour.
    assert day.due(dsn, NOON + 25 * HOUR, ON)


def test_a_simulated_run_does_not_count_and_the_setting_turns_it_off(db, dsn):
    scope = day.new_simulation(dsn, NOON.date(), NOON.date(), {})
    db.execute("INSERT INTO day_run (at, simulation_id, agents, settings, started_at, status)"
               " VALUES (%s, %s, '{}', '{}', %s, 'finished')", (NOON + HOUR, scope, NOON + HOUR))

    assert day.due(dsn, NOON + 2 * HOUR, ON)
    assert not day.due(dsn, NOON + 2 * HOUR, Settings(day_run_hour=13, day_run_on=False))


def test_the_timer_starts_nothing_and_needs_no_key_when_the_run_is_not_due(dsn, monkeypatch, capsys):
    from labrador.cli import main
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert main(["day", "--timer", "--at", "2026-12-02T12:00"]) == 0
    assert capsys.readouterr().out.strip() == "The day's run is not due."


def brief(db, at, simulation_id=None):
    """A run of at that finished with its brief."""
    run_id = db.execute("INSERT INTO day_run (at, simulation_id, agents, settings, started_at, status)"
                        " VALUES (%s, %s, '{}', '{}', %s, 'finished') RETURNING id", (at, simulation_id, at)).fetchone()["id"]
    db.execute("INSERT INTO brief (run_id, alerts, moved, closed, instructions, could_not, written_at)"
               " VALUES (%s, '[]', '[]', '[]', '[]', 'Nothing.', %s)", (run_id, at))


LATE = "The day's run of 2026-12-02 has written no brief by 14:00 UTC."


def test_the_brief_is_late_an_hour_after_the_runs_hour_until_a_live_run_writes_one(db, dsn):
    assert day.late(dsn, NOON + 2 * HOUR - timedelta(seconds=1), ON) is None
    assert day.late(dsn, NOON + 2 * HOUR, ON) == LATE
    live(db, NOON + HOUR, "unfinished")
    brief(db, NOON + HOUR, day.new_simulation(dsn, NOON.date(), NOON.date(), {}))
    assert day.late(dsn, NOON + 3 * HOUR, ON) == LATE
    assert day.late(dsn, NOON + 3 * HOUR, Settings(day_run_hour=13, day_run_on=False)) is None
    brief(db, NOON + 2 * HOUR)
    assert day.late(dsn, NOON + 3 * HOUR, ON) is None
    # Yesterday's brief does not count for today.
    assert day.late(dsn, NOON + 26 * HOUR, ON) == "The day's run of 2026-12-03 has written no brief by 14:00 UTC."


def test_a_late_brief_opens_one_problem_that_closes_when_the_brief_is_written(db, dsn):
    day.brief_problem(dsn, NOON + 2 * HOUR, ON)
    day.brief_problem(dsn, NOON + 3 * HOUR, ON)
    brief(db, NOON + 3 * HOUR)
    day.brief_problem(dsn, NOON + 4 * HOUR, ON)

    got = db.execute("SELECT kind, what, since, times, cleared_at FROM problem").fetchall()
    assert [tuple(p.values()) for p in got] == [("day_brief_late", LATE, NOON + 2 * HOUR, 2, NOON + 4 * HOUR)]


def test_check_fails_while_the_brief_is_late(db, dsn):
    from labrador.ops.check import wrong

    reasons = wrong(dsn, ON, running="abc1234", expected="abc1234", now=NOON + 2 * HOUR)

    assert LATE in reasons


def test_the_timer_opens_the_problem_even_when_the_run_can_not_start(db, dsn, monkeypatch, tmp_path):
    from labrador.cli import main

    on = tmp_path / "on.toml"
    on.write_text("day_run_on = true\n")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", str(on))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert main(["day", "--timer", "--at", "2026-12-02T14:00"]) == 1

    assert [p["what"] for p in db.execute("SELECT what FROM problem WHERE cleared_at IS NULL")] == [LATE]


def test_a_run_stopped_at_its_budget_is_not_run_again_that_day(db, dsn):
    # Each run again would spend its budget again, up to every hour of the day.
    live(db, NOON + HOUR, "stopped at budget")

    assert not day.due(dsn, NOON + 2 * HOUR, ON)
