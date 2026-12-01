"""The labels: a model's answers about items, which measure the filter. The filter never reads them.

Claude Opus labels the sets the filter page names, through Anthropic's Batch API, at half the
price. Claude Sonnet labels the second labels and does not see the first. The truth the labeller
is tested on comes from the known events, the events of the cases, and noise picked by hand.
"""

import json
import random
from statistics import NormalDist
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from labrador.filter import PRERELEASE, Decision, Versions, decide, seen_by_jev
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


def drawn_under(settings, questions=None) -> dict:
    """The versions a set is drawn under: the questions', Jev's model and the settings that decide a result."""
    version = Versions.of(settings, questions or load())
    return {"questions": version.questions, "model": version.model, "settings": version.settings}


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
    if set_name == "check":
        # Never an item of the tuning set, nor of a check set drawn before.
        seen = {r["item_id"] for r in conn.execute("SELECT item_id FROM label WHERE item_set IN ('tuning', 'check')")}
        rows = [r for r in _current(conn, settings, questions) if r["item_id"] not in seen]
        kept = [r["item_id"] for r in rows if r["result"] == "kept"]
        dropped = [r["item_id"] for r in rows if r["result"] in ("routine", "not information")]
        return sorted(rng.sample(kept, min(settings.label_check_kept, len(kept)))
                      + rng.sample(dropped, min(settings.label_check_dropped, len(dropped))))
    # The second labels: the items Opus has answered for whose sum lies closest to the bar.
    labelled = {r["item_id"] for r in conn.execute(
        "SELECT item_id FROM label WHERE source = 'claude opus' AND item_set IN ('tuning', 'check')"
        " AND labelled_at IS NOT NULL AND prompt = %s", (PROMPT_VERSION,))}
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


def _truth(conn) -> dict:
    """The known events and the events of the cases that we hold, each with its item, and those we do not.

    An item with no text and no title is held with nothing to read: nobody can judge it."""
    held, empty = {}, set()
    for row in conn.execute("SELECT id, key, title, text FROM item"):
        for form in forms(row["key"]):
            held.setdefault(form, row["id"])
        if not (row["title"] or "").strip() and not (row["text"] or "").strip():
            empty.add(row["id"])

    def find(address):
        return next((held[k] for k in forms(item_key(address)) if k in held), None) if address else None

    known, missing, nothing = [], [], []
    for event in conn.execute("SELECT * FROM known_item ORDER BY id"):
        name = f"{event['list']} {event['event']}"
        number = next((n for a in [event["primary_address"], *event["other_addresses"]] if (n := find(a))), None)
        if number is None:
            missing.append(name)
        elif number in empty:
            nothing.append(name)
        else:
            known.append((name, event["list"], number))
    events = conn.execute(
        "SELECT what, address FROM case_event WHERE address IS NOT NULL AND channel_id IS NOT NULL ORDER BY case_id, id"
    ).fetchall()
    found = [(e["what"], n) for e in events if (n := find(e["address"])) and n not in empty]
    return {"known": known, "missing": missing, "nothing": nothing, "events": found, "all_events": len(events),
            "find": lambda key: next((held[k] for k in forms(key) if k in held), None) or find(key)}


def truth(dsn, noise_keys, *, clock) -> list[str]:
    """The labels the labeller is tested on, in place of those held before: the known events and
    the events of the cases that we hold, as wanted, and the noise picked by hand, as not information."""
    now = clock.now()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        held = _truth(conn)
        conn.execute("DELETE FROM label WHERE source IN ('known event', 'noise by hand')")
        rows = {}
        for _, kind, number in held["known"]:
            team = "investment_wants" if kind == "investment" else "ai_team_wants"
            rows.setdefault(number, {"source": "known event", "investment_wants": None, "ai_team_wants": None})[team] = True
        all_known = len(held["known"]) + len(held["missing"]) + len(held["nothing"])
        lines = [
            f"Known events held: {all_known - len(held['missing'])} of {all_known}."
            + (f" Not held: {', '.join(held['missing'])}." if held["missing"] else "")
            + (f" Held with nothing to read, so left out: {', '.join(held['nothing'])}." if held["nothing"] else "")
        ]
        for _, number in held["events"]:
            rows.setdefault(number, {"source": "known event", "investment_wants": None, "ai_team_wants": None})["investment_wants"] = True
        lines.append(f"Events of the cases held: {len(held['events'])} of {held['all_events']}.")
        lost = []
        for key in noise_keys:
            number = held["find"](key)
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


