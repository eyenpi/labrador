"""The email of a day's highlights, with a link to the day's reports. The program writes it, and the server sends it
to its environment's topic, since the server's role may send and the program's container can't reach that role. The
first line is the run, which the server keeps so as not to send it again, the second the subject, the rest the body."""

import unicodedata
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from labrador.day_page import IMPACT, calls
from labrador.settings import Settings
from labrador.status import OPEN_PROBLEMS, problem_lines
from labrador.ui import day_name

# A run with a highlight in either team's report, with both reports' highlights and stories.
BRIEF = ("SELECT r.id, r.at, r.simulation_id, coalesce(b.alerts, '[]') AS alerts, coalesce(a.alerts, '[]') AS ai_alerts,"
         " b.stories, a.stories AS ai_stories"
         " FROM day_run r LEFT JOIN brief b ON b.run_id = r.id LEFT JOIN ai_brief a ON a.run_id = r.id"
         " WHERE jsonb_array_length(coalesce(b.alerts, '[]')) + jsonb_array_length(coalesce(a.alerts, '[]')) > 0")
TAGS = {"up": "BUY", "down": "SELL"}


def _when(time: datetime) -> str:
    return f"{time:%Y-%m-%d %H:%M} UTC"


def _subject(text: str) -> str:
    """A subject SNS takes: one line of plain ASCII, at most 100 characters."""
    plain = unicodedata.normalize("NFKD", " ".join(text.split())).encode("ascii", "ignore").decode()
    return plain[:100]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _highlights(alerts: list[dict], stories: list[dict] | None, readings: dict) -> list[dict]:
    """Each highlight with its title and text. A brief from before the reports has its alert's line and what changed."""
    told = {s["reading"]: s for s in stories or []}
    return [{"title": told[e["reading"]]["title"] if e["reading"] in told else e["line"],
             "text": told[e["reading"]]["text"] if e["reading"] in told else readings[e["reading"]]["what_changed"],
             "reading": readings[e["reading"]]} for e in alerts]


def text(dsn: str, settings: Settings, *, after: int | None = None, run: int | None = None,
         now: datetime | None = None) -> str:
    """The email of the oldest live run after the run `after` whose report has a highlight, when the run is no
    older than alert_mail_hours. Or the email of the run `run`, of any scope, for a person to see what it would be.
    Empty when there is none."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        if run is not None:
            found = conn.execute(BRIEF + " AND r.id = %s", (run,)).fetchone()
        else:
            found = conn.execute(BRIEF + " AND r.simulation_id IS NULL AND r.id > %s AND r.at > %s ORDER BY r.id LIMIT 1",
                                 (after, now - timedelta(hours=settings.alert_mail_hours))).fetchone()
        if found is None:
            return ""
        readings = {r["id"]: r for r in conn.execute(
            "SELECT id, companies, what_changed FROM reading WHERE id = ANY(%s)",
            ([e["reading"] for e in found["alerts"]],))}
        ai_readings = {r["id"]: r for r in conn.execute(
            "SELECT id, what_changed, what_to_do, confidence, first_step FROM ai_reading WHERE id = ANY(%s)",
            ([e["reading"] for e in found["ai_alerts"]],))}
    pm = _highlights(found["alerts"], found["stories"], readings)
    dev = _highlights(found["ai_alerts"], found["ai_stories"], ai_readings)
    every = pm + dev
    day = day_name(found["at"])
    lines = [str(found["id"]),
             _subject(f"Labrador: {every[0]['title']}" if len(every) == 1 else f"Labrador: {len(every)} highlights of {day}"),
             f"The highlight{'' if len(every) == 1 else 's'} of {day}"
             f"{'' if found['simulation_id'] is None else ', in a simulation'}."]
    for heading, told in (("For PMs", pm), ("For devs", dev)):
        if told:
            lines += ["", heading]
        for h in told:
            lines += ["", _one_line(h["title"]), _one_line(h["text"])]
            if heading == "For PMs":
                lines += [f"{TAGS[c['direction']]} {c.get('ticker') or ''} {c['name']}: {float(c['probability']):.0%} sure,"
                          f" {IMPACT.get(c.get('size'), c.get('size') or '')} impact".replace("  ", " ")
                          for c in calls(h["reading"]["companies"])]
            else:
                r = h["reading"]
                lines.append(f"{r['what_to_do'].upper()}, {float(r['confidence']):.0%} sure. First step: {_one_line(r['first_step'])}")
    path = f"/day/{found['id']}"
    lines += ["", f"The day's reports: {settings.report_address}{path}" if settings.report_address
              else f"The day's reports: {path} on the app."]
    return "\n".join(lines) + "\n"


def problems_text(dsn: str, settings: Settings, *, after: int) -> str:
    """The email of the problems still open whose number is above `after`, the number of the newest the server
    sent. Its first line is the newest problem's number, its second the subject. Empty when there is none, and
    when problem_mail_on is off."""
    if not settings.problem_mail_on:
        return ""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        found = conn.execute(OPEN_PROBLEMS + " AND p.id > %s ORDER BY p.id", (after,)).fetchall()
    if not found:
        return ""
    each = [problem_lines(p) for p in found]
    count = len(found)
    lines = [str(found[-1]["id"]),
             _subject(f"Labrador problem: {each[0][0]}" if count == 1 else f"Labrador: {count} problems opened"),
             f"{count} problem{'' if count == 1 else 's'} opened since the last email."]
    for problem in each:
        lines += ["", *problem]
    lines += ["", "Every open problem: /status on the app."]
    return "\n".join(lines) + "\n"
