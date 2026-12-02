"""A day of the system, as both readers see it: the investment team's alerts and readings beside the AI team's,
for one run of the day, live or of a simulation, with the other days of the same scope a click away."""

from html import escape

from labrador import app_page, insights_page
from labrador.insights_page import _connect
from labrador.ui import a, badge, day_name, lean, money, page, short_day

TEAMS = {"investment": "PMs · Investment team", "ai": "Devs · AI team"}


def newest_live(dsn) -> int | None:
    with _connect(dsn) as conn:
        found = conn.execute("SELECT id FROM day_run WHERE simulation_id IS NULL ORDER BY at DESC, id DESC LIMIT 1").fetchone()
    return found and found["id"]


def data(dsn, run_id: int) -> dict | None:
    run = insights_page.run(dsn, run_id)
    if run is None:
        return None
    ai = app_page.ai_brief(dsn, run_id)
    with _connect(dsn) as conn:
        if run["brief"]:
            run["brief"]["alerts"] = app_page._alerts(conn, "investment", run_id, run["brief"]["alerts"])
        strip = conn.execute(
            "SELECT r.id AS run, r.at, r.status, coalesce(jsonb_array_length(b.alerts), 0) AS alerts,"
            " coalesce(jsonb_array_length(x.alerts), 0) AS ai_alerts FROM day_run r"
            " LEFT JOIN brief b ON b.run_id = r.id LEFT JOIN ai_brief x ON x.run_id = r.id"
            " WHERE r.simulation_id IS NOT DISTINCT FROM %s ORDER BY r.at", (run["simulation"],)).fetchall()
        simulation = conn.execute("SELECT id, title, starts_on, ends_on FROM simulation WHERE id = %s",
                                  (run["simulation"],)).fetchone() if run["simulation"] else None
        precision = {reader: app_page.precision(conn, reader) for reader in TEAMS}
    return {"run": run, "ai": ai, "strip": strip, "simulation": simulation, "precision": precision}


def _strip(data) -> str:
    chips = []
    for d in data["strip"]:
        total = d["alerts"] + d["ai_alerts"]
        said = (f'<small class="hot">{total} alert{"s" if total != 1 else ""}</small>' if total
                else f"<small>{'no alert' if d['status'] == 'finished' else escape(d['status'])}</small>")
        on = ' class="on"' if d["run"] == data["run"]["run"] else ""
        chips.append(f'<a{on} href="/day/{d["run"]}">{escape(short_day(d["at"]))}{said}</a>')
    return f'<div class="strip">{"".join(chips)}</div>'


def _threads(heading: str, entries: list[dict]) -> list[str]:
    if not entries:
        return []
    return [f"<h3>{heading}</h3>", '<ul class="plain">' + "".join(
        f"<li>{a(f'/threads/{e['thread']}', e.get('title') or f'Thread {e['thread']}')}"
        f'<div class="small muted">{escape(e["line"])}</div></li>' for e in entries) + "</ul>"]


def _precision(p: dict) -> str:
    return f'<p class="small muted">{escape(app_page._precision_line(p))}</p>'


def _investment(run: dict, password: str, back: str, precision: dict) -> list[str]:
    brief = run["brief"]
    alerts = brief["alerts"] if brief else []
    body = [f'<section class="team inv"><h2>{TEAMS["investment"]} {badge(f"{len(alerts)} alert" + ("s" if len(alerts) != 1 else ""), "alert" if alerts else "")}</h2>',
            _precision(precision)]
    if not brief:
        body.append(f'<p class="empty">No brief yet. The investment team\'s session is {escape(run["status"])}.</p>')
    for alert in alerts:
        body.append(
            '<div class="card alert">'
            f'<div class="small muted">Alert · {a(f"/threads/{alert['thread']}", alert["title"] or f"Thread {alert['thread']}")}</div>'
            f'<div class="head">{escape(alert["line"])}</div>'
            f'<div>{"".join(lean(c) for c in alert["companies"] if c.get("direction") in ("up", "down"))}</div>'
            f'<p class="small"><b>Why it was flagged:</b> {escape(alert["alert_why"])}</p>'
            f'<p>{a(f"/readings/{alert['reading']}", "Read the reading, its quotes and sources →")}</p>'
            + app_page._form(password, "investment", alert["reading"], back, alert["marks"]) + "</div>")
    if brief and not alerts:
        body.append('<p class="empty">No alert this day.</p>')
    shown = {x["reading"] for x in alerts}
    others = [r for r in run["readings"] if r["reading"] not in shown]
    if others:
        body.append("<h3>Readings</h3>")
        for r in others:
            leaning = sorted((c for c in r["companies"] if c.get("direction") in ("up", "down")),
                             key=lambda c: -(c.get("probability") or 0))[:4]
            body.append(
                f'<div class="card"><div>{a(f"/readings/{r['reading']}", r["title"] or f"Reading {r['reading']}")}</div>'
                f'<div>{"".join(lean(c) for c in leaning) or "<span class=\"small muted\">No company leans.</span>"}</div></div>')
    if brief:
        body += _threads("Threads that moved", brief["moved"]) + _threads("Threads closed", brief["closed"])
        if brief["could_not"]:
            body.append(f'<details><summary>What the run could not do</summary><p class="small">{escape(brief["could_not"])}</p></details>')
    body.append("</section>")
    return body


