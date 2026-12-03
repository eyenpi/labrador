"""The status command: the version that is running, and the open problems first."""

from datetime import datetime, timedelta

from labrador.fetch.run import run
from labrador.core.settings import Settings
from labrador.ops.status import report
from tests.made_up import FEED, NOON, UTC, Clock, Net, add_case, add_channel, add_web_channel, lab, post

ONE_TRY = Settings(retry_waits_seconds=[], failures_before_problem=2)


def test_status_shows_the_version_that_is_running(dsn):
    assert report(dsn, Settings(), commit="3f2c1ab", now=NOON).splitlines()[0] == "labrador 3f2c1ab"


def test_status_says_so_when_no_problem_is_open(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON)

    assert "No open problems." in text
    assert "1 item" in text
    assert "Last poll 2026-11-29 12:00 UTC" in text


def test_a_poll_for_a_case_is_not_the_last_poll_the_status_names(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=clock)
    add_case(db, 3, datetime(2026, 7, 27, tzinfo=UTC), datetime(2026, 8, 3, tzinfo=UTC), (channel, None))

    # Read by hand three hours later. It says nothing about whether the regular polls go on.
    clock.forward(hours=3)
    run(dsn, Settings(), transport=net.transport, clock=clock, case=3)

    assert "Last poll 2026-11-29 12:00 UTC" in report(dsn, Settings(), commit="3f2c1ab", now=clock.now())


def test_status_lists_each_open_problem_with_what_where_since_when_how_often_and_what_to_try(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)
    for _ in range(2):
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        clock.forward(hours=1)

    text = report(dsn, ONE_TRY, commit="3f2c1ab", now=clock.now())

    assert "1 open problem" in text
    assert f"web {FEED}" in text
    assert f"404 from {FEED}" in text
    assert "since 2026-11-29 12:00 UTC" in text
    assert "2 times" in text
    assert "Try: Look at the address by hand." in text

    # A problem that cleared is not listed.
    lab(net, post(net, "/news/new-model"))
    clock.forward(hours=2)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert "No open problems." in report(dsn, ONE_TRY, commit="3f2c1ab", now=clock.now())


def test_status_counts_the_channels_that_are_on_and_those_never_polled(db, dsn):
    add_web_channel(db, FEED)
    add_web_channel(db, "https://lab.example/research/feed.xml")
    paused = add_web_channel(db, "https://lab.example/old/feed.xml")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    add_channel(db, "x", "LabOne")  # X is off in the settings
    db.execute("UPDATE channel SET last_polled_at = now() WHERE address = %s", (FEED,))

    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON)

    assert "4 channels: 2 on, 1 never polled" in text


def a_run(db, ended, started_by="timer"):
    db.execute(
        "INSERT INTO run (started_at, ended_at, started_by, commit) VALUES (%s, %s, %s, %s)",
        (NOON - timedelta(hours=9), ended, started_by, "3f2c1ab"),
    )


def test_status_shows_the_last_run_that_finished(db, dsn):
    a_run(db, NOON - timedelta(hours=5))
    a_run(db, NOON - timedelta(minutes=58))

    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON)

    assert "Last run finished 2026-11-29 11:02 UTC, started by the timer" in text
    assert "LATE" not in text


def test_status_marks_it_when_no_run_started_by_the_timer_has_finished_for_two_hours(db, dsn):
    a_run(db, NOON - timedelta(hours=3))
    # A run a person started does not show that the timer works, and neither does a run that never ended.
    a_run(db, NOON - timedelta(minutes=9), started_by="person")
    a_run(db, None)

    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON)

    # It stands above everything else but the version.
    assert text.splitlines()[2] == (
        "LATE: no run started by the timer has finished since 2026-11-29 09:00 UTC. A run is late after 2 hours."
    )
    assert "Last run finished 2026-11-29 11:51 UTC, started by a person" in text
    # The limit is a setting.
    assert "LATE" not in report(dsn, Settings(late_run_hours=4), commit="3f2c1ab", now=NOON)


def test_status_marks_it_when_no_run_has_ever_finished(db, dsn):
    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON)
    assert text.splitlines()[2] == "LATE: no run started by the timer has finished yet."


