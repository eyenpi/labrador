"""Made-up readings of the AI team: a grader for agents, and a run with one AI team alert."""

import json

from labrador.insights import ai
from labrador.insights.tools import answer
from tests.made_up.day import HOUR, T, item


def ok(found):
    assert not found.is_error, found.text
    return json.loads(found.text)


def open_thread(run, agent, item_id, title):
    return ok(answer(run, agent, "thread", {"action": "open", "title": title, "summary": "s",
                                             "items": [{"item": item_id, "why": "w"}], "reason": "r"}))["id"]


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


def ai_alert(db, dsn, run_id):
    """The AI team's session on the same run, with one alert and its brief, on news of an hour before the run."""
    at = db.execute("SELECT at FROM day_run WHERE id = %s", (run_id,)).fetchone()["at"]
    post = item(db, "https://lab.example/grader", text="We grade every run with a second model.", published=at - HOUR)
    with ai.ai_views(dsn, run_id) as run:
        thread_id = open_thread(run, ai.AGENT, post, "A grader for agents")
        reading_id = json.loads(answer(run, ai.AGENT, "write_reading", reading(thread_id, post)).text)["reading"]
        written = answer(run, ai.AGENT, "write_brief", {
            "headline": "A cheaper grader for agents' runs.",
            "stories": [{"reading": reading_id, "title": "Try the grader on last week's readings.",
                         "text": "Lab One grades every run of its agents with a second model.", "highlight": True}],
            "watching": [{"thread": thread_id, "line": "Whether others grade this way."}],
            "instructions": [], "could_not": "Nothing."})
        assert not written.is_error, written.text
    return thread_id, reading_id, post


def simulation_of(db, run_id):
    return db.execute("SELECT simulation_id FROM day_run WHERE id = %s", (run_id,)).fetchone()["simulation_id"]
