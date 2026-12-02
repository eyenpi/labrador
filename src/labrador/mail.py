"""The email of a brief's alerts. The program writes it, and the server sends it to its environment's topic,
since the server's role may send and the program's container can't reach that role. The first line is the run,
which the server keeps so as not to send it again, the second the subject, the rest the body."""

import unicodedata
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from labrador.settings import Settings

BRIEF = ("SELECT r.id, r.at, r.simulation_id, b.alerts FROM day_run r JOIN brief b ON b.run_id = r.id"
         " WHERE jsonb_array_length(b.alerts) > 0")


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
        alerts = found["alerts"]
        readings = {r["id"]: r for r in conn.execute(
            "SELECT id, companies, what_changed, objection FROM reading WHERE id = ANY(%s)",
            ([a["reading"] for a in alerts],))}
    count = len(alerts)
    scope = "The day's run" if found["simulation_id"] is None else f"Simulation {found['simulation_id']}'s run"
    lines = [str(found["id"]),
             _subject(f"Labrador alert: {alerts[0]['line']}" if count == 1
                      else f"Labrador: {count} alerts from the run of {_when(found['at'])}"),
             f"{scope} of {_when(found['at'])} raised {count} alert{'' if count == 1 else 's'}."]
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
    return "\n".join(lines) + "\n"
