"""The register agent: once a day it reads the day's news for people who joined, left or founded an org, people
and orgs to follow, and their channels, and proposes each change with quotes. A person accepts or refuses each
proposal on the register page. Nothing changes the register before that."""

import json
import re

import pytest

from labrador.core.settings import Settings
from labrador.insights.tools import answer
from labrador.register import agent as register_agent
from tests.insights.test_ai_team import finished_run
from tests.made_up import NOON, PASSWORD
from tests.made_up.day import HOUR, T, item, live_run, rows, sim_run
from tests.made_up.session import NoWait, call, client, idle


def ok(found):
    assert not found.is_error, found.text
    return json.loads(found.text)


def org(db, name, kind="lab"):
    return db.execute("INSERT INTO org (name, kind) VALUES (%s, %s) RETURNING id", (name, kind)).fetchone()["id"]


def person(db, name):
    return db.execute("INSERT INTO person (name) VALUES (%s) RETURNING id", (name,)).fetchone()["id"]


def tie(db, person_id, org_id, since=None, until=None, public_at=None, ended_public_at=None):
    db.execute("INSERT INTO affiliation (person_id, org_id, from_date, until_date, source, public_at, ended_public_at)"
               " VALUES (%s, %s, %s, %s, 'made up', %s, %s)", (person_id, org_id, since, until, public_at, ended_public_at))


def test_the_agents_see_the_register_as_it_stood_at_t(db, dsn):
    # A tie or its end that we learnt after T was not known at T, so a simulated day must not see it.
    one, two = org(db, "Lab One"), org(db, "Lab Two")
    seeded, joined_later, left_later, left_before = (person(db, n) for n in ("Ann Seed", "Ben Later", "Cy Left", "Di Gone"))
    tie(db, seeded, one)
    tie(db, joined_later, two, since="2026-10", public_at=T + HOUR)
    tie(db, left_later, one, until="2026-10-02", ended_public_at=T + HOUR)
    tie(db, left_before, one, until="2026-09", ended_public_at=T - HOUR)

    with sim_run(dsn) as run:
        seen = rows(answer(run, "lead", "query", {"sql": "SELECT p.name, a.until_date FROM affiliation a"
                                                          " JOIN person p ON p.id = a.person_id ORDER BY p.name"}))

    assert seen == [["Ann Seed", None], ["Cy Left", None], ["Di Gone", "2026-09"]]


NEWS = "Ada Example has left Lab One to join Lab Two, the lab said on Monday."


def move(post, **changed):
    return {"kind": "move", "person": "Ada Example", "left_org": "Lab One", "joined_org": "Lab Two",
            "on_date": "2026-09", "why": "A lead researcher of a lab we follow moved to another.",
            "claims": [{"sentence": "Ada Example left Lab One for Lab Two.", "source": {"item": post},
                        "quote": "has left Lab One to join Lab Two"}]} | changed


def a_day_with_news(db, dsn, text=NEWS):
    """Lab One and Lab Two, Ada Example at Lab One, an item of the day, and a run of the day, opened for the
    register agent."""
    one, two = org(db, "Lab One"), org(db, "Lab Two")
    ada = person(db, "Ada Example")
    tie(db, ada, one)
    post = item(db, "https://news.example/ada", text=text, published=T - HOUR)
    with sim_run(dsn) as run:
        pass
    return post, register_agent.views(dsn, run.id)


def test_a_move_is_proposed_in_the_registers_spelling_once_its_quotes_pass(db, dsn):
    post, run = a_day_with_news(db, dsn)
    with run:
        made = ok(answer(run, register_agent.AGENT, "propose_change",
                         move(post, person="ada example", left_org="LAB ONE", joined_org="lab two")))

    stored = db.execute("SELECT id, run_id, kind, person, left_org, joined_org, on_date, status, claims"
                        " FROM register_change").fetchall()
    assert [tuple(r.values()) for r in stored] == [
        (made["change"], run.id, "move", "Ada Example", "Lab One", "Lab Two", "2026-09", "proposed",
         [{"sentence": "Ada Example left Lab One for Lab Two.", "source": {"item": post},
           "quote": "has left Lab One to join Lab Two"}])]
    # The register itself waits for a person.
    assert db.execute("SELECT count(*) AS n FROM affiliation").fetchone()["n"] == 1


def change(kind, post, **fields):
    return {"kind": kind, "why": "w", "claims": [{"sentence": "s", "source": {"item": post},
                                                  "quote": "has left Lab One to join Lab Two"}]} | fields


