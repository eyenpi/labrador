"""The labels: a model's answers about items, which measure the filter. The filter never reads them.

Claude Opus labels the sets the filter page names, through Anthropic's Batch API, at half the
price. Claude Sonnet labels the second labels and does not see the first. The truth the labeller
is tested on comes from the known events, the events of the cases, and noise picked by hand.
"""

import json
import random
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from labrador.cases import window_of
from labrador.filter import Decision, Versions, decide, seen_by_jev
from labrador.keys import forms, item_key
from labrador.questions import NAMES, load

PROMPT = Path(__file__).with_name("labeller.md")
# The version of the labeller's instructions, kept in each label. A test ties it to the file's text.
PROMPT_VERSION = 2
# The sets as the command names them, and as the table does. The labeller's own test has no set.
SETS = {"test": None, "tuning": "tuning", "check": "check", "repeats": "repeats", "second": "second labels"}


class Batches:
    """Anthropic's Message Batches API."""

    def __init__(self, key):
        import anthropic

        self.client = anthropic.Anthropic(api_key=key)

    def create(self, requests) -> str:
        return self.client.messages.batches.create(requests=requests).id

    def ended(self, batch_id) -> bool:
        return self.client.messages.batches.retrieve(batch_id).processing_status == "ended"

    def results(self, batch_id):
        return self.client.messages.batches.results(batch_id)


def instructions(questions=None) -> str:
    """The labeller's instructions: the file, then the filter's eleven questions with what a yes and a no mean."""
    questions = questions or load()
    lines = [
        f"- {name}: {q.instructions['question']} Yes: {q.criteria['true']['what']} No: {q.criteria['false']['what']}"
        for name, q in questions.asked.items()
    ]
    return PROMPT.read_text() + "\n".join(lines) + "\n"


def schema(repeat: bool) -> dict:
    yes_no = {"type": "boolean"}
    properties = {
        "information": yes_no, "investment_wants": yes_no, "ai_team_wants": yes_no,
        "signs": {"type": "object", "properties": {name: yes_no for name in NAMES}, "required": list(NAMES),
                  "additionalProperties": False},
    }
    if repeat:
        properties["repeat_adds_fact"] = yes_no
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _connector_of(conn) -> dict[int, str]:
    return {
        row["id"]: row["connector"]
        for row in conn.execute(
            "SELECT i.id, coalesce((SELECT min(c.connector) FROM sighting s JOIN channel c ON c.id = s.channel_id"
            " WHERE s.item_id = i.id), 'none') AS connector FROM item i ORDER BY i.id"
        )
    }


def _current(conn, settings, questions) -> list[dict]:
    version = Versions.of(settings, questions)
    return conn.execute(
        "SELECT item_id, result, total FROM filter_result WHERE questions = %s AND model = %s AND settings = %s"
        " ORDER BY item_id",
        (version.questions, version.model, Jsonb(version.settings)),
    ).fetchall()


def draw(conn, settings, set_name, questions=None) -> list[int]:
    """The items of a set, by number. The same seed draws the same items."""
    conn.row_factory = dict_row
    questions = questions or load()
    rng = random.Random(f"{settings.label_seed}-{set_name}")
    if set_name == "test":
        return [r["item_id"] for r in conn.execute(
            "SELECT DISTINCT item_id FROM label WHERE source IN ('known event', 'noise by hand') ORDER BY item_id")]
    if set_name == "tuning":
        groups = defaultdict(list)
        for number, connector in _connector_of(conn).items():
            groups[connector].append(number)
        return sorted(_evenly(rng, groups, settings.label_tuning))
    if set_name == "repeats":
        repeats = [r["item_id"] for r in _current(conn, settings, questions) if r["result"] == "repeat"]
        return sorted(rng.sample(repeats, min(settings.label_repeats, len(repeats))))
    tuning = {r["item_id"] for r in conn.execute("SELECT item_id FROM label WHERE item_set = 'tuning'")}
    if set_name == "check":
        rows = [r for r in _current(conn, settings, questions) if r["item_id"] not in tuning]
        kept = [r["item_id"] for r in rows if r["result"] == "kept"]
        dropped = [r["item_id"] for r in rows if r["result"] in ("routine", "not information")]
        return sorted(rng.sample(kept, min(settings.label_check_kept, len(kept)))
                      + rng.sample(dropped, min(settings.label_check_dropped, len(dropped))))
    # The second labels: the labelled items whose sum lies closest to the bar.
    labelled = {r["item_id"] for r in conn.execute(
        "SELECT item_id FROM label WHERE source = 'claude opus' AND item_set IN ('tuning', 'check')")}
    near = sorted(
        (abs(r["total"] - Decimal(str(settings.keep_from))), r["item_id"])
        for r in _current(conn, settings, questions) if r["item_id"] in labelled and r["total"] is not None
    )
    return sorted(number for _, number in near[: settings.label_second])


