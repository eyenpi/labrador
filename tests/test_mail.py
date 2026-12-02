"""The email of a brief's alerts. `labrador mail` prints it, and the server sends it to the environment's topic
once: its first line is the run, which the server keeps so as not to send it again, its second the subject, the
rest the body."""

import json
from datetime import datetime, timezone

from labrador.cli import main
from labrador.tools import answer
from tests.made_up_day import HOUR, T, live_run, sim_run
from tests.test_readings import LEANING, claim, open_thread, reading, setup

LINE = "Data Store Inc loses its chief executive to a lab."
# A live run sees what fetch had seen by its time, and the made-up items were seen on 1 December.
LIVE = datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)


def day(db, dsn, run, post, alert=True):
    with run as r:
        thread_id = open_thread(r, post)
        written = answer(r, "analyst", "write_reading", reading(
            thread_id, post, claim({"item": post}, "who joins us from Data Store Inc"),
            companies=[LEANING, reading(0, 0)["companies"][1]], alert=alert))
        reading_id = json.loads(written.text)["reading"]
        brief = answer(r, "lead", "write_brief", {
            "alerts": [{"reading": reading_id, "line": LINE}] if alert else [],
            "moved": [], "closed": [], "instructions": [], "could_not": "Nothing."})
        assert not brief.is_error, brief.text
    return r.id, reading_id


def mail(capsys, *args):
    assert main(["mail", *args]) == 0
    return capsys.readouterr().out


def test_a_live_briefs_alert_is_mailed_with_its_company_lean_and_reading(db, dsn, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    run_id, reading_id = day(db, dsn, live_run(dsn, at=LIVE), setup(db))

    out = mail(capsys, "--after", "0", "--at", "2026-12-02T14:00")

    assert out.splitlines() == [
        str(run_id),
        "Labrador alert: Data Store Inc loses its chief executive to a lab.",
        "The day's run of 2026-12-02 13:00 UTC raised 1 alert.",
        "",
        LINE,
        "Data Store Inc (DATA): down, probability 0.80, size large, named",
        "What changed: A lab hired the chief executive of a listed database company.",
        "Objection: She may have planned to leave anyway.",
        f"Reading {reading_id}: /readings/{reading_id} on the app.",
    ]


def test_nothing_is_mailed_twice_or_late_or_without_an_alert_or_from_a_simulation(db, dsn, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    post = setup(db)
    run_id, _ = day(db, dsn, live_run(dsn, at=LIVE), post)
    quiet, _ = day(db, dsn, live_run(dsn, at=LIVE + 24 * HOUR), post, alert=False)
    simulated, _ = day(db, dsn, sim_run(dsn, at=T), post)

    # The run the server sent last.
    assert mail(capsys, "--after", str(run_id), "--at", "2026-12-04T14:00") == ""
    # A brief older than alert_mail_hours is not sent, so the first send on a server is not a pile of old ones.
    assert mail(capsys, "--after", "0", "--at", "2026-12-03T14:00") == ""
    assert quiet > run_id and simulated > run_id
    # A person may send a run of their choice, a simulated one too, to try the way an email goes.
    assert mail(capsys, "--run", str(simulated)).splitlines()[0] == str(simulated)
    assert mail(capsys, "--run", str(quiet)) == ""
