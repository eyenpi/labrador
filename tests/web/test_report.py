"""Each team's report of the day: a headline, its stories, each on a reading of the run and told for its reader, the
highlights first, and what to watch. A highlight is a story whose reading is an alert. A day's page shows both
reports, each story with its calls or its to-do and its sources, linked to where they were published."""

import json
import re
from datetime import datetime, timezone
from html import escape

from labrador.insights import ai
from labrador.insights.tools import answer
from tests.made_up.ai_readings import open_thread as open_ai_thread, reading as ai_reading
from tests.made_up.day import HOUR, T, item, live_run, sim_run
from tests.made_up.readings import LEANING, POST, claim, open_thread, reading, setup

DAY = 24 * HOUR
# A live run sees what fetch had seen by its time, and the made-up items were seen on 1 December.
LIVE = datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)
HEADLINE = "A lab hires a listed company's chief executive."
TITLE = "Data Store loses its chief executive to a lab"
STORY = ("A lab hired Data Store's chief executive to lead its new platform. Investors are likely to expect less"
         " from Data Store until it names a new one.")
DEV_HEADLINE = "A cheaper way to grade our agents' runs."
DEV_TITLE = "A lab's grader for agents' runs"
DEV_STORY = "Lab One grades every run of its agents with a second model, which could grade our readings for less."


def report(stories, watching=(), headline=HEADLINE):
    return {"headline": headline, "stories": list(stories), "watching": list(watching), "instructions": [],
            "could_not": "Nothing."}


def story(reading_id, title=TITLE, text=STORY, highlight=True):
    return {"reading": reading_id, "title": title, "text": text, "highlight": highlight}


def two_readings(run, post):
    """An alert, and a reading that is none, each on a thread of its own."""
    alert = json.loads(answer(run, "analyst", "write_reading", reading(
        open_thread(run, post), post, claim({"item": post}, "who joins us from Data Store Inc"),
        companies=[LEANING])).text)["reading"]
    quiet_thread = json.loads(answer(run, "lead", "thread", {
        "action": "open", "title": "A chip", "summary": "s", "items": [{"item": post, "why": "w"}], "reason": "r"}).text)["id"]
    quiet = json.loads(answer(run, "analyst", "write_reading", reading(
        quiet_thread, post, claim({"item": post}, "who joins us from Data Store Inc"),
        companies=[LEANING | {"probability": 0.65}], alert=False, alert_why="No company meets the bar.")).text)["reading"]
    return alert, quiet, quiet_thread


def test_the_lead_writes_the_report_once_on_this_runs_readings_and_highlights_only_an_alert(db, dsn):
    post = setup(db)
    with sim_run(dsn) as run:
        alert, quiet, quiet_thread = two_readings(run, post)
        given = report([story(alert), story(quiet, "A chip maker's quiet day", "Nothing moves.", highlight=False)],
                       [{"thread": quiet_thread, "line": "Whether the chip ships."}])
        by_analyst = answer(run, "analyst", "write_brief", given)
        not_ours = answer(run, "lead", "write_brief", report([story(999)]))
        not_an_alert = answer(run, "lead", "write_brief", report([story(quiet)]))
        twice = answer(run, "lead", "write_brief", report([story(alert), story(alert, highlight=False)]))
        too_many = answer(run, "lead", "write_brief", report([story(alert, highlight=False)] * 7))
        written = answer(run, "lead", "write_brief", given)
        again = answer(run, "lead", "write_brief", given)

    assert by_analyst.is_error and "Only the lead" in by_analyst.text
    assert not_ours.is_error and "reading 999" in not_ours.text
    assert not_an_alert.is_error and "not an alert" in not_an_alert.text
    assert twice.is_error and "twice" in twice.text
    assert too_many.is_error and "at most 6" in too_many.text
    assert not written.is_error, written.text
    assert again.is_error and "already" in again.text
    stored = db.execute("SELECT headline, stories, watching, alerts FROM brief").fetchone()
    assert stored["headline"] == HEADLINE and stored["stories"] == given["stories"]
    assert stored["watching"] == [{"thread": quiet_thread, "line": "Whether the chip ships."}]
    # The highlights are the day's alerts, which the email and the past days read.
    assert stored["alerts"] == [{"reading": alert, "line": TITLE}]


