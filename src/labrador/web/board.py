"""A day's two reports, the page to read: the PM report, then the dev report. Each team's agent writes its report
last in its run: a headline, its stories in order, each told for its reader on a reading of the run, and the threads
to watch. The highlights come first. A PM's story shows its calls, a developer's its to-do and first step, and each
its sources, linked to where they were published. A day is one run of the day, live or of a simulation.

The past days list each live day with both headlines and highlights. A live day with a highlight was mailed."""

import re
from html import escape
from urllib.parse import urlsplit

from labrador.core import db
from labrador.web.ui import IMPACT, a, day_name, page, pct, short_day, tag

TEAMS = {"pm": ("brief", "reading"), "dev": ("ai_brief", "ai_reading")}
TEAM_NAMES = {"pm": "For PMs", "dev": "For devs"}
# How a source is named after who published it, by the connector that brought it.
KINDS = {"x": "on X", "openalex": "paper", "github": "on GitHub", "huggingface": "on Hugging Face"}
# Among calls as sure, the biggest first.
SIZE_ORDER = {"large": 0, "some": 1, "small": 2}


# The data.

def newest_live(dsn) -> int | None:
    with db.connect(dsn) as conn:
        found = conn.execute("SELECT id FROM day_run WHERE simulation_id IS NULL ORDER BY at DESC, id DESC LIMIT 1").fetchone()
    return found and found["id"]


def calls(companies) -> list[dict]:
    """The companies a reading makes a call on, up or down with how sure: the surest and biggest first."""
    called = [c for c in companies or [] if c.get("direction") in ("up", "down") and c.get("probability") is not None]
    return sorted(called, key=lambda c: (-float(c["probability"]), SIZE_ORDER.get(c.get("size"), 3), c["name"]))


def _sources(conn, claims) -> list[dict]:
    """Where a reading's facts were published, each once, oldest first: what it is, who published it, when, and where."""
    items = sorted({c["source"]["item"] for c in claims or [] if "item" in (c.get("source") or {})})
    filings = sorted({c["source"]["source"] for c in claims or [] if "source" in (c.get("source") or {})})
    found = conn.execute(
        "SELECT i.address, left(coalesce(nullif(i.title, ''), i.text), 120) AS what,"
        " coalesce(t.at, i.published_at, i.first_seen_at) AS at, w.who, w.connector"
        " FROM item i LEFT JOIN item_time t ON t.item_id = i.id"
        " LEFT JOIN LATERAL (SELECT coalesce(o.name, p.name) AS who, c.connector FROM sighting s"
        "  JOIN channel c ON c.id = s.channel_id LEFT JOIN org o ON o.id = c.org_id LEFT JOIN person p ON p.id = c.person_id"
        "  WHERE s.item_id = i.id ORDER BY s.seen_at LIMIT 1) w ON true WHERE i.id = ANY(%s)", (items,)).fetchall()
    found += conn.execute(
        "SELECT address, title AS what, public_at AS at, 'SEC filing' AS who, 'sec' AS connector,"
        " record->>'form' AS form, record->>'file' AS file FROM source WHERE id = ANY(%s)", (filings,)).fetchall()
    for f in found:
        if f["connector"] == "sec" and f["form"]:
            f["what"] = _filing(f["form"], f["file"] or "")
    return sorted(found, key=lambda s: s["at"])


def _filing(form: str, file: str) -> str:
    """A filing as a reader names it: its form, after the company's ticker when its file is named by it, such as
    nvda-20260726.htm."""
    ticker = re.fullmatch(r"([a-z]{1,5})-\d{8}\.htm", file)
    return f"{ticker[1].upper()} {form}" if ticker else form


def _titles(conn, run_id: int, threads) -> dict:
    """Each thread's title as of the run."""
    return {r["thread_id"]: r["title"] for r in conn.execute(
        "SELECT DISTINCT ON (thread_id) thread_id, title FROM thread_state WHERE thread_id = ANY(%s) AND run_id <= %s"
        " ORDER BY thread_id, run_id DESC, id DESC", (sorted(threads), run_id))}


def _counts(team: str, r: dict, settings) -> bool:
    """Whether a reading of a brief from before the reports is a story: for a PM it moves a listed company, for a
    developer it has something to do."""
    if team == "pm":
        return any(float(c["probability"]) >= settings.report_call_probability for c in calls(r["companies"]))
    return r["what_to_do"] != "nothing"


