"""When the timer starts the day's live run: on, past the run's hour, and no finished live run since then.
A run that did not finish is run again at the next hour."""

from datetime import datetime, timedelta, timezone

from labrador import day
from labrador.settings import Settings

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
