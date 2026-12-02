"""The day's board, the page to demo: what to act on today, what to buy and what to sell, and what the developers
should adopt or try. A day is one run of the day, live or of a simulation. Its lists hold each company's newest
call, and each thread's newest to-do, from the days of the setting up to that run, in the run's own scope.
The past days list each live day with its alerts."""

from datetime import timedelta
from html import escape

from labrador import app_page
from labrador.insights_page import _connect
from labrador.ui import IMPACT, a, day_name, page, pct, plural, short_day, tag

# Biggest impact first, among calls as sure.
SIZE_ORDER = {"large": 0, "some": 1, "small": 2}
# A company's call: a lean up or down with its probability. Older readings may say unclear, and are no call.
IS_CALL = "c->>'direction' IN ('up', 'down') AND c ? 'probability'"
TEAMS = ("investment", "ai")


# The data.

def newest_live(dsn) -> int | None:
    with _connect(dsn) as conn:
        found = conn.execute("SELECT id FROM day_run WHERE simulation_id IS NULL ORDER BY at DESC, id DESC LIMIT 1").fetchone()
    return found and found["id"]


def newest_calls(rows: list[dict]) -> dict:
    """Each company's newest call, from rows newest first: the buys and the sells, surest first."""
    seen, calls = set(), []
    for row in rows:
        company = row["company"]
        key = (company.get("ticker") or company["name"]).strip().upper()
        if key not in seen:
            seen.add(key)
            calls.append(company | {"reading": row["reading"], "at": row["at"]})
    order = lambda c: (-float(c["probability"]), SIZE_ORDER.get(c.get("size"), 3), c["name"])  # noqa: E731
    return {way: sorted((c for c in calls if c["direction"] == side), key=order)
            for way, side in (("buy", "up"), ("sell", "down"))}


def newest_tries(rows: list[dict]) -> list[dict]:
    """Each thread's newest to-do, from rows newest first, when it is still to adopt or try: alerts first."""
    seen, tries = set(), []
    for row in rows:
        if row["thread"] not in seen:
            seen.add(row["thread"])
            if row["what_to_do"] in ("adopt", "try"):
                tries.append(row)
    return sorted(tries, key=lambda t: (not t["alert"], t["what_to_do"] != "adopt", -float(t["confidence"])))


def data(dsn, run_id: int, settings) -> dict | None:
    with _connect(dsn) as conn:
        run = conn.execute(
            "SELECT r.id AS run, r.at, r.status, r.simulation_id AS simulation, b.alerts, x.alerts AS ai_alerts,"
            " (SELECT status FROM ai_session WHERE run_id = r.id ORDER BY id DESC LIMIT 1) AS ai_status"
            " FROM day_run r LEFT JOIN brief b ON b.run_id = r.id LEFT JOIN ai_brief x ON x.run_id = r.id"
            " WHERE r.id = %s", (run_id,)).fetchone()
        if run is None:
            return None
        scope, at = run["simulation"], run["at"]
        window = (scope, at, at - timedelta(days=settings.board_days))
        calls = conn.execute(
            "SELECT x.id AS reading, r.at, c AS company FROM reading x JOIN day_run r ON r.id = x.run_id"
            f" CROSS JOIN LATERAL jsonb_array_elements(x.companies) c WHERE {IS_CALL}"
            " AND r.simulation_id IS NOT DISTINCT FROM %s AND r.at <= %s AND r.at > %s"
            " ORDER BY r.at DESC, (c->>'probability')::numeric DESC, x.id", window).fetchall()
        tries = conn.execute(
            "SELECT x.id AS reading, r.at, x.thread_id AS thread, x.what_it_is, x.what_to_do, x.first_step,"
            " x.confidence, x.alert FROM ai_reading x JOIN day_run r ON r.id = x.run_id"
            " WHERE r.simulation_id IS NOT DISTINCT FROM %s AND r.at <= %s AND r.at > %s"
            " ORDER BY r.at DESC, x.id", window).fetchall()
        before, after = (conn.execute(
            f"SELECT id FROM day_run WHERE simulation_id IS NOT DISTINCT FROM %s AND at {way} %s"
            f" ORDER BY at {order} LIMIT 1", (scope, at)).fetchone() for way, order in (("<", "DESC"), (">", "ASC")))
        simulation = conn.execute("SELECT id, title FROM simulation WHERE id = %s", (scope,)).fetchone() if scope else None
        alerts = {"investment": app_page._alerts(conn, "investment", run_id, run["alerts"] or []),
                  "ai": app_page._alerts(conn, "ai", run_id, run["ai_alerts"] or [])}
    return {"run": run, "alerts": alerts, "calls": newest_calls(calls), "tries": newest_tries(tries),
            "before": before and before["id"], "after": after and after["id"], "simulation": simulation,
            "days": settings.board_days, "bar": settings.alert_probability}


