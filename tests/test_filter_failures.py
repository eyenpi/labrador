"""The table "When something fails" of the filter page, one made-up failure at a time."""

from datetime import timedelta

import httpx2

from labrador.core.settings import Settings
from tests.made_up import NOON, Clock, add_channel, count
from tests.made_up_jev import KEPT, Jev, busy, down, good, refused, slow, too_long
from tests.test_filter_run import add_item, go, results

QUICK = Settings(jev_retry_seconds=0)


def open_problems(db):
    return {r["kind"]: r for r in db.execute("SELECT * FROM problem WHERE cleared_at IS NULL")}


def setup(db, n=3, seen=NOON):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    for i in range(n):
        add_item(db, web, f"k{i}", f"Post {i}", published=NOON - timedelta(days=10 - i), seen=seen)


def test_a_5xx_is_tried_again_by_the_library(dsn, db):
    setup(db, 1)
    jev = Jev()
    jev.put("Post 0", down(503), down(500), KEPT)
    go(dsn, jev, QUICK)
    assert jev.asked == ["Post 0"] * 3 and results(db) == {"Post 0": [("kept", "kept: done, first hand, measured")]}


def test_when_jev_gives_no_answer_after_the_library_s_tries_the_items_wait(dsn, db):
    setup(db, 3)
    jev = Jev()
    for i in range(3):
        jev.put(f"Post {i}", httpx2.ReadTimeout("made up"))
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_retries=1, jev_at_once=2))
    # The first two were tried twice each. Every request failed, so the run stopped: Post 2 was never sent.
    assert sorted(jev.asked) == ["Post 0", "Post 0", "Post 1", "Post 1"]
    assert count(db, "filter_result") == 0
    jev.put("Post 0", KEPT), jev.put("Post 1", KEPT), jev.put("Post 2", KEPT)
    go(dsn, jev, QUICK)
    assert count(db, "filter_result") == 3


def test_a_429_is_waited_out_as_the_answer_says_and_fewer_go_at_once(dsn, db):
    setup(db, 8)
    clock = Clock()
    jev = Jev(clock)
    for i in range(8):
        jev.put(f"Post {i}", slow(KEPT))
    jev.put("Post 1", busy(7), slow(KEPT))
    go(dsn, jev, QUICK, clock=clock)
    assert clock.sleeps == [7]
    assert count(db, "filter_result") == 8
    # Sent after the wait: at most half as many at once.
    after = [flight for flight, time in zip(jev.flights, jev.times) if time > NOON]
    assert after and max(after) <= 2 < max(jev.flights)


def test_a_429_that_names_no_wait_waits_the_setting(dsn, db):
    setup(db, 1)
    clock = Clock()
    jev = Jev()
    jev.put("Post 0", busy(), KEPT)
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_busy_wait_seconds=12), clock=clock)
    assert clock.sleeps == [12] and count(db, "filter_result") == 1


def test_a_429_that_asks_for_a_long_wait_ends_the_run_and_the_items_wait(dsn, db):
    setup(db, 2)
    clock = Clock()
    jev = Jev()
    jev.put("Post 0", busy(3600))
    jev.put("Post 1", busy(3600))
    go(dsn, jev, QUICK, clock=clock)
    assert clock.sleeps == [] and count(db, "filter_result") == 0


def test_a_refused_key_stops_the_step_at_once_and_opens_one_problem(dsn, db):
    setup(db, 3)
    jev = Jev()
    for i in range(3):
        jev.put(f"Post {i}", refused())
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_at_once=1))
    # No try again, and no second item.
    assert jev.asked == ["Post 0"] and count(db, "filter_result") == 0
    assert "jev_key_refused" in open_problems(db)
    for i in range(3):
        jev.put(f"Post {i}", KEPT)
    go(dsn, jev, QUICK)
    assert count(db, "filter_result") == 3 and open_problems(db) == {}


def test_no_key_at_all_is_a_refused_key(dsn, db):
    setup(db, 1)
    jev = Jev()
    go(dsn, jev, QUICK, key="")
    assert jev.asked == [] and "jev_key_refused" in open_problems(db)


