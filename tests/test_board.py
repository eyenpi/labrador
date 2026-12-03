"""The day's board, the page to demo: what to act on today, then what to buy and what to sell, each company's
newest call from the last days, then what the developers should adopt or try. The past days, and a reading's
story, told for a reader."""

import json
import re
from datetime import timedelta

from labrador.insights.tools import answer
from tests.made_up_day import HOUR, T, item, live_run, sim_run
from tests.test_app import ai_alert, simulation_of
from tests.test_insights_page import day_with_an_alert
from tests.test_readings import LEANING, POST, claim, reading
from tests.test_status_page import page  # noqa: F401, the fixture

DAY = 24 * HOUR
QUOTE = "who joins us from Data Store Inc"


def call(name, ticker, direction, probability, size="some"):
    return LEANING | {"name": name, "ticker": ticker, "direction": direction, "probability": probability,
                      "size": size, "what_changes": f"The news changes what {name} earns."}


def post(db, at, name):
    """A post published an hour before a run, stored before the run begins, as fetch would have."""
    return item(db, f"https://lab.example/{name}", text=POST, published=at - HOUR, seen=at - HOUR)


def write(run, post, title, companies, *, alert=False):
    """One thread of the run and its reading, on its post."""
    opened = answer(run, "lead", "thread", {
        "action": "open", "title": title, "summary": "s", "items": [{"item": post, "why": "w"}], "reason": "r"})
    assert not opened.is_error, opened.text
    thread_id = json.loads(opened.text)["id"]
    written = answer(run, "analyst", "write_reading", reading(
        thread_id, post, claim({"item": post}, QUOTE), companies=companies, alert=alert))
    assert not written.is_error, written.text
    return json.loads(written.text)["reading"]


def side(html, which):
    """The rows of the board's buy or sell list, in their order: each row's ticker."""
    found = re.search(rf'<section class="calls {which}">(.*?)</section>', html, re.S)
    assert found, f"no {which} list"
    return re.findall(r'<b class="ticker">([^<]*)</b>', found[1])


def test_a_day_leads_with_what_to_act_on_then_what_to_buy_and_sell_then_what_developers_should_try(db, dsn, page):
    run_id, _, reading_id, _, _ = day_with_an_alert(db, dsn)
    _, ai_reading_id, _ = ai_alert(db, dsn, run_id)
    db.execute("UPDATE day_run SET status = 'finished'")

    shown = page(f"/day/{run_id}").text

    order = [shown.index(s) for s in (
        "Act now", "Data Store Inc loses its chief executive to a lab.", "Try the grader on last week",
        "Buy and sell", "Adopt and try")] + [shown.rindex("A way to grade agents")]
    assert order == sorted(order)
    # The alert's company, as a call: sell, how sure and how big.
    assert side(shown, "sell") == ["DATA"] and side(shown, "buy") == []
    assert re.search(r"SELL</span>\s*<b class=\"ticker\">DATA</b>", shown) and "80%" in shown and "big" in shown
    # Each call and each alert leads to its story; the logs of the run are not on the board.
    assert f'href="/readings/{reading_id}"' in shown and f'href="/ai/readings/{ai_reading_id}"' in shown
    assert "Threads that moved" not in shown and "Precision" not in shown
    # The records are a link away, at the foot of the page.
    assert '<a href="/status">' in shown and '<a href="/cases">' in shown


