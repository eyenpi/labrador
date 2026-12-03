"""A reading told as a story, for a reader: what happened, the calls it makes, the evidence with its quotes and
sources, and what could make it wrong. One for the investment team's readings and one for the AI team's. An
alert's story carries the form that marks it."""

import re
from html import escape

from labrador.core import db
from labrador.web import app
from labrador.web.board import call_row
from labrador.web.insights import reading as investment_reading
from labrador.web.ui import a, day_name, page, pct, tag


def _context(dsn, data: dict) -> dict:
    """The day the reading was written, its simulation, the sources its claims quote, and its marks."""
    items = [c["source"]["item"] for c in data["claims"] if "item" in c["source"]] + [data["shown_by"]]
    sources = [c["source"]["source"] for c in data["claims"] if "source" in c["source"]]
    with db.connect(dsn) as conn:
        scope = conn.execute("SELECT s.id, s.title FROM day_run r JOIN simulation s ON s.id = r.simulation_id"
                             " WHERE r.id = %s", (data["run"],)).fetchone()
        found = {("item", r["id"]): r for r in conn.execute("SELECT id, address, title FROM item WHERE id = ANY(%s)", (items,))}
        found |= {("source", r["id"]): r for r in conn.execute(
            "SELECT id, address, title FROM source WHERE id = ANY(%s)", (sources,))}
    return {"simulation": scope, "sources": found}


def _crumbs(data: dict, simulation: dict | None) -> str:
    day = a(f"/day/{data['run']}", day_name(data["at"]))
    if simulation:
        return (f'<div class="crumbs">{a("/sims", "Simulations")} › {a(f"/sim/{simulation['id']}", simulation["title"] or "")}'
                f" › {day}</div>")
    return f'<div class="crumbs">{day}</div>'


def _source(kind: str, number: int, sources: dict) -> str:
    """Where a fact comes from: the original, when its address is a web address, and the copy the system stored."""
    found = sources.get((kind, number)) or {}
    name = found.get("title") or found.get("address") or f"{kind} {number}"
    original = (f'<a href="{escape(found["address"])}">{escape(name)} ↗</a>'
                if re.match(r"https?://", found.get("address") or "") else escape(name))
    return f'{original} · {a(f"/{kind}s/{number}", "stored copy")}'


def _evidence(claims: list[dict], sources: dict) -> list[str]:
    out = ['<h2>The evidence</h2><ol class="evidence">']
    for claim in claims:
        kind, number = next(iter(claim["source"].items()))
        out.append(f"<li><p>{escape(claim['sentence'])}</p><blockquote>{escape(claim['quote'])}</blockquote>"
                   f'<p class="small muted">{_source(kind, number, sources)}</p></li>')
    out.append("</ol>")
    return out


def _alert(dsn, data: dict, reader: str, password: str, back: str) -> list[str]:
    if not data["alert"]:
        return []
    with db.connect(dsn) as conn:
        marks = app._marks_of(conn, reader, data["reading"])
    return [f'<div class="card alert"><b>Alert.</b> {escape(data["alert_why"])}'
            + app._form(password, reader, data["reading"], back, marks) + "</div>"]


def investment(dsn, reading_id: int, password: str) -> str | None:
    data = investment_reading(dsn, reading_id)
    if data is None:
        return None
    context = _context(dsn, data)
    body = [_crumbs(data, context["simulation"]), f"<h1>{escape(data['title'] or f'Reading {reading_id}')}</h1>",
            f'<p class="lead">{escape(data["what_changed"])}</p>',
            f'<p class="sub">{pct(data["confidence"])} sure the main effect is real · source: '
            f'{_source("item", data["shown_by"], context["sources"])}</p>',
            *_alert(dsn, data, "investment", password, f"/readings/{reading_id}"),
            "<h2>The calls</h2>",
            '<table class="calls">' + "".join(call_row(c) for c in data["companies"]) + "</table>" if data["companies"]
            else '<p class="empty">The news moves no listed company.</p>',
            *_evidence(data["claims"], context["sources"]),
            "<h2>What could make it wrong</h2>", f"<p>{escape(data['objection'])}</p>",
            "<h2>Not known yet</h2>", f"<p>{escape(data['not_known'])}</p>"]
    if not data["alert"]:
        body += ["<h2>Why no alert</h2>", f"<p>{escape(data['alert_why'])}</p>"]
    body.append(f'<p class="small muted">How the news reaches the market: {escape(data["chain_link"])} · '
                f'{a(f"/threads/{data['thread']}", "the thread it belongs to")}</p>')
    return page(data["title"] or f"Reading {reading_id}", body, active="/sims" if context["simulation"] else "/",
                heading=False)


def ai(dsn, reading_id: int, password: str) -> str | None:
    data = app.ai_reading(dsn, reading_id)
    if data is None:
        return None
    context = _context(dsn, data)
    body = [_crumbs(data, context["simulation"]), f"<h1>{escape(data['what_it_is'])}</h1>",
            f'<p class="lead">{escape(data["what_changed"])}</p>',
            f'<p class="sub">{tag(data["what_to_do"])} · {pct(data["confidence"])} sure · a {escape(data["kind"])}'
            f' by {escape(data["made_by"])} · source: {_source("item", data["shown_by"], context["sources"])}</p>',
            *_alert(dsn, data, "ai", password, f"/ai/readings/{reading_id}"),
            "<h2>First step</h2>", f"<p>{escape(data['first_step'])}</p>",
            "<h2>For our platform</h2>", f"<p><b>{escape(data['platform_part'])}:</b> {escape(data['for_platform'])}</p>",
            "<h2>How well it is shown</h2>", f"<p>{escape(data['evidence'])}</p>",
            *_evidence(data["claims"], context["sources"]),
            "<h2>What could make it wrong</h2>", f"<p>{escape(data['objection'])}</p>"]
    if not data["alert"]:
        body += ["<h2>Why no alert</h2>", f"<p>{escape(data['alert_why'])}</p>"]
    body.append(f'<p class="small muted">{a(f"/threads/{data['thread']}", "The thread it belongs to")}</p>')
    return page(data["what_it_is"], body, active="/sims" if context["simulation"] else "/", heading=False)
