"""The record of live calls: each company a reading leaned on when it was written, against what its share then did
beside its market, in units of its own noise."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from labrador.core.settings import Settings
from labrador.insights import calls
from tests.made_up import Clock, Net
from tests.made_up.day import item
from tests.made_up.prices import chart, not_found, put

UTC = timezone.utc
SETTINGS = Settings(calls_noise_sessions=4, calls_after_sessions=[1, 5], calls_history_days=30)
# Thursday 3 December 2026, 13:40 UTC: 08:40 in New York, before the open.
WRITTEN = datetime(2026, 12, 3, 13, 40, tzinfo=UTC)
# Tuesday 8 December, after New York's close.
NOW = datetime(2026, 12, 8, 22, 0, tzinfo=UTC)
SINCE = datetime(2026, 11, 3, tzinfo=UTC)
# US sessions. Thanksgiving, 26 November, has none.
DAYS = [date(2026, 11, 25), date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2),
        date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 7), date(2026, 12, 8)]


def closes(*values):
    return dict(zip(DAYS, values))


# The market: flat, then 1% up on 3 December.
SPY = closes(100, 100, 100, 100, 100, 101, 101, 101, 101)
# Each share moves 1% one way and back before the call, a noise of about 1.15% a day. On 3 December one rises 4%,
# 3% beyond the market, and one rises 1.5%, 0.5% beyond it.
RISER = closes(200, 202, 200, 202, 200, 208, 208, 208, 208)
LOWER = closes(50, 50.5, 50, 50.5, 50, 52, 52, 52, 52)
FLAT = closes(100, 101, 100, 101, 100, 101.5, 101.5, 101.5, 101.5)


def company(ticker, direction, probability=None):
    c = {"name": f"{ticker} Inc", "ticker": ticker, "direction": direction, "how_it_earns": "h", "what_changes": "w",
         "holding": False}
    if probability is not None:
        c |= {"probability": probability, "tie": "named", "size": "small"}
    return c


def reading(db, at, written, companies, simulation_id=None):
    run = db.execute("INSERT INTO day_run (at, simulation_id, agents, settings, started_at, status)"
                     " VALUES (%s, %s, '{}', '{}', %s, 'finished') RETURNING id", (at, simulation_id, at)).fetchone()["id"]
    thread = db.execute("INSERT INTO thread (simulation_id, opened_by) VALUES (%s, %s) RETURNING id",
                        (simulation_id, run)).fetchone()["id"]
    db.execute("INSERT INTO thread_state (thread_id, run_id, title, summary, state, action, reason, written_at)"
               " VALUES (%s, %s, 'A lab ships a model', 's', 'open', 'open', 'r', %s)", (thread, run, written))
    shown = item(db, f"https://lab.example/{thread}")
    return db.execute(
        "INSERT INTO reading (thread_id, run_id, agent, what_changed, shown_by, chain_link, companies, claims, objection,"
        " confidence, not_known, alert, alert_why, written_at) VALUES (%s, %s, 'lead', 'w', %s, 'c', %s, '[]', 'o', 0.7,"
        " 'n', false, '', %s) RETURNING id", (thread, run, shown, json.dumps(companies), written)).fetchone()["id"]


def prices(net):
    return calls.Yahoo(SETTINGS, clock=Clock(NOW), transport=net.transport)


def test_a_live_call_is_scored_against_its_market_once_its_sessions_have_closed(dsn, db):
    # Catches: a call measured from the wrong close, the market not taken out, a move inside the share's own noise
    # counted as right or wrong, a horizon scored before its session has closed, and calls that were not made live.
    reading(db, datetime(2026, 12, 3, 13, tzinfo=UTC), WRITTEN,
            [company("RISR", "up", 0.7), company("LOWR", "down", 0.6), company("FLAT", "up", 0.55),
             company("NONE", "unclear")])
    # A simulated day of September, written in December: not a call made at the time.
    sim = db.execute("INSERT INTO simulation (starts_on, ends_on, agents, created_at) VALUES"
                     " ('2026-09-09', '2026-09-09', '{}', now()) RETURNING id").fetchone()["id"]
    reading(db, datetime(2026, 9, 9, 13, tzinfo=UTC), datetime(2026, 12, 1, 3, tzinfo=UTC),
            [company("RISR", "down", 0.9)], simulation_id=sim)
    net = Net()
    for symbol, values in (("SPY", SPY), ("RISR", RISER), ("LOWR", LOWER), ("FLAT", FLAT)):
        put(net, SETTINGS, symbol, chart(symbol, values), since=SINCE, until=NOW)

    found = calls.record(dsn, SETTINGS, prices(net))

    got = {c["ticker"]: c for c in found["calls"]}
    assert sorted(got) == ["FLAT", "LOWR", "RISR"]
    one = got["RISR"]["after"][0]
    assert (one["sessions"], one["on"], one["verdict"]) == (1, date(2026, 12, 3), "right")
    assert one["excess"] == pytest.approx(0.03, abs=1e-9)
    assert one["noise"] == pytest.approx(0.0115, rel=0.01)
    assert got["RISR"]["benchmark"] == "SPY"
    assert got["RISR"]["after_open"] is False
    assert [(a["verdict"], a["excess"] and round(a["excess"], 4)) for a in got["LOWR"]["after"]] == [
        ("wrong", 0.03), ("not yet", None)]
    assert [a["verdict"] for a in got["FLAT"]["after"]] == ["inside noise", "not yet"]
    assert found["summary"][0] == {"sessions": 1, "right": 1, "wrong": 1, "inside noise": 1, "not yet": 0,
                                   "no price": 0, "way right": 2, "scored": 3}
    # The strong calls are those the report shows, at its bar of 0.65: here only RISR's.
    assert (found["strong"][0]["right"], found["strong"][0]["scored"]) == (1, 1)


@pytest.mark.parametrize("written, first, after_open", [
    # After New York's close: from that day's close, so the next session is the first.
    (datetime(2026, 12, 3, 21, 30, tzinfo=UTC), date(2026, 12, 4), False),
    # During the session: from the close before, and marked as made after the open.
    (datetime(2026, 12, 3, 15, 0, tzinfo=UTC), date(2026, 12, 3), True),
    # On a Saturday: from Friday's close to Monday's.
    (datetime(2026, 12, 5, 13, 40, tzinfo=UTC), date(2026, 12, 7), False),
])
def test_a_move_is_measured_from_the_last_close_before_the_call(dsn, db, written, first, after_open):
    # Catches: a call after the close given the move of its own day, which it saw happen, and a call made during the
    # session passed off as made before it.
    reading(db, written.replace(hour=13, minute=0), written, [company("RISR", "up", 0.7)])
    net = Net()
    since = datetime.combine((written - timedelta(days=30)).date(), datetime.min.time(), UTC)
    for symbol, values in (("SPY", SPY), ("RISR", RISER)):
        put(net, SETTINGS, symbol, chart(symbol, values), since=since, until=NOW)

    found = calls.record(dsn, SETTINGS, prices(net))

    call = found["calls"][0]
    assert (call["after"][0]["on"], call["after_open"]) == (first, after_open)


def test_a_session_still_open_has_no_close_yet(dsn, db):
    # Catches: the price of a session in progress scored as its close.
    now = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    written = datetime(2026, 12, 8, 13, 40, tzinfo=UTC)
    reading(db, datetime(2026, 12, 8, 13, tzinfo=UTC), written, [company("RISR", "up", 0.7)])
    net = Net()
    since = datetime(2026, 11, 8, tzinfo=UTC)
    for symbol, values in (("SPY", SPY), ("RISR", RISER)):
        put(net, SETTINGS, symbol, chart(symbol, values), since=since, until=now)

    found = calls.record(dsn, SETTINGS, calls.Yahoo(SETTINGS, clock=Clock(now), transport=net.transport))

    assert [a["verdict"] for a in found["calls"][0]["after"]] == ["not yet", "not yet"]


def test_a_share_that_cannot_be_priced_says_why(dsn, db):
    # Catches: a ticker Yahoo does not know, or a market with no benchmark, scored against nothing or failing the
    # whole record; and a Yahoo that refuses asked again for every call after it.
    reading(db, datetime(2026, 12, 3, 13, tzinfo=UTC), WRITTEN,
            [company("GONE", "up", 0.7), company("8888.ZZ", "down", 0.6), company("RISR", "up", 0.7),
             company("LOWR", "down", 0.6)])
    net = Net()
    put(net, SETTINGS, "GONE", not_found(), since=SINCE, until=NOW, status=404)
    put(net, SETTINGS, "8888.ZZ", chart("8888.ZZ", RISER, zone="Africa/Lagos"), since=SINCE, until=NOW)
    put(net, SETTINGS, "RISR", "Too Many Requests", since=SINCE, until=NOW, status=429)

    found = calls.record(dsn, SETTINGS, prices(net))

    why = {c["ticker"]: c["why"] for c in found["calls"]}
    assert why["GONE"] == "Yahoo has no share by this ticker."
    assert why["8888.ZZ"] == "No benchmark is set for its market, Africa/Lagos."
    assert why["RISR"] == why["LOWR"] == found["failed"] == "Yahoo answered 429 for RISR."
    assert not any("LOWR" in address for address in net.requests)
    assert found["summary"][0]["no price"] == 4


def test_closes_are_kept_a_while(dsn, db):
    # Catches: Yahoo asked again on every load of the page.
    reading(db, datetime(2026, 12, 3, 13, tzinfo=UTC), WRITTEN, [company("RISR", "up", 0.7)])
    net = Net()
    for symbol, values in (("SPY", SPY), ("RISR", RISER)):
        put(net, SETTINGS, symbol, chart(symbol, values), since=SINCE, until=NOW)
    clock = Clock(NOW)
    yahoo = calls.Yahoo(SETTINGS, clock=clock, transport=net.transport)

    calls.record(dsn, SETTINGS, yahoo)
    clock.time = NOW + timedelta(minutes=SETTINGS.calls_cache_minutes - 1)
    calls.record(dsn, SETTINGS, yahoo)

    assert len(net.requests) == 2
