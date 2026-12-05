"""Made-up readings of the investment team: a hire at a listed company, its quotes, and a day with an alert."""

import json

from labrador.insights.tools import answer
from tests.made_up.day import HOUR, T, item, sim_run


POST = ("We are launching a platform for companies. It is led by Dana Roe, who joins us from "
        "Data Store Inc, where she was chief executive.")


def reading(thread_id, shown_by, *claims, **changed):
    given = {
        "thread": thread_id,
        "what_changed": "A lab hired the chief executive of a listed database company.",
        "shown_by": shown_by,
        "chain_link": "A rival of the lab's suppliers",
        "companies": [
            # An alert leans on a company sure enough of a large effect.
            {"name": "Data Store Inc", "ticker": "DATA", "direction": "down", "probability": 0.8, "tie": "named",
             "size": "large", "how_it_earns": "Subscriptions to its database.",
             "what_changes": "It loses its chief executive."},
            {"name": "Chip Maker Inc", "ticker": "CHIP", "direction": "unclear",
             "how_it_earns": "Selling chips to labs.", "what_changes": "Nothing yet."},
        ],
        "claims": list(claims),
        "objection": "She may have planned to leave anyway.",
        "confidence": 0.7,
        "not_known": "Who replaces her.",
        "alert": True,
        "alert_why": "A listed company lost its chief executive.",
    }
    return given | changed


def claim(source, quote, sentence="Dana Roe led Data Store Inc."):
    return {"sentence": sentence, "source": source, "quote": quote}


def setup(db):
    post = item(db, "https://lab.example/platform", title="A platform for companies", text=POST, published=T - HOUR)
    db.execute(
        "INSERT INTO holding (fund, document, kind, data_as_of, public_at, public_from, name, ticker, weight_pct, address)"
        " VALUES ('Fund One', 'Report', 'full', '2026-06-30', %s, 'made up', 'Chip Maker Inc', 'CHIP', 4.1, 'https://funds.example/r.pdf'),"
        "        ('Fund One', 'Factsheet', 'top ten', '2026-09-30', %s, 'made up', 'Data Store Inc', 'DATA', 2.0, 'https://funds.example/f.pdf')",
        (T - 30 * 24 * HOUR, T + 24 * HOUR),
    )
    return post


def open_thread(run, post):
    found = answer(run, "lead", "thread", {"action": "open", "title": "A hire", "summary": "s",
                                            "items": [{"item": post, "why": "w"}], "reason": "r"})
    assert not found.is_error, found.text
    return json.loads(found.text)["id"]


LEANING = {"name": "Data Store Inc", "ticker": "DATA", "direction": "down", "probability": 0.8, "tie": "named",
           "size": "large", "how_it_earns": "Subscriptions to its database.", "what_changes": "It loses its chief executive."}


QUOTE = "who joins us from Data Store Inc, where she was chief executive"


def day_with_an_alert(db, dsn):
    """A simulated day whose analyst wrote one reading, which the brief raises as an alert."""
    post = setup(db)
    filing = db.execute(
        "INSERT INTO source (kind, address, title, text, public_at, stored_at, record) VALUES ('filing',"
        " 'https://www.sec.gov/Archives/edgar/data/1/000000000026000001/a.htm', 'Data Store Inc, 8-K',"
        " 'Item 5.02. Our chief executive has resigned.', %s, %s, '{}') RETURNING id",
        (T - 2 * HOUR, T - HOUR),
    ).fetchone()["id"]
    with sim_run(dsn) as run:
        thread_id = open_thread(run, post)
        written = answer(run, "analyst", "write_reading", reading(
            thread_id, post, claim({"item": post}, QUOTE),
            claim({"source": filing}, "Our chief executive has resigned", "She resigned."),
            # A reading written before probabilities came says unclear; a later one leans, with its probability.
            companies=[LEANING, reading(0, 0)["companies"][1]]))
        reading_id = json.loads(written.text)["reading"]
        brief = answer(run, "lead", "write_brief", {
            "headline": "A lab hires a listed company's chief executive.",
            "stories": [{"reading": reading_id, "title": "Data Store Inc loses its chief executive to a lab.",
                         "text": "A lab hired Data Store's chief executive.", "highlight": True}],
            "watching": [{"thread": thread_id, "line": "A lab hires a listed company's chief executive."}],
            "instructions": [], "could_not": "Nothing."})
        assert not brief.is_error, brief.text
    return run.id, thread_id, reading_id, post, filing
