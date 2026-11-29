"""A failure that needs a person opens one problem. It closes by itself when the cause is gone."""

from datetime import timedelta

from labrador.run import run
from labrador.settings import Settings
from tests.made_up import FEED, NOON, ONE_TRY, Clock, Net, add_web_channel, count, lab, one, post


def hourly_runs(dsn, net, clock, hours, settings=ONE_TRY):
    for _ in range(hours):
        run(dsn, settings, transport=net.transport, clock=clock)
        clock.forward(hours=1)


def test_a_failed_channel_is_tried_at_the_next_run_then_the_wait_doubles_up_to_six_hours(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)

    hourly_runs(dsn, net, clock, 21)

    polled = [r["started_at"] for r in db.execute('SELECT started_at FROM "fetch" ORDER BY id')]
    # Waits of 1, 2, 4, 6 and 6 hours.
    assert [(t - NOON) // timedelta(hours=1) for t in polled] == [0, 1, 3, 7, 13, 19]


def test_three_failures_in_a_row_open_one_problem_and_it_closes_when_the_channel_works(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)

    hourly_runs(dsn, net, clock, 2)
    assert count(db, "problem") == 0

    hourly_runs(dsn, net, clock, 2)  # the third failure, three hours in
    problem = one(db, "SELECT * FROM problem")
    assert (problem["kind"], problem["channel_id"], problem["times"]) == ("channel_failing", channel, 3)
    assert problem["since"] == NOON
    assert "404" in problem["what"] and FEED in problem["what"]
    assert problem["try"]
    assert problem["cleared_at"] is None

    hourly_runs(dsn, net, clock, 4)  # the fourth failure, seven hours in
    assert one(db, "SELECT * FROM problem")["times"] == 4

    lab(net, post(net, "/news/new-model"))
    hourly_runs(dsn, net, clock, 6)  # thirteen hours in, it works
    assert one(db, "SELECT * FROM problem")["cleared_at"] == NOON + timedelta(hours=13)
    assert one(db, "SELECT failures FROM channel")["failures"] == 0


def test_a_poll_that_works_starts_the_count_again(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    for feed in (404, 404, 200, 404, 404):
        if feed == 200:
            lab(net, post(net, "/news/new-model"))
        else:
            net.put(FEED, status=feed)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        clock.forward(days=1)

    statuses = [r["status"] for r in db.execute('SELECT status FROM "fetch" ORDER BY id')]
    assert statuses == ["failed", "failed", "ok", "failed", "failed"]
    assert count(db, "problem") == 0


def test_the_number_of_failures_before_a_problem_is_a_setting(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    net.put(FEED, status=404)

    run(dsn, Settings(failures_before_problem=1), transport=net.transport, clock=Clock(NOON))

    assert one(db, "SELECT times FROM problem")["times"] == 1


def test_a_channel_that_has_failed_for_months_is_still_tried_every_six_hours(db, dsn):
    broken = add_web_channel(db, FEED)
    fine = add_web_channel(db, "https://other.example/feed.xml", org="Other Lab")
    db.execute("UPDATE channel SET failures = 5000, last_polled_at = %s WHERE id = %s", (NOON, broken))
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)
    net.put("https://other.example/feed.xml", status=404)

    polled = []
    for hour in range(13):
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        if net.asked(FEED) > len(polled):
            polled.append(hour)
        clock.forward(hours=1)

    assert polled == [6, 12]
    # The other channel was polled all along.
    assert net.asked("https://other.example/feed.xml") > 0
    assert one(db, "SELECT failures FROM channel WHERE id = %s", broken)["failures"] == 5002


def test_a_run_started_by_hand_inside_the_hour_does_not_bring_a_channel_forward(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    # The timer's runs start a little after the hour, never at the same second.
    clock.forward(seconds=7)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    clock.forward(hours=23, minutes=40)   # 11:40 the next day, by hand
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert net.asked(FEED) == 1

    clock.forward(minutes=20, seconds=-5)   # 12:00:02 the next day, by the timer
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert net.asked(FEED) == 2
