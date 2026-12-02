"""The simulations in the app: the form that asks for one, the list of all of them, and one simulation's days,
each with what both teams alerted on it. A simulation is run by the worker, never by the page: the page only
stores what a reader asked for. The form and the buttons are GET forms, which CloudFront passes as it is, guarded
by a token made from the password and by the browser's word that they came from this site."""

import hashlib
import hmac
from datetime import date, timedelta
from html import escape
from urllib.parse import parse_qs

from labrador import app_page, sims
from labrador.insights_page import _connect
from labrador.ui import a, badge, day_name, from_this_site, lean, money, page, short_day

# How often a simulation's page looks again by itself while its days run, in seconds.
REFRESH = 20


def token(password: str, what: str) -> str:
    """The token a simulation's form or button carries: only a page served behind the password can know it."""
    return hmac.new(password.encode(), f"simulation {what}".encode(), hashlib.sha256).hexdigest()[:32]


# The data.

COST = ("(SELECT coalesce(sum(r.list_cost), 0) FROM day_run r WHERE r.simulation_id = s.id)"
        " + (SELECT coalesce(sum(a.list_cost), 0) FROM ai_session a JOIN day_run r ON r.id = a.run_id"
        "    WHERE r.simulation_id = s.id)"
        " + (SELECT coalesce(sum(list_cost), 0) FROM removed_run WHERE simulation_id = s.id)")


def listing(dsn) -> list[dict]:
    with _connect(dsn) as conn:
        return conn.execute(
            "SELECT s.id, s.title, s.starts_on, s.ends_on, s.asked_at, s.stop_asked_at, s.stopped_why, s.ended_at,"
            " s.created_at, s.ends_on - s.starts_on + 1 AS days,"
            " (SELECT count(*) FROM day_run r WHERE r.simulation_id = s.id AND r.status = 'finished') AS done,"
            " (SELECT min(r.at) FROM day_run r WHERE r.simulation_id = s.id AND r.status = 'running') AS running_at,"
            " (SELECT coalesce(sum(jsonb_array_length(b.alerts)), 0) FROM day_run r JOIN brief b ON b.run_id = r.id"
            "  WHERE r.simulation_id = s.id) AS alerts,"
            " (SELECT coalesce(sum(jsonb_array_length(x.alerts)), 0) FROM day_run r JOIN ai_brief x ON x.run_id = r.id"
            f"  WHERE r.simulation_id = s.id) AS ai_alerts, {COST} AS cost"
            " FROM simulation s ORDER BY s.id DESC").fetchall()


def one(dsn, simulation_id: int) -> dict | None:
    found = next((s for s in listing(dsn) if s["id"] == simulation_id), None)
    if found is None:
        return None
    with _connect(dsn) as conn:
        runs = {r["at"].date(): r for r in conn.execute(
            "SELECT r.id AS run, r.at, r.status, r.list_cost AS cost, coalesce(b.alerts, '[]') AS alerts,"
            " coalesce(x.alerts, '[]') AS ai_alerts, a.status AS ai_status, a.list_cost AS ai_cost,"
            " (SELECT count(*) FROM reading WHERE run_id = r.id) AS readings,"
            " (SELECT count(*) FROM ai_reading WHERE run_id = r.id) AS ai_readings"
            " FROM day_run r LEFT JOIN brief b ON b.run_id = r.id LEFT JOIN ai_brief x ON x.run_id = r.id"
            " LEFT JOIN LATERAL (SELECT status, list_cost FROM ai_session WHERE run_id = r.id ORDER BY id DESC LIMIT 1) a"
            " ON true WHERE r.simulation_id = %s", (simulation_id,))}
        for r in runs.values():
            r["alerts"] = app_page._alerts(conn, "investment", r["run"], r["alerts"])
            r["ai_alerts"] = app_page._alerts(conn, "ai", r["run"], r["ai_alerts"])
        ahead = conn.execute(
            "SELECT count(*) AS n FROM simulation WHERE asked_at IS NOT NULL AND ended_at IS NULL AND stop_asked_at IS NULL"
            " AND stopped_why IS NULL AND (asked_at, id) < (%s, %s)", (found["asked_at"], simulation_id)).fetchone()["n"] \
            if found["asked_at"] else 0
    days = []
    on = found["starts_on"]
    while on <= found["ends_on"]:
        days.append({"on": on, "run": runs.get(on)})
        on += timedelta(days=1)
    return found | {"days_list": days, "ahead": ahead}


