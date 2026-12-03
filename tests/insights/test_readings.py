"""A thread's reading, and the day's brief. Every fact in a reading has a quote that code finds in a
source the run could see, and code, not the agent, says which companies are holdings."""

import json

import pytest

from labrador.core.settings import Settings
from labrador.insights.tools import answer
from tests.made_up.day import HOUR, T, item, rows, sim_run
from tests.made_up.readings import LEANING, claim, open_thread, reading, setup











def test_a_reading_with_its_quotes_found_is_written_and_code_marks_the_holdings(db, dsn):
    post = setup(db)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        written = answer(run, "analyst", "write_reading", reading(
            thread_id, post, claim({"item": post}, "who joins us from Data Store Inc, where she was chief executive")))
        stored = rows(answer(run, "lead", "query", {"sql": "SELECT agent, companies, confidence, alert FROM reading"}))

    assert not written.is_error, written.text
    agent, companies, confidence, alert = stored[0]
    assert (agent, confidence, alert) == ("analyst", 0.7, True)
    # The factsheet that lists Data Store Inc became public after T, so at T it is not a holding.
    assert [(c["ticker"], c["holding"]) for c in json.loads(companies)] == [("DATA", False), ("CHIP", True)]




def test_a_company_is_kept_with_its_lean_its_probability_its_tie_and_its_size(db, dsn):
    post = setup(db)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        written = answer(run, "analyst", "write_reading", reading(
            thread_id, post, claim({"item": post}, "who joins us from Data Store Inc"), companies=[LEANING]))
        stored = rows(answer(run, "lead", "query", {"sql": "SELECT companies FROM reading"}))

    assert not written.is_error, written.text
    assert json.loads(stored[0][0]) == [LEANING | {"holding": False}]


@pytest.mark.parametrize("company", [LEANING | {"probability": 0.6}, LEANING | {"size": "some"}])
def test_an_alert_needs_a_company_whose_lean_is_sure_and_touches_much_of_what_it_earns(db, dsn, company):
    # Alerts are rare: a reader asked to look at every possible effect stops looking.
    post = setup(db)
    good = claim({"item": post}, "who joins us from Data Store Inc")
    with sim_run(dsn, settings=Settings(alert_probability=0.7)) as run:
        thread_id = open_thread(run, post)
        refused = answer(run, "analyst", "write_reading", reading(thread_id, post, good, companies=[company]))
        quiet = answer(run, "analyst", "write_reading", reading(thread_id, post, good, companies=[company], alert=False))

    assert refused.is_error and "alert" in refused.text and "0.7" in refused.text
    assert not quiet.is_error, quiet.text


def test_a_quote_with_other_spacing_and_quote_marks_still_matches(db, dsn):
    post = item(db, "https://lab.example/q", text="He said: “we will  ship\nit soon”.", published=T - HOUR)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        written = answer(run, "lead", "write_reading", reading(thread_id, post, claim({"item": post}, '"we will ship it soon"')))

    assert not written.is_error, written.text


@pytest.mark.parametrize(
    "quote, said",
    [
        ("who joins us from Data Store Inc, where she was its founder", "Claim 1"),
        # Looser than the rule: other words, or other letters.
        ("Dana Roe, who joined us from Data Store Inc", "Claim 1"),
        ("WHO JOINS US FROM DATA STORE INC", "Claim 1"),
    ],
)
def test_a_quote_not_in_its_source_is_refused_and_says_which_claim(db, dsn, quote, said):
    post = setup(db)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        refused = answer(run, "lead", "write_reading", reading(thread_id, post, claim({"item": post}, quote)))
        stored = rows(answer(run, "lead", "query", {"sql": "SELECT count(*) FROM reading"}))

    assert refused.is_error and said in refused.text
    assert stored == [[0]]


def test_a_quote_from_a_source_made_public_after_t_is_refused(db, dsn):
    post = setup(db)
    filing = db.execute(
        "INSERT INTO source (kind, address, title, text, public_at, stored_at) VALUES"
        " ('filing', 'https://www.sec.gov/Archives/x.htm', '8-K', 'Our chief executive has resigned.', %s, now()) RETURNING id",
        (T + HOUR,),
    ).fetchone()["id"]
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        refused = answer(run, "lead", "write_reading", reading(
            thread_id, post, claim({"source": filing}, "Our chief executive has resigned.")))

    assert refused.is_error and f"source {filing}" in refused.text


