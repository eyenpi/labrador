"""Cases only: a run gathers what the loaded cases need, pair by pair, and polls no channel the regular way."""

from datetime import datetime

import psycopg
from psycopg.rows import dict_row

from labrador.core.settings import Settings
from labrador.fetch.cases import pairs
from labrador.fetch.run import run
from tests.made_up import (
    FEED,
    NOON,
    UTC,
    Clock,
    Net,
    add_case,
    add_channel,
    add_web_channel,
    article,
    count,
    keys,
    lab,
    one,
    post,
    rss,
)

SUMMER = (datetime(2026, 7, 27, tzinfo=UTC), datetime(2026, 8, 3, 14, 30, tzinfo=UTC))
CASES = Settings(run_polls="cases", connectors_on=["web", "page"], retry_waits_seconds=[])
RESEARCH = "https://lab.example/research/feed.xml"


def rows(db):
    """Each poll's channel, case, status and what it read, in the order they ran."""
    return [
        (p["channel_id"], p["case_id"], p["status"], p["case_from"], p["case_until"])
        for p in db.execute('SELECT channel_id, case_id, status, case_from, case_until FROM "fetch" ORDER BY id')
    ]


def states(dsn, settings=CASES):
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return {(pair.case, pair.channel["id"]): (pair.state, pair.why) for pair in pairs(conn, settings)}


def test_a_run_reads_each_pair_of_a_case_and_a_channel_until_it_is_done_and_no_channel_the_regular_way(db, dsn):
    feed = add_web_channel(db, FEED)
    research = add_web_channel(db, RESEARCH)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/summer", "A post from the summer", "Sat, 01 Aug 2026 09:00:00 GMT"), post(net, "/news/new-model"))
    net.put(RESEARCH, rss(post(net, "/research/paper", "A paper", "Tue, 28 Jul 2026 10:00:00 GMT")), type="application/rss+xml")
    add_case(db, 3, *SUMMER, (feed, "https://lab.example/news/summer"))

    assert run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer") is True

    # The case's channel is read for the case, over its window, and the other channel not at all.
    assert rows(db) == [(feed, 3, "ok", *SUMMER)]
    assert net.asked(RESEARCH) == 0
    assert keys(db) == ["https://lab.example/news/summer"]
    # No regular poll ran: the channel is as it was.
    assert one(db, "SELECT last_polled_at, memory FROM channel WHERE id = %s", feed) == {"last_polled_at": None, "memory": {}}
    assert states(dsn) == {(3, feed): ("done", None)}

    # The pair is done. The next run asks nothing, and the timer's run still leaves its row.
    asked = len(net.requests)
    clock.forward(hours=1)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert (len(net.requests), count(db, "fetch"), count(db, "run")) == (asked, 1, 2)

    # A case loaded later is picked up by the next run, and a case whose window grows is read again.
    add_case(db, 4, *SUMMER, (research, None))
    later = datetime(2026, 8, 10, 14, 30, tzinfo=UTC)
    db.execute('UPDATE "case" SET ends_at = %s WHERE id = 3', (later,))
    clock.forward(hours=1)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert sorted(rows(db)[1:]) == sorted([(feed, 3, "ok", SUMMER[0], later), (research, 4, "ok", *SUMMER)])
    assert keys(db) == ["https://lab.example/news/summer", "https://lab.example/research/paper"]
    assert set(states(dsn).values()) == {("done", None)}

    # Run again and again, it gathers nothing twice.
    clock.forward(hours=1)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert (count(db, "fetch"), count(db, "item"), count(db, "sighting")) == (3, 2, 2)


def test_a_pair_whose_poll_failed_is_tried_again_by_the_usual_waits(db, dsn):
    feed = add_web_channel(db, FEED)
    add_case(db, 3, *SUMMER, (feed, None))
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=500)

    def a_run(**how):
        run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer", **how)
        return [p[2] for p in rows(db)]

    assert a_run() == ["failed"]
    assert states(dsn)[(3, feed)][0] == "waiting"
    assert "failed" in states(dsn)[(3, feed)][1]
    # After one failure the pair is tried at the next run. After two it waits two runs, as a channel does.
    clock.forward(hours=1)
    assert a_run() == ["failed", "failed"]
    clock.forward(hours=1)
    assert a_run() == ["failed", "failed"]
    # A run asked to poll now tries it at once.
    lab(net, post(net, "/news/new-model"))
    assert a_run(every=True) == ["failed", "failed", "ok"]
    assert states(dsn) == {(3, feed): ("done", None)}
    # A pair's failures open no problem of the channel's, and leave the channel as it was.
    assert (count(db, "problem"), one(db, "SELECT failures FROM channel")["failures"]) == (0, 0)


