"""The app: the reader's front page with each team's alerts first, the register, the AI team's brief and readings,
and a case's page, behind the status page's password."""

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


def test_the_link_to_an_ai_reading_opens_its_page_as_the_brief_and_its_thread_give_it(db, dsn, page):
    run_id, _, _, _, _ = day_with_an_alert(db, dsn)
    thread_id, ai_reading_id, post = ai_alert(db, dsn, run_id)
    link = f'href="/ai/readings/{ai_reading_id}"'
    assert link in page(f"/ai/{run_id}").text and link in page(f"/threads/{thread_id}").text

    shown = page(f"/ai/readings/{ai_reading_id}")

    assert shown.status_code == 200 and shown.headers["content-type"].startswith("text/html")
    for text in ("A way to grade agents&#x27; runs", "Grade last week&#x27;s readings with it.", "We  grade every run",
                 "Its tasks are not ours.", f'<a href="/items/{post}">', f'<a href="/threads/{thread_id}">',
                 f'<a href="/day/{run_id}">'):
        assert text in shown.text, text
    assert page("/ai/readings/99").status_code == 404
    assert page(f"/api/ai/readings/{ai_reading_id}").json()["first_step"] == "Grade last week's readings with it."


def test_each_form_on_the_ai_teams_brief_sends_to_a_path_the_server_answers(db, dsn, page):
    # Its alerts had a form to /marks, which the server stopped answering on 3 December 2026. Ali, 4 December: the form goes.
    run_id, _, _, _, _ = day_with_an_alert(db, dsn)
    ai_alert(db, dsn, run_id)
    shown = page(f"/ai/{run_id}").text

    assert "<h2>Alerts</h2>" in shown
    for action in re.findall(r'<form[^>]* action="([^"]+)"', shown):
        assert page(action).status_code != 404, action
