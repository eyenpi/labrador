"""The email of a day's highlights. `labrador mail` prints it, and the server sends it to the environment's topic
once: its first line is the run, which the server keeps so as not to send it again, its second the subject, the
rest the body."""

import json
from datetime import datetime, timezone

import pytest

from labrador.cli import main
from labrador.insights.tools import answer
from tests.made_up.day import HOUR, T, item, live_run, sim_run
from tests.made_up.readings import LEANING, POST, claim, open_thread, reading, setup

LINE = "Data Store Inc loses its chief executive to a lab."
STORY = "A lab hired Data Store's chief executive. Investors are likely to expect less from it for a while."
# A live run sees what fetch had seen by its time, and the made-up items were seen on 1 December.
LIVE = datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)
REPORTS = "The day's reports: https://d1mzdtgfv6bmlv.cloudfront.net/day/{}"


def day(db, dsn, run, post, alert=True):
    """A day whose lead wrote one reading and its report, the reading's story a highlight when it is an alert."""
    with run as r:
        thread_id = open_thread(r, post)
        written = answer(r, "analyst", "write_reading", reading(
            thread_id, post, claim({"item": post}, "who joins us from Data Store Inc"),
            companies=[LEANING, reading(0, 0)["companies"][1]], alert=alert))
        reading_id = json.loads(written.text)["reading"]
        brief = answer(r, "lead", "write_brief", {
            "headline": "A lab hires a listed company's chief executive.",
            "stories": [{"reading": reading_id, "title": LINE, "text": STORY, "highlight": alert}],
            "watching": [], "instructions": [], "could_not": "Nothing."})
        assert not brief.is_error, brief.text
    return r.id, reading_id


def fresh_post(db):
    """The made-up post, published an hour before the live day, as the day's news is."""
    post = setup(db)
    db.execute("UPDATE item SET published_at = %s WHERE id = %s", (LIVE - HOUR, post))
    return post


def mail(capsys, *args):
    assert main(["mail", *args]) == 0
    return capsys.readouterr().out


def test_every_alert_code_accepted_is_mailed_whether_the_lead_marked_it_a_highlight_or_told_it_at_all(db, dsn, capsys, monkeypatch):
    # Ali, 5 December 2026: reading 258 was an alert code accepted. The lead told it with highlight false, as it rested
    # on one source, and no email went out. Its story's text says what it rests on.
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    post = setup(db)
    good = claim({"item": post}, "who joins us from Data Store Inc")
    with sim_run(dsn) as run:
        told = json.loads(answer(run, "analyst", "write_reading", reading(
            open_thread(run, post), post, good, companies=[LEANING])).text)["reading"]
        second = json.loads(answer(run, "lead", "thread", {
            "action": "open", "title": "A second hire", "summary": "s", "items": [{"item": post, "why": "w"}],
            "reason": "r"}).text)["id"]
        untold = json.loads(answer(run, "analyst", "write_reading", reading(
            second, post, good, companies=[LEANING])).text)["reading"]
        brief = answer(run, "lead", "write_brief", {
            "headline": "A lab hires a listed company's chief executive.",
            "stories": [{"reading": told, "title": LINE, "text": STORY, "highlight": False}],
            "watching": [], "instructions": [], "could_not": "Nothing."})
        assert not brief.is_error, brief.text

    stored = db.execute("SELECT stories, alerts FROM brief").fetchone()
    assert [s["highlight"] for s in stored["stories"]] == [True]
    assert stored["alerts"] == [{"reading": told, "line": LINE}, {"reading": untold, "line": "A second hire"}]
    out = mail(capsys, "--run", str(run.id))
    assert LINE in out and STORY in out and "A second hire" in out


def test_a_live_days_highlight_is_mailed_with_its_story_its_calls_and_the_link_to_the_days_reports(db, dsn, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    post = fresh_post(db)
    run_id, _ = day(db, dsn, live_run(dsn, at=LIVE), post)

    out = mail(capsys, "--after", "0", "--at", "2026-12-02T14:00")

    assert out.splitlines() == [
        str(run_id),
        f"Labrador: {LINE}",
        "The highlight of Wed 2 Dec 2026.",
        "",
        "For PMs",
        "",
        LINE,
        STORY,
        "SELL DATA Data Store Inc: 80% sure, big impact",
        "",
        REPORTS.format(run_id),
    ]


def test_nothing_is_mailed_twice_or_late_or_without_a_highlight_or_from_a_simulation(db, dsn, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    post = setup(db)
    new = item(db, "https://lab.example/new", text=POST, published=LIVE - HOUR)
    run_id, _ = day(db, dsn, live_run(dsn, at=LIVE), new)
    quiet, _ = day(db, dsn, live_run(dsn, at=LIVE + 24 * HOUR), new, alert=False)
    simulated, _ = day(db, dsn, sim_run(dsn, at=T), post)

    # The run the server sent last.
    assert mail(capsys, "--after", str(run_id), "--at", "2026-12-04T14:00") == ""
    # A report older than alert_mail_hours is not sent, so the first send on a server is not a pile of old ones.
    assert mail(capsys, "--after", "0", "--at", "2026-12-03T14:00") == ""
    assert quiet > run_id and simulated > run_id
    # A person may send a run of their choice, a simulated one too, to see the email it would have made.
    assert mail(capsys, "--run", str(simulated)).splitlines()[:3] == [
        str(simulated), f"Labrador: {LINE}", "The highlight of Mon 28 Sep 2026, in a simulation."]
    assert mail(capsys, "--run", str(quiet)) == ""


def test_the_dev_reports_highlights_follow_the_pm_reports_under_their_own_heading(db, dsn, capsys, monkeypatch):
    from tests.made_up.ai_readings import ai_alert
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    post = fresh_post(db)
    run_id, _ = day(db, dsn, live_run(dsn, at=LIVE), post)
    ai_alert(db, dsn, run_id)

    out = mail(capsys, "--after", "0", "--at", "2026-12-02T14:00")

    assert out.splitlines() == [
        str(run_id),
        "Labrador: 2 highlights of Wed 2 Dec 2026",
        "The highlights of Wed 2 Dec 2026.",
        "",
        "For PMs",
        "",
        LINE,
        STORY,
        "SELL DATA Data Store Inc: 80% sure, big impact",
        "",
        "For devs",
        "",
        "Try the grader on last week's readings.",
        "Lab One grades every run of its agents with a second model.",
        "TRY, 80% sure. First step: Grade last week's readings with it.",
        "",
        REPORTS.format(run_id),
    ]


def test_a_day_whose_only_highlight_is_the_dev_reports_is_mailed(db, dsn, capsys, monkeypatch):
    from tests.made_up.ai_readings import ai_alert
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", "settings/dev.toml")
    post = fresh_post(db)
    run_id, _ = day(db, dsn, live_run(dsn, at=LIVE), post, alert=False)
    ai_alert(db, dsn, run_id)

    out = mail(capsys, "--after", "0", "--at", "2026-12-02T14:00").splitlines()

    assert out[:5] == [str(run_id), "Labrador: Try the grader on last week's readings.",
                       "The highlight of Wed 2 Dec 2026.", "", "For devs"]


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
