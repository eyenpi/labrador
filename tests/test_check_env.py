"""check dev and check prod: what the program finds wrong when it reads its own environment."""

from datetime import timedelta

from labrador.ops.check import wrong
from labrador.core.settings import Settings
from tests.made_up import NOON, Clock, add_channel, add_web_channel

COMMIT = "3f2c1ab"


def a_run(db, ended, started_by="timer"):
    db.execute(
        "INSERT INTO run (started_at, ended_at, started_by, commit) VALUES (%s, %s, %s, %s)",
        (NOON - timedelta(hours=5), ended, started_by, COMMIT),
    )


def healthy(db):
    """A channel that was polled, and a timer run that finished an hour ago."""
    channel = add_web_channel(db)
    db.execute("UPDATE channel SET last_polled_at = %s WHERE id = %s", (NOON, channel))
    a_run(db, NOON - timedelta(hours=1))


def test_nothing_is_wrong_when_the_version_is_right_the_timer_ran_and_every_channel_was_polled(db, dsn):
    healthy(db)
    assert wrong(dsn, Settings(), running=COMMIT, expected=COMMIT, now=NOON) == []


def test_it_is_wrong_when_the_running_version_is_not_the_one_that_was_pushed(db, dsn):
    healthy(db)
    reasons = wrong(dsn, Settings(), running="0000000", expected=COMMIT, now=NOON)
    assert len(reasons) == 1 and "0000000" in reasons[0] and COMMIT in reasons[0]


def test_it_is_wrong_when_no_run_started_by_the_timer_has_finished_within_the_late_run_limit(db, dsn):
    channel = add_web_channel(db)
    db.execute("UPDATE channel SET last_polled_at = %s WHERE id = %s", (NOON, channel))
    assert len(wrong(dsn, Settings(), running=COMMIT, expected=COMMIT, now=NOON)) == 1

    a_run(db, NOON - timedelta(hours=3))                        # by the timer, too long ago
    a_run(db, NOON - timedelta(minutes=10), started_by="person")  # by a person
    a_run(db, None)                                              # by the timer, never finished
    reasons = wrong(dsn, Settings(), running=COMMIT, expected=COMMIT, now=NOON)
    assert len(reasons) == 1 and "timer" in reasons[0] and "2026-11-29 09:00 UTC" in reasons[0]

    # The limit is a setting.
    assert wrong(dsn, Settings(late_run_hours=4), running=COMMIT, expected=COMMIT, now=NOON) == []


def test_it_is_wrong_when_a_channel_that_is_on_has_never_been_polled(db, dsn):
    healthy(db)
    add_web_channel(db, "https://lab.example/research/feed.xml")
    # A paused channel and a channel of a connector that is off are not on.
    paused = add_web_channel(db, "https://lab.example/old/feed.xml")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    add_channel(db, "x", "LabOne")

    reasons = wrong(dsn, Settings(), running=COMMIT, expected=COMMIT, now=NOON)

    assert len(reasons) == 1 and "1 channel" in reasons[0] and "https://lab.example/research/feed.xml" in reasons[0]


def test_in_cases_mode_a_channel_never_polled_the_regular_way_is_no_fault(db, dsn):
    # A run gathers only what the cases need, so a channel no case reads is never polled, and only waits.
    healthy(db)
    add_web_channel(db, "https://lab.example/research/feed.xml")

    assert wrong(dsn, Settings(run_polls="cases"), running=COMMIT, expected=COMMIT, now=NOON) == []


def test_it_is_wrong_when_the_pushed_version_is_set_up_but_no_timer_run_of_it_has_finished(db, dsn):
    healthy(db)   # its timer run finished an hour ago, on the commit before
    new = "9d8c7b6"

    reasons = wrong(dsn, Settings(), running=new, expected=new, now=NOON)

    # The version is the one that was pushed, and nothing shows yet that it runs.
    assert len(reasons) == 1 and new in reasons[0] and "timer" in reasons[0]

    db.execute(
        "INSERT INTO run (started_at, ended_at, started_by, commit) VALUES (%s, %s, 'timer', %s)",
        (NOON - timedelta(minutes=5), NOON - timedelta(minutes=3), new),
    )
    assert wrong(dsn, Settings(), running=new, expected=new, now=NOON) == []


def test_it_is_wrong_when_an_item_waits_for_the_filter_longer_than_the_late_run_limit(db, dsn):
    from labrador.filter import run as filter_run
    from tests.made_up_jev import Jev
    from tests.test_filter_run import add_item

    healthy(db)
    web = add_channel(db, "web", "https://lab.example/other.xml", "feed")
    x = add_channel(db, "x", "LabOne")
    db.execute("UPDATE channel SET last_polled_at = %s", (NOON,))
    add_item(db, web, "done", "Done", seen=NOON - timedelta(hours=5))
    # Posts on X are left out of the filter here, as a setting can leave out any connector. The day's run is
    # off, so its late brief is not among the reasons.
    settings = Settings(jev_retry_seconds=0, jev_connectors=["web"], day_run_on=False)
    filter_run.run(dsn, settings, key="k", transport=Jev().transport, clock=Clock())
    # Seen after the filter ran, and a post on X.
    add_item(db, web, "fresh", "Fresh", seen=NOON - timedelta(minutes=30))
    add_item(db, x, "x:post:1", "A post", seen=NOON - timedelta(hours=5))
    assert wrong(dsn, settings, running=COMMIT, expected=COMMIT, now=NOON) == []

    # An item that has waited past the limit, while Jev answered within it: a backlog that shrinks.
    add_item(db, web, "old", "Old", seen=NOON - timedelta(hours=3))
    assert wrong(dsn, settings, running=COMMIT, expected=COMMIT, now=NOON) == []
    # Three hours on, Jev has answered nothing since the run at noon.
    later = NOON + timedelta(hours=3)
    db.execute("UPDATE run SET ended_at = %s", (later - timedelta(minutes=30),))
    reasons = wrong(dsn, settings, running=COMMIT, expected=COMMIT, now=later)
    assert reasons == [
        "2 items seen before 2026-11-29 13:00 UTC wait for the filter, and Jev has answered no item since 2026-11-29 12:00 UTC."
    ]
    # Off on prod until Ali turns it on: then nobody waits.
    assert wrong(dsn, Settings(filter_on=False, day_run_on=False), running=COMMIT, expected=COMMIT, now=later) == []
