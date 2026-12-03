"""The page of live calls, /calls: each call with its move beside its market, and the counts above them."""

import threading
from datetime import datetime, timezone

import httpx

from labrador.core.settings import Settings
from labrador.insights import calls
from labrador.web.server import make_server
from tests.insights.test_calls import NOW, RISER, SINCE, SPY, WRITTEN, company, reading
from tests.made_up import PASSWORD, Clock, Net
from tests.made_up.prices import chart, put

UTC = timezone.utc
SETTINGS = Settings(calls_noise_sessions=4, calls_after_sessions=[1, 5], calls_history_days=30)


def serve(dsn, net):
    server = make_server(dsn, SETTINGS, commit="3f2c1ab", password=PASSWORD, port=0, now=lambda: NOW,
                         prices=calls.Yahoo(SETTINGS, clock=Clock(NOW), transport=net.transport))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def test_the_calls_page_shows_each_call_with_its_move_and_the_counts(dsn, db):
    # Catches: a page that hides how a call did, a verdict without the move behind it, and a thread's title, which
    # comes from a source, shown as markup.
    reading(db, datetime(2026, 12, 3, 13, tzinfo=UTC), WRITTEN, [company("RISR", "up", 0.7)])
    db.execute("UPDATE thread_state SET title = 'Lab <b>ships</b> a model'")
    net = Net()
    for symbol, values in (("SPY", SPY), ("RISR", RISER)):
        put(net, SETTINGS, symbol, chart(symbol, values), since=SINCE, until=NOW)

    answer = httpx.get(serve(dsn, net) + "/calls", auth=("labrador", PASSWORD))

    assert answer.status_code == 200
    html = answer.text
    assert "Lab &lt;b&gt;ships&lt;/b&gt; a model" in html
    for part in ("RISR", "+3.0%", "2.6× noise", "right", "not yet", "SPY", "Thu 3 Dec 13:40 UTC"):
        assert part in html, part
    # The counts: one call scored after one session, right beyond its noise.
    assert "1 of 1 went the called way" in html