def test_after_the_refusals_of_the_setting_a_thread_gets_no_reading_that_day(db, dsn):
    post = setup(db)
    good = claim({"item": post}, "who joins us from Data Store Inc")
    with sim_run(dsn, settings=Settings(quote_refusals=2)) as run:
        thread_id = open_thread(run, post)
        for _ in range(2):
            assert answer(run, "lead", "write_reading", reading(thread_id, post, claim({"item": post}, "made up"))).is_error
        refused = answer(run, "lead", "write_reading", reading(thread_id, post, good))

    assert refused.is_error and "no reading" in refused.text


@pytest.mark.parametrize(
    "changed, said",
    [
        ({"confidence": 1.5}, "confidence"),
        ({"companies": [{"name": "Data Store Inc", "ticker": "DATA", "direction": "sideways",
                         "how_it_earns": "x", "what_changes": "y"}]}, "direction"),
        # A company named with no line on how its revenue changes is not named.
        ({"companies": [{"name": "Data Store Inc", "ticker": "DATA", "direction": "down", "how_it_earns": "x"}]}, "what_changes"),
        ({"claims": []}, "claims"),
        # A probability is how likely the lean is right, so below one half it should have leaned the other way.
        ({"companies": [LEANING | {"probability": 0.3}]}, "probability"),
        ({"companies": [LEANING | {"probability": 1.2}]}, "probability"),
        ({"companies": [LEANING | {"probability": "high"}]}, "probability"),
        # With a probability, a company leans: an even call is the likelier side at one half.
        ({"companies": [LEANING | {"direction": "unclear"}]}, "up or down"),
        ({"companies": [LEANING | {"tie": "cousin"}]}, "tie"),
        ({"companies": [{k: v for k, v in LEANING.items() if k != "size"}]}, "size"),
    ],
)
def test_a_reading_that_lacks_a_field_or_breaks_its_rule_is_refused(db, dsn, changed, said):
    post = setup(db)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        refused = answer(run, "lead", "write_reading", reading(
            thread_id, post, claim({"item": post}, "who joins us from Data Store Inc"), **changed))

    assert refused.is_error and said in refused.text


def test_a_thread_has_one_reading_a_run(db, dsn):
    post = setup(db)
    given = reading(1, post, claim({"item": post}, "who joins us from Data Store Inc"))
    with sim_run(dsn) as run:
        given["thread"] = open_thread(run, post)
        assert not answer(run, "lead", "write_reading", given).is_error
        again = answer(run, "analyst", "write_reading", given)

    assert again.is_error and "already" in again.text


def test_the_brief_is_written_once_by_the_lead_and_names_this_runs_readings(db, dsn):
    post = setup(db)
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        written = json.loads(answer(run, "lead", "write_reading", reading(
            thread_id, post, claim({"item": post}, "who joins us from Data Store Inc"))).text)
        brief = {
            "alerts": [{"reading": written["reading"], "line": "Data Store Inc lost its chief executive."}],
            "moved": [{"thread": thread_id, "line": "A hire."}], "closed": [],
            "instructions": [], "could_not": "Nothing.",
        }
        by_analyst = answer(run, "analyst", "write_brief", brief)
        wrong = answer(run, "lead", "write_brief", brief | {"alerts": [{"reading": 999, "line": "x"}]})
        first = answer(run, "lead", "write_brief", brief)
        second = answer(run, "lead", "write_brief", brief)

    assert by_analyst.is_error and wrong.is_error and "reading 999" in wrong.text
    assert not first.is_error, first.text
    assert second.is_error and "already" in second.text
    stored = db.execute("SELECT alerts, could_not FROM brief").fetchall()
    assert [(r["alerts"], r["could_not"]) for r in stored] == [
        ([{"reading": written["reading"], "line": "Data Store Inc lost its chief executive."}], "Nothing.")]
