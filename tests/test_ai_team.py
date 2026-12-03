"""The AI team's run: its own threads, readings and brief beside the investment team's, on the same T and
scope. The investment run never sees the AI team's threads."""

import json

from labrador import ai, day
from labrador.tools import answer
from tests.made_up_day import HOUR, T, item, rows, sim_run, simulation


def ok(found):
    assert not found.is_error, found.text
    return json.loads(found.text)


def open_thread(run, agent, item_id, title):
    return ok(answer(run, agent, "thread", {"action": "open", "title": title, "summary": "s",
                                             "items": [{"item": item_id, "why": "w"}], "reason": "r"}))["id"]


def test_the_investment_run_never_sees_the_ai_teams_threads(db, dsn):
    post = item(db, "https://lab.example/a", published=T - HOUR)
    scope = simulation(dsn)
    with sim_run(dsn, simulation_id=scope) as run:
        open_thread(run, "lead", post, "A launch, for the investment team")
    with ai.ai_views(dsn, run.id) as ai_run:
        open_thread(ai_run, ai.AGENT, post, "A launch, for the AI team")

    with sim_run(dsn, at=T + 24 * HOUR, simulation_id=scope) as later:
        seen = rows(answer(later, "lead", "query", {"sql": "SELECT title FROM thread"}))
        message = day.first_message(later)

    assert seen == [["A launch, for the investment team"]]
    assert "for the AI team" not in message


def test_the_ai_team_reads_the_investment_teams_threads_and_can_not_change_them(db, dsn):
    post = item(db, "https://lab.example/a", published=T - HOUR)
    other = item(db, "https://lab.example/b", published=T - HOUR)
    with sim_run(dsn) as run:
        theirs = open_thread(run, "lead", post, "A launch, for the investment team")
    with ai.ai_views(dsn, run.id) as ai_run:
        open_thread(ai_run, ai.AGENT, post, "A launch, for the AI team")
        own = rows(answer(ai_run, ai.AGENT, "query", {"sql": "SELECT title FROM thread"}))
        team = rows(answer(ai_run, ai.AGENT, "query", {"sql": "SELECT title FROM team_thread"}))
        changed = answer(ai_run, ai.AGENT, "thread", {"action": "add", "thread": theirs, "reason": "r",
                                                       "items": [{"item": other, "why": "w"}]})

    assert own == [["A launch, for the AI team"]]
    assert team == [["A launch, for the investment team"]]
    assert changed.is_error and f"no thread {theirs}" in changed.text


def reading(thread_id, post, **changed):
    return {"thread": thread_id, "kind": "technique", "what_it_is": "A way to grade agents' runs", "made_by": "Lab One",
            "what_changed": "Lab One published how it grades its agents.", "shown_by": post,
            "evidence": "Lab One measured it on its own tasks. Nobody has reproduced it.",
            "platform_part": "the evaluation", "for_platform": "It would grade our readings at a lower cost.",
            "what_to_do": "try", "first_step": "Grade last week's readings with it.",
            "claims": [{"sentence": "Lab One grades its agents' runs.", "source": {"item": post},
                        "quote": "We  grade every run"}],
            "objection": "Its tasks are not ours.", "confidence": 0.8, "alert": True,
            "alert_why": "A cheaper grader for a part we pay for every day."} | changed


def test_an_ai_reading_is_stored_with_its_fields_after_its_quotes_pass(db, dsn):
    post = item(db, "https://lab.example/a", text="We grade every run with a second model.", published=T - HOUR)
    with sim_run(dsn) as run:
        pass
    with ai.ai_views(dsn, run.id) as ai_run:
        thread_id = open_thread(ai_run, ai.AGENT, post, "A grader for agents")
        written = ok(answer(ai_run, ai.AGENT, "write_reading", reading(thread_id, post)))

    stored = db.execute("SELECT * FROM ai_reading").fetchall()
    assert [(r["id"], r["thread_id"], r["run_id"], r["what_to_do"], r["alert"], r["claims"][0]["quote"])
            for r in stored] == [(written["reading"], thread_id, run.id, "try", True, "We  grade every run")]
    assert db.execute("SELECT count(*) AS n FROM reading").fetchone()["n"] == 0