# Each mistake the agent could make, and the words of the refusal that tell it what to change.
REFUSALS = {
    "an unknown kind": (lambda p: change("rumour", p), "kind is one of move, person, org, channel"),
    "a quote not in its item": (lambda p: move(p, claims=[{"sentence": "s", "source": {"item": p},
                                                           "quote": "has joined Lab Three"}]), "not in its source"),
    "a claim on a filing": (lambda p: move(p, claims=[{"sentence": "s", "source": {"source": 1}, "quote": "q"}]),
                            "{item: number}"),
    "a move of someone not followed": (lambda p: move(p, person="Bo Nobody"), "No person named Bo Nobody"),
    "a move from an org with no open tie": (lambda p: move(p, left_org="Lab Two", joined_org=None),
                                            "has no open tie with Lab Two"),
    "a move to an unknown org": (lambda p: move(p, joined_org="Lab Three"), "No org named Lab Three"),
    "a move to nowhere": (lambda p: move(p, left_org=None, joined_org=None), "left_org, joined_org or both"),
    "a move to an org already joined": (lambda p: move(p, left_org=None, joined_org="Lab One"), "already at Lab One"),
    "a move dated in words": (lambda p: move(p, on_date="September 2026"), "on_date is YYYY-MM-DD or YYYY-MM"),
    "a move with no date": (lambda p: move(p, on_date=None), "on_date is YYYY-MM-DD or YYYY-MM"),
    "a person already followed": (lambda p: change("person", p, person="ada example"), "already in the register"),
    "a person with no name": (lambda p: change("person", p), "person is missing"),
    "an org already followed": (lambda p: change("org", p, org="lab two", org_kind="lab"), "already in the register"),
    "an org of no kind we keep": (lambda p: change("org", p, org="Lab Three", org_kind="startup"),
                                  "org_kind is one of lab, evaluator, company"),
    "a web channel not saying how it is read": (
        lambda p: change("channel", p, person="Ada Example", connector="web", address="https://ada.example/feed.xml"),
        "A web channel says how it is read"),
    "a channel already in the register": (
        lambda p: change("channel", p, org="Lab One", connector="web", address="https://lab.example/feed.xml", via="feed"),
        "already in the register"),
    "a channel of someone not followed": (lambda p: change("channel", p, person="Bo Nobody", connector="x", address="bo"),
                                          "No person named Bo Nobody"),
    "a channel of two owners": (lambda p: change("channel", p, person="Ada Example", org="Lab One", connector="x",
                                                 address="ada"), "a person or an org, not both"),
    "a channel of a source we don't read": (lambda p: change("channel", p, person="Ada Example", connector="linkedin",
                                                             address="ada"), "connector is one of"),
}


def test_a_change_may_build_on_one_proposed_before_and_none_is_proposed_twice(db, dsn):
    # A founder leaves for a new lab: the lab, the move, a new person there and their channel are proposed in a row,
    # before a person has accepted any of them.
    post, run = a_day_with_news(db, dsn)
    with run:
        steps = [change("org", post, org="Lab Three", org_kind="lab", person="Stray Field"),
                 move(post, joined_org="lab three"),
                 change("person", post, person="Cy New", joined_org="LAB THREE", on_date="2026-09-21"),
                 change("channel", post, person="cy new", connector="x", address="cy_new")]
        made = [ok(answer(run, register_agent.AGENT, "propose_change", step))["change"] for step in steps]
    with sim_run(dsn, at=T + 24 * HOUR, simulation_id=db.execute("SELECT simulation_id FROM day_run").fetchone()[
            "simulation_id"]) as next_day:
        pass
    with register_agent.views(dsn, next_day.id) as later:
        again = answer(later, register_agent.AGENT, "propose_change", move(post, joined_org="Lab Three"))

    stored = db.execute("SELECT id, kind, person, org, org_kind, left_org, joined_org, on_date, connector, address"
                        " FROM register_change ORDER BY id").fetchall()
    assert [tuple(r.values()) for r in stored] == [
        (made[0], "org", None, "Lab Three", "lab", None, None, None, None, None),
        (made[1], "move", "Ada Example", None, None, "Lab One", "Lab Three", "2026-09", None, None),
        (made[2], "person", "Cy New", None, None, None, "Lab Three", "2026-09-21", None, None),
        (made[3], "channel", "Cy New", None, None, None, None, None, "x", "cy_new")]
    assert again.is_error and f"Change {made[1]} already proposes this move" in again.text