def test_a_pair_whose_poll_left_an_article_to_a_later_try_waits_a_day_and_its_next_poll_reads_it(db, dsn):
    # A poll for a case keeps no memory, so what it leaves for a later try is read only by the pair's next poll.
    feed = add_web_channel(db, FEED)
    add_case(db, 3, *SUMMER, (feed, "https://lab.example/news/broken"))
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/summer", "A post from the summer", "Sat, 01 Aug 2026 09:00:00 GMT"),
        post(net, "/news/broken", "A page that fails", "Sun, 02 Aug 2026 09:00:00 GMT"))
    net.put("https://lab.example/news/broken", status=503)

    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")

    # What it could read is kept. The poll worked, and its row says it left something.
    assert keys(db) == ["https://lab.example/news/summer"]
    assert one(db, 'SELECT status, left_later FROM "fetch"') == {"status": "ok", "left_later": True}
    state, why = states(dsn)[(3, feed)]
    assert state == "waiting" and why.startswith("its last poll left things to a later try: 1 of 2 articles failed")

    # An article that failed is tried again a day later, as a channel tries it.
    net.put("https://lab.example/news/broken", article("A page that fails"))
    clock.forward(hours=1)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert count(db, "fetch") == 1
    clock.forward(days=1)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert keys(db) == ["https://lab.example/news/broken", "https://lab.example/news/summer"]
    assert states(dsn) == {(3, feed): ("done", None)}
    assert net.asked("https://lab.example/news/broken") == 2


def test_a_pair_whose_polls_keep_leaving_a_thing_gives_it_up_after_the_article_tries(db, dsn):
    # A page that fails for good, here one dated after the window, which the poll reads all the same.
    feed = add_web_channel(db, FEED)
    add_case(db, 3, *SUMMER, (feed, None))
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/summer", "A post from the summer", "Sat, 01 Aug 2026 09:00:00 GMT"),
        post(net, "/news/gone", "A page that is gone", "Fri, 27 Nov 2026 09:00:00 GMT"))
    net.put("https://lab.example/news/gone", status=404)

    for _ in range(CASES.article_tries):
        run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
        clock.forward(days=1)

    state, why = states(dsn)[(3, feed)]
    assert state == "done" and why.startswith("its last 3 polls each left things to a later try, the last: 1 of 1 articles failed")
    asked = len(net.requests)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert len(net.requests) == asked


def test_runs_by_hand_do_not_use_up_a_pairs_tries_faster_than_a_channel_would(db, dsn):
    # A channel tries a failed article at most once in article_try_every_hours, however often it is read.
    feed = add_web_channel(db, FEED)
    add_case(db, 3, *SUMMER, (feed, "https://lab.example/news/broken"))
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/summer", "A post from the summer", "Sat, 01 Aug 2026 09:00:00 GMT"),
        post(net, "/news/broken", "A page that fails", "Sun, 02 Aug 2026 09:00:00 GMT"))
    net.put("https://lab.example/news/broken", status=503)

    for _ in range(CASES.article_tries + 1):
        run(dsn, CASES, transport=net.transport, clock=clock, every=True)
        clock.forward(minutes=5)

    assert states(dsn)[(3, feed)][0] == "waiting"
    # The page comes back, and the timer's run a day later reads it.
    net.put("https://lab.example/news/broken", article("A page that fails"))
    clock.forward(days=1)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert "https://lab.example/news/broken" in keys(db)
    assert states(dsn) == {(3, feed): ("done", None)}


def test_a_pair_that_cant_be_done_says_why_and_is_not_polled(db, dsn):
    feed = add_web_channel(db, FEED)
    notes = add_channel(db, "page", "https://lab.example/docs/release-notes")
    resting = add_web_channel(db, RESEARCH)
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (resting,))
    papers = add_channel(db, "openalex", "I123")
    add_case(db, 3, *SUMMER, (notes, None), (resting, None), (papers, None), (None, "https://investor.example/news"))
    # A window with no start begins at the oldest item we hold: there is nothing to reach back for.
    add_case(db, 6, None, SUMMER[1], (feed, None))
    net = Net()

    run(dsn, CASES, transport=net.transport, clock=Clock(NOON), started_by="timer")

    assert (net.requests, count(db, "fetch"), count(db, "run")) == ([], 0, 1)
    assert states(dsn) == {
        (3, notes): ("can't", "a watched page has no past to read"),
        (3, resting): ("can't", "it is paused"),
        (3, papers): ("can't", "it reads openalex, which is switched off in the settings"),
        (6, feed): ("can't", "the case's window has no start, so it begins at the oldest item we hold"),
    }


def test_a_poll_for_a_case_by_hand_counts_for_its_pairs(db, dsn):
    feed = add_web_channel(db, FEED)
    add_case(db, 3, *SUMMER, (feed, None))
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=clock, case=3)

    assert rows(db) == [(feed, 3, "ok", *SUMMER)]
    assert states(dsn) == {(3, feed): ("done", None)}
    clock.forward(hours=1)
    run(dsn, CASES, transport=net.transport, clock=clock, started_by="timer")
    assert count(db, "fetch") == 1


def test_a_regular_run_polls_no_pair(db, dsn):
    feed = add_web_channel(db, FEED)
    add_case(db, 3, *SUMMER, (feed, None))
    net = Net()
    lab(net, post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON), started_by="timer")

    assert rows(db) == [(feed, None, "ok", None, None)]
    assert states(dsn)[(3, feed)] == ("waiting", "not polled yet")