def test_the_ai_teams_report_highlights_only_its_own_alerts(db, dsn):
    post = item(db, "https://lab.example/grader", text="We grade every run with a second model.", published=T - HOUR)
    with sim_run(dsn) as run:
        pass
    with ai.ai_views(dsn, run.id) as ai_run:
        alert = json.loads(answer(ai_run, ai.AGENT, "write_reading", ai_reading(
            open_ai_thread(ai_run, ai.AGENT, post, "A grader"), post)).text)["reading"]
        watch = json.loads(answer(ai_run, ai.AGENT, "write_reading", ai_reading(
            open_ai_thread(ai_run, ai.AGENT, post, "Another grader"), post, what_to_do="watch", alert=False,
            confidence=0.5)).text)["reading"]
        not_an_alert = answer(ai_run, ai.AGENT, "write_brief", report([story(watch, DEV_TITLE, DEV_STORY)], headline=DEV_HEADLINE))
        written = answer(ai_run, ai.AGENT, "write_brief", report(
            [story(alert, DEV_TITLE, DEV_STORY), story(watch, "Another grader", "Not yet.", highlight=False)],
            headline=DEV_HEADLINE))

    assert not_an_alert.is_error and "not an alert" in not_an_alert.text
    assert not written.is_error, written.text
    stored = db.execute("SELECT headline, alerts FROM ai_brief").fetchone()
    assert stored == {"headline": DEV_HEADLINE, "alerts": [{"reading": alert, "line": DEV_TITLE}]}
    assert db.execute("SELECT count(*) AS n FROM brief").fetchone()["n"] == 0


def pm_and_dev_day(db, dsn, make_run, at=T):
    """A day of both teams: the lead's report with one highlight and one thread to watch, and the AI team's with one."""
    post = setup(db)
    filing = db.execute(
        "INSERT INTO source (kind, address, title, text, public_at, stored_at, record) VALUES ('filing',"
        " 'https://www.sec.gov/Archives/edgar/data/1/000000000026000001/data-20260928.htm', '8-K data-20260928.htm',"
        " 'Item 5.02. Our chief executive has resigned.', %s, %s, '{\"form\": \"8-K\", \"file\": \"data-20260928.htm\"}')"
        " RETURNING id", (T - 2 * HOUR, T - HOUR),
    ).fetchone()["id"]
    grader = item(db, "https://lab.example/grader", text="We grade every run with a second model.", published=T - HOUR)
    # The day's news was published an hour before it.
    db.execute("UPDATE item SET published_at = %s", (at - HOUR,))
    with make_run() as run:
        thread_id = open_thread(run, post)
        alert = json.loads(answer(run, "analyst", "write_reading", reading(
            thread_id, post, claim({"item": post}, "who joins us from Data Store Inc"),
            claim({"source": filing}, "Our chief executive has resigned", "She resigned."),
            companies=[{"name": "Data Store Inc", "ticker": "DATA", "direction": "down", "probability": 0.8, "tie": "named",
                        "size": "large", "how_it_earns": "Subscriptions.", "what_changes": "It loses its chief executive."},
                       {"name": "Chip Maker Inc", "ticker": "CHIP", "direction": "up", "probability": 0.6, "tie": "rival",
                        "size": "small", "how_it_earns": "Chips.", "what_changes": "A rival is weaker."}])).text)["reading"]
        written = answer(run, "lead", "write_brief", report(
            [story(alert)], [{"thread": thread_id, "line": "Who Data Store names next."}]))
        assert not written.is_error, written.text
    with ai.ai_views(dsn, run.id) as ai_run:
        dev = json.loads(answer(ai_run, ai.AGENT, "write_reading", ai_reading(
            open_ai_thread(ai_run, ai.AGENT, grader, DEV_TITLE), grader)).text)["reading"]
        written = answer(ai_run, ai.AGENT, "write_brief", report([story(dev, DEV_TITLE, DEV_STORY)], headline=DEV_HEADLINE))
        assert not written.is_error, written.text
    db.execute("UPDATE day_run SET status = 'finished'")
    db.execute("INSERT INTO ai_session (run_id, agents, started_at, ended_at, status) VALUES (%s, '{}', %s, %s, 'finished')",
               (run.id, T, T))
    return run.id, alert, dev


