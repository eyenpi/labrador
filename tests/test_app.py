"""The app: the reader's front page with each team's alerts first, the register, the marks on alerts, and a
case's page, behind the status page's password."""

import json
import re

from labrador import ai
from labrador.tools import answer
from tests.made_up_day import HOUR, T, item
from tests.test_ai_team import open_thread as open_ai_thread, reading as ai_reading_input
from tests.test_insights_page import day_with_an_alert
from tests.test_status_page import page  # noqa: F401, the fixture


def ai_alert(db, dsn, run_id):
    """The AI team's session on the same run, with one alert and its brief."""
    post = item(db, "https://lab.example/grader", text="We grade every run with a second model.", published=T - HOUR)
    with ai.ai_views(dsn, run_id) as run:
        thread_id = open_ai_thread(run, ai.AGENT, post, "A grader for agents")
        reading_id = json.loads(answer(run, ai.AGENT, "write_reading", ai_reading_input(thread_id, post)).text)["reading"]
        written = answer(run, ai.AGENT, "write_brief", {
            "alerts": [{"reading": reading_id, "line": "Try the grader on last week's readings."}],
            "moved": [{"thread": thread_id, "line": "A lab published its grader."}], "closed": [],
            "instructions": [], "could_not": "Nothing."})
        assert not written.is_error, written.text
    return thread_id, reading_id, post


def simulation_of(db, run_id):
    return db.execute("SELECT simulation_id FROM day_run WHERE id = %s", (run_id,)).fetchone()["simulation_id"]


def test_a_days_page_leads_with_each_teams_alerts_then_its_readings_and_threads_side_by_side(db, dsn, page):
    # The page of one day, live or of a simulation: the investment team's side, then the AI team's.
    run_id, thread_id, reading_id, _, _ = day_with_an_alert(db, dsn)
    ai_thread, ai_reading_id, _ = ai_alert(db, dsn, run_id)
    db.execute("UPDATE day_run SET status = 'finished'")

    live, simulated = page("/"), page(f"/day/{run_id}")

    assert live.status_code == simulated.status_code == 200
    # With no live day yet, the front page says so and leads to the simulations.
    assert "No live day yet." in live.text and '<a href="/sims">' in live.text
    shown = simulated.text
    # The investment team's alert comes before its brief's threads, and the AI team's after them.
    order = [shown.index(s) for s in (
        "Data Store Inc loses its chief executive to a lab.", f'<a href="/readings/{reading_id}">',
        "A lab hires a listed company", "Try the grader on last week",
        f'<a href="/ai/readings/{ai_reading_id}">', "A lab published its grader.")]
    assert order == sorted(order)
    # Why each alert was flagged, in the reading's own words.
    assert "A cheaper grader for a part we pay for every day." in shown
    assert f'<a href="/threads/{thread_id}">' in shown and f'<a href="/threads/{ai_thread}">' in shown
    assert f'<a href="/day/{run_id}">' in shown and f'<a href="/ai/{run_id}">' in shown
    assert '<a href="/status">' in shown


def test_the_status_page_is_one_link_away(page):
    assert "open problem" in page("/status").text or "No open problem" in page("/status").text


def form_of(html, reader, reading_id):
    """The fields of an alert's mark form, as the page wrote them."""
    found = re.search(rf'name="reader" value="{reader}"><input type="hidden" name="reading" value="{reading_id}">'
                      r'<input type="hidden" name="token" value="(\w+)"><input type="hidden" name="back" value="([^"]+)">',
                      html)
    assert found, f"no form for {reader} {reading_id}"
    return {"reader": reader, "reading": str(reading_id), "token": found[1], "back": found[2]}


def post(page, fields, **headers):
    """The form's own way: a GET to /marks with its fields, which CloudFront passes as it is."""
    import httpx
    from tests.test_status_page import PASSWORD
    host = "%s:%s" % page.server
    return httpx.get(f"http://{host}/marks", params=fields, auth=("labrador", PASSWORD), headers=headers)


def test_a_mark_from_an_alerts_form_is_stored_and_counted_in_the_precision(db, dsn, page):
    run_id, _, reading_id, _, _ = day_with_an_alert(db, dsn)
    _, ai_reading_id, _ = ai_alert(db, dsn, run_id)
    shown = page(f"/day/{run_id}").text
    on_its_page = page(f"/readings/{reading_id}").text

    marked = post(page, form_of(shown, "investment", reading_id) | {"mark": "useful"}, **{"Sec-Fetch-Site": "same-origin"})
    post(page, form_of(shown, "ai", ai_reading_id) | {"mark": "late"})
    post(page, form_of(shown, "ai", ai_reading_id) | {"mark": "not useful"})   # the newest mark counts

    assert (marked.status_code, marked.headers["location"]) == (303, f"/day/{run_id}")
    assert form_of(on_its_page, "investment", reading_id)["back"] == f"/readings/{reading_id}"
    assert '<form method="get" action="/marks">' in shown
    assert [(r["reading_id"], r["ai_reading_id"], r["mark"]) for r in db.execute("SELECT * FROM mark ORDER BY id")] == [
        (reading_id, None, "useful"), (None, ai_reading_id, "late"), (None, ai_reading_id, "not useful")]
    after = page(f"/day/{run_id}").text
    assert "1 useful of 1 marked (100%)" in after and "0 useful of 1 marked (0%): 1 not useful, 0 late" in after


