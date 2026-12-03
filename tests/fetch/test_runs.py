"""Each run of fetch leaves one row: its start, its end, who started it and the commit that ran."""

import threading
from datetime import timedelta

from labrador.cli import main
from labrador.core.settings import Settings
from labrador.fetch.run import run
from tests.made_up import FEED, NOON, Clock, Net, add_web_channel, count, lab, one, post


def test_a_run_leaves_one_row_with_its_start_its_end_who_started_it_and_the_commit(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=500)   # three more tries, after 2, 8 and 30 seconds

    run(dsn, Settings(), transport=net.transport, clock=clock, started_by="timer", commit="3f2c1ab")

    row = one(db, "SELECT * FROM run")
    assert (row["started_at"], row["ended_at"]) == (NOON, NOON + timedelta(seconds=40))
    assert (row["started_by"], row["commit"]) == ("timer", "3f2c1ab")


def test_a_run_with_nothing_due_still_leaves_its_row(db, dsn):
    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON), commit="3f2c1ab")

    row = one(db, "SELECT * FROM run")
    # A run started with no word on who started it was started by a person.
    assert (row["started_by"], row["ended_at"]) == ("person", NOON)


def test_a_run_turned_away_at_the_lock_leaves_no_row(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    feed = net.answers[FEED]
    entered, release = threading.Event(), threading.Event()

    def slow(request):
        entered.set()
        assert release.wait(10)
        return feed

    net.answers[FEED] = slow
    first = threading.Thread(target=run, args=(dsn, Settings()), kwargs={"transport": net.transport, "clock": Clock()})
    first.start()
    try:
        assert entered.wait(10)
        assert run(dsn, Settings(), transport=net.transport, clock=Clock()) is False
        # The run that holds the lock has its row, with no end yet. The other left none.
        assert one(db, "SELECT ended_at FROM run")["ended_at"] is None
    finally:
        release.set()
        first.join()
    assert one(db, "SELECT ended_at FROM run")["ended_at"] is not None


def test_the_timer_says_so_on_the_command_line(db, dsn, monkeypatch, tmp_path):
    settings = tmp_path / "settings.toml"
    settings.write_text("")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", str(settings))
    monkeypatch.setenv("LABRADOR_COMMIT", "3f2c1ab")

    assert main(["fetch", "--timer"]) == 0
    assert main(["fetch"]) == 0

    rows = db.execute("SELECT started_by, commit FROM run ORDER BY id").fetchall()
    assert [(r["started_by"], r["commit"]) for r in rows] == [("timer", "3f2c1ab"), ("person", "3f2c1ab")]
    assert count(db, "run") == 2
