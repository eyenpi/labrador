"""Contributors: for each lab and person we follow, the key contributions of a window that ends at a given time,
with a score for each contribution and each contributor. Its design is docs/prompts/5-contributors.md.

A fixed workflow, not an agent: code gathers each owner's items in the window, one model call per owner picks the key
contributions and writes each one, and code checks each quote against its item. The calls go through Anthropic's
Batch API. A contribution belongs to the owner whose channel published its items.

The score is lean. A contribution's inputs are things we hold: the filter's total for its strongest item, how many of
our items show it, and on how many kinds of channel. Each becomes its rank among the run's contributions, from 0 to
1, and the score is their mean, with equal weights. A contributor's score is the sum of its contributions' scores."""

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from labrador.insights import day, views
from labrador.core.clock import Clock
from labrador.core.settings import Settings
from labrador.insights.tools import uniform

PROMPT = Path(__file__).with_name("contributors.md")
KINDS = ("model", "paper", "code", "product", "move", "direction")
READERS = ("investment", "ai", "both")
logger = logging.getLogger(__name__)

# Each item in a window with its owner, by the channel of its first sighting, and the filter's newest result.
ITEMS = """
    SELECT i.id, i.title, i.text, t.at, c.connector, c.org_id, c.person_id, f.result, f.total, o.kind AS org_kind
    FROM item i JOIN item_time t ON t.item_id = i.id
    JOIN LATERAL (SELECT s.channel_id FROM sighting s WHERE s.item_id = i.id ORDER BY s.seen_at, s.channel_id
                  LIMIT 1) first ON true
    JOIN channel c ON c.id = first.channel_id
    LEFT JOIN org o ON o.id = c.org_id
    LEFT JOIN LATERAL (SELECT result, total FROM filter_result WHERE item_id = i.id
                       ORDER BY decided_at DESC, id DESC LIMIT 1) f ON true
    WHERE t.at > %s AND t.at <= %s"""


def schema() -> dict:
    text = {"type": "string"}
    return {"type": "object", "additionalProperties": False, "required": ["contributions"], "properties": {
        "contributions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["name", "what", "kind", "items", "why", "reader"],
            "properties": {
                "name": text, "what": text, "kind": {"type": "string", "enum": list(KINDS)}, "why": text,
                "reader": {"type": "string", "enum": list(READERS)},
                "items": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["item", "quote"],
                    "properties": {"item": {"type": "integer"}, "quote": text}}},
            }}}}}


def _key(owner) -> str:
    return f"org-{owner[1]}" if owner[0] == "org" else f"person-{owner[1]}"


def _owners(conn, start: datetime, end: datetime) -> dict[tuple, list[dict]]:
    """Each owner's items in the window, but those the filter found to be no information or a repeat."""
    owners: dict[tuple, list[dict]] = {}
    for row in conn.execute(ITEMS, (start, end)).fetchall():
        # A company is followed for a case or a holding, and is no lab: it is no contributor. The press writes about
        # labs and people, never for them.
        if row["result"] in ("not information", "repeat") or row["org_kind"] in ("company", "press"):
            continue
        owner = ("org", row["org_id"]) if row["org_id"] else ("person", row["person_id"])
        owners.setdefault(owner, []).append(row)
    return owners


def _names(conn) -> dict[tuple, str]:
    names = {("org", r["id"]): r["name"] for r in conn.execute("SELECT id, name FROM org")}
    return names | {("person", r["id"]): r["name"] for r in conn.execute("SELECT id, name FROM person")}


def _request(owner, name: str, items: list[dict], settings: Settings, model: str, system: str, start, end) -> dict:
    """One owner's request: its items in the window, the strongest first by the filter's total, cut to the setting."""
    chosen = sorted(items, key=lambda i: (-(i["total"] or 0), i["at"], i["id"]))[: settings.contributors_items]
    shown = [{"item": i["id"], "date": f"{i['at']:%Y-%m-%d}", "channel": i["connector"], "title": i["title"],
              "text": (i["text"] or "")[: settings.contributors_item_chars]} for i in sorted(chosen, key=lambda i: i["at"])]
    content = {"owner": name, "kind": "a lab or organisation" if owner[0] == "org" else "a person",
               "window": f"{start:%Y-%m-%d} to {end:%Y-%m-%d}", "items": shown}
    return {"custom_id": _key(owner), "params": {
        "model": model, "max_tokens": settings.contributors_max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": json.dumps(content, ensure_ascii=False, default=str)}],
        "output_config": {"effort": settings.contributors_effort, "format": {"type": "json_schema", "schema": schema()}},
    }}


