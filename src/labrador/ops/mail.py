"""The email of a brief's alerts. The program writes it, and the server sends it to its environment's topic,
since the server's role may send and the program's container can't reach that role. The first line is the run,
which the server keeps so as not to send it again, the second the subject, the rest the body."""

import unicodedata
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from labrador.core.settings import Settings
from labrador.ops.status import OPEN_PROBLEMS, problem_lines

# A run with an alert in either team's brief, with both briefs' alerts.
BRIEF = ("SELECT r.id, r.at, r.simulation_id, coalesce(b.alerts, '[]') AS alerts, coalesce(a.alerts, '[]') AS ai_alerts"
         " FROM day_run r LEFT JOIN brief b ON b.run_id = r.id LEFT JOIN ai_brief a ON a.run_id = r.id"
         " WHERE jsonb_array_length(coalesce(b.alerts, '[]')) + jsonb_array_length(coalesce(a.alerts, '[]')) > 0")


def _when(time: datetime) -> str:
    return f"{time:%Y-%m-%d %H:%M} UTC"


def _subject(text: str) -> str:
    """A subject SNS takes: one line of plain ASCII, at most 100 characters."""
    plain = unicodedata.normalize("NFKD", " ".join(text.split())).encode("ascii", "ignore").decode()
    return plain[:100]


def text(dsn: str, settings: Settings, *, after: int | None = None, run: int | None = None,
         now: datetime | None = None) -> str:
    """The email of the oldest live run after the run `after` whose brief has an alert, when the run is no older
    than alert_mail_hours. Or the email of the run `run`, of any scope, for a person trying the way. Empty when
    there is none."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        if run is not None:
            found = conn.execute(BRIEF + " AND r.id = %s", (run,)).fetchone()
        else:
            found = conn.execute(BRIEF + " AND r.simulation_id IS NULL AND r.id > %s AND r.at > %s ORDER BY r.id LIMIT 1",
                                 (after, now - timedelta(hours=settings.alert_mail_hours))).fetchone()
        if found is None:
            return ""
        alerts, ai_alerts = found["alerts"], found["ai_alerts"]
        readings = {r["id"]: r for r in conn.execute(
            "SELECT id, companies, what_changed, objection FROM reading WHERE id = ANY(%s)",
            ([a["reading"] for a in alerts],))}
        ai_readings = {r["id"]: r for r in conn.execute(
            "SELECT id, what_it_is, made_by, what_to_do, confidence, first_step, objection FROM ai_reading"
            " WHERE id = ANY(%s)", ([a["reading"] for a in ai_alerts],))}
    count = len(alerts) + len(ai_alerts)
    raised = (f"{len(alerts)} alert{'' if len(alerts) == 1 else 's'}" if not ai_alerts
              else f"{len(ai_alerts)} alert{'' if len(ai_alerts) == 1 else 's'} for the AI team" if not alerts
              else f"{len(alerts)} alert{'' if len(alerts) == 1 else 's'} for the investment team and {len(ai_alerts)}"
                   " for the AI team")
    scope = "The day's run" if found["simulation_id"] is None else f"Simulation {found['simulation_id']}'s run"
    lines = [str(found["id"]),
             _subject(f"Labrador alert: {(alerts + ai_alerts)[0]['line']}" if count == 1
                      else f"Labrador: {count} alerts from the run of {_when(found['at'])}"),
             f"{scope} of {_when(found['at'])} raised {raised}."]
    for alert in alerts:
        reading = readings[alert["reading"]]
        lines += ["", " ".join(alert["line"].split())]
        for c in reading["companies"]:
            if "probability" in c:
                ticker = f" ({c['ticker']})" if c.get("ticker") else ""
                lines.append(f"{c['name']}{ticker}: {c['direction']}, probability {c['probability']:.2f},"
                             f" size {c['size']}, {c['tie']}")
        lines += [f"What changed: {reading['what_changed']}", f"Objection: {reading['objection']}",
                  f"Reading {reading['id']}: /readings/{reading['id']} on the app."]
    if ai_alerts:
        lines += ["", "For the AI team"]
    for alert in ai_alerts:
        reading = ai_readings[alert["reading"]]
        lines += ["", " ".join(alert["line"].split()),
                  f"{reading['what_it_is']}, by {reading['made_by']}: {reading['what_to_do']},"
                  f" confidence {reading['confidence']:.2f}",
                  f"First step: {reading['first_step']}", f"Objection: {reading['objection']}",
                  f"Reading {reading['id']}: /ai/readings/{reading['id']} on the app."]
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