def test_a_days_page_is_the_pm_report_then_the_dev_report_each_highlight_first_with_its_calls_and_sources(db, dsn, page):
    run_id, _, _ = pm_and_dev_day(db, dsn, lambda: sim_run(dsn))

    shown = page(f"/day/{run_id}").text

    order = [shown.index(escape(s)) for s in (
        "For PMs", HEADLINE, "Highlight", TITLE, STORY, "Watching", "Who Data Store names next.",
        "For devs", DEV_HEADLINE, DEV_TITLE, DEV_STORY, "First step: Grade last week")]
    assert order == sorted(order)
    # The calls are part of the story: sell Data Store, how sure, how big; buy the chip maker.
    assert re.search(r"SELL</span>\s*<b class=\"ticker\">DATA</b>", shown) and "80% sure" in shown and "big impact" in shown
    assert re.search(r"BUY</span>\s*<b class=\"ticker\">CHIP</b>", shown)
    # Each source links to where it was published, by who published it and when.
    assert 'href="https://lab.example/platform"' in shown and "A platform for companies" in shown
    # A filing is named by the company's ticker and its form, not by its file.
    assert 'href="https://www.sec.gov/Archives/edgar/data/1/000000000026000001/data-20260928.htm">DATA 8-K</a>' in shown
    assert ">8-K data-20260928.htm<" not in shown
    # One page, nothing to click through to: no readings, no act-now box, no records at the foot.
    assert "/readings/" not in shown and "Act now" not in shown and 'href="/cases"' not in shown
    nav = re.search(r"<nav>(.*?)</nav>", shown, re.S)[1]
    assert re.findall(r">([^<]+)</a>", nav) == ["Today", "Past days", "Simulations"]


def test_a_source_from_another_year_than_the_day_shows_its_year(db, dsn, page):
    # Without the year, last November's filing on a September day reads as a source from after the day.
    run_id, _, _ = pm_and_dev_day(db, dsn, lambda: sim_run(dsn))
    db.execute("UPDATE source SET public_at = %s", (datetime(2025, 11, 3, 21, 0, tzinfo=timezone.utc),))

    shown = page(f"/day/{run_id}").text

    assert "· SEC filing, Mon 3 Nov 2025</span>" in shown
    assert re.search(r'href="https://lab.example/platform">[^<]*</a> <span class="muted">· [^<]*, Mon 28 Sep</span>', shown)


def test_a_brief_from_before_the_reports_is_told_from_its_readings(db, dsn, page):
    post = setup(db)
    with sim_run(dsn) as run:
        alert = json.loads(answer(run, "analyst", "write_reading", reading(
            open_thread(run, post), post, claim({"item": post}, "who joins us from Data Store Inc"))).text)["reading"]
    db.execute("INSERT INTO brief (run_id, alerts, moved, closed, instructions, could_not, written_at)"
               " VALUES (%s, %s, '[]', '[]', '[]', 'Nothing.', %s)",
               (run.id, json.dumps([{"reading": alert, "line": "Data Store loses its chief executive."}]), T))

    shown = page(f"/day/{run.id}").text

    assert "Highlight" in shown and escape("Data Store loses its chief executive.") in shown
    assert "A lab hired the chief executive of a listed database company." in shown


def test_a_day_whose_report_is_not_written_says_so(db, dsn, page):
    with sim_run(dsn) as run:
        pass

    shown = page(f"/day/{run.id}").text

    assert "No report yet. The run is running." in shown


def test_the_past_days_list_each_live_day_newest_first_with_its_headlines_highlights_and_a_mail_mark(db, dsn, page):
    first, _, _ = pm_and_dev_day(db, dsn, lambda: live_run(dsn, at=LIVE), at=LIVE)
    with live_run(dsn, at=LIVE + DAY) as quiet:
        written = answer(quiet, "lead", "write_brief", report([], headline="A quiet day."))
        assert not written.is_error, written.text

    shown = page("/days").text

    order = [shown.index(escape(s)) for s in ("A quiet day.", HEADLINE, TITLE, DEV_TITLE)]
    assert order == sorted(order)
    assert shown.count("✉") == 1 and f'href="/day/{first}"' in shown and f'href="/day/{quiet.id}"' in shown


