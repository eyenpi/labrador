"""The email of a brief's alerts. `labrador mail` prints it, and the server sends it to the environment's topic
once: its first line is the run, which the server keeps so as not to send it again, its second the subject, the
rest the body."""

import json
from datetime import datetime, timezone

import pytest

from labrador.cli import main
from labrador.insights.tools import answer
from tests.made_up.day import HOUR, T, live_run, sim_run
from tests.made_up.readings import LEANING, claim, open_thread, reading, setup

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


def test_the_ai_teams_alerts_of_the_same_run_follow_under_their_own_heading(db, dsn, capsys, monkeypatch):
    from tests.made_up.ai_readings import ai_alert
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    run_id, reading_id = day(db, dsn, live_run(dsn, at=LIVE), setup(db))
    _, ai_reading_id, _ = ai_alert(db, dsn, run_id)

    out = mail(capsys, "--after", "0", "--at", "2026-12-02T14:00")

    assert out.splitlines() == [
        str(run_id),
        "Labrador: 2 alerts from the run of 2026-12-02 13:00 UTC",
        "The day's run of 2026-12-02 13:00 UTC raised 1 alert for the investment team and 1 for the AI team.",
        "",
        LINE,
        "Data Store Inc (DATA): down, probability 0.80, size large, named",
        "What changed: A lab hired the chief executive of a listed database company.",
        "Objection: She may have planned to leave anyway.",
        f"Reading {reading_id}: /readings/{reading_id} on the app.",
        "",
        "For the AI team",
        "",
        "Try the grader on last week's readings.",
        "A way to grade agents' runs, by Lab One: try, confidence 0.80",
        "First step: Grade last week's readings with it.",
        "Objection: Its tasks are not ours.",
        f"Reading {ai_reading_id}: /ai/readings/{ai_reading_id} on the app.",
    ]


def test_a_run_whose_only_alerts_are_the_ai_teams_is_mailed(db, dsn, capsys, monkeypatch):
    from tests.made_up.ai_readings import ai_alert
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    run_id, _ = day(db, dsn, live_run(dsn, at=LIVE), setup(db), alert=False)
    ai_alert(db, dsn, run_id)

    out = mail(capsys, "--after", "0", "--at", "2026-12-02T14:00").splitlines()

    assert out[:3] == [str(run_id), "Labrador alert: Try the grader on last week's readings.",
                       "The day's run of 2026-12-02 13:00 UTC raised 1 alert for the AI team."]


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_each_problem_that_opened_since_the_last_email_is_mailed_once(db, dsn, capsys, monkeypatch, tmp_path, env):
    from labrador.core import problems
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", f"settings/{env}.toml")
    since = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
    # One that opened and closed between two emails is not sent.
    problems.opened(db, problems.X_STREAM_AWAY, what="The stream is away.", since=since, to_try="Wait.")
    problems.cleared(db, problems.X_STREAM_AWAY, since + HOUR)
    problems.opened(db, problems.DAY_BRIEF_LATE, what="No brief by 14:00 UTC.", since=since, to_try="Read the log.")
    late = db.execute("SELECT id FROM problem WHERE kind = %s", (problems.DAY_BRIEF_LATE,)).fetchone()["id"]

    out = mail(capsys, "--problems-after", "0")

    assert out.splitlines() == [
        str(late), "Labrador problem: the day's run", "1 problem opened since the last email.", "",
        "the day's run", "No brief by 14:00 UTC.", "since 2026-12-02 14:00 UTC, 1 time", "Try: Read the log.", "",
        "Every open problem: /status on the app.",
    ]
    # The server keeps the newest problem it sent.
    assert mail(capsys, "--problems-after", str(late)) == ""
    # Settings that do not turn the problems' email on mail none.
    (tmp_path / "off.toml").write_text("")
    monkeypatch.setenv("LABRADOR_SETTINGS", str(tmp_path / "off.toml"))
    assert mail(capsys, "--problems-after", "0") == ""
