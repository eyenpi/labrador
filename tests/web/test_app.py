"""The app: the reader's front page with each team's alerts first, the register, the marks on alerts, and a
case's page, behind the status page's password."""

import re

from tests.made_up.ai_readings import ai_alert
from tests.made_up.day import HOUR, T, item
from tests.made_up.readings import day_with_an_alert
def test_with_no_live_day_the_front_page_says_so_and_leads_to_the_simulations(db, dsn, page):
    day_with_an_alert(db, dsn)   # a simulation's day only

    live = page("/")

    assert live.status_code == 200
    assert "No live day yet." in live.text and '<a href="/sims">' in live.text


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
    from tests.made_up import PASSWORD
    host = "%s:%s" % page.server
    return httpx.get(f"http://{host}/marks", params=fields, auth=("labrador", PASSWORD), headers=headers)


def test_a_mark_from_an_alerts_form_is_stored_and_counted_in_the_track_record(db, dsn, page):
    # An alert's story carries the form; the past days count the marks.
    run_id, _, reading_id, _, _ = day_with_an_alert(db, dsn)
    _, ai_reading_id, _ = ai_alert(db, dsn, run_id)
    story, ai_story = page(f"/readings/{reading_id}").text, page(f"/ai/readings/{ai_reading_id}").text

    marked = post(page, form_of(story, "investment", reading_id) | {"mark": "useful"}, **{"Sec-Fetch-Site": "same-origin"})
    post(page, form_of(ai_story, "ai", ai_reading_id) | {"mark": "late"})
    post(page, form_of(ai_story, "ai", ai_reading_id) | {"mark": "not useful"})   # the newest mark counts

    assert (marked.status_code, marked.headers["location"]) == (303, f"/readings/{reading_id}")
    assert form_of(ai_story, "ai", ai_reading_id)["back"] == f"/ai/readings/{ai_reading_id}"
    assert '<form method="get" action="/marks">' in story
    assert [(r["reading_id"], r["ai_reading_id"], r["mark"]) for r in db.execute("SELECT * FROM mark ORDER BY id")] == [
        (reading_id, None, "useful"), (None, ai_reading_id, "late"), (None, ai_reading_id, "not useful")]
    after = page("/days").text
    assert "1 useful of 1 marked (100%)" in after and "0 useful of 1 marked (0%): 1 not useful, 0 late" in after


def test_a_mark_is_refused_from_another_site_without_its_token_or_on_what_is_no_alert(db, dsn, page):
    run_id, _, reading_id, _, _ = day_with_an_alert(db, dsn)
    fields = form_of(page(f"/readings/{reading_id}").text, "investment", reading_id) | {"mark": "useful"}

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
    from labrador.register.seed import seed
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


def test_the_ai_teams_brief_of_a_run_leads_with_its_alerts(db, dsn, page):
    run_id, _, _, _, _ = day_with_an_alert(db, dsn)
    _, ai_reading_id, _ = ai_alert(db, dsn, run_id)

    ai_page = page(f"/ai/{run_id}").text

    assert ai_page.index("<h2>Alerts</h2>") < ai_page.index(f'href="/ai/readings/{ai_reading_id}"') < ai_page.index(
        "<h2>Threads that moved</h2>")
