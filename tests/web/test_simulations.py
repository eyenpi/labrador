"""The simulations in the app: the form that asks for one, the list, and a simulation's days, each with what both
teams alerted. Behind the page's password; the form and the buttons carry a token and come only from the site."""

import re
import threading
from datetime import date
from urllib.parse import urlencode

import httpx
import pytest

from labrador.core.settings import Settings
from labrador.insights import simulations
from labrador.web.server import make_server
from tests.made_up.session import AGENTS, AI_AGENTS, NoWait
from tests.made_up.simulations import NOW, ON, days_of
PASSWORD = "a made-up password"


@pytest.fixture
def site(dsn):
    """The app with simulations started from the page, as on dev."""
    server = make_server(dsn, ON, commit="3f2c1ab", password=PASSWORD, port=0, now=lambda: NOW)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_address[1]}"

    def ask(path, headers=None):
        return httpx.get(address + path, auth=("labrador", PASSWORD), headers=headers or {}, follow_redirects=False)

    yield ask
    server.shutdown()
    server.server_close()


def form_token(text: str) -> str:
    return re.search(r'name="token" value="([0-9a-f]+)"', text).group(1)


def test_the_form_asks_for_a_simulation_and_its_page_follows_it_day_by_day(db, dsn, site):
    listing = site("/sims")
    token = form_token(listing.text)

    started = site("/sims/new?" + urlencode({"title": "Case 2: MongoDB", "starts": "2026-09-27", "ends": "2026-09-28",
                                             "token": token}))
    asked = int(started.headers["location"].rsplit("/", 1)[1])
    waiting = site(f"/sim/{asked}")
    simulations.step(dsn, NOW, ON, days_of(1), AGENTS, AI_AGENTS, clock=NoWait())
    one_day = site(f"/sim/{asked}")

    assert listing.status_code == 200 and '<form method="get" action="/sims/new"' in listing.text
    assert started.status_code == 303 and started.headers["location"] == f"/sim/{asked}"
    assert db.execute("SELECT title FROM simulation WHERE id = %s", (asked,)).fetchone()["title"] == "Case 2: MongoDB"
    # Waiting, the page says so and looks again by itself.
    assert "Case 2: MongoDB" in waiting.text and "Queued" in waiting.text and 'http-equiv="refresh"' in waiting.text
    # After the worker's first day: that day is done and links to both teams' day; the second waits.
    run = db.execute("SELECT id FROM day_run WHERE simulation_id = %s", (asked,)).fetchone()["id"]
    assert f'<a href="/day/{run}">' in one_day.text and "Sun 27 Sep" in one_day.text and "Mon 28 Sep" in one_day.text
    assert "1 of 2 days" in one_day.text
    assert "Case 2: MongoDB" in site("/sims").text


@pytest.mark.parametrize("change, said", [
    ({"token": "0" * 32}, "token"),
    ({"ends": "2026-09-20"}, "ends before it starts"),
    ({"starts": "not a day"}, "a day such as 2026-09-27"),
])
def test_a_form_that_cant_start_a_simulation_is_refused_and_starts_nothing(db, site, change, said):
    token = form_token(site("/sims").text)
    given = {"title": "A period", "starts": "2026-09-27", "ends": "2026-09-28", "token": token} | change

    refused = site("/sims/new?" + urlencode(given))

    assert refused.status_code in (400, 403) and said in refused.text
    assert db.execute("SELECT count(*) AS n FROM simulation").fetchone()["n"] == 0


def test_a_form_from_another_site_starts_nothing(db, site):
    token = form_token(site("/sims").text)
    given = urlencode({"title": "A period", "starts": "2026-09-27", "ends": "2026-09-28", "token": token})

    refused = site("/sims/new?" + given, headers={"Sec-Fetch-Site": "cross-site"})

    assert refused.status_code == 403
    assert db.execute("SELECT count(*) AS n FROM simulation").fetchone()["n"] == 0


def test_a_reader_stops_a_simulation_and_runs_it_again_from_its_page(db, dsn, site):
    asked = simulations.ask(dsn, "Two days", date(2026, 9, 27), date(2026, 9, 28), NOW, ON)
    shown = site(f"/sim/{asked}").text

    stopped = site(f"/sim/{asked}/stop?token={form_token(shown)}")
    after_stop = site(f"/sim/{asked}")
    again = site(f"/sim/{asked}/again?token={form_token(after_stop.text)}")

    assert stopped.status_code == again.status_code == 303
    assert "Stopped" in after_stop.text and 'http-equiv="refresh"' not in after_stop.text
    assert db.execute("SELECT stop_asked_at FROM simulation WHERE id = %s", (asked,)).fetchone()["stop_asked_at"] is None


def test_where_simulations_are_not_started_from_the_page_the_list_has_no_form(dsn):
    server = make_server(dsn, Settings(), commit="3f2c1ab", password=PASSWORD, port=0, now=lambda: NOW)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        shown = httpx.get(f"http://127.0.0.1:{server.server_address[1]}/sims", auth=("labrador", PASSWORD))
    finally:
        server.shutdown()
        server.server_close()

    assert shown.status_code == 200 and "/sims/new" not in shown.text and "run on dev" in shown.text