def _evenly(rng, groups: dict, n: int) -> list[int]:
    """n items drawn at random, as evenly across the groups as their sizes allow."""
    left = {name: sorted(items) for name, items in groups.items()}
    chosen = []
    while n > len(chosen) and any(left.values()):
        open_groups = [name for name in sorted(left) if left[name]]
        share, extra = divmod(n - len(chosen), len(open_groups))
        for i, name in enumerate(open_groups):
            take = min(share + (i < extra), len(left[name]))
            picked = rng.sample(left[name], take)
            chosen += picked
            left[name] = [item for item in left[name] if item not in set(picked)]
    return chosen


def truth(dsn, noise_keys, *, clock) -> list[str]:
    """The labels the labeller is tested on, in place of those held before: the known events and
    the events of the cases that we hold, as wanted, and the noise picked by hand, as not information."""
    now = clock.now()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        held, empty = {}, set()
        for row in conn.execute("SELECT id, key, title, text FROM item"):
            for form in forms(row["key"]):
                held.setdefault(form, row["id"])
            # Nobody can judge an item with no text and no title, so it is not a test of the labeller.
            if not (row["title"] or "").strip() and not (row["text"] or "").strip():
                empty.add(row["id"])

        def find(address):
            return next((held[k] for k in forms(item_key(address)) if k in held), None) if address else None

        def by_key(key):
            return next((held[k] for k in forms(key) if k in held), None) or find(key)

        conn.execute("DELETE FROM label WHERE source IN ('known event', 'noise by hand')")
        rows, lines = {}, []
        known = conn.execute("SELECT * FROM known_item ORDER BY id").fetchall()
        missing, nothing = [], []
        for event in known:
            number = next((n for a in [event["primary_address"], *event["other_addresses"]] if (n := find(a))), None)
            if number is None:
                missing.append(f"{event['list']} {event['event']}")
                continue
            if number in empty:
                nothing.append(f"{event['list']} {event['event']}")
                continue
            team = "investment_wants" if event["list"] == "investment" else "ai_team_wants"
            rows.setdefault(number, {"source": "known event", "investment_wants": None, "ai_team_wants": None})[team] = True
        lines.append(
            f"Known events held: {len(known) - len(missing)} of {len(known)}."
            + (f" Not held: {', '.join(missing)}." if missing else "")
            + (f" Held with nothing to read, so left out: {', '.join(nothing)}." if nothing else "")
        )
        events = [e for e in conn.execute("SELECT * FROM case_event WHERE address IS NOT NULL AND channel_id IS NOT NULL")]
        found = [n for e in events if (n := find(e["address"])) and n not in empty]
        for number in found:
            rows.setdefault(number, {"source": "known event", "investment_wants": None, "ai_team_wants": None})["investment_wants"] = True
        lines.append(f"Events of the cases held: {len(found)} of {len(events)}.")
        lost = []
        for key in noise_keys:
            number = by_key(key)
            if number is None:
                lost.append(key)
            else:
                rows[number] = {"source": "noise by hand", "information": False, "investment_wants": False, "ai_team_wants": False}
        lines.append(f"Noise items held: {len(noise_keys) - len(lost)} of {len(noise_keys)}." + (f" Not held: {', '.join(lost)}." if lost else ""))
        for number, row in rows.items():
            conn.execute(
                "INSERT INTO label (item_id, source, information, investment_wants, ai_team_wants, labelled_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (number, row["source"], row.get("information", True), row["investment_wants"], row["ai_team_wants"], now),
            )
    return lines