def _ai(ai: dict | None, password: str, back: str, precision: dict, run_id: int) -> list[str]:
    brief = ai and ai["brief"]
    alerts = brief["alerts"] if brief else []
    body = [f'<section class="team ai"><h2>{TEAMS["ai"]} {badge(f"{len(alerts)} alert" + ("s" if len(alerts) != 1 else ""), "alert" if alerts else "")}</h2>',
            _precision(precision)]
    if not brief:
        session = ai and ai["session"]
        said = f"Its session is {session['status']}." if session else "The AI team's session has not run on this day."
        body.append(f'<p class="empty">No brief yet. {escape(said)}</p>')
    else:
        body.append(f'<p class="small">{a(f"/ai/{run_id}", "The AI team\'s brief")}, with the items that carried instructions'
                    " for an AI agent.</p>")
    for alert in alerts:
        body.append(
            '<div class="card alert">'
            f'<div class="small muted">Alert · {a(f"/threads/{alert['thread']}", alert["title"] or f"Thread {alert['thread']}")}</div>'
            f'<div class="head">{escape(alert["line"])}</div>'
            f'<p>{badge(f"{alert['what_to_do']} · {float(alert['confidence']):.2f}", "alert")} {escape(alert["what_it_is"])}</p>'
            f'<p class="small"><b>First step:</b> {escape(alert["first_step"])}</p>'
            f'<p class="small"><b>Why it was flagged:</b> {escape(alert["alert_why"])}</p>'
            f'<p>{a(f"/ai/readings/{alert['reading']}", "Read the reading, its quotes and sources →")}</p>'
            + app_page._form(password, "ai", alert["reading"], back, alert["marks"]) + "</div>")
    if brief and not alerts:
        body.append('<p class="empty">No alert this day.</p>')
    shown = {x["reading"] for x in alerts}
    others = [r for r in (ai["readings"] if ai else []) if r["reading"] not in shown]
    if others:
        body.append("<h3>Readings</h3>")
        for r in others:
            body.append(
                f'<div class="card"><div>{a(f"/ai/readings/{r['reading']}", r["title"] or f"Reading {r['reading']}")}</div>'
                f'<div class="small">{badge(f"{r['what_to_do']} · {float(r['confidence']):.2f}")} {escape(r["what_it_is"])}</div></div>')
    if brief:
        body += _threads("Threads that moved", brief["moved"]) + _threads("Threads closed", brief["closed"])
        if brief["could_not"]:
            body.append(f'<details><summary>What the run could not do</summary><p class="small">{escape(brief["could_not"])}</p></details>')
    body.append("</section>")
    return body


def day_page(data: dict, password: str, back: str) -> str:
    run, ai, simulation = data["run"], data["ai"], data["simulation"]
    session = ai and ai["session"]
    if simulation:
        crumbs = (f'<div class="crumbs">{a("/sims", "Simulations")} › {a(f"/sim/{simulation['id']}", simulation["title"] or f"Simulation {simulation['id']}")}'
                  " · a day as the system would have seen it then</div>")
    else:
        crumbs = '<div class="crumbs">Live</div>'
    meta = (f'<p class="sub">The day\'s run at {run["at"]:%H:%M} UTC · investment team {escape(run["status"])}, {money(run["cost"])}'
            f' · AI team {escape(session["status"]) if session else "not run"}{", " + money(session["cost"]) if session else ""}'
            f' · {a(f"/day/{run['run']}", f"run {run['run']}")}</p>')
    body = [crumbs, f"<h1>{escape(day_name(run['at']))}</h1>", meta, _strip(data), '<div class="grid2">',
            *_investment(run, password, back, data["precision"]["investment"]),
            *_ai(ai, password, back, data["precision"]["ai"], run["run"]), "</div>"]
    return page(day_name(run["at"]), body, active="/" if not simulation else "/sims", heading=False)


def empty_page() -> str:
    return page("Today", ['<p class="empty">No live day yet. The day\'s run writes its first brief at its hour.</p>',
                          f'<p>{a("/sims", "Run a simulation of past days →")}</p>'], active="/")
