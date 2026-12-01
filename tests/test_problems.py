"""A failure that needs a person opens one problem. It closes by itself when the cause is gone."""

from datetime import datetime, timedelta

from labrador.register import pause, resume
from labrador.run import run
from labrador.settings import Settings
from tests.made_up import FEED, NOON, ONE_TRY, UTC, Clock, Net, add_case, add_channel, add_web_channel, count, lab, one, post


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
    add_web_channel(db, "https://other.example/feed.xml", org="Other Lab")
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


def daily_posts(net, days_ago):
    """A feed with one post a day, the days before NOON given, each at 09:00 UTC."""
    entries = []
    for n in days_ago:
        day = NOON - timedelta(days=n, hours=3)
        entries.append(post(net, f"/news/day-{n}", f"Post of day {n}", day))
    lab(net, *entries)


def quiet_problems(db):
    return db.execute("SELECT * FROM problem WHERE kind = 'site_quiet' ORDER BY id").fetchall()


def test_a_site_that_publishes_often_and_has_been_quiet_for_three_times_its_usual_gap_opens_one_problem(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    # One post a day for a week, and the last one three days and three hours ago.
    daily_posts(net, range(3, 10))

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    problem = one(db, "SELECT * FROM problem")
    assert (problem["kind"], problem["channel_id"], problem["cleared_at"]) == ("site_quiet", channel, None)
    assert "2026-11-26 09:00 UTC" in problem["what"] and problem["try"]
    assert problem["since"] == NOON

    # Still quiet a day later: the same problem, not a second one.
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert len(quiet_problems(db)) == 1

    # A new post closes it by itself.
    daily_posts(net, [-1, *range(3, 10)])
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert one(db, "SELECT cleared_at FROM problem")["cleared_at"] == clock.now()


def test_a_site_inside_three_times_its_usual_gap_is_not_quiet(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # One post a day, and the last one two days and three hours ago.
    daily_posts(net, range(2, 9))

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert quiet_problems(db) == []


def test_a_site_with_too_few_posts_to_know_its_usual_gap_is_not_judged(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # Four posts over three days, then nothing for twenty days.
    daily_posts(net, [20, 21, 22, 23])

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert quiet_problems(db) == []
    # How many posts it takes is a setting.
    clock = Clock(NOON)
    clock.forward(days=1)
    run(dsn, Settings(retry_waits_seconds=[], quiet_needs_items=4), transport=net.transport, clock=clock)
    assert len(quiet_problems(db)) == 1


def test_how_many_times_the_usual_gap_is_a_setting(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    daily_posts(net, range(3, 10))

    run(dsn, Settings(retry_waits_seconds=[], quiet_factor=5), transport=net.transport, clock=Clock(NOON))

    assert quiet_problems(db) == []


def test_a_gap_shorter_than_the_time_between_two_reads_counts_as_that_time(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # Six posts within one day, the last a day and a half ago. Read once a day, such a
    # site is not quiet after three times a few hours.
    entries = [post(net, f"/news/burst-{n}", f"Burst {n}", NOON - timedelta(days=1, hours=12 + n)) for n in range(6)]
    lab(net, *entries)

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert quiet_problems(db) == []


def test_a_site_that_rests_at_weekends_is_not_quiet_after_a_long_weekend(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # NOON is a Sunday. Three weeks of posts on weekdays, the last on the Tuesday
    # before a holiday, five days ago. Seen on real sites on the first day on dev.
    weekdays = [n for n in range(5, 26) if (NOON - timedelta(days=n)).weekday() < 5]
    assert weekdays[0] == 5 and len(weekdays) == 15
    daily_posts(net, weekdays)

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert quiet_problems(db) == []

    # Ten days of nothing is three times its usual gap, a weekend, and more.
    clock = Clock(NOON)
    clock.forward(days=5)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert len(quiet_problems(db)) == 1


def test_a_site_seen_for_less_time_than_the_silence_is_not_judged(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # Six posts over two days, the last five days ago: all a short first window shows of a
    # site. Two days of history can't say that five quiet days are unusual.
    entries = [post(net, f"/news/early-{n}", f"Early {n}", NOON - timedelta(days=5, hours=8 * n)) for n in range(6)]
    lab(net, *entries)

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert quiet_problems(db) == []


def test_only_sites_are_judged_for_being_quiet(db, dsn, monkeypatch):
    from types import SimpleNamespace

    from labrador.connectors import CONNECTORS
    from labrador.poll import Found, Result

    # A repository's published time is the day it was made, which says nothing about a gap.
    def old_repositories(poll):
        return Result(found=[
            Found(key=f"gh:repo:lab-one/{n}", address=f"https://github.example/{n}", record={},
                  published_at=NOON - timedelta(days=30 + n))
            for n in range(8)
        ])

    monkeypatch.setitem(CONNECTORS, "github", SimpleNamespace(HOSTS=(), ROBOTS=False, KEY=None, poll=old_repositories))
    add_channel(db, "github", "org/lab-one")

    run(dsn, ONE_TRY, transport=Net().transport, clock=Clock(NOON))

    assert quiet_problems(db) == []


def test_a_quiet_problem_on_a_channel_that_is_no_longer_judged_closes(db, dsn):
    # Such a problem was opened by an earlier version, which judged every connector.
    channel = add_channel(db, "github", "org/lab-one")
    db.execute(
        "INSERT INTO problem (kind, channel_id, what, since, try) VALUES ('site_quiet', %s, 'Nothing new', %s, 'look')",
        (channel, NOON),
    )

    run(dsn, Settings(connectors_on=["web"]), transport=Net().transport, clock=Clock(NOON))

    assert one(db, "SELECT cleared_at FROM problem")["cleared_at"] == NOON


def test_a_site_that_breaks_shows_as_one_problem_and_not_as_quiet_too(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    daily_posts(net, range(1, 12))
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # The feed breaks. Days later the site is both failing and, by its dates, quiet.
    net.put(FEED, status=404)
    for _ in range(24 * 6):
        clock.forward(hours=1)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    kinds = [p["kind"] for p in db.execute("SELECT kind FROM problem WHERE cleared_at IS NULL")]
    assert kinds == ["channel_failing"]


def test_a_site_whose_parser_broke_early_is_still_found_quiet_in_the_end(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    # Five posts in ten days, then nothing more: all we ever saw of this site.
    daily_posts(net, [4, 11, 12, 13, 14])
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert quiet_problems(db) == []

    clock.forward(days=60)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert len(quiet_problems(db)) == 1


def test_a_post_dated_in_the_future_does_not_switch_the_check_off(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    daily_posts(net, [-90, *range(3, 12)])   # one entry dated three months ahead

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    clock.forward(days=10)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert len(quiet_problems(db)) == 1


def test_new_items_with_no_date_show_that_a_site_is_not_quiet(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    dated = [post(net, f"/news/day-{n}", f"Post of day {n}", NOON - timedelta(days=n, hours=3)) for n in range(3, 12)]
    lab(net, *dated)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert len(quiet_problems(db)) == 1

    # The site goes on publishing, now with no dates on its entries.
    undated = [post(net, "/news/undated", "A post with no date", None)]
    lab(net, *undated, *dated)
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert one(db, "SELECT cleared_at FROM problem WHERE kind = 'site_quiet'")["cleared_at"] == clock.now()


def test_a_problem_on_a_channel_that_was_paused_meanwhile_closes_at_the_next_run(db, dsn):
    channel = add_web_channel(db, FEED)
    # The channel was paused while its poll was still going, so the poll's problem came after the pause.
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (channel,))
    db.execute(
        "INSERT INTO problem (kind, channel_id, what, since, try) VALUES ('channel_failing', %s, '404', %s, 'look')",
        (channel, NOON),
    )
    # The same for a connector whose channels are all paused: nothing would ever try its key again.
    paused = add_channel(db, "github", "org/lab-one")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    db.execute(
        "INSERT INTO problem (kind, connector, what, since, try) VALUES ('key_refused', 'github', '401', %s, 'look')", (NOON,)
    )

    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))

    assert count(db, "problem") == 2
    assert db.execute("SELECT count(*) AS n FROM problem WHERE cleared_at IS NULL").fetchone()["n"] == 0


def test_items_with_no_published_time_say_nothing_about_a_sites_usual_gap(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    # A site that gives no dates: twenty entries on the first poll, then one more each week.
    entries = [post(net, f"/news/{n}", f"Post {n}", None) for n in range(20)]
    lab(net, *entries)
    for day in range(28):
        if day and day % 7 == 0:
            entries.insert(0, post(net, f"/news/week-{day}", f"Post of day {day}", None))
            lab(net, *entries)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        clock.forward(days=1)

    # With no published times there are no gaps to know, so the site is never judged.
    assert quiet_problems(db) == []


def test_one_failed_poll_neither_closes_a_quiet_problem_nor_opens_a_second_one(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    daily_posts(net, range(3, 12))
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert [p["cleared_at"] for p in quiet_problems(db)] == [None]

    # One poll fails. The site is still quiet, and one failure opens no problem of its own.
    net.put(FEED, status=500)
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert [p["cleared_at"] for p in quiet_problems(db)] == [None]

    # The feed answers again, with nothing new: the same problem, since the same time.
    daily_posts(net, range(3, 12))
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert [(p["cleared_at"], p["since"]) for p in quiet_problems(db)] == [(None, NOON)]


def test_the_problems_of_a_channel_whose_connector_was_switched_off_close_at_the_next_run(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)
    failing = Settings(failures_before_problem=1, retry_waits_seconds=[])
    run(dsn, failing, transport=net.transport, clock=clock)
    assert one(db, "SELECT kind, cleared_at FROM problem") == {"kind": "channel_failing", "cleared_at": None}

    # The connector is switched off in the settings. Its channels are not polled, so nothing else would close it.
    clock.forward(hours=1)
    off = Settings(failures_before_problem=1, retry_waits_seconds=[], connectors_on=["page"])
    run(dsn, off, transport=net.transport, clock=clock)

    assert one(db, "SELECT cleared_at FROM problem")["cleared_at"] == clock.now()


def test_a_broken_site_that_was_paused_and_resumed_is_not_called_quiet_while_it_waits_for_its_poll(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    daily_posts(net, range(1, 12))
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    # The feed breaks for six days, and the channel has its failing problem.
    net.put(FEED, status=404)
    for _ in range(24 * 6):
        clock.forward(hours=1)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    pause(dsn, channel)
    resume(dsn, channel)

    # Until a poll has worked again, nothing new is known about how quiet the site is. So
    # the next runs show no problem, or the failing one again, and never a quiet one.
    for _ in range(30):
        clock.forward(hours=1)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        assert [p["kind"] for p in db.execute("SELECT kind FROM problem WHERE cleared_at IS NULL")] in ([], ["channel_failing"])
    assert quiet_problems(db) == []


def test_an_item_with_no_date_found_on_a_first_poll_says_nothing_about_a_quiet_site(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # One post a day until three days ago, and an entry with no date, which may be from any time.
    dated = [post(net, f"/news/day-{n}", f"Post of day {n}", NOON - timedelta(days=n, hours=3)) for n in range(3, 12)]
    lab(net, post(net, "/news/undated", "A post with no date", None), *dated)

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    # On a first poll, or a poll for a case, such an entry is only as new as our reading of it.
    assert [p["cleared_at"] for p in quiet_problems(db)] == [None]


def test_what_a_poll_for_a_case_brought_says_nothing_about_a_quiet_site(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    # One post a day until four days ago, and fifteen from the summer, also one a day.
    recent = [post(net, f"/news/day-{n}", f"Post of day {n}", NOON - timedelta(days=n, hours=3)) for n in range(4, 9)]
    summer = [post(net, f"/news/summer-{n}", f"Summer post {n}", datetime(2026, 8, n, 9, tzinfo=UTC)) for n in range(1, 16)]
    lab(net, *recent, *summer)
    # The first poll reaches back ten days, which is too short a history to judge the site by.
    ten_days = Settings(retry_waits_seconds=[], first_poll_days=10)
    run(dsn, ten_days, transport=net.transport, clock=clock)
    assert quiet_problems(db) == []
    add_case(db, 3, datetime(2026, 7, 27, tzinfo=UTC), datetime(2026, 8, 20, tzinfo=UTC), (channel, None))

    clock.forward(hours=1)
    run(dsn, ten_days, transport=net.transport, clock=clock, case=3)
    assert count(db, "item") == 20
    # The next regular run judges the site by what its regular polls found, as before.
    clock.forward(hours=1)
    run(dsn, ten_days, transport=net.transport, clock=clock)

    assert quiet_problems(db) == []


def test_a_site_read_every_hour_is_not_quiet_over_a_weekend(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # A post every four hours for ten days, the last two and a half days ago. Read every hour,
    # its usual gap is still counted as one day at least, so a weekend is not three of them.
    entries = [
        post(net, f"/news/often-{n}", f"Often {n}", NOON - timedelta(days=2, hours=12 + 4 * n)) for n in range(60)
    ]
    lab(net, *entries)
    hourly = Settings(retry_waits_seconds=[], read_every_days={"web": 1 / 24})

    run(dsn, hourly, transport=net.transport, clock=Clock(NOON))
    assert quiet_problems(db) == []

    # Three days and a half with nothing is more than three days.
    clock = Clock(NOON)
    clock.forward(days=1)
    run(dsn, hourly, transport=net.transport, clock=clock)
    assert len(quiet_problems(db)) == 1
