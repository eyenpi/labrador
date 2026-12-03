"""The page of live calls, /calls: each company a live reading leaned on, and what its share did next beside its
market, with the counts above. A call's thread title comes from a source, so it is escaped."""

from datetime import timezone
from html import escape

from labrador.web.ui import a, badge, page, plural, short_day

KINDS = {"right": "ok", "wrong": "bad", "inside noise": "", "not yet": "run", "no price": ""}


def _move(after: dict) -> str:
    if after["excess"] is None:
        return badge(after["verdict"], KINDS[after["verdict"]])
    times = f" · {after['times']:.1f}× noise" if after["times"] is not None else ""
    return (f"{after['excess']:+.1%}{times}<br>{badge(after['verdict'], KINDS[after['verdict']])}"
            f'<br><span class="muted small">to {short_day(after["on"])}</span>')


def _counts(title: str, counts: list[dict]) -> str:
    cells = []
    for c in counts:
        cells.append(
            f"<td><b>{c['way right']} of {c['scored']} went the called way</b><br>"
            f"Beyond the noise: {c['right']} right, {c['wrong']} wrong. Inside it: {c['inside noise']}<br>"
            f'<span class="muted small">Not yet: {c["not yet"]}. No price: {c["no price"]}</span></td>')
    return f"<tr><th>{escape(title)}</th>{''.join(cells)}</tr>"


def calls_page(found: dict, settings) -> str:
    horizons = [plural(s, "session") for s in settings.calls_after_sessions]
    body = [
        '<p class="sub">Each company a reading leaned on, up or down with a probability, when the reading was written '
        "on its run's day, before what came next. The move is the share's return less its market's, from the last "
        "close before the call. Its noise is the spread of the share's daily moves beside its market over the "
        f"{settings.calls_noise_sessions} sessions before. Daily closes are Yahoo's. A record, not advice.</p>"]
    if found["failed"]:
        body.append(f'<div class="error">Prices could not be read: {escape(found["failed"])}</div>')
    if not found["calls"]:
        body.append('<p class="empty">No live reading has leaned on a company yet.</p>')
        return page("Calls made live", body, active="/calls")
    head = "".join(f"<th>After {escape(h)}</th>" for h in horizons)
    body += [
        "<h2>Counts</h2>", f"<table><tr><th></th>{head}</tr>",
        _counts("Every call", found["summary"]),
        _counts(f"Calls at {settings.report_call_probability:g} or more, as the report shows them", found["strong"]),
        "</table>",
        "<h2>Each call</h2>", f"<table><tr><th>Written</th><th>Thread</th><th>Call</th>{head}</tr>"]
    for call in reversed(found["calls"]):
        arrow = "▲" if call["direction"] == "up" else "▼"
        held = ' <span class="held">★ held</span>' if call["holding"] else ""
        written = call["written_at"].astimezone(timezone.utc)
        when = f"{short_day(written)} {written:%H:%M} UTC"
        late = '<br><span class="hl">after the open</span>' if call["after_open"] else ""
        against = f'<br><span class="muted small">against {escape(call["benchmark"])}</span>' if call["benchmark"] else ""
        why = f'<br><span class="muted small">{escape(call["why"])}</span>' if call["why"] else ""
        moves = "".join(f"<td>{_move(after)}</td>" for after in call["after"])
        body.append(
            f"<tr><td>{when}{late}</td><td>{a(f'/readings/{call['reading']}', call['title'] or 'a thread')}</td>"
            f'<td><span class="chip {call["direction"]}">{arrow} <b>{escape(call["name"])}</b>'
            f'<span class="ticker">{escape(call["ticker"])}</span> {call["probability"]:.2f}'
            f" · {escape(call['size'] or '')}</span>{held}{against}{why}</td>{moves}</tr>")
    body.append("</table>")
    return page("Calls made live", body, active="/calls")