def _checked(given: dict, items: dict[int, dict], settings: Settings) -> tuple[list[dict], int]:
    """The contributions whose every quote is in its item, word for word after spaces and quote marks are made
    uniform, and how many were refused. An item must be one of the owner's in the window."""
    kept, refused = [], 0
    for c in given.get("contributions", [])[: settings.contributors_per_owner]:
        shown = [(items.get(e["item"]), e["quote"]) for e in c["items"]]
        if not shown or any(i is None or uniform(q) not in uniform(f"{i['title'] or ''}\n{i['text'] or ''}")
                            for i, q in shown):
            refused += 1
            continue
        kept.append(c | {"shown": [i for i, _ in shown]})
    return kept, refused


def _ranks(values: list[float]) -> list[float]:
    """Each value's rank among the values, from 0 to 1, ties sharing the mean of their ranks."""
    if len(values) < 2:
        return [0.5] * len(values)
    order = sorted(range(len(values)), key=lambda n: values[n])
    ranks = [0.0] * len(values)
    n = 0
    while n < len(order):
        same = n
        while same + 1 < len(order) and values[order[same + 1]] == values[order[n]]:
            same += 1
        for m in range(n, same + 1):
            ranks[order[m]] = (n + same) / 2 / (len(values) - 1)
        n = same + 1
    return ranks


def _cost(tokens: dict, model: str, settings: Settings) -> Decimal:
    inp, out, read, write = settings.contributors_prices_usd[model]
    dollars = (tokens["input"] * inp + tokens["output"] * out + tokens["cache_read"] * read
               + tokens["cache_write"] * write) / 1_000_000 * settings.batch_discount
    return Decimal(str(round(dollars, 6)))