def test_an_ai_reading_is_refused_when_a_field_or_its_alert_does_not_hold(db, dsn):
    post = item(db, "https://lab.example/a", text="We grade every run with a second model.", published=T - HOUR)
    with sim_run(dsn) as run:
        pass
    with ai.ai_views(dsn, run.id) as ai_run:
        thread_id = open_thread(ai_run, ai.AGENT, post, "A grader for agents")
        refused = {why: answer(ai_run, ai.AGENT, "write_reading", reading(thread_id, post, **given)) for why, given in {
            "an alert on watch": {"what_to_do": "watch"},
            "an alert below the bar": {"confidence": 0.6},
            "an unknown action": {"what_to_do": "buy", "alert": False},
            "an unknown kind": {"kind": "rumour", "alert": False},
            "a quote not in its source": {"claims": [{"sentence": "s", "source": {"item": post}, "quote": "We never grade"}],
                                          "alert": False},
        }.items()}

    assert {why: found.is_error for why, found in refused.items()} == dict.fromkeys(refused, True)
    assert "adopt or try" in refused["an alert on watch"].text
    assert "0.7" in refused["an alert below the bar"].text
    assert db.execute("SELECT count(*) AS n FROM ai_reading").fetchone()["n"] == 0


def test_the_ai_brief_lists_only_its_own_alerts_and_is_kept_apart_from_the_investment_brief(db, dsn):
    post = item(db, "https://lab.example/a", text="We grade every run with a second model.", published=T - HOUR)
    with sim_run(dsn) as run:
        pass
    with ai.ai_views(dsn, run.id) as ai_run:
        thread_id = open_thread(ai_run, ai.AGENT, post, "A grader for agents")
        alert = ok(answer(ai_run, ai.AGENT, "write_reading", reading(thread_id, post)))["reading"]
        brief = {"headline": "A grader.", "watching": [{"thread": thread_id, "line": "new"}], "instructions": [],
                 "could_not": "nothing"}
        not_an_alert = answer(ai_run, ai.AGENT, "write_brief", brief | {"stories": [
            {"reading": alert + 1, "title": "x", "text": "x", "highlight": True}]})
        written = answer(ai_run, ai.AGENT, "write_brief", brief | {"stories": [
            {"reading": alert, "title": "Try it.", "text": "A grader.", "highlight": True}]})

    assert not_an_alert.is_error
    assert not written.is_error, written.text
    assert [(r["run_id"], r["alerts"]) for r in db.execute("SELECT * FROM ai_brief")] == [
        (run.id, [{"reading": alert, "line": "Try it."}])]
    assert db.execute("SELECT count(*) AS n FROM brief").fetchone()["n"] == 0


# The AI team's session, on a made-up Managed Agents session.
from decimal import Decimal  # noqa: E402

import pytest  # noqa: E402

from labrador.clock import Clock  # noqa: E402
from labrador.settings import Settings  # noqa: E402
from tests.made_up_session import call, client, idle  # noqa: E402

AGENTS = {"lead": {"id": "agent_lead", "version": 3}, "analyst": {"id": "agent_analyst", "version": 2},
          "environment": "env_made_up"}
AI_AGENTS = {"ai": {"id": "agent_ai", "version": 1}, "environment": "env_made_up"}
BRIEF = {"headline": "A quiet day.", "stories": [], "watching": [], "instructions": [], "could_not": "Nothing."}


class NoWait(Clock):
    def sleep(self, seconds):
        pass


def finished_run(dsn, at=T, scope=None):
    """A run of the day whose investment session wrote its brief."""
    made_up = client([call(at.day * 10, "write_brief", BRIEF), idle(at.day * 10, "end_turn")])
    made_up.beta.sessions.created.extend([None] * (at.day + 100))   # an id of its own, apart from the AI's
    return day.run_day(dsn, at, scope or simulation(dsn), Settings(), made_up, AGENTS, clock=NoWait())


