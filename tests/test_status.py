"""The status command: the version that is running, and the open problems first."""

from labrador.run import run
from labrador.settings import Settings
from labrador.status import report
from tests.made_up import FEED, NOON, Clock, Net, add_channel, add_web_channel, lab, post

ONE_TRY = Settings(retry_waits_seconds=[], failures_before_problem=2)


def test_status_shows_the_version_that_is_running(dsn):
    assert report(dsn, Settings(), commit="3f2c1ab").splitlines()[0] == "labrador 3f2c1ab"


def test_status_says_so_when_no_problem_is_open(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    text = report(dsn, Settings(), commit="3f2c1ab")

    assert "No open problems." in text
    assert "1 item" in text
    assert "Last poll 2026-11-29 12:00 UTC" in text


def test_status_lists_each_open_problem_with_what_where_since_when_how_often_and_what_to_try(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)
    for _ in range(2):
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        clock.forward(hours=1)

    text = report(dsn, ONE_TRY, commit="3f2c1ab")

    assert "1 open problem" in text
    assert f"web {FEED}" in text
    assert f"404 from {FEED}" in text
    assert "since 2026-11-29 12:00 UTC" in text
    assert "2 times" in text
    assert "Try: Open the address in a browser." in text

    # A problem that cleared is not listed.
    lab(net, post(net, "/news/new-model"))
    clock.forward(hours=2)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert "No open problems." in report(dsn, ONE_TRY, commit="3f2c1ab")


def test_status_counts_the_channels_that_are_on_and_those_never_polled(db, dsn):
    add_web_channel(db, FEED)
    add_web_channel(db, "https://lab.example/research/feed.xml")
    paused = add_web_channel(db, "https://lab.example/old/feed.xml")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    add_channel(db, "x", "LabOne")  # X is off in the settings
    db.execute("UPDATE channel SET last_polled_at = now() WHERE address = %s", (FEED,))

    text = report(dsn, Settings(), commit="3f2c1ab")

    assert "4 channels: 2 on, 1 never polled" in text