def state(s: dict) -> tuple[str, str]:
    """What a simulation is doing, in a word or two, and how the badge shows it."""
    if s["ended_at"] or (s["asked_at"] is None and s["done"] == s["days"]):
        return "Done", "ok"
    if s["stopped_why"]:
        return "Stopped: " + s["stopped_why"], "bad"
    if s["stop_asked_at"]:
        return "Stopped", ""
    if s["asked_at"] is None:
        return f"Made by hand, {s['done']} of {s['days']} days", ""
    if s["running_at"]:
        return f"Running {short_day(s['running_at'])}", "run"
    return ("Running", "run") if s["done"] else ("Queued", "run")


def _going(s: dict) -> bool:
    label, kind = state(s)
    return kind == "run"


# The pages.

NOTE = ('<p class="note">A simulation runs a past period one day at a time, as if the system had gone live on its '
        "first day: no open thread, and the first day reads what came in the day before it. Each day runs at the "
        "hour of the live run, the investment team's session first and then the AI team's, and sees only what "
        "had been published by then.</p>")


def _progress(s: dict) -> str:
    width = round(100 * s["done"] / s["days"]) if s["days"] else 0
    return (f'<div class="bar" title="{s["done"]} of {s["days"]} days"><span style="width:{width}%"></span></div>'
            f'<div class="small muted">{s["done"]} of {s["days"]} days</div>')


def _form(password: str, given: dict, error: str | None) -> str:
    starts, ends = given.get("starts", ""), given.get("ends", "")
    return (
        '<div class="card"><h2 style="margin-top:0">New simulation</h2>'
        + (f'<div class="error">{escape(error)}</div>' if error else "")
        + '<form method="get" action="/sims/new"><div class="row">'
        f'<label style="flex:2 1 260px">Title<input name="title" value="{escape(given.get("title", ""))}"'
        ' placeholder="Case 2: MongoDB\'s CEO leaves" required maxlength="200"></label>'
        f'<label>First day<input type="date" name="starts" value="{escape(starts)}" required></label>'
        f'<label>Last day<input type="date" name="ends" value="{escape(ends)}" required></label>'
        f'<input type="hidden" name="token" value="{token(password, "new")}">'
        '<button class="primary">Run simulation</button></div></form></div>')


def listing_page(rows: list[dict], password: str, settings, given: dict | None = None, error: str | None = None) -> str:
    body = [NOTE]
    if settings.simulations_from_page:
        body.append(_form(password, given or {}, error))
    else:
        body.append('<p class="note">Simulations are started from the page on dev, and run on dev. Here they are '
                    "listed to read.</p>")
    if not rows:
        body.append('<p class="empty">No simulation yet.</p>')
    else:
        body.append("<table><tr><th>Simulation</th><th>Period</th><th>Progress</th><th>Alerts</th><th>Cost</th>"
                    "<th>State</th></tr>")
        for s in rows:
            label, kind = state(s)
            body.append(
                f"<tr><td>{a(f'/sim/{s['id']}', s['title'] or f'Simulation {s['id']}')}"
                f'<div class="small muted">#{s["id"]}</div></td>'
                f"<td>{escape(short_day(s['starts_on']))} → {escape(day_name(s['ends_on']))}</td>"
                f"<td>{_progress(s)}</td>"
                f'<td class="small">{s["alerts"]} PMs · {s["ai_alerts"]} devs</td>'
                f"<td>{money(s['cost'])}</td><td>{badge(label[:60], kind)}</td></tr>")
        body.append("</table>")
    return page("Simulations", body, active="/sims", refresh=REFRESH if any(_going(s) for s in rows) else None)


def _alert_lines(alerts: list[dict], reader: str) -> str:
    if not alerts:
        return '<span class="small muted">—</span>'
    out = []
    for x in alerts:
        href = f"/readings/{x['reading']}" if reader == "investment" else f"/ai/readings/{x['reading']}"
        extra = ("".join(lean(c) for c in x["companies"] if c.get("direction") in ("up", "down"))
                 if reader == "investment" else badge(f"{x['what_to_do']} · {float(x['confidence']):.2f}", "alert"))
        out.append(f'<div style="margin-bottom:8px">{a(href, x["line"])}<div>{extra}</div></div>')
    return "".join(out)