def report(conn, run_id: int, team: str, settings) -> dict | None:
    """A team's report of a run, each story with its reading and its sources, the highlights first. A brief from
    before the reports is told from its readings: its alerts are the highlights, and each reading that would be a
    story now is one."""
    briefs, readings = TEAMS[team]
    brief = conn.execute(f"SELECT headline, stories, watching, alerts FROM {briefs} WHERE run_id = %s", (run_id,)).fetchone()
    if brief is None:
        return None
    rows = {r["id"]: r for r in conn.execute(f"SELECT * FROM {readings} WHERE run_id = %s", (run_id,))}
    stories = brief["stories"]
    if stories is None:
        highlighted = {e["reading"]: e["line"] for e in brief["alerts"] or []}
        titles = _titles(conn, run_id, {r["thread_id"] for r in rows.values()})
        ordered = sorted((r for r in rows.values() if r["id"] in highlighted or _counts(team, r, settings)),
                         key=lambda r: (-float(r["confidence"] or 0), r["id"]))
        stories = [{"reading": r["id"], "title": highlighted.get(r["id"]) or titles.get(r["thread_id"]) or "A thread",
                    "text": r["what_changed"], "highlight": r["id"] in highlighted} for r in ordered]
    stories = [s for s in stories if s["highlight"]] + [s for s in stories if not s["highlight"]]
    told = [s | {"r": rows[s["reading"]], "sources": _sources(conn, rows[s["reading"]]["claims"])}
            for s in stories if s["reading"] in rows]
    watching = brief["watching"] or []
    titles = _titles(conn, run_id, {w["thread"] for w in watching})
    return {"headline": brief["headline"], "stories": told,
            "watching": [w | {"title": titles.get(w["thread"])} for w in watching]}


def data(dsn, run_id: int, settings) -> dict | None:
    with db.connect(dsn) as conn:
        run = conn.execute(
            "SELECT r.id AS run, r.at, r.status, r.simulation_id AS simulation,"
            " (SELECT status FROM ai_session WHERE run_id = r.id ORDER BY id DESC LIMIT 1) AS ai_status"
            " FROM day_run r WHERE r.id = %s", (run_id,)).fetchone()
        if run is None:
            return None
        scope, at = run["simulation"], run["at"]
        before, after = (conn.execute(
            f"SELECT id FROM day_run WHERE simulation_id IS NOT DISTINCT FROM %s AND at {way} %s"
            f" ORDER BY at {order} LIMIT 1", (scope, at)).fetchone() for way, order in (("<", "DESC"), (">", "ASC")))
        simulation = conn.execute("SELECT id, title FROM simulation WHERE id = %s", (scope,)).fetchone() if scope else None
        reports = {team: report(conn, run_id, team, settings) for team in TEAMS}
    return {"run": run, "reports": reports, "before": before and before["id"], "after": after and after["id"],
            "simulation": simulation}


# What the past days and a simulation's days show of each day.
SUMMARY = ("b.headline, coalesce(b.alerts, '[]') AS alerts, x.headline AS ai_headline,"
           " coalesce(x.alerts, '[]') AS ai_alerts")


def days(dsn) -> list[dict]:
    """Each live day, newest first, with both teams' headlines and highlights."""
    with db.connect(dsn) as conn:
        return conn.execute(
            f"SELECT r.id AS run, r.at, r.status, {SUMMARY} FROM day_run r LEFT JOIN brief b ON b.run_id = r.id"
            " LEFT JOIN ai_brief x ON x.run_id = r.id WHERE r.simulation_id IS NULL ORDER BY r.at DESC").fetchall()


# The parts of a page.

def _host(address: str) -> str:
    return urlsplit(address).hostname or address


def _source(s: dict, year: int) -> str:
    """A source as a reader sees it. Its date has its year when the day's year is another, so last year's filing on a
    day reads as before it."""
    who = " ".join(w for w in (s["who"] or _host(s["address"]), KINDS.get(s["connector"], "")) if w)
    what = " ".join((s["what"] or "").split()) or who
    link = (f'<a href="{escape(s["address"])}">{escape(what)}</a>' if s["address"].startswith(("https://", "http://"))
            else escape(what))
    when = f", {escape(short_day(s['at']) if s['at'].year == year else day_name(s['at']))}" if s["at"] else ""
    return f'<li>{link} <span class="muted">· {escape(who)}{when}</span></li>'


def _call(c: dict) -> str:
    held = ' <span class="held">★ held by the fund</span>' if c.get("holding") else ""
    impact = IMPACT.get(c.get("size"), c.get("size") or "")
    return (f'<li>{tag(c["direction"])} <b class="ticker">{escape(c.get("ticker") or "")}</b>'
            f' <span class="name">{escape(c["name"])}</span>{held}'
            f' <span class="muted">· {pct(c["probability"])} sure, {escape(impact)} impact</span></li>')