@pytest.mark.parametrize("tool", ["thread", "write_reading", "search_filings"])
def test_the_register_agent_can_not_call_the_teams_tools(db, dsn, tool):
    # Its file names none of them, and the program does not answer them for it either: a reading or a thread
    # written as the register agent would land among the investment team's.
    post, run = a_day_with_news(db, dsn)
    with run:
        found = answer(run, register_agent.AGENT, tool, {"action": "open", "thread": 1, "words": "w"})

    assert found.is_error and found.text == f"There is no tool named {tool}."


@pytest.mark.parametrize("mistake", REFUSALS)
def test_a_proposal_that_could_not_apply_is_refused_with_what_to_change(db, dsn, mistake):
    proposal, said = REFUSALS[mistake]
    post, run = a_day_with_news(db, dsn)
    with run:
        refused = answer(run, register_agent.AGENT, "propose_change", proposal(post))

    assert refused.is_error and said in refused.text, refused.text
    assert db.execute("SELECT count(*) AS n FROM register_change").fetchone()["n"] == 0


# The register agent's session, with a made-up Managed Agents session in place of Anthropic's, which costs money.
AGENTS = {"register": {"id": "agent_register", "version": 1}, "environment": "env_made_up"}
BRIEF = {"summary": "One move of a lead researcher.", "instructions": [], "could_not": "Nothing."}


def go(dsn, run_id, script, settings=Settings(), sessions_before=0):
    made_up = client(script)
    made_up.beta.sessions.created.extend([None] * sessions_before)   # so each session has an id of its own
    register_agent.run_register(dsn, run_id, settings, made_up, AGENTS, clock=NoWait())
    return made_up.beta.sessions


def the_register(db, text=NEWS):
    one = org(db, "Lab One")
    org(db, "Lab Two")
    tie(db, person(db, "Ada Example"), one)
    return item(db, "https://news.example/ada", text=text, published=T - HOUR)


def test_the_register_session_proposes_as_the_register_agent_and_is_finished_when_its_brief_is_written(db, dsn):
    post = the_register(db)
    run_id = finished_run(dsn)

    sessions = go(dsn, run_id, [
        call(101, "propose_change", move(post)),
        idle(101, "requires_action", "sevt_call101"),
        call(102, "write_brief", BRIEF),
        idle(102, "end_turn"),
    ])

    assert [tuple(r.values()) for r in db.execute(
        "SELECT event_id, agent, tool, is_error FROM agent_call WHERE agent = 'register' ORDER BY id")] == [
        ("sevt_call101", "register", "propose_change", False), ("sevt_call102", "register", "write_brief", False)]
    session = db.execute("SELECT status, session_id FROM register_session WHERE run_id = %s", (run_id,)).fetchone()
    assert tuple(session.values()) == ("finished", "sesn_made_up_1")
    assert [r["run_id"] for r in db.execute("SELECT run_id FROM register_change")] == [run_id]
    assert db.execute("SELECT summary FROM register_brief").fetchone()["summary"] == "One move of a lead researcher."
    created = sessions.created[0]
    assert created["agent"] == {"type": "agent", "id": "agent_register", "version": 1}
    assert created["budget"] == {"type": "limit", "max_list_cost": {"amount": "200", "currency": "USD"}}


def test_the_first_message_gives_the_register_at_t_the_changes_that_wait_and_what_the_run_before_could_not_do(db, dsn):
    post = the_register(db)
    person(db, "Bo Free")
    item(db, "https://news.example/today", title="A post of the second day", published=T + 23 * HOUR)
    scope = db.execute("INSERT INTO simulation (starts_on, ends_on, agents, created_at) VALUES"
                       " ('2026-09-28', '2026-09-29', '{}', now()) RETURNING id").fetchone()["id"]
    first = finished_run(dsn, T, scope)
    go(dsn, first, [call(101, "propose_change", move(post)), idle(101, "requires_action", "sevt_call101"),
                    call(102, "write_brief", BRIEF | {"could_not": "Could not read a long page."}), idle(102, "end_turn")])
    second = finished_run(dsn, T + 24 * HOUR, scope)

    sessions = go(dsn, second, [call(201, "write_brief", BRIEF), idle(201, "end_turn")], sessions_before=1)

    message = sessions.sent[0]["content"][0]["text"]
    waiting = db.execute("SELECT id FROM register_change").fetchone()["id"]
    assert message.startswith("The run's time T is 2026-09-29 13:00 UTC.")
    # Ali, 3 December 2026: the agents query the day's items, rather than get all of them in the first message.
    assert ("The day's items, 1, from 2026-09-28 13:00 UTC to T, are in the view day_item, each with the filter's"
            " result as a hint. screen takes at most 100 items a call.") in message
    assert "A post of the second day" not in message
    assert "People, each with the orgs they are at: Ada Example (Lab One); Bo Free (no open tie)." in message
    assert "Orgs: Lab One (lab); Lab Two (lab)." in message
    assert (f"Changes proposed before that wait for a person, 1:\n[{waiting}] Ada Example left Lab One and joined"
            " Lab Two, 2026-09 | proposed 2026-09-28") in message
    assert message.endswith("What the run of 2026-09-28 13:00 UTC could not do: Could not read a long page.")