def one_page(s: dict, password: str) -> str:
    label, kind = state(s)
    going = kind == "run"
    head = [f'<div class="crumbs">{a("/sims", "Simulations")} · #{s["id"]}</div>',
            f"<h1>{escape(s['title'] or f'Simulation {s['id']}')}</h1>",
            f'<p class="sub">{escape(day_name(s["starts_on"]))} → {escape(day_name(s["ends_on"]))} · {badge(label[:120], kind)}'
            f" · {s['alerts']} alerts for PMs, {s['ai_alerts']} for devs · {money(s['cost'])}</p>",
            _progress(s)]
    if s["asked_at"] and label == "Queued" and s["ahead"]:
        head.append(f'<p class="small muted">{s["ahead"]} simulation{"s" if s["ahead"] != 1 else ""} ahead of it.</p>')
    buttons = []
    if s["asked_at"] and going:
        buttons.append(f'<form class="inline" method="get" action="/sim/{s["id"]}/stop">'
                       f'<input type="hidden" name="token" value="{token(password, f"stop {s["id"]}")}">'
                       "<button>Stop</button></form>" + '<span class="small muted"> A day that is running ends first.</span>')
    if s["asked_at"] and not s["ended_at"] and (s["stopped_why"] or s["stop_asked_at"]):
        buttons.append(f'<form class="inline" method="get" action="/sim/{s["id"]}/again">'
                       f'<input type="hidden" name="token" value="{token(password, f"again {s["id"]}")}">'
                       '<button class="primary">Run again from the first day not done</button></form>')
    if buttons:
        head.append(f'<p class="row">{"".join(buttons)}</p>')
    rows = ["<table><tr><th>Day</th><th>PMs · Investment team</th><th>Devs · AI team</th><th></th></tr>"]
    for d in s["days_list"]:
        r = d["run"]
        if r is None:
            status = badge("waiting")
            cells = '<td class="small muted">—</td><td class="small muted">—</td><td></td>'
        else:
            status = badge("done", "ok") if r["status"] == "finished" else badge(r["status"], "run")
            ai_note = "" if r["ai_status"] in (None, "finished") else f'<div class="small muted">AI team: {escape(r["ai_status"])}</div>'
            cells = (f'<td>{_alert_lines(r["alerts"], "investment")}<div class="small muted">{r["readings"]} readings</div></td>'
                     f'<td>{_alert_lines(r["ai_alerts"], "ai")}{ai_note}<div class="small muted">{r["ai_readings"]} readings</div></td>'
                     f'<td>{a(f"/day/{r['run']}", "Open the day →")}<div class="small muted">{money((r["cost"] or 0) + (r["ai_cost"] or 0))}</div></td>')
        rows.append(f"<tr><td><b>{escape(short_day(d['on']))}</b><div>{status}</div></td>{cells}</tr>")
    rows.append("</table>")
    return page(s["title"] or f"Simulation {s['id']}", [*head, NOTE, *rows], active="/sims",
                refresh=REFRESH if going else None, heading=False)


# What a form or a button asks.

def _fields(query: str) -> dict:
    return {name: values[0] for name, values in parse_qs(query, keep_blank_values=True).items()}


def start(dsn, settings, password: str, query: str, headers, now) -> tuple[int, str]:
    """Store a simulation from the form. Returns 303 and its page, or the status and a page that says why not."""
    given = _fields(query)
    if not from_this_site(headers) or not hmac.compare_digest(given.get("token", ""), token(password, "new")):
        return 403, page("Refused", ['<p class="error">The form\'s token does not match, or it came from another site.</p>',
                                     f"<p>{a('/sims', 'Back to the simulations')}</p>"], active="/sims")
    try:
        try:
            starts, ends = date.fromisoformat(given.get("starts", "")), date.fromisoformat(given.get("ends", ""))
        except ValueError:
            raise ValueError("Give each day as a day such as 2026-09-27.") from None
        asked = sims.ask(dsn, given.get("title", "")[:200], starts, ends, now, settings)
    except ValueError as refused:
        return 400, listing_page(listing(dsn), password, settings, given, str(refused))
    return 303, f"/sim/{asked}"


def act(dsn, password: str, simulation_id: int, what: str, query: str, headers, now) -> tuple[int, str]:
    """Stop a simulation, or let it go on. Returns 303 and its page, or 403 with why not."""
    given = _fields(query)
    if not from_this_site(headers) or not hmac.compare_digest(given.get("token", ""), token(password, f"{what} {simulation_id}")):
        return 403, "The button's token does not match, or it came from another site."
    if what == "stop":
        sims.stop(dsn, simulation_id, now)
    else:
        sims.again(dsn, simulation_id)
    return 303, f"/sim/{simulation_id}"
