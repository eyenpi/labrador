"""Step 3 on the status page: the day's runs, a run's brief, a thread, a reading, and the item or filing a
claim quotes. Each is read as data, which /api/ gives as JSON, and shown as a page. Text from a source is
always escaped, and only an http or https address becomes a link."""

import json
import re
from datetime import datetime
from decimal import Decimal
from html import escape

import psycopg
from psycopg.rows import dict_row

# /day, /day/<run>, /threads/<n>, /readings/<n>, /items/<n>, /sources/<n>, each also under /api/.
PATH = re.compile(r"/(api/)?(day|threads|readings|items|sources)(?:/(\d{1,9}))?")
# A thread's title as of a time: its newest state written by a run of that time or before.
TITLE = """(SELECT s.title FROM thread_state s JOIN day_run d ON d.id = s.run_id
            WHERE s.thread_id = {} AND d.at <= {} ORDER BY d.at DESC, s.id DESC LIMIT 1)"""
OWNER = """(SELECT coalesce(o.name, p.name) FROM sighting s JOIN channel c ON c.id = s.channel_id
            LEFT JOIN org o ON o.id = c.org_id LEFT JOIN person p ON p.id = c.person_id
            WHERE s.item_id = {} ORDER BY s.seen_at, s.channel_id LIMIT 1)"""


def _connect(dsn):
    conn = psycopg.connect(dsn, row_factory=dict_row)
    conn.execute("SET TIME ZONE 'UTC'")
    return conn


def runs(dsn) -> list[dict]:
    with _connect(dsn) as conn:
        return conn.execute(
            "SELECT r.id AS run, r.simulation_id AS simulation, r.at, r.status, r.list_cost AS cost, r.note,"
            " b.run_id IS NOT NULL AS brief, coalesce(jsonb_array_length(b.alerts), 0) AS alerts"
            " FROM day_run r LEFT JOIN brief b ON b.run_id = r.id ORDER BY r.at DESC, r.id DESC"
        ).fetchall()


def run(dsn, run_id: int) -> dict | None:
    with _connect(dsn) as conn:
        found = conn.execute(
            "SELECT id AS run, simulation_id AS simulation, at, status, list_cost AS cost, note, started_at, ended_at"
            " FROM day_run WHERE id = %s", (run_id,)).fetchone()
        if not found:
            return None
        brief = conn.execute(
            "SELECT alerts, moved, closed, instructions, could_not, written_at FROM brief WHERE run_id = %s",
            (run_id,)).fetchone()
        if brief:
            for entry in brief["moved"] + brief["closed"]:
                entry["title"] = conn.execute(f"SELECT {TITLE.format('%s', '%s')} AS t",
                                              (entry["thread"], found["at"])).fetchone()["t"]
        readings = conn.execute(
            f"SELECT x.id AS reading, x.thread_id AS thread, {TITLE.format('x.thread_id', '%s')} AS title, x.agent,"
            " x.alert, x.confidence, x.companies FROM reading x WHERE x.run_id = %s"
            # The alerts first, then the surest lean of each reading, so the few strong ones lead.
            " ORDER BY x.alert DESC, (SELECT max((c->>'probability')::float) FROM jsonb_array_elements(x.companies) c)"
            " DESC NULLS LAST, x.id",
            (found["at"], run_id)).fetchall()
    return found | {"brief": brief, "readings": readings}


