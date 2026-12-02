"""The app: the reader's front page, the AI team's brief and readings, the register, and the marks on alerts.

The front page leads with each team's alerts, then its brief, then its open threads, for live or for one
simulation. A reader marks an alert useful, not useful, late or a repeat. Each mark is a row, and the marks are
the only thing the site writes: a GET form behind the password, with a token made from the password for that alert,
refused from any other origin. Text from a source is always escaped, and only an http or https address becomes a
link. The same data is JSON under /api/."""

import hashlib
import hmac
import re
from datetime import datetime, timezone
from html import escape
from urllib.parse import parse_qs

from labrador.insights_page import (
    STYLE, TITLE, _a, _connect, _cost, _out, _when, as_json, reading as investment_reading, reading_page,
    thread as investment_thread, thread_page)

MARKS = ("useful", "not useful", "late", "repeat")
READERS = {"investment": ("the investment team", "reading", "/readings/"), "ai": ("the AI team", "ai_reading", "/ai/readings/")}
# A thread's state now: its newest row.
NOW = "(SELECT s.{} FROM thread_state s WHERE s.thread_id = {} ORDER BY s.id DESC LIMIT 1)"


# The data.

def simulations(conn) -> list[dict]:
    return conn.execute("SELECT id AS simulation, starts_on, ends_on FROM simulation ORDER BY id DESC").fetchall()


def _alerts(conn, reader: str, run_id: int, entries: list[dict]) -> list[dict]:
    table = READERS[reader][1]
    out = []
    for entry in entries:
        found = conn.execute(
            f"SELECT x.id AS reading, x.thread_id AS thread, x.alert_why, x.confidence, x.what_changed,"
            f" {TITLE.format('x.thread_id', 'r.at')} AS title"
            + (", x.companies" if reader == "investment" else ", x.what_it_is, x.what_to_do, x.first_step")
            + f" FROM {table} x JOIN day_run r ON r.id = x.run_id WHERE x.id = %s AND x.run_id = %s",
            (entry["reading"], run_id)).fetchone()
        if found:
            out.append(found | {"line": entry["line"], "marks": _marks_of(conn, reader, found["reading"])})
    return out


def _marks_of(conn, reader: str, reading_id: int) -> list[str]:
    column = "reading_id" if reader == "investment" else "ai_reading_id"
    return [r["mark"] for r in conn.execute(f"SELECT mark FROM mark WHERE {column} = %s ORDER BY id", (reading_id,))]


def _team(conn, reader: str, scope: int | None) -> dict:
    """One team's newest brief in the scope, its open threads, and its past briefs by day."""
    briefs = "brief" if reader == "investment" else "ai_brief"
    runs = conn.execute(
        f"SELECT r.id AS run, r.at, jsonb_array_length(b.alerts) AS alerts FROM day_run r JOIN {briefs} b"
        " ON b.run_id = r.id WHERE r.simulation_id IS NOT DISTINCT FROM %s ORDER BY r.at DESC", (scope,)).fetchall()
    newest = None
    if runs:
        brief = conn.execute(f"SELECT alerts, moved, closed, could_not FROM {briefs} WHERE run_id = %s",
                             (runs[0]["run"],)).fetchone()
        at = runs[0]["at"]
        for entry in brief["moved"] + brief["closed"]:
            entry["title"] = conn.execute(f"SELECT {TITLE.format('%s', '%s')} AS t", (entry["thread"], at)).fetchone()["t"]
        newest = {"run": runs[0]["run"], "at": at, "alerts": _alerts(conn, reader, runs[0]["run"], brief["alerts"]),
                  "moved": brief["moved"], "closed": brief["closed"], "could_not": brief["could_not"]}
    threads = conn.execute(
        f"SELECT t.id AS thread, {NOW.format('title', 't.id')} AS title, {NOW.format('summary', 't.id')} AS summary"
        f" FROM thread t WHERE t.reader = %s AND t.simulation_id IS NOT DISTINCT FROM %s"
        f" AND {NOW.format('state', 't.id')} = 'open' ORDER BY t.id DESC", (reader, scope)).fetchall()
    return {"newest": newest, "open": threads, "briefs": runs, "precision": precision(conn, reader)}