def run(dsn: str, at: datetime, settings: Settings, batches, *, model: str | None = None, only: list[str] | None = None,
        clock=Clock()) -> int:
    """One run: a batch of one request per owner with items in the window, its answers checked and scored. only names
    owners as org-<id> or person-<id>, for a sample. Returns the run's number."""
    model = model or settings.contributors_model
    start = at - timedelta(days=settings.contributors_window_days)
    # Each item's time is written under the day's lock, as a run of the day writes it. While a run of the day is
    # going it holds the lock, and the times it wrote when it began are read as they are.
    try:
        lock = day._lock(dsn)
    except day.Busy:
        lock = None
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        if lock is not None:
            try:
                views.write_item_times(conn, settings.day_zones)
            finally:
                lock.close()
        owners = {o: i for o, i in _owners(conn, start, at).items() if not only or _key(o) in only}
        before = _owners(conn, start - timedelta(days=settings.contributors_window_days), start)
        names = _names(conn)
        run_id = conn.execute(
            "INSERT INTO contributor_run (at, window_days, model, owners, started_at, status)"
            " VALUES (%s, %s, %s, %s, %s, 'running') RETURNING id",
            (at, settings.contributors_window_days, model, json.dumps(only) if only else None, clock.now())).fetchone()["id"]
        conn.commit()
    system = PROMPT.read_text().replace("{per_owner}", str(settings.contributors_per_owner))
    requests = [_request(o, names[o], items, settings, model, system, start, at) for o, items in sorted(owners.items())]
    batch_id = batches.create(requests) if requests else None
    with psycopg.connect(dsn) as conn:
        conn.execute("UPDATE contributor_run SET batch_id = %s WHERE id = %s", (batch_id, run_id))
    logger.info("Contributors run %s: %s owners, batch %s", run_id, len(requests), batch_id)
    if batch_id:
        waited = 0.0
        while not batches.ended(batch_id):
            if waited > settings.label_wait_minutes * 60:
                raise TimeoutError(f"Batch {batch_id} of contributors run {run_id} is still running.")
            clock.sleep(settings.label_poll_seconds)
            waited += settings.label_poll_seconds
    found, refused, tokens = [], 0, {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    for result in batches.results(batch_id) if batch_id else []:
        kind, _, number = result.custom_id.partition("-")
        owner = (kind, int(number))
        if result.result.type != "succeeded":
            logger.warning("Contributors run %s: %s got no answer (%s)", run_id, result.custom_id, result.result.type)
            continue
        message = result.result.message
        usage = message.usage
        tokens["input"] += usage.input_tokens or 0
        tokens["output"] += usage.output_tokens or 0
        tokens["cache_read"] += usage.cache_read_input_tokens or 0
        tokens["cache_write"] += usage.cache_creation_input_tokens or 0
        text = next((b.text for b in message.content if b.type == "text"), None)
        if text is None:
            continue
        kept, out = _checked(json.loads(text), {i["id"]: i for i in owners.get(owner, [])}, settings)
        refused += out
        found += [(owner, c) for c in kept]
    # The score: each input's rank among the run's contributions, with equal weights.
    inputs = [{"strength": float(max((i["total"] or 0) for i in c["shown"])), "items": len(c["shown"]),
               "connectors": len({i["connector"] for i in c["shown"]})} for _, c in found]
    ranks = {name: _ranks([x[name] for x in inputs]) for name in ("strength", "items", "connectors")}
    scores = [round(sum(ranks[name][n] for name in ranks) / len(ranks), 4) for n in range(len(found))]
    with psycopg.connect(dsn) as conn:
        for n, (owner, c) in enumerate(found):
            conn.execute(
                "INSERT INTO contribution (run_id, org_id, person_id, name, what, kind, on_date, items, why, reader,"
                " score, inputs) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (run_id, owner[1] if owner[0] == "org" else None, owner[1] if owner[0] == "person" else None,
                 c["name"], c["what"], c["kind"], min(i["at"] for i in c["shown"]).date(),
                 json.dumps([{"item": e["item"], "quote": e["quote"]} for e in c["items"]], ensure_ascii=False),
                 c["why"], c["reader"], scores[n], json.dumps(inputs[n])))
        for owner, items in owners.items():
            mine = [scores[n] for n, (o, _) in enumerate(found) if o == owner]
            conn.execute(
                "INSERT INTO contributor (run_id, org_id, person_id, score, inputs, before) VALUES (%s, %s, %s, %s, %s, %s)",
                (run_id, owner[1] if owner[0] == "org" else None, owner[1] if owner[0] == "person" else None,
                 round(sum(mine), 4), json.dumps({"contributions": len(mine), "items": len(items)}),
                 json.dumps({"items": len(before.get(owner, []))})))
        conn.execute("UPDATE contributor_run SET status = 'finished', ended_at = %s, tokens = %s, cost = %s, refused = %s"
                     " WHERE id = %s", (clock.now(), json.dumps(tokens), _cost(tokens, model, settings), refused, run_id))
    return run_id


def summary(dsn: str, run_id: int) -> str:
    """A run in one line: its owners and contributions, the contributions refused for their quotes, and its cost."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT cost, refused, (SELECT count(*) FROM contribution WHERE run_id = r.id) AS contributions,"
            " (SELECT count(*) FROM contributor WHERE run_id = r.id) AS owners FROM contributor_run r WHERE id = %s",
            (run_id,)).fetchone()
    return (f"run {run_id}: {row['owners']} owners, {row['contributions']} contributions,"
            f" {row['refused']} refused for their quotes, ${row['cost']}")


def window_end(dsn: str, run_id: int) -> datetime:
    """When a run's window ends."""
    with psycopg.connect(dsn) as conn:
        return conn.execute("SELECT at FROM contributor_run WHERE id = %s", (run_id,)).fetchone()[0]