def test_the_timer_starts_the_register_session_after_todays_finished_live_run_and_not_after_a_budget_stop(db, dsn):
    from labrador.insights import day
    from tests.made_up.session import AGENTS as DAY_AGENTS, BRIEF as DAY_BRIEF
    live = client([call(401, "write_brief", DAY_BRIEF), idle(401, "end_turn")])
    yesterday = client([call(402, "write_brief", DAY_BRIEF), idle(402, "end_turn")])
    yesterday.beta.sessions.created.append(None)
    today = day.run_day(dsn, T, None, Settings(), live, DAY_AGENTS, clock=NoWait())
    day.run_day(dsn, T - 24 * HOUR, None, Settings(), yesterday, DAY_AGENTS, clock=NoWait())

    due_now = register_agent.due(dsn, T + HOUR, Settings())
    due_when_off = register_agent.due(dsn, T + HOUR, Settings(register_run_on=False))
    db.execute("INSERT INTO register_session (run_id, agents, started_at, status)"
               " VALUES (%s, '{}', now(), 'stopped at budget')", (today,))
    due_after_a_stop = register_agent.due(dsn, T + HOUR, Settings())

    assert (due_now, due_when_off, due_after_a_stop) == (today, None, None)


def test_a_register_session_that_does_not_finish_leaves_nothing_it_wrote_and_can_go_again(db, dsn):
    post = the_register(db)
    run_id = finished_run(dsn)
    proposed = call(101, "propose_change", move(post))

    go(dsn, run_id, [proposed, idle(101, "requires_action", "sevt_call101"), idle(102, "end_turn"),
                     idle(103, "end_turn")])
    after_failure = db.execute("SELECT count(*) AS n FROM register_change").fetchone()["n"]
    go(dsn, run_id, [call(201, "write_brief", BRIEF), idle(201, "end_turn")], sessions_before=1)

    assert after_failure == 0
    assert [r["status"] for r in db.execute("SELECT status FROM register_session ORDER BY id")] == [
        "unfinished", "finished"]
    with pytest.raises(ValueError, match="already"):
        go(dsn, run_id, [idle(1, "end_turn")], sessions_before=2)
    with sim_run(dsn, at=T + 24 * HOUR) as not_finished:
        pass   # its investment session never ran: the run is still marked running
    with pytest.raises(ValueError, match="not finished"):
        go(dsn, not_finished.id, [idle(1, "end_turn")], sessions_before=3)


# Accepting or refusing a proposal on the register page, served on this machine with its password.


def live_proposals(db, dsn, *steps):
    """The register of a_day_with_news, and the proposals of a live run of the day, by the register agent."""
    one, two = org(db, "Lab One"), org(db, "Lab Two")
    tie(db, person(db, "Ada Example"), one)
    post = item(db, "https://news.example/ada", text=NEWS, seen=T - HOUR, first_poll=False)
    with live_run(dsn) as run:
        pass
    with register_agent.views(dsn, run.id) as run:
        return post, [ok(answer(run, register_agent.AGENT, "propose_change", step(post)))["change"] for step in steps]


def button(html, change_id, what):
    """The address a proposal's button asks for, as the page wrote it."""
    found = re.search(rf'<form method="get" action="/register/changes/{change_id}/{what}">'
                      r'<input type="hidden" name="token" value="(\w+)">', html)
    assert found, f"no {what} button for change {change_id}"
    return f"/register/changes/{change_id}/{what}", {"token": found[1]}


def press(page, address, fields, **headers):
    import httpx
    return httpx.get("http://%s:%s" % page.server + address, params=fields, auth=("labrador", PASSWORD), headers=headers)


def ties(db):
    return [tuple(r.values()) for r in db.execute(
        "SELECT p.name AS person, o.name AS org, a.from_date, a.until_date, a.source, a.public_at, a.ended_public_at"
        " FROM affiliation a"
        " JOIN person p ON p.id = a.person_id JOIN org o ON o.id = a.org_id ORDER BY a.id")]


