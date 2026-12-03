"""A simulation runs the day for each date of a past period, in order, as if the system had been running.
A day that fails is removed with what it wrote, and the simulation goes on from it later."""

from datetime import date, timedelta
from decimal import Decimal

from labrador.insights import day
from labrador.core.settings import Settings
from tests.made_up.day import HOUR, T, item
from tests.made_up.session import call, client, idle
from tests.made_up.session import AGENTS, BRIEF, NoWait
def opens(n, post):
    return call(n, "thread", {"action": "open", "title": "A launch", "summary": "s",
                              "items": [{"item": post, "why": "w"}], "reason": "r"})


def test_each_day_runs_in_order_at_the_hour_and_sees_the_threads_of_the_days_before(db, dsn):
    first = item(db, "https://lab.example/a", published=T - HOUR)
    made_up = client([
        opens(1, first), call(2, "write_brief", BRIEF), idle(1, "end_turn"),
        call(3, "query", {"sql": "SELECT title FROM thread"}), call(4, "write_brief", BRIEF), idle(2, "end_turn"),
    ])

    scope = day.simulate(dsn, date(2026, 9, 28), date(2026, 9, 29), Settings(day_run_hour=13), made_up, AGENTS, clock=NoWait())

    runs = db.execute("SELECT at, status FROM day_run WHERE simulation_id = %s ORDER BY at", (scope,)).fetchall()
    assert [(r["at"], r["status"]) for r in runs] == [(T, "finished"), (T + timedelta(days=1), "finished")]
    seen = db.execute("SELECT output FROM agent_call WHERE event_id = 'sevt_call3'").fetchone()["output"]
    assert '"A launch"' in seen
    # Every day runs under the simulation's versions of the agents.
    assert [c["agent"]["version"] for c in made_up.beta.sessions.created] == [3, 3]


def test_a_failed_day_is_removed_with_what_it_wrote_and_the_simulation_goes_on_from_it(db, dsn):
    first = item(db, "https://lab.example/a", published=T - HOUR)
    second = item(db, "https://lab.example/b", published=T + 20 * HOUR)
    made_up = client([
        opens(1, first), call(2, "write_brief", BRIEF), idle(1, "end_turn"),
        call(3, "thread", {"action": "close", "thread": 1, "final_line": "Done.", "reason": "r"}),
        opens(4, second), idle(2, "retries_exhausted"),
    ])

    scope = day.simulate(dsn, date(2026, 9, 28), date(2026, 9, 29), Settings(), made_up, AGENTS, clock=NoWait())

    assert [r["at"] for r in db.execute("SELECT at FROM day_run WHERE simulation_id = %s", (scope,))] == [T]
    # The failed day's thread is gone, and the thread it closed is open again.
    assert [(r["id"], r["state"]) for r in db.execute(
        "SELECT DISTINCT ON (t.id) t.id, s.state FROM thread t JOIN thread_state s ON s.thread_id = t.id"
        " ORDER BY t.id, s.id DESC")] == [(1, "open")]

    made_up.beta.sessions.script += [call(5, "write_brief", BRIEF), idle(3, "end_turn")]
    day.resume(dsn, scope, Settings(), made_up, clock=NoWait())

    runs = db.execute("SELECT at, status FROM day_run WHERE simulation_id = %s ORDER BY at", (scope,)).fetchall()
    assert [(r["at"], r["status"]) for r in runs] == [(T, "finished"), (T + timedelta(days=1), "finished")]


def test_the_commands_say_so_when_there_is_no_key_for_anthropic(dsn, monkeypatch, capsys):
    from labrador.cli import main
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert main(["simulate", "2026-09-28", "2026-09-28"]) == 1
    assert main(["day"]) == 1
    assert main(["reread", "1", "2"]) == 1

    assert capsys.readouterr().err.splitlines() == ["simulate: there is no ANTHROPIC_API_KEY", "day: there is no ANTHROPIC_API_KEY",
                                                    "reread: there is no ANTHROPIC_API_KEY"]


def test_a_simulation_refused_while_a_run_is_going_leaves_no_simulation_behind(db, dsn):
    import pytest

    from tests.made_up.day import sim_run

    with sim_run(dsn):
        with pytest.raises(day.Busy):
            day.simulate(dsn, date(2026, 9, 28), date(2026, 9, 28), Settings(), client([]), AGENTS, clock=NoWait())

    assert db.execute("SELECT count(*) AS n FROM simulation").fetchone()["n"] == 1


def test_a_removed_day_keeps_its_session_and_its_cost(db, dsn):
    # Its readings go, but Anthropic was paid for it: the cost is kept, to check against the bill.
    made_up = client([idle(1, "retries_exhausted")])

    scope = day.simulate(dsn, date(2026, 9, 28), date(2026, 9, 28), Settings(), made_up, AGENTS, clock=NoWait())

    kept = db.execute("SELECT simulation_id, at, session_id, status, list_cost FROM removed_run").fetchall()
    assert [tuple(r.values()) for r in kept] == [(scope, T, "sesn_made_up_1", "unfinished", Decimal("2.10"))]
