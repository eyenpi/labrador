"""A question to a past run: one tool call answered as the run would have answered it, at its T and in its
scope, writing nothing. The checks before any number run this way on dev's real rows."""

import json

import pytest

from labrador.cli import main
from labrador.core.settings import Settings
from labrador.insights import day
from tests.made_up.day import HOUR, T, item, rows, sim_run
from tests.made_up.readings import claim, open_thread, reading, setup
ITEMS = {"sql": "SELECT id FROM item ORDER BY id"}


def test_a_past_run_answers_as_at_its_time_and_leaves_no_views_behind(db, dsn):
    before = item(db, "https://lab.example/before", published=T - HOUR)
    item(db, "https://lab.example/after", published=T + HOUR)
    with sim_run(dsn) as run:
        pass

    got = rows(day.ask(dsn, run.id, "query", ITEMS, Settings()))

    assert got == [[before]]
    # The views and the agent's login last only as long as the question.
    assert db.execute("SELECT count(*) AS n FROM pg_namespace WHERE nspname LIKE 'run\\_%'").fetchone()["n"] == 0
    assert db.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'labrador_agent'").fetchone()["rolcanlogin"] is False


def test_a_reading_asked_of_a_past_run_has_its_quotes_checked_and_is_never_written(db, dsn):
    post = setup(db)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)

    spaced = day.ask(dsn, run.id, "write_reading", reading(
        thread_id, post, claim({"item": post}, "who joins  us from Data Store Inc,\nwhere she was chief executive")), Settings())
    made_up = day.ask(dsn, run.id, "write_reading", reading(
        thread_id, post, claim({"item": post}, "who joins us from Data Store Inc as its chairman")), Settings())

    assert not spaced.is_error, spaced.text
    assert json.loads(spaced.text)["reading"] is None
    assert made_up.is_error and made_up.text.startswith("Claim 1: its quote is not in its source")
    assert db.execute("SELECT count(*) AS n FROM reading").fetchone()["n"] == 0


@pytest.mark.parametrize("tool, given", [
    ("thread", {"action": "open", "title": "A hire", "summary": "s", "items": [{"item": 0, "why": "w"}], "reason": "r"}),
    ("write_brief", {"headline": "A quiet day.", "stories": [], "watching": [], "instructions": [], "could_not": "Nothing."}),
])
def test_a_past_run_refuses_the_tools_that_only_write(db, dsn, tool, given):
    post = item(db, "https://lab.example/post", published=T - HOUR)
    with sim_run(dsn) as run:
        pass
    if tool == "thread":
        given["items"][0]["item"] = post

    got = day.ask(dsn, run.id, tool, given, Settings())

    assert got.is_error
    assert db.execute("SELECT (SELECT count(*) FROM thread_state) + (SELECT count(*) FROM brief) AS n").fetchone()["n"] == 0


def test_a_question_waits_for_no_run_and_is_refused_while_one_is_going(db, dsn):
    with sim_run(dsn) as finished:
        pass
    with sim_run(dsn, at=T + 24 * HOUR):
        with pytest.raises(day.Busy):
            day.ask(dsn, finished.id, "query", ITEMS, Settings())


def test_a_run_that_does_not_exist_is_said_so_and_holds_no_lock(db, dsn):
    with sim_run(dsn) as run:
        pass
    with pytest.raises(ValueError, match="There is no run 99"):
        day.ask(dsn, 99, "query", ITEMS, Settings())
    assert not day.ask(dsn, run.id, "query", ITEMS, Settings()).is_error


def test_ask_prints_the_answer_and_fails_on_a_refusal(db, dsn, monkeypatch, capsys):
    post = item(db, "https://lab.example/post", published=T - HOUR)
    with sim_run(dsn) as run:
        pass
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")

    assert main(["ask", str(run.id), "query", json.dumps(ITEMS)]) == 0
    assert json.loads(capsys.readouterr().out)["rows"] == [[post]]
    assert main(["ask", str(run.id), "query", json.dumps({"sql": "SELECT * FROM case_event"})]) == 1
    assert capsys.readouterr().out.startswith("The query was refused")