def thread(dsn, thread_id: int) -> dict | None:
    with _connect(dsn) as conn:
        found = conn.execute(
            "SELECT id AS thread, simulation_id AS simulation, opened_by, split_from FROM thread WHERE id = %s",
            (thread_id,)).fetchone()
        if not found:
            return None
        states = conn.execute(
            "SELECT s.run_id AS run, r.at, s.title, s.summary, s.state, s.final_line, s.merged_into, s.action,"
            " s.reason FROM thread_state s JOIN day_run r ON r.id = s.run_id WHERE s.thread_id = %s ORDER BY s.id",
            (thread_id,)).fetchall()
        items = conn.execute(
            "SELECT ti.item_id AS item, i.title, coalesce(t.at, i.published_at, i.first_seen_at) AS time,"
            " ti.added_by, ti.why, ti.removed_by FROM thread_item ti JOIN item i ON i.id = ti.item_id"
            " LEFT JOIN item_time t ON t.item_id = i.id WHERE ti.thread_id = %s ORDER BY ti.id",
            (thread_id,)).fetchall()
        readings = conn.execute(
            "SELECT x.id AS reading, x.run_id AS run, r.at, x.agent, x.alert, x.confidence FROM reading x"
            " JOIN day_run r ON r.id = x.run_id WHERE x.thread_id = %s ORDER BY x.id", (thread_id,)).fetchall()
    return found | {"states": states, "items": items, "readings": readings}


def reading(dsn, reading_id: int) -> dict | None:
    with _connect(dsn) as conn:
        return conn.execute(
            f"SELECT x.id AS reading, x.run_id AS run, r.at, x.thread_id AS thread, {TITLE.format('x.thread_id', 'r.at')}"
            " AS title, x.agent, x.what_changed, x.shown_by, x.chain_link, x.companies, x.claims, x.objection,"
            " x.confidence, x.not_known, x.alert, x.alert_why, x.written_at"
            " FROM reading x JOIN day_run r ON r.id = x.run_id WHERE x.id = %s", (reading_id,)).fetchone()


def item(dsn, item_id: int) -> dict | None:
    with _connect(dsn) as conn:
        return conn.execute(
            f"SELECT i.id AS item, i.address, i.title, coalesce(t.at, i.published_at, i.first_seen_at) AS time,"
            f" {OWNER.format('i.id')} AS owner, f.result AS filter, f.reason AS filter_reason, i.text"
            " FROM item i LEFT JOIN item_time t ON t.item_id = i.id"
            " LEFT JOIN LATERAL (SELECT result, reason FROM filter_result WHERE item_id = i.id"
            "                    ORDER BY decided_at DESC, id DESC LIMIT 1) f ON true WHERE i.id = %s",
            (item_id,)).fetchone()


def source(dsn, source_id: int) -> dict | None:
    with _connect(dsn) as conn:
        return conn.execute(
            "SELECT id AS source, kind, address, title, public_at, text FROM source WHERE id = %s",
            (source_id,)).fetchone()


def as_json(data) -> str:
    def plain(value):
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, Decimal):
            return float(value)
        raise TypeError(f"{type(value).__name__} is not JSON")

    return json.dumps(data, default=plain)


# The pages.

STYLE = ("body{font:16px/1.5 system-ui,sans-serif;max-width:50em;margin:2em auto;padding:0 1em}"
         "blockquote{border-left:3px solid #999;margin:0.5em 0;padding-left:1em}.text{white-space:pre-wrap}"
         "td,th{padding:0 0.6em 0 0;text-align:left;vertical-align:top}")


def _when(time) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC") if time else "no time"


def _a(href: str, text) -> str:
    return f'<a href="{escape(href)}">{escape(str(text))}</a>'


def _out(address) -> str:
    """A stored address as a link when it is a web address, else as text."""
    if address and re.match(r"https?://", address):
        return _a(address, address)
    return escape(address or "")


def _page(title: str, body: list[str]) -> str:
    return "\n".join([
        "<!doctype html>",
        f'<html lang="en"><head><meta charset="utf-8"><title>{escape(title)}</title><style>{STYLE}</style></head><body>',
        f'<p>{_a("/", "Front page")} · {_a("/status", "Status")} · {_a("/day", "The days")}</p>',
        f"<h1>{escape(title)}</h1>", *body, "</body></html>"])


def _scope(data) -> str:
    return f"simulation {data['simulation']}" if data["simulation"] else "live"


def _cost(cost) -> str:
    return f"${cost:.2f}" if cost is not None else "no cost yet"