def label(dsn, settings, set_name, *, batches, clock, batch_id=None, again=False, say=None, questions=None) -> list[str]:
    """Label the items of a set, in one batch.

    A set is drawn once. Each item sent gets its label row at once, with no answer yet, so the
    set stays as it was drawn and nothing is paid for twice: a run sends nothing while items
    wait for an answer, unless asked to send them again. A set labelled under earlier
    instructions is labelled again, and those labels go. The batch is waited for up to
    label_wait_minutes. One that has not ended by then is read later with batch_id. say gets
    each line as soon as it is known, so the batch's id is never lost.
    """
    questions = questions or load()
    second = set_name == "second"
    model = settings.label_second_model if second else settings.label_model
    source = "claude sonnet" if second else "claude opus"
    item_set = SETS[set_name]
    lines = []

    def tell(line):
        lines.append(line)
        if say:
            say(line)

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        mine = "source = %s AND item_set IS NOT DISTINCT FROM %s"
        old = sorted(r["item_id"] for r in conn.execute(
            f"DELETE FROM label WHERE {mine} AND prompt <> %s RETURNING item_id", (source, item_set, PROMPT_VERSION)))
        if old:
            tell(f"{set_name}: {len(old)} labels made under earlier instructions removed.")
        rows = conn.execute(f"SELECT item_id, labelled_at FROM label WHERE {mine}", (source, item_set)).fetchall()
        if batch_id is None:
            if not rows:
                # A set labelled before keeps its items. Only a new one is drawn.
                todo = old or draw(conn.cursor(row_factory=dict_row), settings, set_name, questions)
                with conn.transaction():
                    for number in todo:
                        conn.execute(
                            "INSERT INTO label (item_id, source, model, prompt, item_set) VALUES (%s, %s, %s, %s, %s)",
                            (number, source, model, PROMPT_VERSION, item_set),
                        )
            else:
                waiting = [r["item_id"] for r in rows if r["labelled_at"] is None]
                if not waiting:
                    return lines + [f"{set_name}: all {len(rows)} items are labelled."]
                if not again:
                    return lines + [f"{set_name}: {len(waiting)} items were sent and have no answer."
                                    " Read their batch with --batch, or send them again with --again."]
                todo = waiting
            items = {r["id"]: r for r in conn.execute("SELECT id, address, title, text FROM item WHERE id = ANY(%s)", (todo,))}
            firsts = _first_items(conn, settings, questions, todo) if set_name == "repeats" else {}
            requests = [_request(items[n], settings, model, questions, firsts.get(n)) for n in todo]
            batch_id = batches.create(requests)
            tell(f"{set_name}: {len(todo)} items sent to {model} in batch {batch_id}.")
        waited = 0.0
        while not batches.ended(batch_id):
            if waited + settings.label_poll_seconds > settings.label_wait_minutes * 60:
                tell(f"Batch {batch_id} is still running. Read it later with: label {set_name} --batch {batch_id}")
                return lines
            clock.sleep(settings.label_poll_seconds)
            waited += settings.label_poll_seconds
        written, failed, tokens = 0, [], {"input": 0, "written": 0, "cached": 0, "output": 0}
        for result in batches.results(batch_id):
            number = int(result.custom_id)
            if result.result.type != "succeeded":
                error = getattr(result.result, "error", None)
                inner = getattr(error, "error", None)
                failed.append(f"{inner.type}: {inner.message}" if inner else result.result.type)
                continue
            message = result.result.message
            usage = message.usage
            tokens["input"] += usage.input_tokens or 0
            tokens["written"] += usage.cache_creation_input_tokens or 0
            tokens["cached"] += usage.cache_read_input_tokens or 0
            tokens["output"] += usage.output_tokens or 0
            try:
                given = json.loads(next(b.text for b in message.content if b.type == "text"))
                signs = {name: bool(given["signs"][name]) for name in NAMES}
            except (StopIteration, ValueError, KeyError, TypeError) as error:
                failed.append(f"the answer could not be read: {error}")
                continue
            written += conn.execute(
                f"UPDATE label SET model = %s, information = %s, investment_wants = %s, ai_team_wants = %s, signs = %s,"
                f" repeat_adds_fact = %s, labelled_at = %s WHERE item_id = %s AND {mine} AND labelled_at IS NULL",
                (message.model, bool(given["information"]), bool(given["investment_wants"]), bool(given["ai_team_wants"]),
                 Jsonb(signs), given.get("repeat_adds_fact"), clock.now(), number, source, item_set),
            ).rowcount
    line = f"{set_name}: {written} labelled"
    if failed:
        line += f", {len(failed)} failed, the first: {failed[0].rstrip('.')}. Send those again with --again."
    tell(line + ("" if failed else "."))
    price_in, price_out = (Decimal(str(p)) for p in settings.label_prices_usd[model])
    cost = (
        tokens["input"] * price_in + tokens["written"] * price_in * Decimal(str(settings.label_cache_write_share))
        + tokens["cached"] * price_in * Decimal(str(settings.label_cache_read_share)) + tokens["output"] * price_out
    ) / 1_000_000 * Decimal(str(settings.label_batch_share))
    tell(
        f"Tokens: {tokens['input']} input, {tokens['written']} written to the cache, {tokens['cached']} read from it,"
        f" {tokens['output']} output. About ${cost:.4f} at half price."
    )
    return lines