def test_control_characters_from_a_source_do_not_reach_the_terminal_or_the_page(db, dsn):
    from labrador.web.status import status_page

    channel = add_web_channel(db, FEED)
    db.execute(
        "INSERT INTO problem (kind, channel_id, what, since, try) VALUES ('channel_failing', %s, %s, %s, 'look')",
        (channel, "404 from https://lab.example/\x1b[2J\x1b[31mcleared\x07 your screen", NOON),
    )

    for shown in (report(dsn, Settings(), commit="3f2c1ab", now=NOON), status_page(dsn, Settings(), "3f2c1ab", NOON)):
        assert "\x1b" not in shown and "\x07" not in shown
        assert "cleared" in shown and "your screen" in shown


def test_status_counts_each_result_of_the_filter_s_last_run_by_connector(db, dsn):
    from labrador.filter import run as filter_run
    from tests.made_up.jev import OFF_TOPIC, ROUTINE, Jev
    from tests.made_up.filter import add_item
    web = add_web_channel(db, FEED)
    github = add_channel(db, "github", "org/lab-one")
    add_item(db, web, "a", "Model Two")
    add_item(db, web, "b", "Office move")
    add_item(db, github, "gh:repo:lab-one/tool", "lab-one/tool")
    jev = Jev()
    jev.put("Office move", ROUTINE)
    clock = Clock(NOON)
    filter_run.run(dsn, Settings(jev_retry_seconds=0), key="k", transport=jev.transport, clock=clock)
    # A later run counts alone.
    add_item(db, web, "c", "A cooking show")
    jev.put("A cooking show", OFF_TOPIC)
    clock.forward(hours=1)
    filter_run.run(dsn, Settings(jev_retry_seconds=0), key="k", transport=jev.transport, clock=clock)

    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON + timedelta(hours=1))

    assert "Filter's last run, 2026-11-29 13:00 UTC: web 1 not information" in text.splitlines()
    assert "github" not in text


def test_a_problem_of_the_filter_says_it_is_the_filter_s(db, dsn):
    from labrador.core import problems

    problems.opened(db, problems.JEV_FAILING, what="Jev has given no answer since 2026-11-29 11:00 UTC.",
                    since=NOON, to_try="Look at TypeSafe's status page.")
    assert "  the filter" in report(dsn, Settings(), commit="3f2c1ab", now=NOON).splitlines()


def test_status_shows_how_many_items_wait_for_the_filter(db, dsn):
    from tests.made_up.filter import add_item
    web = add_web_channel(db, FEED)
    add_item(db, web, "a", "Model Two")
    add_item(db, web, "b", "Office move")
    assert "2 items wait for the filter" in report(dsn, Settings(), commit="3f2c1ab", now=NOON).splitlines()
    assert "wait for the filter" not in report(dsn, Settings(filter_on=False), commit="3f2c1ab", now=NOON)


def test_status_names_the_deletion_service_for_a_problem_of_its_own(db, dsn):
    # Such a problem belongs to no channel and no connector.
    db.execute(
        "INSERT INTO problem (kind, what, since, try) VALUES ('x_stream_away', 'The stream is away.', %s, 'Look.')",
        (NOON,),
    )

    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON)

    assert "  X's deletion service" in text.splitlines()
    assert "The stream is away." in text


def test_status_names_the_days_last_run_its_scope_its_state_and_its_cost(db, dsn):
    def day_run(at, simulation_id, status, cost, note=None):
        db.execute("INSERT INTO day_run (at, simulation_id, agents, settings, started_at, status, list_cost, note)"
                   " VALUES (%s, %s, '{}', '{}', %s, %s, %s, %s)", (at, simulation_id, at, status, cost, note))

    assert "The day's run has not run yet." in report(dsn, Settings(), commit="3f2c1ab", now=NOON)
    simulation = db.execute("INSERT INTO simulation (starts_on, ends_on, agents, created_at) VALUES ('2026-09-28', '2026-09-28', '{}', now())"
                            " RETURNING id").fetchone()["id"]
    day_run(datetime(2026, 9, 28, 13, tzinfo=UTC), simulation, "finished", 0.6712)
    day_run(NOON - timedelta(hours=23), None, "unfinished", 0.3, "The session ended without a brief.")

    text = report(dsn, Settings(), commit="3f2c1ab", now=NOON)

    assert ("The day's last run: run 2, live, T 2026-11-28 13:00 UTC, unfinished, $0.30."
            " The session ended without a brief.") in text