def test_an_item_that_fails_three_times_while_others_pass_is_kept_without_answers(dsn, db):
    setup(db, 3)
    jev = Jev()
    jev.put("Post 0", too_long())
    # An answer that lacks a question, and one from another model, are failures too.
    jev.put("Post 1", good(KEPT, leave_out=["unplanned"]), good(KEPT, model="jev-1.13.0"), good(KEPT, leave_out=["done"]))
    go(dsn, jev, QUICK)
    assert jev.asked.count("Post 0") == 3 and jev.asked.count("Post 1") == 3
    assert results(db) == {
        "Post 0": [("kept", "kept: could not be filtered")],
        "Post 1": [("kept", "kept: could not be filtered")],
        "Post 2": [("kept", "kept: done, first hand, measured")],
    }
    assert db.execute("SELECT count(*) AS n FROM filter_result WHERE answers IS NULL").fetchone()["n"] == 2


def test_jev_failing_for_an_hour_opens_one_problem_that_closes_by_itself(dsn, db):
    setup(db, 2, seen=NOON - timedelta(minutes=10))
    clock = Clock()
    jev = Jev()
    jev.put("Post 0", down(503))
    jev.put("Post 1", down(503))
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_retries=0), clock=clock)
    assert open_problems(db) == {}
    clock.forward(hours=1)
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_retries=0), clock=clock)
    problem = open_problems(db)["jev_failing"]
    assert problem["since"] == NOON - timedelta(minutes=10)
    assert problem["what"].startswith("Jev has answered no item since 2026-11-29 11:50 UTC. The last failure: TypeSafeInternalServerError: POST https://api.typesafe.ai/v1/systemone: 503")
    jev.put("Post 0", KEPT), jev.put("Post 1", KEPT)
    clock.forward(hours=1)
    go(dsn, jev, QUICK, clock=clock)
    assert open_problems(db) == {} and count(db, "filter_result") == 2


def test_the_day_s_cap_holds_the_rest_until_the_next_day(dsn, db):
    setup(db, 3)
    clock = Clock()
    jev = Jev()
    capped = Settings(jev_retry_seconds=0, jev_daily_cap=2)
    go(dsn, jev, capped, clock=clock)
    assert sorted(results(db)) == ["Post 0", "Post 1"] and "jev_daily_cap" in open_problems(db)
    clock.forward(hours=1)
    go(dsn, jev, capped, clock=clock)
    assert len(jev.asked) == 2 and "jev_daily_cap" in open_problems(db)
    clock.forward(days=1)
    go(dsn, jev, capped, clock=clock)
    assert sorted(results(db)) == ["Post 0", "Post 1", "Post 2"] and open_problems(db) == {}


def test_an_item_that_gets_a_5xx_while_others_pass_waits_for_the_next_run(dsn, db):
    setup(db, 4)
    jev = Jev()
    jev.put("Post 1", down(503))
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_retries=2))
    # The library tried it three times, and the run did not send it again.
    assert jev.asked.count("Post 1") == 3
    assert sorted(results(db)) == ["Post 0", "Post 2", "Post 3"]
    jev.put("Post 1", KEPT)
    go(dsn, jev, QUICK)
    assert results(db)["Post 1"] == [("kept", "kept: done, first hand, measured")]


def test_items_that_jev_refuses_do_not_hold_up_the_others(dsn, db):
    # Four items at the head of the queue that Jev answers with a 400, then four good ones.
    setup(db, 8)
    jev = Jev()
    for i in range(4):
        jev.put(f"Post {i}", too_long())
    go(dsn, jev, QUICK)
    assert sorted(results(db)) == [f"Post {i}" for i in range(8)]
    assert [r for i in range(4) for r in results(db)[f"Post {i}"]] == [("kept", "kept: could not be filtered")] * 4
    assert open_problems(db) == {}