def test_an_accepted_move_ends_the_old_tie_and_starts_the_new_one_from_its_item(db, dsn, page):
    _, (made,) = live_proposals(db, dsn, move)
    listing = page("/register").text

    accepted = press(page, *button(listing, made, "accept"), **{"Sec-Fetch-Site": "same-origin"})

    assert "Ada Example left Lab One and joined Lab Two, 2026-09" in listing
    assert "has left Lab One to join Lab Two" in listing   # the quote it rests on
    assert (accepted.status_code, accepted.headers["location"]) == (303, "/register")
    assert ties(db) == [
        ("Ada Example", "Lab One", None, "2026-09", "made up", None, T),
        ("Ada Example", "Lab Two", "2026-09", None, f"Register change {made}, from https://news.example/ada", T, None)]
    assert tuple(db.execute("SELECT status, decided_at FROM register_change").fetchone().values()) == ("accepted", NOON)
    assert "Ada Example left Lab One" not in page("/register").text   # it waits no more


def test_an_accepted_org_person_and_channel_are_added_to_the_register(db, dsn, page):
    _, made = live_proposals(
        db, dsn, lambda p: change("org", p, org="Lab Three", org_kind="lab"),
        lambda p: change("person", p, person="Cy New", joined_org="Lab Three", on_date="2026-09-21"),
        lambda p: change("channel", p, person="Cy New", connector="x", address="cy_new"))
    listing = page("/register").text

    for change_id in made:
        assert press(page, *button(listing, change_id, "accept")).status_code == 303

    assert db.execute("SELECT kind FROM org WHERE name = 'Lab Three'").fetchone()["kind"] == "lab"
    assert ties(db)[-1] == ("Cy New", "Lab Three", "2026-09-21", None,
                            f"Register change {made[1]}, from https://news.example/ada", T, None)
    # An X channel starts paused, like every X channel: X costs money, so a person resumes it.
    assert tuple(db.execute("SELECT c.connector, c.address, c.paused, p.name FROM channel c"
                            " JOIN person p ON p.id = c.person_id").fetchone().values()) == ("x", "cy_new", True, "Cy New")


def test_a_refused_or_stale_or_forged_decision_changes_nothing_in_the_register(db, dsn, page):
    _, (stale, early, refused) = live_proposals(
        db, dsn, move, lambda p: change("org", p, org="Lab Three", org_kind="lab"),
        lambda p: change("person", p, person="Cy New", joined_org="Lab Three"))
    listing = page("/register").text
    # By hand, before anyone accepts the move: Ada's tie with Lab One ends.
    db.execute("UPDATE affiliation SET until_date = '2026-08'")
    before = ties(db)

    answers = {
        "another site": press(page, *button(listing, stale, "accept"), **{"Sec-Fetch-Site": "cross-site"}).status_code,
        "another change's token": press(page, button(listing, early, "accept")[0], button(listing, stale, "accept")[1]
                                        ).status_code,
        "refuse": press(page, *button(listing, refused, "refuse")).status_code,
        "accept what was refused": press(page, *button(listing, refused, "accept")).status_code,
        "a move that no longer applies": press(page, *button(listing, stale, "accept")),
    }
    with sim_run(dsn) as simulated:
        pass
    with register_agent.views(dsn, simulated.id) as run:
        in_a_simulation = ok(answer(run, register_agent.AGENT, "propose_change",
                                    change("org", 0, org="Lab Four", org_kind="lab") | {"claims": [
                                        {"sentence": "s", "source": {"item": 1}, "quote": "has left Lab One"}]}))["change"]
    simulated_page = page("/register").text

    assert {k: v for k, v in answers.items() if k != "a move that no longer applies"} == {
        "another site": 403, "another change's token": 403, "refuse": 303, "accept what was refused": 409}
    stale_answer = answers["a move that no longer applies"]
    assert (stale_answer.status_code, stale_answer.text) == (409, "Ada Example has no open tie with Lab One now.")
    assert ties(db) == before
    assert [tuple(r.values()) for r in db.execute("SELECT id, status FROM register_change ORDER BY id")] == [
        (stale, "proposed"), (early, "proposed"), (refused, "refused"), (in_a_simulation, "proposed")]
    # A simulation's proposal is the past replayed: it is never offered, and never changes the register.
    assert f"/register/changes/{in_a_simulation}/" not in simulated_page
    assert db.execute("SELECT count(*) AS n FROM person WHERE name = 'Cy New'").fetchone()["n"] == 0