def _company(c) -> str:
    lean = f" {c['probability']:.2f}, {c['tie']}, {c['size']}" if "probability" in c else ""
    return f"{c['name']} ({c['ticker']}): {c['direction']}{lean}{', a holding' if c.get('holding') else ''}"


def runs_page(rows) -> str:
    body = ["<table><tr><th>Run</th><th>Scope</th><th>T</th><th>Status</th><th>Cost</th><th>Alerts</th></tr>"]
    for r in rows:
        alerts = r["alerts"] if r["brief"] else "no brief"
        body.append(f"<tr><td>{_a(f'/day/{r['run']}', r['run'])}</td><td>{escape(_scope(r))}</td>"
                    f"<td>{_when(r['at'])}</td><td>{escape(r['status'])}</td><td>{_cost(r['cost'])}</td>"
                    f"<td>{escape(str(alerts))}</td></tr>")
    return _page("The days", [*body, "</table>"] if rows else ["<p>No run yet.</p>"])


def run_page(data) -> str:
    body = [f"<p>{escape(_scope(data))}, {escape(data['status'])}, {_cost(data['cost'])}."
            f"{' ' + escape(data['note']) if data['note'] else ''}</p>", "<h2>The brief</h2>"]
    brief = data["brief"]
    if not brief:
        body.append("<p>No brief yet.</p>")
    else:
        def listed(heading, entries, line):
            body.append(f"<h3>{heading}</h3>")
            body.append("<ul>" + "".join(f"<li>{line(e)}</li>" for e in entries) + "</ul>" if entries else "<p>None.</p>")

        listed("Alerts", brief["alerts"], lambda e: f"{_a(f'/readings/{e['reading']}', f'Reading {e['reading']}')}: {escape(e['line'])}")
        def thread_line(e):
            return f"{_a(f'/threads/{e['thread']}', e.get('title') or f'Thread {e['thread']}')}: {escape(e['line'])}"

        listed("Threads that moved", brief["moved"], thread_line)
        listed("Threads closed", brief["closed"], thread_line)
        listed("Items that carried instructions for an AI agent", brief["instructions"],
               lambda e: f"{_a(f'/items/{e['item']}', f'Item {e['item']}')}: {escape(e['what'])}")
        body += ["<h3>What it could not do</h3>", f"<p>{escape(brief['could_not'])}</p>"]
    body.append("<h2>Readings</h2>")
    body.append("<ul>" + "".join(
        f"<li>{_a(f'/readings/{r['reading']}', f'Reading {r['reading']}')}{' (alert)' if r['alert'] else ''},"
        f" {_a(f'/threads/{r['thread']}', r['title'] or f'Thread {r['thread']}')}, by the {escape(r['agent'])},"
        f" confidence {r['confidence']:g}: {escape('; '.join(_company(c) for c in r['companies']) or 'no company')}</li>"
        for r in data["readings"]) + "</ul>" if data["readings"] else "<p>No reading.</p>")
    return _page(f"Run {data['run']}, T {_when(data['at'])}", body)


def thread_page(data) -> str:
    last = data["states"][-1] if data["states"] else {}
    body = [f"<p>{escape(last.get('state', ''))}. {escape(last.get('summary') or '')}</p>"]
    if last.get("final_line"):
        body.append(f"<p>{escape(last['final_line'])}</p>")
    body.append("<h2>Items</h2><ul>" + "".join(
        f"<li>{_a(f'/items/{i['item']}', i['title'] or f'Item {i['item']}')}, {_when(i['time'])}: {escape(i['why'] or '')}"
        f"{' (removed)' if i['removed_by'] else ''}</li>" for i in data["items"]) + "</ul>")
    body.append("<h2>Readings</h2><ul>" + "".join(
        f"<li>{_a(f'/readings/{r['reading']}', f'Reading {r['reading']}')} of {_a(f'/day/{r['run']}', f'run {r['run']}')},"
        f" T {_when(r['at'])}{', an alert' if r['alert'] else ''}, confidence {r['confidence']:g}</li>"
        for r in data["readings"]) + "</ul>")
    body.append("<h2>History</h2><ul>" + "".join(
        f"<li>{_a(f'/day/{s['run']}', f'Run {s['run']}')}: {escape(s['action'])}, {escape(s['state'])}. {escape(s['reason'] or '')}</li>"
        for s in data["states"]) + "</ul>")
    return _page(last.get("title") or f"Thread {data['thread']}", body)