def test_the_lists_hold_each_companys_newest_call_of_the_last_days_in_the_days_scope_surest_first(db, dsn, page):
    scope = simulation_of(db, day_with_an_alert(db, dsn)[0])
    early, late = post(db, T + 6 * DAY, "early"), post(db, T + 8 * DAY, "late")
    with sim_run(dsn, at=T + 6 * DAY, simulation_id=scope) as before:
        write(before, early, "Two days before", [call("Chip Maker Inc", "CHIP", "up", 0.6), call("Zed Corp", "ZED", "down", 0.55)])
    with sim_run(dsn, at=T + 8 * DAY, simulation_id=scope) as today:
        write(today, late, "Today", [call("Zed Corp", "ZED", "up", 0.75), call("Wye Inc", "WYE", "down", 0.65),
                                     call("Ex Co", "EXCO", "up", 0.52)])
        quiet = answer(today, "lead", "write_brief", {"alerts": [], "moved": [], "closed": [], "instructions": [],
                                                      "could_not": "Nothing."})
        assert not quiet.is_error, quiet.text
    with live_run(dsn, at=T + 8 * DAY) as live:
        write(live, late, "Live", [call("Live Co", "LIVE", "up", 0.9)])
    db.execute("UPDATE day_run SET status = 'finished'")

    board, front = page(f"/day/{today.id}").text, page("/").text

    # Zed's newest call is a buy, and its older sell is gone. Data Store's sell, from the first day, is older than
    # the seven days the board shows. The live run's call is in another scope.
    assert side(board, "buy") == ["ZED", "CHIP", "EXCO"]
    assert side(board, "sell") == ["WYE"]
    assert "No alert. Nothing to act on this day." in board
    # The front page is the newest live day.
    assert side(front, "buy") == ["LIVE"]


def test_the_past_days_list_each_live_day_newest_first_with_its_alerts(db, dsn, page):
    first_post, second_post = post(db, T, "first"), post(db, T + DAY, "second")
    with live_run(dsn, at=T) as first:
        alert = write(first, first_post, "A hire", [call("Data Store Inc", "DATA", "down", 0.8, "large")], alert=True)
        brief = answer(first, "lead", "write_brief", {"alerts": [{"reading": alert, "line": "Sell Data Store."}],
                                                      "moved": [], "closed": [], "instructions": [], "could_not": "Nothing."})
        assert not brief.is_error, brief.text
    with live_run(dsn, at=T + DAY) as second:
        write(second, second_post, "A quiet day", [call("Chip Maker Inc", "CHIP", "up", 0.6)])
    day_with_an_alert(db, dsn)   # a simulation's day, which is no live day

    shown = page("/days").text

    assert shown.index(f'href="/day/{second.id}"') < shown.index(f'href="/day/{first.id}"')
    rows = re.findall(r"<tr>(.*?)</tr>", shown, re.S)[1:]
    assert len(rows) == 2
    assert "No alert" in rows[0] and "1 call" in rows[0]
    assert "SELL" in rows[1] and "DATA" in rows[1]


def test_a_readings_story_shows_its_calls_the_evidence_with_its_sources_and_what_could_make_it_wrong(db, dsn, page):
    _, _, reading_id, post, filing = day_with_an_alert(db, dsn)

    shown = page(f"/readings/{reading_id}").text

    assert "<h1>A hire</h1>" in shown and "A lab hired the chief executive of a listed database company." in shown
    data = re.search(r'<tr class="call[^"]*">(?:(?!</tr>).)*DATA.*?</tr>', shown, re.S)[0]
    chip = re.search(r'<tr class="call[^"]*">(?:(?!</tr>).)*CHIP.*?</tr>', shown, re.S)[0]
    assert "SELL" in data and "80%" in data and "big" in data and "held by the fund" not in data
    # A company with no clear way, and the fund's holding, as code found it at the run's time.
    assert "No clear call" in chip and "held by the fund" in chip
    # Each fact with its quote, the original's address and the copy the system stored.
    assert QUOTE in shown and '<a href="https://lab.example/platform">' in shown and f'href="/items/{post}"' in shown
    assert "Our chief executive has resigned" in shown and f'href="/sources/{filing}"' in shown
    assert "She may have planned to leave anyway." in shown and "Who replaces her." in shown
    assert "70% sure" in shown


def test_an_ai_readings_story_says_what_to_do_and_the_first_step(db, dsn, page):
    run_id, *_ = day_with_an_alert(db, dsn)
    _, ai_reading_id, _ = ai_alert(db, dsn, run_id)

    shown = page(f"/ai/readings/{ai_reading_id}").text

    assert "<h1>A way to grade agents&#x27; runs</h1>" in shown and "TRY" in shown
    assert "Grade last week&#x27;s readings with it." in shown and "It would grade our readings at a lower cost." in shown
    assert "Nobody has reproduced it." in shown