def proxy(dsn: str, run_id: int, until: datetime) -> list[dict]:
    """The check that is not among the score's inputs: for each contribution, how many other owners we follow named
    it in an item dated after the run's window and up to until. A name matches as a phrase, ignoring case."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        at = conn.execute("SELECT at FROM contributor_run WHERE id = %s", (run_id,)).fetchone()["at"]
        out = []
        for c in conn.execute("SELECT id, org_id, person_id, name, score FROM contribution WHERE run_id = %s ORDER BY id",
                              (run_id,)).fetchall():
            named = conn.execute(
                "SELECT count(DISTINCT coalesce('org-' || ch.org_id, 'person-' || ch.person_id)) FROM item i"
                " JOIN item_time t ON t.item_id = i.id"
                " JOIN LATERAL (SELECT s.channel_id FROM sighting s WHERE s.item_id = i.id ORDER BY s.seen_at, s.channel_id"
                "               LIMIT 1) first ON true JOIN channel ch ON ch.id = first.channel_id"
                " WHERE t.at > %s AND t.at <= %s AND (coalesce(i.title, '') || ' ' || coalesce(i.text, '')) ILIKE %s"
                " AND NOT (ch.org_id IS NOT DISTINCT FROM %s AND ch.person_id IS NOT DISTINCT FROM %s)",
                (at, until, "%" + c["name"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",
                 c["org_id"], c["person_id"])).fetchone()["count"]
            out.append({"contribution": c["id"], "name": c["name"], "score": float(c["score"]), "after": named})
    return out


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = sum((a - mx) ** 2 for a in rx) ** 0.5
    sy = sum((b - my) ** 2 for b in ry) ** 0.5
    return round(cov / (sx * sy), 3) if sx and sy else None


def proxy_numbers(echoes: list[dict]) -> dict:
    """How the score agrees with the proxy: Spearman's rank correlation over all contributions, and the share named by
    another owner after the window in the top and the bottom quarter of scores, with their counts."""
    ordered = sorted(echoes, key=lambda e: e["score"])
    quarter = len(ordered) // 4
    low, high = ordered[:quarter], ordered[len(ordered) - quarter:] if quarter else []
    named = lambda part: sum(1 for e in part if e["after"] > 0)  # noqa: E731
    return {"contributions": len(echoes), "spearman": _spearman([e["score"] for e in echoes], [e["after"] for e in echoes]),
            "top_quarter_named": f"{named(high)} of {len(high)}", "bottom_quarter_named": f"{named(low)} of {len(low)}",
            "named_after": f"{named(echoes)} of {len(echoes)}"}


def sample(dsn: str, run_id: int, n: int, seed: int) -> list[dict]:
    """A sample of a run's contributions for a person to judge, drawn evenly across the four quarters of scores. The
    person writes yes or no in key: is it one of the owner's key contributions of the window?"""
    import random
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT c.id, coalesce(o.name, p.name) AS owner, c.name, c.what, c.kind, c.on_date, c.score, c.items"
            " FROM contribution c LEFT JOIN org o ON o.id = c.org_id LEFT JOIN person p ON p.id = c.person_id"
            " WHERE c.run_id = %s ORDER BY c.score, c.id", (run_id,)).fetchall()
    rng, quarter = random.Random(seed), max(1, len(rows) // 4)
    parts = [rows[k:k + quarter] for k in range(0, len(rows), quarter)][:4]
    drawn = []
    for k, part in enumerate(parts):
        drawn += rng.sample(part, min(len(part), n // 4 + (1 if k < n % 4 else 0)))
    rng.shuffle(drawn)
    return [{"contribution": r["id"], "owner": r["owner"], "name": r["name"], "what": r["what"], "kind": r["kind"],
             "date": str(r["on_date"]), "items": " ".join(str(i["item"]) for i in r["items"]),
             "score": str(r["score"]), "key": ""} for r in drawn]


def due(dsn: str, now: datetime, settings: Settings) -> bool:
    """Whether the timer runs contributors now: the setting is on, and the newest run of all owners, finished or still
    running, is older than contributors_every_days. A run that never finished counts as finished after a day."""
    if settings.contributors_every_days is None:
        return False
    with psycopg.connect(dsn) as conn:
        newest = conn.execute(
            "SELECT max(at) FROM contributor_run WHERE owners IS NULL AND (status = 'finished' OR started_at > %s)",
            (now - timedelta(days=1),)).fetchone()[0]
    return newest is None or newest <= now - timedelta(days=settings.contributors_every_days)