def days(dsn) -> dict:
    """Each live day, newest first, with both teams' alerts and how many calls and to-dos it made."""
    with _connect(dsn) as conn:
        rows = conn.execute(
            "SELECT r.id AS run, r.at, r.status, b.alerts, x.alerts AS ai_alerts,"
            f" (SELECT count(*) FROM reading y CROSS JOIN LATERAL jsonb_array_elements(y.companies) c"
            f"  WHERE y.run_id = r.id AND {IS_CALL}) AS calls,"
            " (SELECT count(*) FROM ai_reading y WHERE y.run_id = r.id AND y.what_to_do IN ('adopt', 'try')) AS tries"
            " FROM day_run r LEFT JOIN brief b ON b.run_id = r.id LEFT JOIN ai_brief x ON x.run_id = r.id"
            " WHERE r.simulation_id IS NULL ORDER BY r.at DESC").fetchall()
        for r in rows:
            r["alerts"] = app_page._alerts(conn, "investment", r["run"], r["alerts"] or [])
            r["ai_alerts"] = app_page._alerts(conn, "ai", r["run"], r["ai_alerts"] or [])
        precision = {reader: app_page.precision(conn, reader) for reader in TEAMS}
    return {"days": rows, "precision": precision}


# The parts of a page.

def strong(alert: dict, bar: float) -> list[dict]:
    """The companies an alert is about: those whose call meets the bar, or every call when none does."""
    called = [c for c in alert["companies"] if c.get("direction") in ("up", "down") and "probability" in c]
    return [c for c in called if float(c["probability"]) >= bar and c.get("size") == "large"] or called


def company(c: dict) -> str:
    """A company as a call names it: the call, the ticker and the name, and whether the fund holds it."""
    held = ' <span class="held">★ held by the fund</span>' if c.get("holding") else ""
    return (f'{tag(c.get("direction") if "probability" in c else "")} <b class="ticker">{escape(c.get("ticker") or "")}</b>'
            f' <span class="name">{escape(c["name"])}</span>{held}')


def call_row(c: dict, href: str | None = None) -> str:
    """One company's call as a table row. On the board its line leads to its story."""
    line = escape(c.get("what_changes") or "")
    why = f'<a class="why clamp" href="{escape(href)}">{line}</a>' if href else f'<span class="why">{line}</span>'
    if "probability" in c and c.get("direction") in ("up", "down"):
        sure = f'<td class="num">{pct(c["probability"])}<small>sure</small></td>'
        size = f'<td class="num">{escape(IMPACT.get(c.get("size"), c.get("size") or ""))}<small>impact</small></td>'
    else:
        sure, size = '<td class="num" colspan="2"><small>No clear call</small></td>', ""
    when = f'<td class="small muted when">{escape(short_day(c["at"]))}</td>' if "at" in c else ""
    return f'<tr class="call"><td>{company(c)}{why}</td>{sure}{size}{when}</tr>'


def _calls(which: str, calls: list[dict]) -> str:
    rows = "".join(call_row(c, f"/readings/{c['reading']}") for c in calls)
    empty = f'<p class="empty">No {which} call.</p>'
    return f'<section class="calls {which}">' + (f'<table class="calls">{rows}</table>' if calls else empty) + "</section>"


def _try_row(t: dict) -> str:
    return (f'<tr class="call"><td>{tag(t["what_to_do"])} <a href="/ai/readings/{t["reading"]}"><b>{escape(t["what_it_is"])}</b></a>'
            f'<span class="why clamp">First step: {escape(t["first_step"])}</span></td>'
            f'<td class="num">{pct(t["confidence"])}<small>sure</small></td>'
            f'<td class="small muted when">{escape(short_day(t["at"]))}</td></tr>')


def _alert_card(reader: str, alert: dict, bar: float) -> str:
    if reader == "investment":
        what = "".join(f'<div>{company(c)} · {pct(c["probability"])} sure · {escape(IMPACT.get(c.get("size"), ""))} impact</div>'
                       for c in strong(alert, bar))
        href, who, step = f"/readings/{alert['reading']}", "For PMs", ""
    else:
        what = f'<div>{tag(alert["what_to_do"])} <b>{escape(alert["what_it_is"])}</b> · {pct(alert["confidence"])} sure</div>'
        href, who = f"/ai/readings/{alert['reading']}", "For devs"
        step = f'<p class="small">First step: {escape(alert["first_step"])}</p>'
    return (f'<div class="card alert"><div class="who">{who}</div>{what}<div class="head">{escape(alert["line"])}</div>'
            f'{step}<a href="{escape(href)}">Why →</a></div>')