def test_when_jev_refuses_every_item_none_is_marked_and_the_run_ends(dsn, db):
    # The same 400 for everything is no fault of the items, such as a broken question.
    setup(db, 3)
    jev = Jev()
    for i in range(3):
        jev.put(f"Post {i}", too_long())
    go(dsn, jev, QUICK)
    assert count(db, "filter_result") == 0
    assert sorted(jev.asked) == sorted([f"Post {i}" for i in range(3)] * 3)


def test_429s_that_keep_coming_end_the_run_and_the_items_wait(dsn, db):
    setup(db, 2)
    clock = Clock()
    jev = Jev()
    jev.put("Post 0", busy(30))
    jev.put("Post 1", busy(30))
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_busy_run_seconds=100), clock=clock)
    assert sum(clock.sleeps) <= 100 and count(db, "filter_result") == 0


def test_after_the_day_s_cap_an_item_that_needs_no_request_still_gets_its_result(dsn, db):
    setup(db, 2)
    web = db.execute("SELECT id FROM channel").fetchone()["id"]
    add_item(db, web, "empty", None, text=None, published=NOON)
    jev = Jev()
    # One at a time, so the cap is reached before the empty item, the newest, comes up.
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_daily_cap=1, jev_at_once=1))
    assert results(db)[None] == [("routine", "routine: nothing to read")]
    assert len(results(db)) == 2


def test_the_filter_s_problems_close_when_it_is_turned_off(dsn, db):
    setup(db, 1)
    jev = Jev()
    jev.put("Post 0", refused())
    go(dsn, jev, QUICK)
    assert "jev_key_refused" in open_problems(db)
    go(dsn, jev, Settings(filter_on=False))
    assert open_problems(db) == {}


def test_429s_that_ask_for_no_wait_still_end_the_run(dsn, db):
    # A wait of 0, as an empty Retry-After or retry-after-ms 0 reads, counts as the setting's wait.
    setup(db, 2)
    clock = Clock()
    jev = Jev(clock)
    zero = httpx2.Response(429, json={"detail": "Too many requests"}, headers={"retry-after-ms": "0"})
    # After 500 requests the fake answers with a refused key, so a run that would not end still stops.
    jev.put("Post 0", *([zero] * 500), refused())
    jev.put("Post 1", *([zero] * 500), refused())
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_busy_wait_seconds=10, jev_busy_run_seconds=100), clock=clock)
    assert len(jev.asked) <= 2 * 10 and open_problems(db) == {}


def test_when_jev_starts_refusing_everything_in_the_middle_of_a_run_nothing_more_is_marked(dsn, db):
    # Post 0 is answered. Then TypeSafe refuses every request, as when credit runs out.
    setup(db, 6)
    jev = Jev()
    out = httpx2.Response(402, json={"detail": "Made up: no credit left"})
    for i in range(1, 6):
        jev.put(f"Post {i}", out)
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_at_once=1))
    assert results(db) == {"Post 0": [("kept", "kept: done, first hand, measured")]}
    # It stopped after the refusals that one round of tries allows in a row: 1 at once, 3 tries.
    assert len(jev.asked) == 1 + 3


def test_answers_jev_gives_that_the_filter_can_not_use_count_against_the_day_s_cap(dsn, db):
    setup(db, 6)
    jev = Jev()
    jev.put("Post 0", good(KEPT, leave_out=["done"]))
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_daily_cap=4, jev_at_once=1))
    # Post 0's unusable answer, then three good ones: four requests, the day's cap.
    assert len(jev.asked) == 4 and sorted(results(db)) == ["Post 1", "Post 2", "Post 3"]


def test_an_item_refused_only_after_jev_stopped_answering_waits(dsn, db):
    # Posts 0 and 1 are answered. Then Jev refuses Posts 2 and 3 at both their tries, and answers
    # nothing more. Nobody passed while they failed, so they wait.
    setup(db, 4)
    jev = Jev()
    out = httpx2.Response(402, json={"detail": "Made up: no credit left"})
    jev.put("Post 2", out)
    jev.put("Post 3", out)
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_at_once=2, jev_tries=2))
    assert jev.asked.count("Post 2") == 2 and jev.asked.count("Post 3") == 2
    assert sorted(results(db)) == ["Post 0", "Post 1"]