def _first_items(conn, settings, questions, numbers) -> dict[int, dict]:
    version = Versions.of(settings, questions)
    rows = conn.execute(
        "SELECT r.item_id, i.address, i.title, i.text FROM filter_result r JOIN item i ON i.id = r.first_item_id"
        " WHERE r.item_id = ANY(%s) AND r.questions = %s AND r.model = %s AND r.settings = %s",
        (numbers, version.questions, version.model, Jsonb(version.settings)),
    )
    return {r["item_id"]: r for r in rows}


def _request(item, settings, model, questions, first=None) -> dict:
    """One request of a batch: the instructions, then the item as Jev reads it, and its first item for a repeat."""
    seen = (seen_by_jev(item, settings) or {"item": {"title": item["title"], "address": item["address"]}})["item"]
    content = {"title": seen.get("title"), "address": seen.get("address"), "text": seen.get("text", "")}
    if first is not None:
        first_seen = (seen_by_jev(first, settings) or {"item": {"title": first["title"], "address": first["address"]}})["item"]
        content["first_item"] = {"title": first_seen.get("title"), "address": first_seen.get("address"),
                                 "text": first_seen.get("text", "")}
    return {
        "custom_id": str(item["id"]),
        "params": {
            "model": model,
            "max_tokens": settings.label_max_tokens,
            "system": [{"type": "text", "text": instructions(questions), "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": json.dumps(content, ensure_ascii=False)}],
            "output_config": {"effort": settings.label_effort,
                              "format": {"type": "json_schema", "schema": schema(first is not None)}},
        },
    }