def precision(conn, reader: str) -> dict:
    """Of the alerts a reader marked, how many were useful, by each alert's newest mark."""
    column = "reading_id" if reader == "investment" else "ai_reading_id"
    counts = {r["mark"]: r["count"] for r in conn.execute(
        f"SELECT m.mark, count(*) FROM (SELECT DISTINCT ON ({column}) {column}, mark FROM mark"
        f" WHERE {column} IS NOT NULL ORDER BY {column}, id DESC) m GROUP BY m.mark")}
    marked = sum(counts.values())
    return {"marked": marked, **{m: counts.get(m, 0) for m in MARKS},
            "precision": round(counts.get("useful", 0) / marked, 3) if marked else None}


def front(dsn, scope: int | None) -> dict:
    with _connect(dsn) as conn:
        return {"simulation": scope, "simulations": simulations(conn),
                "investment": _team(conn, "investment", scope), "ai": _team(conn, "ai", scope)}


def ai_brief(dsn, run_id: int) -> dict | None:
    with _connect(dsn) as conn:
        found = conn.execute("SELECT id AS run, simulation_id AS simulation, at FROM day_run WHERE id = %s",
                             (run_id,)).fetchone()
        if not found:
            return None
        brief = conn.execute("SELECT alerts, moved, closed, instructions, could_not FROM ai_brief WHERE run_id = %s",
                             (run_id,)).fetchone()
        session = conn.execute("SELECT status, list_cost AS cost, note FROM ai_session WHERE run_id = %s"
                               " ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
        if brief:
            for entry in brief["moved"] + brief["closed"]:
                entry["title"] = conn.execute(f"SELECT {TITLE.format('%s', '%s')} AS t",
                                              (entry["thread"], found["at"])).fetchone()["t"]
            brief["alerts"] = _alerts(conn, "ai", run_id, brief["alerts"])
        readings = conn.execute(
            f"SELECT x.id AS reading, x.thread_id AS thread, {TITLE.format('x.thread_id', '%s')} AS title, x.kind,"
            " x.what_it_is, x.what_to_do, x.confidence, x.alert FROM ai_reading x WHERE x.run_id = %s ORDER BY x.id",
            (found["at"], run_id)).fetchall()
    return found | {"session": session, "brief": brief, "readings": readings}


def ai_reading(dsn, reading_id: int) -> dict | None:
    with _connect(dsn) as conn:
        found = conn.execute(
            f"SELECT x.id AS reading, x.run_id AS run, r.at, x.thread_id AS thread, {TITLE.format('x.thread_id', 'r.at')}"
            " AS title, x.agent, x.kind, x.what_it_is, x.made_by, x.what_changed, x.shown_by, x.evidence,"
            " x.platform_part, x.for_platform, x.what_to_do, x.first_step, x.claims, x.objection, x.confidence,"
            " x.alert, x.alert_why, x.written_at FROM ai_reading x JOIN day_run r ON r.id = x.run_id WHERE x.id = %s",
            (reading_id,)).fetchone()
        if found:
            found["marks"] = _marks_of(conn, "ai", reading_id)
    return found


def ai_thread(dsn, thread_id: int) -> dict | None:
    """An AI team thread: the investment thread's page data, with the AI team's readings."""
    data = investment_thread(dsn, thread_id)
    if data is None:
        return None
    with _connect(dsn) as conn:
        data["readings"] = conn.execute(
            "SELECT x.id AS reading, x.run_id AS run, r.at, x.agent, x.alert, x.confidence FROM ai_reading x"
            " JOIN day_run r ON r.id = x.run_id WHERE x.thread_id = %s ORDER BY x.id", (thread_id,)).fetchall()
    return data


def register(dsn) -> dict:
    with _connect(dsn) as conn:
        orgs = conn.execute(
            "SELECT o.id AS org, o.name, o.kind, (SELECT count(*) FROM channel c WHERE c.org_id = o.id) AS channels,"
            " (SELECT count(DISTINCT a.person_id) FROM affiliation a WHERE a.org_id = o.id) AS people"
            " FROM org o ORDER BY o.kind, o.name").fetchall()
        people = conn.execute(
            "SELECT p.id AS person, p.name, (SELECT count(*) FROM channel c WHERE c.person_id = p.id) AS channels,"
            " (SELECT string_agg(o.name, ', ' ORDER BY o.name) FROM affiliation a JOIN org o ON o.id = a.org_id"
            "  WHERE a.person_id = p.id AND a.until_date IS NULL) AS now_at"
            " FROM person p ORDER BY p.name").fetchall()
    return {"orgs": orgs, "people": people}


def _owner(conn, column: str, owner_id: int, recent: int) -> dict:
    channels = conn.execute(
        f"SELECT id AS channel, connector, address, via, paused FROM channel WHERE {column} = %s ORDER BY connector, address",
        (owner_id,)).fetchall()
    items = conn.execute(
        "SELECT i.id AS item, i.title, coalesce(t.at, i.published_at, i.first_seen_at) AS time, c.connector"
        " FROM item i LEFT JOIN item_time t ON t.item_id = i.id"
        " JOIN LATERAL (SELECT s.channel_id FROM sighting s WHERE s.item_id = i.id ORDER BY s.seen_at, s.channel_id"
        "               LIMIT 1) first ON true JOIN channel c ON c.id = first.channel_id"
        f" WHERE c.{column} = %s ORDER BY coalesce(t.at, i.published_at, i.first_seen_at) DESC NULLS LAST, i.id DESC"
        " LIMIT %s", (owner_id, recent)).fetchall()
    return {"channels": channels, "items": items}


def org(dsn, org_id: int, recent: int = 20) -> dict | None:
    with _connect(dsn) as conn:
        found = conn.execute("SELECT id AS org, name, kind FROM org WHERE id = %s", (org_id,)).fetchone()
        if not found:
            return None
        people = conn.execute(
            "SELECT p.id AS person, p.name, a.from_date, a.until_date FROM affiliation a JOIN person p ON p.id = a.person_id"
            " WHERE a.org_id = %s ORDER BY a.until_date NULLS FIRST, p.name", (org_id,)).fetchall()
        return found | {"people": people} | _owner(conn, "org_id", org_id, recent)


def person(dsn, person_id: int, recent: int = 20) -> dict | None:
    with _connect(dsn) as conn:
        found = conn.execute("SELECT id AS person, name FROM person WHERE id = %s", (person_id,)).fetchone()
        if not found:
            return None
        ties = conn.execute(
            "SELECT o.id AS org, o.name, a.from_date, a.until_date FROM affiliation a JOIN org o ON o.id = a.org_id"
            " WHERE a.person_id = %s ORDER BY a.from_date NULLS FIRST", (person_id,)).fetchall()
        return found | {"ties": ties} | _owner(conn, "person_id", person_id, recent)


# The marks.

def token(password: str, reader: str, reading_id: int) -> str:
    """The token a mark's form carries: only a page served behind the password can know it."""
    return hmac.new(password.encode(), f"mark {reader} {reading_id}".encode(), hashlib.sha256).hexdigest()[:32]


def mark(dsn, password: str, body: bytes, headers) -> tuple[int, str]:
    """Store one mark from a form. Returns the status and, for 303, where to go back; else why it was refused."""
    site = headers.get("Sec-Fetch-Site")
    origin = headers.get("Origin")
    if site not in (None, "same-origin") or (origin and re.sub(r"^https?://", "", origin) != headers.get("Host")):
        return 403, "A mark comes only from this site's own pages."
    fields = {name: values[0] for name, values in parse_qs(body.decode(errors="replace")).items()}
    reader, given, kind = fields.get("reader"), fields.get("reading", ""), fields.get("mark")
    if reader not in READERS or not given.isdecimal() or len(given) > 9 or kind not in MARKS:
        return 400, "A mark names a reader, a reading and one of: " + ", ".join(MARKS) + "."
    reading_id = int(given)
    if not hmac.compare_digest(fields.get("token", ""), token(password, reader, reading_id)):
        return 403, "The mark's token does not match."
    table, column = READERS[reader][1], "reading_id" if reader == "investment" else "ai_reading_id"
    with _connect(dsn) as conn:
        if not conn.execute(f"SELECT 1 FROM {table} WHERE id = %s AND alert", (reading_id,)).fetchone():
            return 404, "There is no such alert."
        conn.execute(f"INSERT INTO mark ({column}, mark, marked_at) VALUES (%s, %s, %s)",
                     (reading_id, kind, datetime.now(timezone.utc)))
    back = fields.get("back", "/")
    # Only a path of this site, so the form can't send a reader elsewhere.
    return 303, back if re.fullmatch(r"/(?!/)[A-Za-z0-9/_-]*", back) else "/"


# The pages.

NAV = [("/", "Front page"), ("/register", "Register"), ("/day", "The days"), ("/cases", "Cases"),
       ("/contributors", "Contributors"), ("/status", "Status")]


def _page(title: str, body: list[str]) -> str:
    return "\n".join([
        "<!doctype html>",
        f'<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}form{{display:inline}}button{{margin:0 0.2em}}"
        ".alert{border:1px solid #c33;padding:0.5em 0.8em;margin:0.8em 0}</style></head><body>",
        "<p>" + " · ".join(_a(href, text) for href, text in NAV) + "</p>",
        f"<h1>{escape(title)}</h1>", *body, "</body></html>"])


def _form(password: str, reader: str, reading_id: int, back: str, marks: list[str]) -> str:
    now = f" Marked {escape(marks[-1])}." if marks else ""
    hidden = (f'<input type="hidden" name="reader" value="{reader}"><input type="hidden" name="reading" value="{reading_id}">'
              f'<input type="hidden" name="token" value="{token(password, reader, reading_id)}">'
              f'<input type="hidden" name="back" value="{escape(back)}">')
    buttons = "".join(f'<button name="mark" value="{m}">{m}</button>' for m in MARKS)
    # A GET form, which CloudFront passes as it is. The token and the check of the origin guard it as they would a POST.
    return f'<p>Mark this alert: <form method="get" action="/marks">{hidden}{buttons}</form>{now}</p>'


def _precision_line(p: dict) -> str:
    if not p["marked"]:
        return "No alert marked yet."
    return (f"Precision of alerts from the marks: {p['useful']} useful of {p['marked']} marked ({p['precision']:.0%}):"
            f" {p['not useful']} not useful, {p['late']} late, {p['repeat']} a repeat.")


def _team_html(reader: str, team: dict, password: str, back: str) -> list[str]:
    name, _, readings = READERS[reader]
    body = [f"<h2>For {name}</h2>", f"<p>{escape(_precision_line(team['precision']))}</p>"]
    newest = team["newest"]
    if not newest:
        body.append("<p>No brief yet in this scope.</p>")
    else:
        brief_link = f"/day/{newest['run']}" if reader == "investment" else f"/ai/{newest['run']}"
        body.append(f"<p>The newest brief: {_a(brief_link, f'run {newest['run']}, T {_when(newest['at'])}')}.</p>")
        body.append("<h3>Alerts</h3>")
        if not newest["alerts"]:
            body.append("<p>No alert. A day with no alert is a normal day.</p>")
        for alert in newest["alerts"]:
            what = (alert.get("what_it_is") and f"{alert['what_it_is']}: {alert['what_to_do']}. {alert['first_step']}") or ""
            body.append(
                f'<div class="alert"><p><strong>{escape(alert["line"])}</strong></p>'
                f"<p>{_a(readings + str(alert['reading']), alert['title'] or f'Reading {alert['reading']}')}"
                f", confidence {alert['confidence']:g}. {escape(what)}</p>"
                f"<p>Why it was flagged: {escape(alert['alert_why'])}</p>"
                + _form(password, reader, alert["reading"], back, alert["marks"]) + "</div>")
        def lines(heading, entries):
            body.append(f"<h3>{heading}</h3>")
            body.append("<ul>" + "".join(
                f"<li>{_a(f'/threads/{e['thread']}', e.get('title') or f'Thread {e['thread']}')}: {escape(e['line'])}</li>"
                for e in entries) + "</ul>" if entries else "<p>None.</p>")
        lines("Threads that moved", newest["moved"])
        lines("Threads closed", newest["closed"])
    body.append("<h3>Open threads</h3>")
    body.append("<ul>" + "".join(
        f"<li>{_a(f'/threads/{t['thread']}', t['title'] or f'Thread {t['thread']}')}: {escape(t['summary'] or '')}</li>"
        for t in team["open"]) + "</ul>" if team["open"] else "<p>None.</p>")
    body.append("<h3>Past briefs</h3>")
    link = (lambda r: f"/day/{r}") if reader == "investment" else (lambda r: f"/ai/{r}")
    body.append("<ul>" + "".join(
        f"<li>{_a(link(r['run']), _when(r['at']))}: {r['alerts']} alert{'s' if r['alerts'] != 1 else ''}</li>"
        for r in team["briefs"]) + "</ul>" if team["briefs"] else "<p>None.</p>")
    return body


def front_page(data, password: str) -> str:
    scope = data["simulation"]
    back = f"/sim/{scope}" if scope else "/"
    choose = [_a("/", "live")] + [_a(f"/sim/{s['simulation']}", f"simulation {s['simulation']}, {s['starts_on']} to {s['ends_on']}")
                                  for s in data["simulations"]]
    body = [f"<p>Showing {'simulation ' + str(scope) if scope else 'live'}. Choose: {' · '.join(choose)}.</p>"]
    if not scope and not data["investment"]["briefs"] and not data["ai"]["briefs"]:
        body.append("<p>No live run yet.</p>")
    body += _team_html("investment", data["investment"], password, back)
    body += _team_html("ai", data["ai"], password, back)
    return _page("Labrador: what the labs did, and what it means", body)


def ai_brief_page(data, password: str) -> str:
    session = data["session"]
    state = f"{session['status']}, {_cost(session['cost'])}" if session else "no AI session"
    body = [f"<p>{'simulation ' + str(data['simulation']) if data['simulation'] else 'live'}, {escape(state)}."
            f" The investment team's brief of the same run: {_a(f'/day/{data['run']}', f'run {data['run']}')}.</p>"]
    brief = data["brief"]
    if not brief:
        body.append("<p>No brief yet.</p>")
    else:
        body.append("<h2>Alerts</h2>")
        if not brief["alerts"]:
            body.append("<p>None.</p>")
        for alert in brief["alerts"]:
            body.append(f'<div class="alert"><p><strong>{escape(alert["line"])}</strong></p>'
                        f"<p>{_a(f'/ai/readings/{alert['reading']}', alert['title'] or f'Reading {alert['reading']}')}."
                        f" Why it was flagged: {escape(alert['alert_why'])}</p>"
                        + _form(password, "ai", alert["reading"], f"/ai/{data['run']}", alert["marks"]) + "</div>")
        for heading, key in (("Threads that moved", "moved"), ("Threads closed", "closed")):
            body.append(f"<h2>{heading}</h2>")
            body.append("<ul>" + "".join(
                f"<li>{_a(f'/threads/{e['thread']}', e.get('title') or f'Thread {e['thread']}')}: {escape(e['line'])}</li>"
                for e in brief[key]) + "</ul>" if brief[key] else "<p>None.</p>")
        body.append("<h2>Items that carried instructions for an AI agent</h2>")
        body.append("<ul>" + "".join(f"<li>{_a(f'/items/{e['item']}', f'Item {e['item']}')}: {escape(e['what'])}</li>"
                                     for e in brief["instructions"]) + "</ul>" if brief["instructions"] else "<p>None.</p>")
        body += ["<h2>What it could not do</h2>", f"<p>{escape(brief['could_not'])}</p>"]
    body.append("<h2>Readings</h2>")
    body.append("<ul>" + "".join(
        f"<li>{_a(f'/ai/readings/{r['reading']}', f'Reading {r['reading']}')}{' (alert)' if r['alert'] else ''},"
        f" {_a(f'/threads/{r['thread']}', r['title'] or f'Thread {r['thread']}')}: {escape(r['what_it_is'])},"
        f" {escape(r['kind'])}, {escape(r['what_to_do'])}, confidence {r['confidence']:g}</li>"
        for r in data["readings"]) + "</ul>" if data["readings"] else "<p>No reading.</p>")
    return _page(f"The AI team's brief, run {data['run']}, T {_when(data['at'])}", body)


def ai_reading_page(data, password: str) -> str:
    body = [f"<p>{_a(f'/threads/{data['thread']}', data['title'] or f'Thread {data['thread']}')},"
            f" {_a(f'/ai/{data['run']}', f'run {data['run']}')}, T {_when(data['at'])}, by the {escape(data['agent'])}.</p>"]
    if data["alert"]:
        body.append(f'<div class="alert"><p>An alert. Why it was flagged: {escape(data["alert_why"])}</p>'
                    + _form(password, "ai", data["reading"], f"/ai/readings/{data['reading']}", data["marks"]) + "</div>")
    body += [
        "<h2>What it is</h2>", f"<p>{escape(data['what_it_is'])}, a {escape(data['kind'])}, by {escape(data['made_by'])}.</p>",
        "<h2>What changed</h2>", f"<p>{escape(data['what_changed'])} Shown by {_a(f'/items/{data['shown_by']}', f'item {data['shown_by']}')}.</p>",
        "<h2>Evidence</h2>", f"<p>{escape(data['evidence'])}</p>",
        "<h2>For our platform</h2>", f"<p>{escape(data['platform_part'])}: {escape(data['for_platform'])}</p>",
        "<h2>What to do</h2>", f"<p>{escape(data['what_to_do'])}. {escape(data['first_step'])}</p>",
        "<h2>Claims</h2><ol>"]
    for claim in data["claims"]:
        kind, number = next(iter(claim["source"].items()))
        where = _a(f"/items/{number}", f"item {number}") if kind == "item" else _a(f"/sources/{number}", f"filing {number}")
        body.append(f"<li><p>{escape(claim['sentence'])}</p><blockquote>{escape(claim['quote'])}</blockquote>"
                    f"<p>From {where}.</p></li>")
    body += ["</ol>", "<h2>Strongest objection</h2>", f"<p>{escape(data['objection'])}</p>",
             "<h2>Confidence</h2>", f"<p>{data['confidence']:g}</p>",
             "<h2>Alert</h2>", f"<p>{'Yes' if data['alert'] else 'No'}. {escape(data['alert_why'])}</p>"]
    return _page(f"AI team reading {data['reading']}", body)


def register_page(data) -> str:
    body = ["<h2>Labs and organisations</h2><table><tr><th>Name</th><th>Kind</th><th>Channels</th><th>People</th></tr>"]
    body += [f"<tr><td>{_a(f'/orgs/{o['org']}', o['name'])}</td><td>{escape(o['kind'])}</td><td>{o['channels']}</td>"
             f"<td>{o['people']}</td></tr>" for o in data["orgs"]]
    body.append("</table><h2>People</h2><table><tr><th>Name</th><th>Now at</th><th>Channels</th></tr>")
    body += [f"<tr><td>{_a(f'/people/{p['person']}', p['name'])}</td><td>{escape(p['now_at'] or '')}</td>"
             f"<td>{p['channels']}</td></tr>" for p in data["people"]]
    body.append("</table>")
    return _page("The register", body)


def _owner_html(data) -> list[str]:
    body = ["<h2>Channels</h2><ul>" + "".join(
        f"<li>{escape(c['connector'])}{' by ' + escape(c['via']) if c['via'] else ''}: {_out(c['address'])}"
        f"{' (paused)' if c['paused'] else ''}</li>" for c in data["channels"]) + "</ul>"]
    body.append("<h2>Recent items</h2>")
    body.append("<ul>" + "".join(
        f"<li>{_when(i['time'])}, {escape(i['connector'])}: {_a(f'/items/{i['item']}', i['title'] or f'Item {i['item']}')}</li>"
        for i in data["items"]) + "</ul>" if data["items"] else "<p>None.</p>")
    if data.get("contributions") is not None:
        body.append(data["contributions"])
    return body


def _tie(t) -> str:
    when = f"{t['from_date'] or 'before'} to {t['until_date'] or 'now'}"
    return f"{when}"


def org_page(data) -> str:
    body = [f"<p>A {escape(data['kind'])}.</p>", "<h2>People</h2>"]
    body.append("<ul>" + "".join(f"<li>{_a(f'/people/{p['person']}', p['name'])}, {escape(_tie(p))}</li>"
                                 for p in data["people"]) + "</ul>" if data["people"] else "<p>None in the register.</p>")
    return _page(data["name"], body + _owner_html(data))


def person_page(data) -> str:
    body = ["<h2>Ties</h2>"]
    body.append("<ul>" + "".join(f"<li>{_a(f'/orgs/{t['org']}', t['name'])}, {escape(_tie(t))}</li>"
                                 for t in data["ties"]) + "</ul>" if data["ties"] else "<p>None in the register.</p>")
    return _page(data["name"], body + _owner_html(data))


def answer(dsn, path: str, password: str) -> tuple[str, str] | None:
    """The kind and body that answer a path of the app, or None to leave it to the other pages."""
    html = "text/html; charset=utf-8"
    found = re.fullmatch(r"/(api/)?(?:(sim|ai|ai/readings|threads|readings|orgs|people|day)/(\d{1,9})|(register|contributors))?", path)
    if not found:
        return None
    api, kind, number, named = found.groups()
    if kind is None and named is None:
        data = front(dsn, None)
        return ("application/json", as_json(data)) if api else (html, front_page(data, password))
    if named == "contributors":
        data = contributors_data(dsn)
        return ("application/json", as_json(data)) if api else (html, contributors_page(data))
    if named == "register":
        data = register(dsn)
        return ("application/json", as_json(data)) if api else (html, register_page(data))
    number = int(number)
    if kind == "sim":
        data = front(dsn, number)
        return ("application/json", as_json(data)) if api else (html, front_page(data, password))
    if kind == "ai":
        data = ai_brief(dsn, number)
        return None if data is None else ("application/json", as_json(data)) if api else (html, ai_brief_page(data, password))
    if kind == "ai/readings":
        data = ai_reading(dsn, number)
        return None if data is None else ("application/json", as_json(data)) if api else (html, ai_reading_page(data, password))
    if kind == "day":
        # The investment team's run page is step 3's; it gains a link to the AI team's brief of the same run.
        if api:
            return None
        from labrador.insights_page import answer as investment_page
        shown = investment_page(dsn, path)
        if shown is None:
            return None
        body = shown[1].replace("<h2>The brief</h2>", f"<p>{_a(f'/ai/{number}', "The AI team's brief of this run")}.</p>"
                                "<h2>The brief</h2>", 1)
        return shown[0], body
    if kind == "threads":
        # An AI team thread shows the AI team's readings. The investment team's threads are step 3's page.
        with _connect(dsn) as conn:
            mine = conn.execute("SELECT 1 FROM thread WHERE id = %s AND reader = 'ai'", (number,)).fetchone()
        if not mine:
            return None
        data = ai_thread(dsn, number)
        if api:
            return "application/json", as_json(data)
        return html, thread_page(data).replace('href="/readings/', 'href="/ai/readings/')
    if kind == "readings":
        # The investment team's reading, with the mark's form when it is an alert.
        if api:
            return None
        data = investment_reading(dsn, number)
        if data is None:
            return None
        shown = reading_page(data)
        if data["alert"]:
            with _connect(dsn) as conn:
                marks = _marks_of(conn, "investment", number)
            shown = shown.replace("<h2>What changed</h2>", '<div class="alert">' + _form(
                password, "investment", number, f"/readings/{number}", marks) + "</div><h2>What changed</h2>", 1)
        return html, shown
    if kind in ("orgs", "people"):
        data = (org if kind == "orgs" else person)(dsn, number)
        if data is None:
            return None
        mine = contributions_of(dsn, "org_id" if kind == "orgs" else "person_id", number)
        data["contributions"] = mine if api else contributions_html(mine, kind)
        return ("application/json", as_json(data)) if api else (html, (org_page if kind == "orgs" else person_page)(data))
    return None


def case_section(dsn, settings, number: int) -> str:
    """What a case's page adds after its events: each thread in any scope that holds one of its events, with the
    thread's readings and their times, and then the fact, as a record."""
    from labrador.evaluate import case_views
    with _connect(dsn) as conn:
        view = next((v for v in case_views(conn, settings)[0] if v.case["id"] == number), None)
        if view is None:
            return ""
        held = [item_id for _, _, item_id in view.events if item_id]
        threads = conn.execute(
            f"SELECT DISTINCT t.id AS thread, t.simulation_id AS simulation, t.reader,"
            f" {NOW.format('title', 't.id')} AS title FROM thread t JOIN thread_item ti ON ti.thread_id = t.id"
            " WHERE ti.item_id = ANY(%s) ORDER BY t.simulation_id NULLS FIRST, t.id", (held,)).fetchall()
        for t in threads:
            if t["reader"] == "investment":
                t["readings"] = conn.execute(
                    "SELECT x.id AS reading, r.at, x.alert, x.confidence, x.companies FROM reading x"
                    " JOIN day_run r ON r.id = x.run_id WHERE x.thread_id = %s ORDER BY r.at", (t["thread"],)).fetchall()
            else:
                t["readings"] = conn.execute(
                    "SELECT x.id AS reading, r.at, x.alert, x.confidence, x.what_it_is, x.what_to_do FROM ai_reading x"
                    " JOIN day_run r ON r.id = x.run_id WHERE x.thread_id = %s ORDER BY r.at", (t["thread"],)).fetchall()
    fact_at = view.case["fact_at"]
    body = [f"<h2>Its threads in the simulations: {len(threads)}</h2>"]
    if not threads:
        body.append("<p>No thread holds one of its events yet.</p>")
    for t in threads:
        scope = f"simulation {t['simulation']}" if t["simulation"] else "live"
        body.append(f"<h3>{_a(f'/threads/{t['thread']}', t['title'] or f'Thread {t['thread']}')}, {escape(scope)},"
                    f" for {escape(READERS[t['reader']][0])}</h3><ul>")
        link = READERS[t["reader"]][2]
        for r in t["readings"]:
            when = "before the fact" if r["at"] < fact_at else "after the fact"
            what = ("; ".join(f"{c['name']} ({c['ticker']}): {c['direction']}" for c in r["companies"]) or "no company"
                    if t["reader"] == "investment" else f"{r['what_it_is']}: {r['what_to_do']}")
            body.append(f"<li>{_a(link + str(r['reading']), f'Reading {r['reading']}')}, {_when(r['at'])}, {when}"
                        f"{', an alert' if r['alert'] else ''}, confidence {r['confidence']:g}: {escape(what)}</li>")
        body.append("</ul>" if t["readings"] else "<li>No reading.</li></ul>")
    body += ["<h2>Then the fact</h2>", f"<p>{_when(fact_at)}. {escape(view.case['fact'])}</p>",
             "<p>What the shares did is a record of what happened, not a forecast. The system never sees a price.</p>"]
    return "\n".join(body)


# Contributors.

def contributors_data(dsn) -> dict | None:
    """The newest finished run of all owners, its contributors by score with their inputs, and its contributions."""
    with _connect(dsn) as conn:
        found = conn.execute("SELECT id AS run, at, window_days, model, cost, refused FROM contributor_run"
                             " WHERE status = 'finished' AND owners IS NULL ORDER BY at DESC, id DESC LIMIT 1").fetchone()
        if not found:
            return None
        found["contributors"] = conn.execute(
            "SELECT c.org_id AS org, c.person_id AS person, coalesce(o.name, p.name) AS name, c.score, c.inputs, c.before"
            " FROM contributor c LEFT JOIN org o ON o.id = c.org_id LEFT JOIN person p ON p.id = c.person_id"
            " WHERE c.run_id = %s ORDER BY c.score DESC, name", (found["run"],)).fetchall()
    return found


def contributions_of(dsn, column: str, owner_id: int) -> list[dict]:
    with _connect(dsn) as conn:
        return conn.execute(
            f"SELECT c.id, c.name, c.what, c.kind, c.on_date, c.items, c.why, c.reader, c.score, c.inputs, r.at,"
            f" r.window_days FROM contribution c JOIN contributor_run r ON r.id = c.run_id WHERE c.{column} = %s AND"
            " r.id = (SELECT id FROM contributor_run WHERE status = 'finished' AND owners IS NULL ORDER BY at DESC, id DESC"
            " LIMIT 1) ORDER BY c.score DESC", (owner_id,)).fetchall()


SCORE_SAID = ("A contribution's score is the mean of three ranks among all contributions of the run, with equal"
              " weights: the filter's total for its strongest item, how many of our items show it, and on how many"
              " kinds of channel. A contributor's score is the sum of its contributions' scores.")


def contributors_page(data) -> str:
    if data is None:
        return _page("Contributors", ["<p>No run yet.</p>"])
    body = [f"<p>The window: {data['window_days']} days to {_when(data['at'])}. {escape(SCORE_SAID)}"
            f" Read by {escape(data['model'])}, {_cost(data['cost'])}; {data['refused']} contributions were dropped"
            " because a quote was not in its item.</p>",
            "<table><tr><th>Lab or person</th><th>Score</th><th>Contributions</th><th>Items</th>"
            "<th>Items in the window before</th></tr>"]
    for c in data["contributors"]:
        link = f"/orgs/{c['org']}" if c["org"] else f"/people/{c['person']}"
        body.append(f"<tr><td>{_a(link, c['name'])}</td><td>{c['score']:g}</td><td>{c['inputs']['contributions']}</td>"
                    f"<td>{c['inputs']['items']}</td><td>{c['before']['items']}</td></tr>")
    body.append("</table>")
    return _page("Contributors", body)


def contributions_html(contributions: list[dict], owner_kind: str) -> str:
    if not contributions:
        return "<h2>Key contributions</h2><p>None in the newest run.</p>"
    first = contributions[0]
    whose = "the lab's own channels" if owner_kind == "orgs" else "the person's own channels"
    out = [f"<h2>Key contributions, {first['window_days']} days to {_when(first['at'])}</h2>",
           f"<p>From {whose}. {escape(SCORE_SAID)}</p><ol>"]
    for c in contributions:
        quotes = "".join(f"<blockquote>{escape(e['quote'])}</blockquote><p>From {_a(f'/items/{e['item']}', f'item {e['item']}')}.</p>"
                         for e in c["items"])
        inputs = c["inputs"]
        out.append(f"<li><p><strong>{escape(c['name'])}</strong>, a {escape(c['kind'])}, {c['on_date']}, for"
                   f" {escape(c['reader'])}. {escape(c['what'])}</p><p>{escape(c['why'])}</p>{quotes}"
                   f"<p>Score {c['score']:g}, from the filter's total {inputs['strength']:g}, {inputs['items']} items,"
                   f" {inputs['connectors']} kinds of channel.</p></li>")
    return "\n".join(out + ["</ol>"])