def go_ai(dsn, run_id, script, settings=Settings(), sessions_before=0):
    made_up = client(script)
    made_up.beta.sessions.created.extend([None] * sessions_before)   # so each session has an id of its own
    ai.run_ai(dsn, run_id, settings, made_up, AI_AGENTS, clock=NoWait())
    return made_up.beta.sessions


def test_the_ai_session_answers_as_the_ai_team_and_is_finished_when_its_brief_is_written(db, dsn):
    post = item(db, "https://lab.example/a", published=T - HOUR)
    run_id = finished_run(dsn)

    sessions = go_ai(dsn, run_id, [
        call(101, "thread", {"action": "open", "title": "A grader", "summary": "s", "reason": "r",
                             "items": [{"item": post, "why": "w"}]}),
        idle(101, "requires_action", "sevt_call101"),
        call(102, "write_brief", BRIEF),
        idle(102, "end_turn"),
    ])

    assert [tuple(r.values()) for r in db.execute(
        "SELECT event_id, agent, tool, is_error FROM agent_call WHERE run_id = %s ORDER BY id", (run_id,))] == [
        ("sevt_call280", "lead", "write_brief", False),
        ("sevt_call101", "ai-team", "thread", False), ("sevt_call102", "ai-team", "write_brief", False)]
    session = db.execute("SELECT status, session_id, list_cost FROM ai_session WHERE run_id = %s", (run_id,)).fetchone()
    assert tuple(session.values()) == ("finished", "sesn_made_up_1", Decimal("2.10"))
    assert db.execute("SELECT reader FROM thread").fetchone()["reader"] == "ai"
    created = sessions.created[0]
    assert created["agent"] == {"type": "agent", "id": "agent_ai", "version": 1}
    assert created["budget"] == {"type": "limit", "max_list_cost": {"amount": "500", "currency": "USD"}}
    first = sessions.sent[0]["content"][0]["text"]
    assert first.startswith(ai.platform_text()) and "The day's items, 1," in first


def test_an_ai_session_waits_for_the_investment_teams_session_of_its_run(db, dsn):
    with sim_run(dsn) as run:
        pass   # its session never ran: the run is still marked running

    with pytest.raises(ValueError, match="not finished"):
        go_ai(dsn, run.id, [idle(1, "end_turn")])


def test_an_ai_session_that_does_not_finish_leaves_nothing_it_wrote_and_can_go_again(db, dsn):
    post = item(db, "https://lab.example/a", published=T - HOUR)
    run_id = finished_run(dsn)
    opened = call(101, "thread", {"action": "open", "title": "A grader", "summary": "s", "reason": "r",
                                  "items": [{"item": post, "why": "w"}]})

    go_ai(dsn, run_id, [opened, idle(101, "requires_action", "sevt_call101"), idle(102, "end_turn"),
                        idle(103, "end_turn")])
    after_failure = db.execute("SELECT count(*) AS n FROM thread WHERE reader = 'ai'").fetchone()["n"]
    go_ai(dsn, run_id, [call(201, "write_brief", BRIEF), idle(201, "end_turn")], sessions_before=1)

    assert after_failure == 0
    assert [r["status"] for r in db.execute("SELECT status FROM ai_session ORDER BY id")] == ["unfinished", "finished"]
    with pytest.raises(ValueError, match="already"):
        go_ai(dsn, run_id, [idle(1, "end_turn")], sessions_before=2)