def test_report(dsn, settings) -> list[str]:
    """The labeller's own test: known events and events of the cases must be wanted, noise must not be information."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT t.item_id, t.source, i.title, i.key, o.information, o.investment_wants, o.ai_team_wants"
            " FROM label t JOIN label o ON o.item_id = t.item_id AND o.source = 'claude opus' AND o.item_set IS NULL"
            " AND o.labelled_at IS NOT NULL AND o.prompt = %s"
            " JOIN item i ON i.id = t.item_id WHERE t.source IN ('known event', 'noise by hand') ORDER BY t.item_id",
            (PROMPT_VERSION,),
        ).fetchall()
    wrong = []
    for r in rows:
        name = f"item {r['item_id']}, {r['title'] or r['key']}"
        if r["source"] == "known event" and not (r["investment_wants"] or r["ai_team_wants"]):
            wrong.append(f"  {name}: a known event, and the labeller wants it for neither team.")
        elif r["source"] == "noise by hand" and r["information"]:
            wrong.append(f"  {name}: noise picked by hand, and the labeller calls it information.")
    allowed = settings.label_test_allowed_wrong
    return [f"The labeller's own test: {len(wrong)} wrong of {len(rows)}."
            f" More than {allowed} wrong means its instructions are fixed first.", *wrong]


def bars(dsn, settings, set_name="tuning", questions=None) -> list[str]:
    """For each bar the settings list, on a labelled set: how many items are kept, and which wanted items are lost.

    The decisions are made again from Jev's stored answers, as a changed bar would make them.
    An item is wanted when the labeller wants it for either team. A repeat is never counted lost:
    it goes to step 3 through its first item.
    """
    questions = questions or load()
    version = Versions.of(settings, questions)
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT DISTINCT ON (r.item_id) r.item_id, r.answers, r.result, r.first_item_id, r.reason,"
            " (l.investment_wants OR l.ai_team_wants) AS wanted FROM label l JOIN filter_result r ON r.item_id = l.item_id"
            " WHERE l.source = 'claude opus' AND l.item_set = %s AND l.labelled_at IS NOT NULL AND l.prompt = %s"
            " AND r.questions = %s AND r.model = %s AND (r.settings->>'words_to_jev')::int = %s"
            " ORDER BY r.item_id, r.id DESC",
            (SETS[set_name], PROMPT_VERSION, version.questions, version.model, settings.words_to_jev),
        ).fetchall()
    lines = [f"On the {set_name} set, {len(rows)} items, {sum(1 for r in rows if r['wanted'])} of them wanted."]
    if not rows:
        return lines
    for name, bars_tried in (("keep_from", settings.label_keep_bars), ("off_topic_below", settings.label_off_topic_bars)):
        for bar in bars_tried:
            trial = settings.model_copy(update={name: bar})
            kept, lost = 0, []
            for r in rows:
                if not r["answers"]:
                    decision = Decision(r["result"], r["reason"], None)
                else:
                    answers = {k: Decimal(str(v)) for k, v in r["answers"].items()}
                    repeat = (r["first_item_id"], "overlap" if r["reason"].endswith("its text") else "link") if r["first_item_id"] else None
                    decision = decide(answers, trial, repeat)
                kept += decision.result == "kept"
                if r["wanted"] and decision.result in ("routine", "not information"):
                    lost.append((decision.total, r["item_id"]))
            wanted = sum(1 for r in rows if r["wanted"])
            names = ", ".join(f"item {n} ({t:.2f})" if t is not None else f"item {n}" for t, n in sorted(lost, key=lambda x: (x[0] or 0, x[1])))
            lines.append(
                f"{name} {bar:.2f}: {kept} of {len(rows)} kept ({kept / len(rows):.0%}), {len(lost)} of {wanted} wanted lost"
                + (f": {names}" if lost else "")
            )
    return lines


def _bounds(part, whole, z) -> tuple[float, float]:
    """The Wilson interval of a share. With nothing counted it is 0 to 1."""
    if not whole:
        return 0.0, 1.0
    p = part / whole
    centre = (p + z * z / (2 * whole)) / (1 + z * z / whole)
    half = z * ((p * (1 - p) / whole + z * z / (4 * whole * whole)) ** 0.5) / (1 + z * z / whole)
    return max(0.0, centre - half), min(1.0, centre + half)


def _share(part, whole, z) -> str:
    """A share with its count and its 95% Wilson interval."""
    if not whole:
        return f"{part} of 0"
    low, high = _bounds(part, whole, z)
    return f"{part} of {whole}, {part / whole:.0%} (95%: {low:.0%} to {high:.0%})"


def numbers(dsn, settings, questions=None) -> list[str]:
    """The numbers of the check set, as the filter page lists them under "The numbers", from the labels and
    the results under the current versions. Recall is estimated from the two halves of the check set, each
    weighted by the size of its pile: what the filter kept, and what it dropped or called routine."""
    questions = questions or load()
    version = Versions.of(settings, questions)
    z = settings.label_z
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        everything = conn.execute(
            "SELECT r.item_id, r.result, r.answers, r.total, r.reason, i.title, i.key,"
            " coalesce((SELECT min(c.connector) FROM sighting s JOIN channel c ON c.id = s.channel_id"
            "           WHERE s.item_id = r.item_id), 'none') AS connector,"
            " EXISTS (SELECT 1 FROM sighting s JOIN channel c ON c.id = s.channel_id JOIN org o ON o.id = c.org_id"
            "         WHERE s.item_id = r.item_id AND o.kind = 'lab') AS from_lab"
            " FROM filter_result r JOIN item i ON i.id = r.item_id"
            " WHERE r.questions = %s AND r.model = %s AND r.settings = %s",
            (version.questions, version.model, Jsonb(version.settings)),
        ).fetchall()
        answered = "labelled_at IS NOT NULL AND prompt = %s"
        labelled = {
            (r["item_set"], r["item_id"]): r
            for r in conn.execute(f"SELECT * FROM label WHERE source = 'claude opus' AND item_set IS NOT NULL AND {answered}",
                                  (PROMPT_VERSION,))
        }
        second = {r["item_id"]: r for r in conn.execute(f"SELECT * FROM label WHERE source = 'claude sonnet' AND {answered}",
                                                         (PROMPT_VERSION,))}
    by_item = {r["item_id"]: r for r in everything}

    def wanted(label, team=None):
        return bool(label["ai_team_wants"]) if team == "ai" else bool(label["investment_wants"]) if team == "investment" else bool(label["investment_wants"] or label["ai_team_wants"])

    pile = {"kept": [r for r in everything if r["result"] == "kept"],
            "dropped": [r for r in everything if r["result"] in ("routine", "not information")]}
    check = {name: [(by_item[n], l) for (s, n), l in labelled.items() if s == "check" and n in by_item
                    and (by_item[n]["result"] == "kept") == (name == "kept") and by_item[n]["result"] != "repeat"]
             for name in pile}

    def recall(keep=lambda item: True, team=None):
        """For the items keep() lets in: the estimated wanted items kept and lost, and recall with its interval.

        Each half's share of wanted items, times the size of its pile, estimates the wanted items in that
        pile. The interval puts each half's Wilson bounds together, the low end with the most that may
        have been lost and the high end with the least. None and the reason when there is no estimate.
        """
        found, ends = {}, {}
        for name in pile:
            size = sum(1 for r in pile[name] if keep(r))
            sampled = [l for r, l in check[name] if keep(r)]
            if size and not sampled:
                return None, f"not known, nothing sampled from what it {'kept' if name == 'kept' else 'dropped'}"
            hits = sum(wanted(l, team) for l in sampled)
            found[name] = size * hits / len(sampled) if sampled else 0.0
            ends[name] = tuple(size * b for b in _bounds(hits, len(sampled), z)) if sampled else (0.0, 0.0)
        if not found["kept"] + found["dropped"]:
            return None, "no wanted item in the check set"
        (kept_low, kept_high), (lost_low, lost_high) = ends["kept"], ends["dropped"]
        low = kept_low / (kept_low + lost_high) if kept_low + lost_high else 0.0
        high = kept_high / (kept_high + lost_low) if kept_high + lost_low else 1.0
        share = found["kept"] / (found["kept"] + found["dropped"])
        return (found["kept"], found["dropped"]), f"{share:.0%} (95%: {low:.0%} to {high:.0%})"

    lines = [f"Check set: {len(check['kept'])} of {len(pile['kept'])} kept items and {len(check['dropped'])} of"
             f" {len(pile['dropped'])} dropped or routine items labelled. {len(everything)} items in all."]
    counts, said = recall()
    lines.append(f"Recall: {said}." + (f" Wanted items: about {counts[0]:.0f} kept and {counts[1]:.0f} lost." if counts else ""))
    for team in ("investment", "ai"):
        lines.append(f"  for the {'investment' if team == 'investment' else 'AI'} team: {recall(team=team)[1]}")
    for connector in sorted({r["connector"] for r in everything}):
        found, said = recall(lambda r, c=connector: r["connector"] == c)
        lines.append(f"  {connector}: {said}" + (f", about {found[0]:.0f} kept and {found[1]:.0f} lost" if found else ""))
    lines.append("Wanted items lost in the check set, each read by a person:")
    for item, label in sorted(check["dropped"], key=lambda pair: pair[0]["item_id"]):
        if wanted(label):
            signs = ", ".join(n.replace("_", " ") for n in NAMES if (item["answers"] or {}).get(n, 0) >= settings.named_from)
            lines.append(f"  item {item['item_id']}, {item['connector']}, {(item['title'] or item['key'])[:80]}: {item['reason']}"
                         f" (sum {item['total'] if item['total'] is not None else '-'};"
                         f" Jev's signs from {settings.named_from}: {signs or 'none'})")
    lines.append(f"Precision, the kept items that are wanted: {_share(sum(wanted(l) for _, l in check['kept']), len(check['kept']), z)}")
    lines.append(f"Share of all items kept: {_share(len(pile['kept']), len(everything), z)}")
    repeats = [l for (s, _), l in labelled.items() if s == "repeats"]
    lines.append(f"Repeats that carry a fact their first item lacks: {sum(bool(l['repeat_adds_fact']) for l in repeats)} of {len(repeats)}")
    pairs = [(labelled.get(("tuning", n)) or labelled.get(("check", n)), l) for n, l in second.items()]
    pairs = [(a, b) for a, b in pairs if a]
    lines.append(f"The two labellers agree on wanted: {_share(sum(wanted(a) == wanted(b) for a, b in pairs), len(pairs), z)};"
                 f" on information: {_share(sum(a['information'] == b['information'] for a, b in pairs), len(pairs), z)}")
    both = [(by_item[n], l) for (s, n), l in labelled.items() if s in ("tuning", "check") and n in by_item and by_item[n]["answers"]]
    bands = settings.label_bands
    lines.append(f"For each sign: agreement of Jev from {settings.named_from} with the labeller; how often the labeller says"
                 f" yes in {bands} bands of Jev's probability; and how often Jev says yes on wanted and on unwanted items.")

    def band(p):
        # Jev answers in hundredths. Counting in whole hundredths puts an answer on a band's edge in the band above.
        return min(round(p * 100) * bands // 100, bands - 1)

    for name in NAMES:
        agree = sum((item["answers"][name] >= settings.named_from) == bool(label["signs"][name]) for item, label in both)
        counted = []
        for i in range(bands):
            inside = [bool(label["signs"][name]) for item, label in both if band(item["answers"][name]) == i]
            counted.append(f"{i / bands:.1f}-{(i + 1) / bands:.1f}: {sum(inside)}/{len(inside)}")
        on_wanted = [item["answers"][name] >= settings.named_from for item, label in both if wanted(label)]
        on_unwanted = [item["answers"][name] >= settings.named_from for item, label in both if not wanted(label)]
        lines.append(f"  {name}: agree {_share(agree, len(both), z)}; bands {'; '.join(counted)};"
                     f" yes on wanted {sum(on_wanted)}/{len(on_wanted)}, on unwanted {sum(on_unwanted)}/{len(on_unwanted)}")
    price_in, price_out = settings.label_prices_usd[settings.step3_model]
    each = (settings.step3_tokens_in * price_in + settings.step3_tokens_out * price_out) / 1_000_000
    plain_kept = sum(1 for r in everything if r["from_lab"] and r["result"] != "repeat")
    plain_counts, plain_said = recall(lambda r: not r["from_lab"])

    def lost(found, said, count):
        return f"about {count(found):.0f} wanted lost" if found else f"wanted lost {said}"

    lines.append(f"Three ways, with step 3 assumed to read {settings.step3_tokens_in} and write {settings.step3_tokens_out}"
                 f" tokens on {settings.step3_model}, ${each:.3f} an item:")
    # Keeping everything sends every item to step 3, repeats too.
    lines.append(f"  keep everything: {len(everything)} kept, 0 wanted lost, ${len(everything) * each:.2f}")
    lines.append(f"  the plain rule, a lab's own channel: {plain_kept} kept,"
                 f" {lost(plain_counts, plain_said, lambda f: f[0] + f[1])}, ${plain_kept * each:.2f}")
    lines.append(f"  the filter: {len(pile['kept'])} kept, {lost(counts, recall()[1], lambda f: f[1])}, ${len(pile['kept']) * each:.2f}")
    return lines