def reading_page(data) -> str:
    body = [
        f"<p>{_a(f'/threads/{data['thread']}', data['title'] or f'Thread {data['thread']}')},"
        f" {_a(f'/day/{data['run']}', f'run {data['run']}')}, T {_when(data['at'])}, by the {escape(data['agent'])}.</p>",
        "<h2>What changed</h2>", f"<p>{escape(data['what_changed'])} Shown by "
        f"{_a(f'/items/{data['shown_by']}', f'item {data['shown_by']}')}.</p>",
        "<h2>Link in the chain</h2>", f"<p>{escape(data['chain_link'])}</p>", "<h2>Companies</h2>",
    ]
    body.append("<ul>" + "".join(
        f"<li>{escape(_company(c))}. {escape(c['how_it_earns'])} {escape(c['what_changes'])}</li>"
        for c in data["companies"]) + "</ul>" if data["companies"] else "<p>None.</p>")
    body.append("<h2>Claims</h2><ol>")
    for claim in data["claims"]:
        kind, number = next(iter(claim["source"].items()))
        where = _a(f"/items/{number}", f"item {number}") if kind == "item" else _a(f"/sources/{number}", f"filing {number}")
        body.append(f"<li><p>{escape(claim['sentence'])}</p><blockquote>{escape(claim['quote'])}</blockquote>"
                    f"<p>From {where}.</p></li>")
    body.append("</ol>")
    body += [
        "<h2>Strongest objection</h2>", f"<p>{escape(data['objection'])}</p>",
        "<h2>Confidence</h2>", f"<p>{data['confidence']:g}</p>",
        "<h2>Not known yet</h2>", f"<p>{escape(data['not_known'])}</p>",
        "<h2>Alert</h2>", f"<p>{'Yes' if data['alert'] else 'No'}. {escape(data['alert_why'] or '')}</p>",
    ]
    return _page(f"Reading {data['reading']}", body)


def item_page(data) -> str:
    body = [f"<p>{escape(data['owner'] or 'No owner')}, {_when(data['time'])}. {_out(data['address'])}</p>"]
    if data["filter"]:
        body.append(f"<p>The filter: {escape(data['filter'])}. {escape(data['filter_reason'] or '')}</p>")
    body.append(f'<div class="text">{escape(data["text"] or "")}</div>')
    return _page(data["title"] or f"Item {data['item']}", body)


def source_page(data) -> str:
    body = [f"<p>A {escape(data['kind'])}, public {_when(data['public_at'])}. {_out(data['address'])}</p>",
            f'<div class="text">{escape(data["text"] or "")}</div>']
    return _page(data["title"] or f"Source {data['source']}", body)


ONE = {"day": (run, run_page), "threads": (thread, thread_page), "readings": (reading, reading_page),
       "items": (item, item_page), "sources": (source, source_page)}


def answer(dsn, path: str) -> tuple[str, str] | None:
    """The kind and body that answer a path, or None when the path or what it names is not there."""
    found = PATH.fullmatch(path)
    if not found:
        return None
    api, kind, number = found.groups()
    if kind == "day" and number is None:
        data, show = runs(dsn), runs_page
    elif number is None:
        return None
    else:
        read, show = ONE[kind]
        data = read(dsn, int(number))
        if data is None:
            return None
    return ("application/json", as_json(data)) if api else ("text/html; charset=utf-8", show(data))