def _act_now(d: dict) -> str:
    run, alerts = d["run"], d["alerts"]
    body = ['<section class="act"><h2>Act now</h2>']
    body += [_alert_card(reader, x, d["bar"]) for reader in TEAMS for x in alerts[reader]]
    if run["alerts"] is None:
        body.append(f'<p class="empty">No brief yet. The day\'s run is {escape(run["status"])}.</p>')
    elif run["ai_alerts"] is None:
        said = f"is {run['ai_status']}" if run["ai_status"] else "has not happened yet"
        body.append(f'<p class="empty">The developers\' run {escape(said)}.</p>')
    if not alerts["investment"] and not alerts["ai"] and run["alerts"] is not None:
        body.append('<p class="empty">No alert. Nothing to act on this day.</p>')
    body.append(f'<p class="small muted">An alert is a call at least {pct(d["bar"])} sure, with a big impact, that the'
                " market has not priced yet; or for the developers, something worth adopting or trying now.</p></section>")
    return "".join(body)


def board_page(d: dict) -> str:
    run, simulation = d["run"], d["simulation"]
    arrows = [a(f"/day/{d['before']}", "‹") if d["before"] else "", f"<h1>{escape(day_name(run['at']))}</h1>",
              a(f"/day/{d['after']}", "›") if d["after"] else ""]
    body = []
    if simulation:
        body.append(f'<div class="crumbs">{a("/sims", "Simulations")} › '
                    f'{a(f"/sim/{simulation['id']}", simulation["title"] or f"Simulation {simulation['id']}")}'
                    " · as the system would have seen it that day</div>")
    window = f"Each company's newest call from the last {d['days']} days."
    body += [f'<div class="dayhead">{"".join(arrows)}</div>',
             f'<p class="sub">The run of {run["at"]:%H:%M} UTC</p>', _act_now(d), '<div class="grid2">',
             f'<section class="team inv"><h2>For PMs: Buy and sell</h2><p class="small muted">{window}</p>',
             "<h3>Buy</h3>", _calls("buy", d["calls"]["buy"]), "<h3>Sell</h3>", _calls("sell", d["calls"]["sell"]),
             "</section>",
             f'<section class="team ai"><h2>For devs: Adopt and try</h2><p class="small muted">From the last {d["days"]} days.</p>',
             f'<table class="calls">{"".join(_try_row(t) for t in d["tries"])}</table>' if d["tries"]
             else '<p class="empty">Nothing to adopt or try.</p>', "</section></div>"]
    return page(day_name(run["at"]), body, active="/sims" if simulation else "/", heading=False)


def empty_page() -> str:
    return page("Today", ['<p class="empty">No live day yet. The day\'s run writes its first brief at its hour.</p>',
                          f'<p>{a("/sims", "Run a simulation of past days →")}</p>'], active="/")


def _alert_chips(alerts: list[dict], reader: str, bar: float) -> str:
    if reader == "investment":
        return "".join(f'<div>{company(c)}</div>' for x in alerts for c in strong(x, bar))
    return "".join(f'<div>{tag(x["what_to_do"])} {escape(x["what_it_is"])}</div>' for x in alerts)


def days_page(d: dict, bar: float) -> str:
    record = " · ".join(f"{who}: {escape(app_page._precision_line(d['precision'][reader]))}"
                        for reader, who in (("investment", "PMs"), ("ai", "Devs")))
    body = [f'<p class="sub">Your marks on the alerts so far. {record}</p>']
    if not d["days"]:
        body.append('<p class="empty">No live day yet.</p>')
    else:
        body.append("<table><tr><th>Day</th><th>For PMs</th><th>For devs</th></tr>")
        for r in d["days"]:
            pms = _alert_chips(r["alerts"], "investment", bar) or '<span class="muted">No alert</span>'
            devs = _alert_chips(r["ai_alerts"], "ai", bar) or '<span class="muted">No alert</span>'
            calls = plural(r["calls"], "call")
            body.append(f"<tr><td>{a(f'/day/{r['run']}', short_day(r['at']))}</td>"
                        f'<td>{pms}<div class="small muted">{calls}</div></td>'
                        f'<td>{devs}<div class="small muted">{r["tries"]} to adopt or try</div></td></tr>')
        body.append("</table>")
    return page("Past days", body, active="/days")