def test_a_simulation_has_its_ai_sessions_in_order_and_goes_on_after_a_failed_day(db, dsn):
    scope = simulation(dsn)
    first, second = finished_run(dsn, T, scope), finished_run(dsn, T + 24 * HOUR, scope)
    fails = client([idle(1, "end_turn"), idle(2, "end_turn")])
    after = client([call(301, "write_brief", BRIEF), idle(301, "end_turn"),
                    call(302, "write_brief", BRIEF), idle(302, "end_turn")])
    after.beta.sessions.created.append(None)

    stopped = ai.simulate(dsn, scope, Settings(), fails, AI_AGENTS, clock=NoWait())
    finished = ai.simulate(dsn, scope, Settings(), after, AI_AGENTS, clock=NoWait())
    again = ai.simulate(dsn, scope, Settings(), client([]), AI_AGENTS, clock=NoWait())

    assert (stopped, finished, again) == (False, True, True)
    assert [(r["run_id"], r["status"]) for r in db.execute("SELECT run_id, status FROM ai_session ORDER BY id")] == [
        (first, "unfinished"), (first, "finished"), (second, "finished")]


def test_the_timer_starts_the_ai_session_after_todays_finished_live_run_and_not_after_a_budget_stop(db, dsn):
    live = client([call(401, "write_brief", BRIEF), idle(401, "end_turn")])
    yesterday = client([call(402, "write_brief", BRIEF), idle(402, "end_turn")])
    yesterday.beta.sessions.created.append(None)
    today = day.run_day(dsn, T, None, Settings(), live, AGENTS, clock=NoWait())
    day.run_day(dsn, T - 24 * HOUR, None, Settings(), yesterday, AGENTS, clock=NoWait())

    due_now = ai.due(dsn, T + HOUR, Settings())
    due_when_off = ai.due(dsn, T + HOUR, Settings(ai_run_on=False))
    db.execute("INSERT INTO ai_session (run_id, agents, started_at, status) VALUES (%s, '{}', now(), 'stopped at budget')",
               (today,))
    due_after_a_stop = ai.due(dsn, T + HOUR, Settings())

    assert (due_now, due_when_off, due_after_a_stop) == (today, None, None)


def test_the_ai_teams_cases_load_from_their_own_files_and_leave_the_investment_teams_cases_alone(db, dsn, seed_folder):
    from labrador.seed import cases, seed
    seed(dsn, seed_folder)
    (seed_folder / "ai_cases.csv").write_text(
        "case,title,fact,fact_time,start,end,must_name,must_not_name,kind,sure\n"
        "101,Lab One's open model,Two other labs published versions of it.,2026-11-20T00:00:00Z,2026-11-14T13:00:00Z,,"
        "Lab One's model,,came next,fair\n")
    (seed_folder / "ai_case_events.csv").write_text(
        "case,time,time_from,address,connector,channel,what\n"
        "101,2026-11-14T16:20:07Z,its published time,https://lab.example/news/model,web,https://lab.example/feed.xml,"
        "Lab One publishes the weights of a model\n")

    cases(dsn, seed_folder)
    loaded = cases(dsn, seed_folder, reader="ai")
    cases(dsn, seed_folder)   # the investment team's cases again: the AI team's stay

    assert loaded == {"case": 1, "case_event": 1}
    assert [(r["id"], r["reader"]) for r in db.execute('SELECT id, reader FROM "case" ORDER BY id')] == [
        (1, "investment"), (2, "investment"), (101, "ai")]


def test_the_ai_session_is_told_what_its_own_run_before_could_not_do_and_not_the_investment_teams(db, dsn):
    scope = simulation(dsn)
    first = finished_run(dsn, T, scope)
    db.execute("UPDATE brief SET could_not = 'The investment team ran out of calls.' WHERE run_id = %s", (first,))
    go_ai(dsn, first, [call(501, "write_brief", BRIEF | {"could_not": "The AI team could not read a long paper."}),
                       idle(501, "end_turn")])
    second = finished_run(dsn, T + 24 * HOUR, scope)

    sessions = go_ai(dsn, second, [call(502, "write_brief", BRIEF), idle(502, "end_turn")], sessions_before=1)

    first_message = sessions.sent[0]["content"][0]["text"]
    assert "The AI team could not read a long paper." in first_message
    assert "ran out of calls" not in first_message
