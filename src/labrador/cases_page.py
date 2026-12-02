"""The cases on the status page: what the system holds for each case, read by the evaluation's own code.

So the page and `labrador evaluate` never disagree. Text from a source is shown as text: every
piece is escaped.
"""

from html import escape

import psycopg
from psycopg.rows import dict_row

from labrador.cases import DONE
from labrador.evaluate import case_views
from labrador.status import STYLE, numbered, plain

# How much of a text the page shows: of an event's item, and of every other item in the window.
EVENT_CHARS = 500
ITEM_CHARS = 300


def _when(time) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC")


def _text(value) -> str:
    """Text from a source, or about it, made safe to show."""
    return escape(plain(str(value)))


def _page(title: str, body: list[str]) -> str:
    return "\n".join(
        [
            "<!doctype html>",
            f'<html lang="en"><head><meta charset="utf-8"><title>{_text(title)}</title><style>{STYLE}'
            "table{border-collapse:collapse}td,th{border-bottom:1px solid #ccc;padding:.3em .6em;text-align:left;vertical-align:top}"
            "blockquote{margin:.3em 0 1em;color:#444;white-space:pre-wrap}</style></head><body>",
            '<p><a href="/">front page</a> · <a href="/status">status</a> · <a href="/cases">cases</a></p>',
            *body,
            "</body></html>",
        ]
    )


def listing(dsn, settings) -> str:
    """Every loaded case on one page: its number, title, kind, window, events held, items in its window, pairs done and whether it can run."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.read_only = True
        conn.execute("SET TIME ZONE 'UTC'")
        views = case_views(conn, settings)[0]
    head = "".join(
        f"<th>{name}</th>"
        for name in ("Case", "Title", "Kind", "Window", "Events held", "Items in the window", "Pairs done", "Can run")
    )
    rows = [
        "<tr>"
        + "".join(
            f"<td>{cell}</td>"
            for cell in (
                f'<a href="/cases/{view.case["id"]}">{view.case["id"]}</a>',
                _text(view.case["title"]),
                _text(view.case["kind"]),
                _text(view.window_said),
                f"{view.held} of {view.on_source}",
                f"{len(view.items)}",
                f"{sum(pair.state == DONE for pair in view.pairs)} of {len(view.pairs)}",
                _text(view.can_run),
            )
        )
        + "</tr>"
        for view in views
    ]
    return _page(
        "labrador cases",
        [
            "<h1>Cases</h1>",
            "<p>Events held counts the events on a source we follow that are held with their text and a time inside"
            " the window. A pair is a case and a channel of its events, done when a poll for the case has worked over its whole window.</p>",
            f"<table><tr>{head}</tr>{''.join(rows)}</table>",
        ],
    )


def one(dsn, settings, number: int) -> str | None:
    """One case: its fact, what it must and must not name, its events, its pairs, and every item in its window,
    newest first. None when there is no such case."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.read_only = True
        conn.execute("SET TIME ZONE 'UTC'")
        view = next((view for view in case_views(conn, settings)[0] if view.case["id"] == number), None)
        if view is None:
            return None
        ids = [held for _, _, held in view.events if held] + [item_id for item_id, _, _ in view.items]
        items = {
            row["id"]: row
            for row in conn.execute("SELECT id, key, address, title, text FROM item WHERE id = ANY(%s)", (ids,))
        }
        channels = [event["channel_id"] for event, _, _ in view.events if event["channel_id"]]
        seen = {}
        for row in conn.execute(
            "SELECT s.item_id, c.connector, c.address FROM sighting s JOIN channel c ON c.id = s.channel_id"
            " WHERE s.item_id = ANY(%s) AND s.channel_id = ANY(%s) ORDER BY c.id",
            (ids, channels),
        ):
            seen.setdefault(row["item_id"], []).append(f"{row['connector']} {row['address']}")
        # The filter's last word on each item.
        results = {
            row["item_id"]: row["reason"]
            for row in conn.execute(
                "SELECT DISTINCT ON (item_id) item_id, reason FROM filter_result WHERE item_id = ANY(%s)"
                " ORDER BY item_id, id DESC",
                (ids,),
            )
        }
    case = view.case
    body = [
        f"<h1>Case {case['id']}: {_text(case['title'])}</h1>",
        f"<p>{_text(case['kind'])}. The window: {_text(view.window_said)}. Can run: {_text(view.can_run)}</p>",
        "<h2>The fact</h2>",
        f"<p>{_text(case['fact'])}</p>",
        f"<p>{_text(view.must_said)}</p>",
    ]
    if case["must_not_name"]:
        body.append(f"<p>It must not name: {_text(' | '.join(case['must_not_name']))}.</p>")
    body.append(f"<h2>Its events: {view.held} of {view.on_source} on a source we follow held</h2>")
    for event, said, held in view.events:
        when = f"{event['public_at']:%Y-%m-%d}" if event["date_only"] else _when(event["public_at"])
        body.append(f"<article><h3>{_text(event['what'])}</h3>")
        body.append(f"<p>{_text(when)}, from {_text(event['time_from'])}. {_text(said)}</p>")
        if event["address"]:
            body.append(f"<p>{_text(event['address'])}</p>")
        # An item the deletion service removed between the two reads has no text to show.
        if held in items and items[held]["text"]:
            body.append(f"<blockquote>{_text(items[held]['text'][:EVENT_CHARS])}</blockquote>")
        body.append("</article>")
    done = sum(pair.state == DONE for pair in view.pairs)
    body.append(f"<h2>Its pairs: {done} of {len(view.pairs)} polled over the whole window</h2>")
    body.append(
        "<ul>"
        + "".join(
            f"<li>{_text(pair.channel['connector'])} {_text(pair.channel['address'])}: {_text(pair.state)}"
            + (f", {_text(pair.why)}" if pair.why else "")
            + ".</li>"
            for pair in view.pairs
        )
        + "</ul>"
    )
    body.append(f"<h2>Items in its window: {numbered(len(view.items), 'item')}, newest first</h2>")
    for item_id, time, where in view.items:
        item = items.get(item_id)
        if item is None:
            continue
        filtered = results.get(item_id) or "No result from the filter yet."
        body += [
            f"<article><h3>{_text(item['title'] or item['key'])}</h3>",
            f"<p>{_when(time)}, {_text(where)}. {_text(', '.join(seen.get(item_id, [])))}. {_text(filtered)}</p>",
            f"<p>{_text(item['address'])}</p>",
            *([f"<blockquote>{_text(item['text'][:ITEM_CHARS])}</blockquote>"] if item["text"] else []),
            "</article>",
        ]
    return _page(f"labrador case {case['id']}", body)