def _story(team: str, s: dict, year: int) -> str:
    r = s["r"]
    if team == "pm":
        called = calls(r["companies"])
        doing = f'<ul class="calls">{"".join(_call(c) for c in called)}</ul>' if called else ""
    else:
        doing = (f'<p class="todo">{tag(r["what_to_do"])} <span class="muted">{pct(r["confidence"])} sure</span></p>'
                 f'<p class="step">First step: {escape(r["first_step"])}</p>' if r["what_to_do"] in ("adopt", "try")
                 else f'<p class="todo">{tag(r["what_to_do"])}</p>')
    sources = f'<ul class="sources">{"".join(_source(x, year) for x in s["sources"])}</ul>' if s["sources"] else ""
    flag = '<p class="flag">Highlight</p>' if s["highlight"] else ""
    return (f'<section class="story{" highlight" if s["highlight"] else ""}">{flag}<h3>{escape(s["title"])}</h3>'
            f'<p>{escape(s["text"])}</p>{doing}{sources}</section>')


# What a team's page says when it has no report, by the state of its run.
NO_REPORT = {"running": "No report yet. The run is running.", "waiting": "No report yet. The dev run follows the PM run.",
             "none": "No dev report for this day."}


def _report(team: str, rep: dict | None, status: str | None, year: int) -> str:
    if rep is None:
        said = NO_REPORT.get(status or "running", f"No report for this day. The run ended: {status}.")
        body = f'<p class="empty">{escape(said)}</p>'
    else:
        headline = f'<p class="headline">{escape(rep["headline"])}</p>' if rep["headline"] else ""
        stories = "".join(_story(team, s, year) for s in rep["stories"]) or '<p class="empty">Nothing to tell this day.</p>'
        watching = ('<h4>Watching</h4><ul class="watching">' + "".join(
            f'<li>{f"<b>{escape(w["title"])}</b>: " if w["title"] else ""}{escape(w["line"])}</li>' for w in rep["watching"])
            + "</ul>") if rep["watching"] else ""
        body = headline + stories + watching
    return f'<article class="report {team}"><h2>{TEAM_NAMES[team]}</h2>{body}</article>'


def day_page(d: dict) -> str:
    run, sim = d["run"], d["simulation"]
    crumbs = (f'<div class="crumbs">{a("/sims", "Simulations")} · {a(f"/sim/{sim["id"]}", sim["title"] or f"Simulation {sim["id"]}")}'
              "</div>") if sim else ""
    before = a(f"/day/{d['before']}", "←") if d["before"] else ""
    after = a(f"/day/{d['after']}", "→") if d["after"] else ""
    head = f'<div class="dayhead">{before}<h1>{escape(day_name(run["at"]))}</h1>{after}</div>'
    # The dev run follows the PM run, and never starts when that one did not finish.
    dev_status = run["ai_status"] or {"running": "waiting", "finished": "none"}.get(run["status"], run["status"])
    reports = ('<div class="reports">' + _report("pm", d["reports"]["pm"], run["status"], run["at"].year)
               + _report("dev", d["reports"]["dev"], dev_status, run["at"].year) + "</div>")
    return page(day_name(run["at"]), [crumbs, head, reports], active="/sims" if sim else "/", heading=False)


def today_page(last: dict | None, settings) -> str:
    """Today before its reports are written: when they come, and the last day that has them."""
    none = "" if last else "No live day yet. "
    body = [f'<p class="empty">{none}Today\'s reports are written at {settings.day_run_hour}:00 UTC.</p>']
    if last:
        body.append(f"<p>{a(f'/day/{last['run']['run']}', f'The last day: {day_name(last['run']['at'])} →')}</p>")
    else:
        body.append(f"<p>{a('/sims', 'See the simulations of past days →')}</p>")
    return page("Today", body, active="/")


def _summary(headline, highlights) -> str:
    lines = [f'<div class="hl">Highlight: {escape(h["line"])}</div>' for h in highlights]
    return (f"<div>{escape(headline)}</div>" if headline else "") + "".join(lines) or '<span class="muted">No report</span>'


def day_cells(r: dict, live: bool = True) -> str:
    """A day's two reports in a line each, and whether its highlights were mailed, or would be on a live day."""
    said = "Its highlights were emailed" if live else "A live day like it emails its highlights"
    mailed = f'<span title="{said}">✉</span>' if r["alerts"] or r["ai_alerts"] else ""
    return (f"<td>{_summary(r['headline'], r['alerts'])}</td><td>{_summary(r['ai_headline'], r['ai_alerts'])}</td>"
            f'<td class="mail">{mailed}</td>')


def days_page(rows: list[dict]) -> str:
    if not rows:
        return page("Past days", ['<p class="empty">No live day yet.</p>'], active="/days")
    body = ["<table><tr><th>Day</th><th>For PMs</th><th>For devs</th><th>Email</th></tr>"]
    for r in rows:
        body.append(f"<tr><td>{a(f'/day/{r['run']}', short_day(r['at']))}</td>{day_cells(r)}</tr>")
    body.append("</table>")
    return page("Past days", body, active="/days")