def test_a_pm_story_moves_a_listed_company_a_dev_story_has_something_to_do_and_every_story_is_new_news(db, dsn):
    # Ali, 3 December 2026: a PM reads what moves a company, and nothing from two months ago.
    post = setup(db)
    old = item(db, "https://lab.example/old", text=POST, published=T - 5 * DAY)
    weak = {"name": "Data Store Inc", "ticker": "DATA", "direction": "down", "probability": 0.6, "tie": "named",
            "size": "small", "how_it_earns": "Subscriptions.", "what_changes": "Little."}
    with sim_run(dsn) as run:
        mild = json.loads(answer(run, "analyst", "write_reading", reading(
            open_thread(run, post), post, claim({"item": post}, "who joins us from Data Store Inc"), companies=[weak],
            alert=False, alert_why="Too weak.")).text)["reading"]
        stale_thread = json.loads(answer(run, "lead", "thread", {
            "action": "open", "title": "Old", "summary": "s", "items": [{"item": old, "why": "w"}], "reason": "r"}).text)["id"]
        stale = json.loads(answer(run, "analyst", "write_reading", reading(
            stale_thread, old, claim({"item": old}, "who joins us from Data Store Inc"))).text)["reading"]
        no_call = answer(run, "lead", "write_brief", report([story(mild, highlight=False)]))
        too_old = answer(run, "lead", "write_brief", report([story(stale)]))
    grader = item(db, "https://lab.example/grader", text="We grade every run with a second model.", published=T - HOUR)
    with ai.ai_views(dsn, run.id) as ai_run:
        nothing = json.loads(answer(ai_run, ai.AGENT, "write_reading", ai_reading(
            open_ai_thread(ai_run, ai.AGENT, grader, "A grader"), grader, what_to_do="nothing", alert=False,
            confidence=0.5)).text)["reading"]
        idle = answer(ai_run, ai.AGENT, "write_brief", report([story(nothing, highlight=False)], headline=DEV_HEADLINE))

    assert no_call.is_error and "moves no listed company 65% sure or more" in no_call.text, no_call.text
    assert too_old.is_error and "more than 2 days before T" in too_old.text, too_old.text
    assert idle.is_error and "nothing to do" in idle.text, idle.text


def test_today_shows_only_todays_reports_and_before_they_are_written_says_when_and_leads_to_the_last_day(db, dsn, page):
    # Ali, 3 December 2026: Today is today. The server's clock says 29 November, noon.
    with live_run(dsn, at=datetime(2026, 11, 28, 13, 0, tzinfo=timezone.utc)) as yesterday:
        assert not answer(yesterday, "lead", "write_brief", report([], headline="Yesterday was quiet.")).is_error
    before = page("/").text
    with live_run(dsn, at=datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)) as today:
        assert not answer(today, "lead", "write_brief", report([], headline="Today is quiet.")).is_error
    after = page("/").text

    assert "Today's reports are written at 13:00 UTC." in before and f'href="/day/{yesterday.id}"' in before
    assert "Yesterday was quiet." not in before
    assert "Today is quiet." in after


def test_a_day_whose_dev_run_never_came_says_so(db, dsn, page):
    with sim_run(dsn) as run:
        assert not answer(run, "lead", "write_brief", report([], headline="Quiet.")).is_error
    db.execute("UPDATE day_run SET status = 'finished'")

    assert "No dev report for this day." in page(f"/day/{run.id}").text


def test_a_live_story_on_a_page_dated_days_before_t_that_a_regular_poll_first_saw_today_is_new_news(db, dsn):
    # Ali, 5 December 2026: Dario Amodei's essay, dated 30 November with no time, went up on 3 December. The day's
    # items take such a page as new news, and so does its story.
    dated = item(db, "https://lab.example/dated", text=POST, published=datetime(2026, 11, 28, tzinfo=timezone.utc),
                 seen=LIVE - HOUR, first_poll=False)
    db.execute("UPDATE item SET published_date_only = true WHERE id = %s", (dated,))
    with live_run(dsn, at=LIVE) as run:
        alert = json.loads(answer(run, "analyst", "write_reading", reading(
            open_thread(run, dated), dated, claim({"item": dated}, "who joins us from Data Store Inc"),
            companies=[LEANING])).text)["reading"]
        told = answer(run, "lead", "write_brief", report([story(alert)]))

    assert not told.is_error, told.text