def test_a_mark_is_refused_from_another_site_without_its_token_or_on_what_is_no_alert(db, dsn, page):
    run_id, _, reading_id, _, _ = day_with_an_alert(db, dsn)
    fields = form_of(page(f"/day/{run_id}").text, "investment", reading_id) | {"mark": "useful"}

    refused = {
        "another site": post(page, fields, **{"Sec-Fetch-Site": "cross-site"}).status_code,
        "another origin": post(page, fields, Origin="https://elsewhere.example").status_code,
        "no token": post(page, fields | {"token": "0" * 32}).status_code,
        "another reading's token": post(page, fields | {"reading": str(reading_id + 1)}).status_code,
        "an unknown mark": post(page, fields | {"mark": "great"}).status_code,
    }
    # A mark that names another host as where to go back is stored, and goes back to the front page instead.
    elsewhere = post(page, fields | {"back": "//intranet"})

    assert refused == {"another site": 403, "another origin": 403, "no token": 403, "another reading's token": 403,
                       "an unknown mark": 400}
    assert (elsewhere.status_code, elsewhere.headers["location"]) == (303, "/")
    assert db.execute("SELECT count(*) AS n FROM mark").fetchone()["n"] == 1


def test_the_register_lists_labs_and_people_and_each_page_shows_its_channels_ties_and_recent_items(db, dsn, page, seed_folder):
    from labrador.seed import seed
    seed(dsn, seed_folder)
    lab = db.execute("SELECT id FROM org WHERE name = 'Lab One'").fetchone()["id"]
    bo = db.execute("SELECT id FROM person WHERE name = 'Bo Sample'").fetchone()["id"]
    channel = db.execute("SELECT id FROM channel WHERE address = 'https://lab.example/feed.xml'").fetchone()["id"]
    post = item(db, "https://lab.example/news/model", title="Lab One's new model <b>", published=T, channel=channel)

    listing, lab_page, bo_page = page("/register").text, page(f"/orgs/{lab}").text, page(f"/people/{bo}").text

    assert f'<a href="/orgs/{lab}">Lab One</a>' in listing and f'<a href="/people/{bo}">Bo Sample</a>' in listing
    assert "Check Co" in listing   # where Bo is now
    assert '<a href="https://lab.example/feed.xml">' in lab_page and f'<a href="/people/{bo}">Bo Sample</a>' in lab_page
    assert f'<a href="/items/{post}">Lab One&#x27;s new model &lt;b&gt;</a>' in lab_page
    assert "2026-03 to 2026-11-03" in bo_page and f'<a href="/orgs/{lab}">Lab One</a>' in bo_page
    assert page(f"/api/orgs/{lab}").json()["items"][0]["item"] == post


def test_a_cases_page_shows_its_events_then_its_threads_and_their_readings_with_their_times_then_the_fact(db, dsn, page):
    run_id, thread_id, reading_id, post, _ = day_with_an_alert(db, dsn)
    channel = db.execute("SELECT channel_id FROM sighting WHERE item_id = %s", (post,)).fetchone()["channel_id"]
    db.execute('INSERT INTO "case" (id, title, fact, fact_at, starts_at, must_name, kind, sure) VALUES'
               " (2, 'A chief executive leaves', 'Data Store Inc closed 18%% below its benchmark.', %s, %s,"
               " '{Data Store Inc, down}', 'came from', 'solid')", (T + HOUR, T - 24 * HOUR))
    db.execute("INSERT INTO case_event (case_id, public_at, time_from, address, channel_id, what) VALUES"
               " (2, %s, 'the feed', 'https://lab.example/platform', %s, 'A lab hires a chief executive')",
               (T - HOUR, channel))

    shown = page("/cases/2").text

    # The fact also heads the page, as the evaluation's page has it; the story ends with it again.
    order = [shown.rindex(s) for s in (
        "A lab hires a chief executive", f'<a href="/threads/{thread_id}">', f'<a href="/readings/{reading_id}">',
        "2026-09-28 13:00 UTC, before the fact, an alert", "Data Store Inc closed 18% below its benchmark.")]
    assert order == sorted(order)
    assert "a record of what happened, not a forecast" in shown


def test_a_runs_page_leads_to_the_ai_teams_brief_of_the_same_run_with_its_alerts_first(db, dsn, page):
    run_id, _, _, _, _ = day_with_an_alert(db, dsn)
    _, ai_reading_id, _ = ai_alert(db, dsn, run_id)

    run_page, ai_page = page(f"/day/{run_id}").text, page(f"/ai/{run_id}").text

    assert f'<a href="/ai/{run_id}">' in run_page
    assert ai_page.index("<h2>Alerts</h2>") < ai_page.index(f'href="/ai/readings/{ai_reading_id}"') < ai_page.index(
        "<h2>Threads that moved</h2>")