def label(dsn, settings, set_name, *, batches, clock, again=False, new=False, say=None, questions=None) -> list[str]:
    """Label the items of a set, through the Batch API.

    A set is drawn once, and each of its items gets a label row at once. A row keeps the batch its item
    went in, so a run first reads the batches that still owe answers, and never sends an item whose
    batch is running. It then sends the items never sent, and, when asked with again, those whose
    batch ended without an answer for them. New labeller instructions, or another model, label the
    same items again. A check set measures the filter it was drawn from: after the questions or bars
    change it is not used, and new draws another, which takes none of the items labelled before. A
    batch is waited for up to label_wait_minutes. say gets each line as soon as it is known.
    """
    questions = questions or load()
    second = set_name == "second"
    model = settings.label_second_model if second else settings.label_model
    source = "claude sonnet" if second else "claude opus"
    item_set = SETS[set_name]
    under = drawn_under(settings, questions)
    lines = []

    def tell(line):
        lines.append(line)
        if say:
            say(line)

    mine = "source = %s AND item_set IS NOT DISTINCT FROM %s"
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:

        def latest():
            """The rows of the set's last draw."""
            return conn.execute(
                f"SELECT item_id, labelled_at, batch, drawn_at, drawn_under FROM label WHERE {mine}"
                f" AND drawn_at IS NOT DISTINCT FROM (SELECT max(drawn_at) FROM label WHERE {mine}) ORDER BY item_id",
                (source, item_set, source, item_set),
            ).fetchall()

        def put(numbers, drawn_at, drawn):
            for number in numbers:
                conn.execute(
                    "INSERT INTO label (item_id, source, model, prompt, item_set, drawn_at, drawn_under)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (number, source, model, PROMPT_VERSION, item_set, drawn_at, Jsonb(drawn)),
                )

        # In one transaction, so a crash can't leave a set half removed.
        with conn.transaction():
            old = conn.execute(
                f"DELETE FROM label WHERE {mine} AND (prompt <> %s OR model IS DISTINCT FROM %s)"
                " RETURNING item_id, drawn_at, drawn_under",
                (source, item_set, PROMPT_VERSION, model),
            ).fetchall()
            if old:
                tell(f"{set_name}: {len(old)} labels made under earlier instructions, or by another model, removed.")
                for r in old:
                    put([r["item_id"]], r["drawn_at"], r["drawn_under"])
            rows = latest()
            stale = set_name == "check" and rows and rows[0]["drawn_under"] != under
            if new and not stale:
                return lines + [f"{set_name}: the set was drawn under these versions of the questions and bars, so no new one is drawn."]
            if stale and not new:
                return lines + [f"{set_name}: the set was drawn under other versions of the questions or bars."
                                f" Draw a new one with: label {set_name} --new"]
            if not rows or new:
                put(draw(conn.cursor(row_factory=dict_row), settings, set_name, questions), clock.now(), under)
                rows = latest()

        def read(batch_id) -> list[str] | None:
            """Wait for a batch and keep its answers. The reasons the failed items failed, or None while it runs."""
            waited = 0.0
            while not batches.ended(batch_id):
                if waited + settings.label_poll_seconds > settings.label_wait_minutes * 60:
                    tell(f"Batch {batch_id} of {set_name} is still running. Run label {set_name} again later to read it.")
                    return None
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
                text = next((b.text for b in message.content if b.type == "text"), None)
                if text is None:
                    # Such as thinking that used every token, or a refusal.
                    failed.append(f"no answer, it stopped at {message.stop_reason}")
                    continue
                try:
                    given = json.loads(text)
                    signs = {name: bool(given["signs"][name]) for name in NAMES}
                except (ValueError, KeyError, TypeError) as error:
                    failed.append(f"the answer could not be read: {type(error).__name__} {error}")
                    continue
                # Only a row of this set that waits for an answer takes it.
                if not conn.execute(
                    f"UPDATE label SET information = %s, investment_wants = %s, ai_team_wants = %s, signs = %s,"
                    f" repeat_adds_fact = %s, labelled_at = %s WHERE item_id = %s AND {mine}"
                    f" AND labelled_at IS NULL",
                    (bool(given["information"]), bool(given["investment_wants"]), bool(given["ai_team_wants"]),
                     Jsonb(signs), given.get("repeat_adds_fact"), clock.now(), number, source, item_set),
                ).rowcount:
                    continue
                written += 1
                usage = message.usage
                tokens["input"] += usage.input_tokens or 0
                tokens["written"] += usage.cache_creation_input_tokens or 0
                tokens["cached"] += usage.cache_read_input_tokens or 0
                tokens["output"] += usage.output_tokens or 0
            return written, failed, tokens

        def report(written, failed, tokens):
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

        # First the batches that still owe answers. A failed item's batch is read again, and pays nothing.
        reasons = []
        for batch_id in sorted({r["batch"] for r in rows if r["batch"] and r["labelled_at"] is None}):
            got = read(batch_id)
            if got is None:
                return lines
            reasons += got[1]
            if got[0]:
                report(*got)
        rows = latest()
        unsent = [r["item_id"] for r in rows if r["batch"] is None]
        failed = [r["item_id"] for r in rows if r["batch"] and r["labelled_at"] is None]
        if failed and not again:
            tell(f"{set_name}: {len(failed)} items were sent and got no answer"
                 + (f", the first: {reasons[0].rstrip('.')}" if reasons else "") + ". Send them again with --again.")
        todo = unsent + (failed if again else [])
        if not todo:
            if not failed:
                tell(f"{set_name}: all {len(rows)} items are labelled.")
            return lines
        items = {r["id"]: r for r in conn.execute("SELECT id, address, title, text FROM item WHERE id = ANY(%s)", (todo,))}
        firsts = _first_items(conn, settings, questions, todo) if set_name == "repeats" else {}
        batch_id = batches.create([_request(items[n], settings, model, questions, firsts.get(n)) for n in todo])
        conn.execute(f"UPDATE label SET batch = %s WHERE item_id = ANY(%s) AND {mine}", (batch_id, todo, source, item_set))
        tell(f"{set_name}: {len(todo)} items sent to {model} in batch {batch_id}.")
        got = read(batch_id)
        if got is not None:
            report(*got)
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
    """The labeller's own test: known events and events of the cases must be wanted, noise must not be information.
    An item with no answer is named, and is not counted right."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT t.item_id, t.source, i.title, i.key, o.labelled_at, o.information, o.investment_wants, o.ai_team_wants"
            " FROM label t JOIN item i ON i.id = t.item_id LEFT JOIN label o ON o.item_id = t.item_id"
            " AND o.source = 'claude opus' AND o.item_set IS NULL AND o.labelled_at IS NOT NULL AND o.prompt = %s"
            " WHERE t.source IN ('known event', 'noise by hand') ORDER BY t.item_id",
            (PROMPT_VERSION,),
        ).fetchall()
    wrong, missing = [], []
    for r in rows:
        name = f"item {r['item_id']}, {r['title'] or r['key']}"
        if r["labelled_at"] is None:
            missing.append(f"  {name}: no answer from the labeller.")
        elif r["source"] == "known event" and not (r["investment_wants"] or r["ai_team_wants"]):
            wrong.append(f"  {name}: a known event, and the labeller wants it for neither team.")
        elif r["source"] == "noise by hand" and r["information"]:
            wrong.append(f"  {name}: noise picked by hand, and the labeller calls it information.")
    allowed = settings.label_test_allowed_wrong
    return [f"The labeller's own test: {len(wrong)} wrong of {len(rows) - len(missing)}"
            + (f", and {len(missing)} with no answer" if missing else "")
            + f". More than {allowed} wrong means its instructions are fixed first.", *wrong, *missing]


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
            f" (SELECT {PRERELEASE} FROM item WHERE id = r.item_id) AS prerelease,"
            " (l.investment_wants OR l.ai_team_wants) AS wanted FROM label l JOIN filter_result r ON r.item_id = l.item_id"
            " WHERE l.source = 'claude opus' AND l.item_set = %s AND l.labelled_at IS NOT NULL AND l.prompt = %s"
            " AND r.questions = %s AND r.model = %s AND (r.settings->>'words_to_jev')::int = %s"
            " ORDER BY r.item_id, r.id DESC",
            (SETS[set_name], PROMPT_VERSION, version.questions, version.model, settings.words_to_jev),
        ).fetchall()
    lines = [f"On the {set_name} set, {len(rows)} items, {sum(1 for r in rows if r['wanted'])} of them wanted."]
    if not rows:
        return lines
    tried = (("keep_from", settings.label_keep_bars), ("off_topic_below", settings.label_off_topic_bars),
             ("says_nothing_below", settings.label_says_nothing_bars))
    for name, bars_tried in tried:
        for bar in bars_tried:
            trial = settings.model_copy(update={name: bar})
            kept, lost = 0, []
            for r in rows:
                if not r["answers"]:
                    decision = Decision(r["result"], r["reason"], None)
                else:
                    answers = {k: Decimal(str(v)) for k, v in r["answers"].items()}
                    repeat = (r["first_item_id"], "overlap" if r["reason"].endswith("its text") else "link") if r["first_item_id"] else None
                    decision = decide(answers, trial, repeat, r["prerelease"])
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


def _share(part, whole, settings) -> str:
    """A share of a sample, with its count and its Wilson interval."""
    if not whole:
        return f"{part} of 0"
    low, high = _bounds(part, whole, _z(settings))
    return f"{part} of {whole}, {part / whole:.0%} ({settings.label_confidence:.0%}: {low:.0%} to {high:.0%})"


def _z(settings) -> float:
    return NormalDist().inv_cdf((1 + settings.label_confidence) / 2)


def numbers(dsn, settings, questions=None) -> list[str]:
    """The numbers of the check set, as the filter page lists them under "The numbers", from the labels and
    the results under the current versions.

    The check set is the last one drawn, and it measures only the versions it was drawn under. Recall is
    estimated from its two halves, each weighted by the size of its pile when it was drawn: what the filter
    kept, and what it dropped or called routine. The per-sign numbers are weighted the same way.
    """
    questions = questions or load()
    version = Versions.of(settings, questions)
    z, title_chars = _z(settings), settings.label_title_chars
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        drawn = conn.execute(
            "SELECT drawn_at, drawn_under FROM label WHERE source = 'claude opus' AND item_set = 'check'"
            " ORDER BY drawn_at DESC NULLS LAST LIMIT 1").fetchone()
        if drawn and drawn["drawn_under"] != drawn_under(settings, questions):
            return ["The check set: the set was drawn under other versions of the questions or bars."
                    " Draw a new one with: label check --new"]
        # Every item with a result when the set was drawn. An item fetched since is not in its piles.
        everything = conn.execute(
            "SELECT r.item_id, r.result, r.answers, r.total, r.reason, r.first_item_id, i.title, i.key,"
            " coalesce((SELECT min(c.connector) FROM sighting s JOIN channel c ON c.id = s.channel_id"
            "           WHERE s.item_id = r.item_id), 'none') AS connector,"
            " EXISTS (SELECT 1 FROM sighting s JOIN channel c ON c.id = s.channel_id JOIN org o ON o.id = c.org_id"
            "         WHERE s.item_id = r.item_id AND o.kind = 'lab') AS from_lab"
            " FROM filter_result r JOIN item i ON i.id = r.item_id"
            " WHERE r.questions = %s AND r.model = %s AND r.settings = %s AND (%s::timestamptz IS NULL OR r.decided_at <= %s)",
            (version.questions, version.model, Jsonb(version.settings), drawn and drawn["drawn_at"], drawn and drawn["drawn_at"]),
        ).fetchall()
        answered = "labelled_at IS NOT NULL AND prompt = %s"
        check = {r["item_id"]: r for r in conn.execute(
            f"SELECT * FROM label WHERE source = 'claude opus' AND item_set = 'check' AND {answered}"
            " AND drawn_at IS NOT DISTINCT FROM %s", (PROMPT_VERSION, drawn and drawn["drawn_at"]))}
        repeats = conn.execute(
            f"SELECT * FROM label WHERE source = 'claude opus' AND item_set = 'repeats' AND {answered}", (PROMPT_VERSION,)).fetchall()
        first_labels = {(r["item_set"], r["item_id"]): r for r in conn.execute(
            f"SELECT * FROM label WHERE source = 'claude opus' AND item_set IN ('tuning', 'check') AND {answered}", (PROMPT_VERSION,))}
        second = conn.execute(f"SELECT * FROM label WHERE source = 'claude sonnet' AND {answered}", (PROMPT_VERSION,)).fetchall()
        held = _truth(conn)
    by_item = {r["item_id"]: r for r in everything}

    def wanted(label, team=None):
        if team == "ai":
            return bool(label["ai_team_wants"])
        if team == "investment":
            return bool(label["investment_wants"])
        return bool(label["investment_wants"] or label["ai_team_wants"])

    pile = {"kept": [r for r in everything if r["result"] == "kept"],
            "dropped": [r for r in everything if r["result"] in ("routine", "not information")]}
    half = {name: [(by_item[n], l) for n, l in check.items() if n in by_item
                   and (by_item[n]["result"] == "kept") == (name == "kept") and by_item[n]["result"] != "repeat"]
            for name in pile}
    weight = {name: len(pile[name]) / len(half[name]) if half[name] else 0.0 for name in pile}

    def recall(keep=lambda item: True, team=None):
        """For the items keep() lets in: the estimated wanted items kept and lost, recall, and a line.

        Each half's share of wanted items, times the size of its pile, estimates the wanted items in that
        pile. The interval puts each half's Wilson bounds together, the low end with the most that may
        have been lost and the high end with the least, so it holds at least as often as each half's.
        Counts are None when a pile has items and nothing was sampled from it.
        """
        found, ends = {}, {}
        for name in pile:
            size = sum(1 for r in pile[name] if keep(r))
            sampled = [l for r, l in half[name] if keep(r)]
            if size and not sampled:
                return None, None, f"not known, nothing sampled from what it {'kept' if name == 'kept' else 'dropped'}"
            hits = sum(wanted(l, team) for l in sampled)
            found[name] = size * hits / len(sampled) if sampled else 0.0
            ends[name] = tuple(size * b for b in _bounds(hits, len(sampled), z)) if sampled else (0.0, 0.0)
        counts = (found["kept"], found["dropped"])
        if not sum(counts):
            return counts, None, "no wanted item in the check set"
        (kept_low, kept_high), (lost_low, lost_high) = ends["kept"], ends["dropped"]
        low = kept_low / (kept_low + lost_high) if kept_low + lost_high else 0.0
        high = kept_high / (kept_high + lost_low) if kept_high + lost_low else 1.0
        share = found["kept"] / sum(counts)
        return counts, share, f"{share:.1%} (each half at {settings.label_confidence:.0%}: {low:.1%} to {high:.1%})"

    bar = settings.label_recall_bar

    def against_bar(share):
        return f", {'meets' if share >= bar else 'misses'} the bar of {bar * 100:g}%" if share is not None else ""

    def reaches(number):
        """Whether an item reaches step 3: kept, or a repeat whose first item is kept."""
        r = by_item.get(number)
        if r is not None and r["result"] == "repeat":
            r = by_item.get(r["first_item_id"])
        return r is not None and r["result"] == "kept"

    def why(number):
        r = by_item.get(number)
        return r["reason"] if r else "no result"

    lines = [f"Check set: {len(half['kept'])} of {len(pile['kept'])} kept items and {len(half['dropped'])} of"
             f" {len(pile['dropped'])} dropped or routine items labelled. {len(everything)} items in all."]
    lost_events = [f"item {n}, {what}: {why(n)}" for what, n in held["events"] if not reaches(n)]
    lines.append(f"Events of the cases kept: {len(held['events']) - len(lost_events)} of {len(held['events'])} held."
                 + (f" Not kept: {'; '.join(lost_events)}." if lost_events else ""))
    lost_known = [f"item {n}, {name}: {why(n)}" for name, _, n in held["known"] if not reaches(n)]
    lines.append(f"Known items kept: {len(held['known']) - len(lost_known)} of {len(held['known'])} held with something to read."
                 + (f" Not kept: {'; '.join(lost_known)}." if lost_known else "")
                 + (f" Not held: {', '.join(held['missing'])}." if held["missing"] else "")
                 + (f" Held with nothing to read: {', '.join(held['nothing'])}." if held["nothing"] else ""))
    counts, share, said = recall()
    lines.append(f"Recall: {said}{against_bar(share)}."
                 + (f" Wanted items: about {counts[0]:.0f} kept and {counts[1]:.0f} lost." if counts else ""))
    for team, name in (("investment", "investment"), ("ai", "AI")):
        _, share, said = recall(team=team)
        lines.append(f"  for the {name} team: {said}{against_bar(share)}")
    for connector in sorted({r["connector"] for r in everything}):
        found, _, said = recall(lambda r, c=connector: r["connector"] == c)
        lines.append(f"  {connector}: {said}" + (f", about {found[0]:.0f} kept and {found[1]:.0f} lost" if found and sum(found) else ""))
    lines.append("Wanted items lost in the check set, each read by a person:")
    for item, label in sorted(half["dropped"], key=lambda pair: pair[0]["item_id"]):
        if wanted(label):
            signs = ", ".join(n.replace("_", " ") for n in NAMES if (item["answers"] or {}).get(n, 0) >= settings.named_from)
            lines.append(f"  item {item['item_id']}, {item['connector']}, {(item['title'] or item['key'])[:title_chars]}: {item['reason']}"
                         f" (sum {item['total'] if item['total'] is not None else '-'};"
                         f" Jev's signs from {settings.named_from}: {signs or 'none'})")
    lines.append(f"Precision, the kept items that are wanted: {_share(sum(wanted(l) for _, l in half['kept']), len(half['kept']), settings)}")
    lines.append(f"Share of all items kept: {len(pile['kept'])} of {len(everything)}"
                 + (f", {len(pile['kept']) / len(everything):.1%}" if everything else ""))
    all_repeats = [r for r in everything if r["result"] == "repeat"]
    lines.append(f"Repeats whose first item is not kept: {sum(1 for r in all_repeats if not reaches(r['item_id']))} of {len(all_repeats)}.")
    with_first = [l for l in repeats if l["repeat_adds_fact"] is not None]
    lines.append(f"Repeats that carry a fact their first item lacks: {sum(bool(l['repeat_adds_fact']) for l in with_first)}"
                 f" of {len(with_first)} labelled with their first item"
                 + (f", and {len(repeats) - len(with_first)} labelled without it" if len(repeats) > len(with_first) else ""))
    pairs = [(first_labels.get(("tuning", l["item_id"])) or first_labels.get(("check", l["item_id"])), l) for l in second]
    pairs = [(a, b) for a, b in pairs if a]
    lines.append(f"The two labellers agree on wanted: {_share(sum(wanted(a) == wanted(b) for a, b in pairs), len(pairs), settings)};"
                 f" on information: {_share(sum(a['information'] == b['information'] for a, b in pairs), len(pairs), settings)}")

    # Per sign, on the check set, each item weighted by its pile, so the numbers stand for all items.
    signed = [(item, label, weight[name]) for name in half for item, label in half[name] if item["answers"]]
    bands = settings.label_bands
    lines.append(f"For each sign, on the check set with each half weighted by its pile: agreement of Jev from"
                 f" {settings.named_from} with the labeller; how often the labeller says yes in {bands} bands of Jev's"
                 f" probability; and how often Jev says yes on wanted and on unwanted items.")

    def weighted(pairs):
        total = sum(w for _, w in pairs)
        return sum(w for yes, w in pairs if yes) / total if total else None

    def band(p):
        # Jev answers in hundredths. Counting in whole hundredths puts an answer on a band's edge in the band above.
        return min(round(p * 100) * bands // 100, bands - 1)

    def shown(share, n):
        return f"{share:.0%} of {n}" if n else "none"

    for name in NAMES:
        yes = lambda item: item["answers"][name] >= settings.named_from  # noqa: E731
        agree = [(yes(item) == bool(label["signs"][name]), w) for item, label, w in signed]
        counted = []
        for i in range(bands):
            inside = [(bool(label["signs"][name]), w) for item, label, w in signed if band(item["answers"][name]) == i]
            counted.append(f"{i / bands:.1f}-{(i + 1) / bands:.1f}: {shown(weighted(inside), len(inside))}")
        on_wanted = [(yes(item), w) for item, label, w in signed if wanted(label)]
        on_unwanted = [(yes(item), w) for item, label, w in signed if not wanted(label)]
        lines.append(f"  {name}: agree {shown(weighted(agree), len(agree))}; bands {'; '.join(counted)};"
                     f" yes on wanted {shown(weighted(on_wanted), len(on_wanted))},"
                     f" on unwanted {shown(weighted(on_unwanted), len(on_unwanted))}")

    price_in, price_out = settings.label_prices_usd[settings.step3_model]
    each = (settings.step3_tokens_in * price_in + settings.step3_tokens_out * price_out) / 1_000_000
    # The plain rule keeps everything from a lab's own channel, repeats too, as keeping everything does.
    plain_kept = sum(1 for r in everything if r["from_lab"])
    plain_counts, _, plain_said = recall(lambda r: not r["from_lab"])

    def lost(counts, said, count):
        return f"about {count(counts):.0f} wanted lost" if counts is not None else f"wanted lost {said}"

    lines.append(f"Three ways, with step 3 assumed to read {settings.step3_tokens_in} and write {settings.step3_tokens_out}"
                 f" tokens on {settings.step3_model}, ${each:.3f} an item:")
    lines.append(f"  keep everything: {len(everything)} kept, 0 wanted lost, ${len(everything) * each:.2f}")
    lines.append(f"  the plain rule, a lab's own channel: {plain_kept} kept,"
                 f" {lost(plain_counts, plain_said, lambda f: f[0] + f[1])}, ${plain_kept * each:.2f}")
    lines.append(f"  the filter: {len(pile['kept'])} kept, {lost(counts, said, lambda f: f[1])}, ${len(pile['kept']) * each:.2f}")
    return lines
