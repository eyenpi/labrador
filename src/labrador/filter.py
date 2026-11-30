"""The filter, step 2: every item gets one of four results, and the reason.

Models observe, code decides. Jev answers eleven yes-or-no questions about the text, each
with the probability of yes, and the result is arithmetic on those answers here.
"""

import logging
import re
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import timedelta, timezone
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from labrador import problems
from labrador.cases import TIMED, item_time
from labrador.clock import Clock
from labrador.jev import Busy, Failed, Jev, KeyRefused
from labrador.questions import EFFECTS, load
from labrador.repeats import first_items

log = logging.getLogger("labrador")

# The database lock that one run of the filter holds. It is a name, not a limit.
LOCK = 2_060_611
# The settings that decide a result. A change to any of them is a new version of the settings.
DECIDING = (
    "off_topic_below", "says_nothing_below", "keep_from", "named_from", "repeat_overlap", "link_repeat_from",
    "repeat_days", "words_to_jev",
)
NOTHING_TO_READ = "routine: nothing to read"
COULD_NOT = "kept: could not be filtered"


@dataclass(frozen=True)
class Decision:
    result: str
    reason: str
    # The sum of the six effect signs. None when the decision ended before it.
    total: Decimal | None
    # For a repeat, its first item.
    first_item: int | None = None


def _named(names) -> str:
    return ", ".join(name.replace("_", " ") for name in names)


def decide(answers: dict[str, Decimal], settings, repeat: tuple[int, str] | None = None) -> Decision:
    """The page's decision, in its order. repeat is the first item code found and how: by
    "overlap", a copy, or by "link", which makes a repeat only of an item that mainly points.

    The answers come with two decimals at most, and are added as exact decimals: in floats
    0.7 + 0.6 + 0.7 is less than 2.
    """
    if answers["about_ai"] < Decimal(str(settings.off_topic_below)):
        return Decision("not information", "not information: off topic", None)
    below = Decimal(str(settings.says_nothing_below))
    if answers["states_fact"] < below and answers["pointer_only"] < below:
        named = Decimal(str(settings.named_from))
        why = [name for name in ("joke_or_banter", "promotion") if answers[name] >= named]
        return Decision("not information", f"not information: {_named(why) or 'says nothing'}", None)
    if repeat:
        first, how = repeat
        if how == "overlap":
            return Decision("repeat", f"repeat of item {first}: its text", None, first)
        if answers["pointer_only"] >= Decimal(str(settings.link_repeat_from)):
            return Decision("repeat", f"repeat of item {first}: points to it", None, first)
    total = sum((answers[name] for name in EFFECTS), Decimal(0))
    result = "kept" if total >= Decimal(str(settings.keep_from)) else "routine"
    signs = [name for name in EFFECTS if answers[name] >= Decimal(str(settings.named_from))]
    return Decision(result, f"{result}: {_named(signs) or 'no sign'}", total)


def seen_by_jev(item, settings) -> dict | None:
    """What Jev reads: the title, the address and the first words of the text, with their own
    spacing. An item with no text is read by its title. With no title either, there is nothing
    to read, and None says so.

    The cut applies to every text: a page, a model card, a README, the lines a watched page
    changed. An abstract or a post is shorter than the cut.
    """
    title = (item["title"] or "").strip()
    text = (item["text"] or "").strip()
    if not text and not title:
        return None
    seen = {"title": item["title"], "address": item["address"]}
    if text:
        ends = [word.end() for word in re.finditer(r"\S+", text)]
        seen["text"] = text if len(ends) <= settings.words_to_jev else text[: ends[settings.words_to_jev - 1]]
    return {"item": seen}


@dataclass(frozen=True)
class Versions:
    questions: int
    model: str
    settings: dict

    @classmethod
    def of(cls, settings, questions):
        return cls(questions.version, settings.jev_model, {name: getattr(settings, name) for name in DECIDING})


def when(item):
    """The item's time, as a case reads it, for its order and for the days before it. An item
    with no time, such as one a first poll found with no date, goes by when we first saw it."""
    time = item_time(item)
    return time[0] if time else item["first_seen_at"]


def waiting(conn, settings, questions, seen_before=None) -> list[int]:
    """The items with no result under the current versions, of the connectors whose items go
    to Jev. An item no channel has seen is in, and one seen only through a connector that is
    left out is not. With seen_before, only those first seen before that time."""
    version = Versions.of(settings, questions)
    return [row["id"] for row in conn.execute(
        """
        SELECT i.id FROM item i
        WHERE NOT EXISTS (SELECT 1 FROM filter_result r WHERE r.item_id = i.id
                          AND r.questions = %(questions)s AND r.model = %(model)s AND r.settings = %(settings)s)
          AND NOT (EXISTS (SELECT 1 FROM sighting s WHERE s.item_id = i.id)
                   AND NOT EXISTS (SELECT 1 FROM sighting s JOIN channel c ON c.id = s.channel_id
                                   WHERE s.item_id = i.id AND c.connector = ANY(%(connectors)s)))
          AND (%(before)s::timestamptz IS NULL OR i.first_seen_at < %(before)s)
        """,
        {"questions": version.questions, "model": version.model, "settings": Jsonb(version.settings),
         "connectors": settings.jev_connectors, "before": seen_before},
    )]


def run(dsn, settings, *, key, transport=None, clock=None, questions=None) -> bool:
    """One run of the filter: every item with no result under the current versions, oldest first.

    False when another run holds the lock, and then nothing is done. Each result is written
    as soon as it is decided, so a run that stops in the middle loses nothing.
    """
    clock = clock or Clock()
    questions = questions or load()
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s) AS mine", (LOCK,)).fetchone()["mine"]:
            return False
        if not settings.filter_on:
            log.info("filter: off in the settings")
            return True
        conn.execute("SET TIME ZONE 'UTC'")
        Run(conn, settings, key, transport, clock, questions).go()
    return True


class Run:
    def __init__(self, conn, settings, key, transport, clock, questions):
        self.conn, self.settings, self.key, self.transport, self.clock = conn, settings, key, transport, clock
        self.questions = questions
        self.version = Versions.of(settings, questions)
        self.started = clock.now()
        self.written = Counter()
        self.tokens = 0

    def go(self):
        todo_ids = waiting(self.conn, self.settings, self.questions)
        if not todo_ids:
            log.info("filter: no item waits")
            return
        items = self._items(todo_ids)
        todo = sorted((items[n] for n in todo_ids), key=lambda i: (i["when"], i["id"]))
        firsts = first_items(todo_ids, items, self.settings)
        stored = self._stored_answers(todo_ids)
        self._decide_all(todo, firsts, stored)
        log.info(
            "filter: %s results, %s, %s tokens read by Jev",
            sum(self.written.values()), ", ".join(f"{n} {r}" for r, n in sorted(self.written.items())), self.tokens,
        )

    def _items(self, todo) -> dict:
        """Every item, with its time and the first item its result names, and the text and record
        of those that can be compared with the items that wait: these and the days before them."""
        items = {}
        for row in self.conn.execute(TIMED.replace("FROM item i", ", i.first_seen_at AS seen FROM item i")):
            items[row["id"]] = {**row, "when": when(row), "text": None, "record": {}, "first_item": None}
        for row in self.conn.execute(
            "SELECT item_id, first_item_id FROM filter_result WHERE result = 'repeat'"
            " AND questions = %s AND model = %s AND settings = %s",
            (self.version.questions, self.version.model, Jsonb(self.version.settings)),
        ):
            items[row["item_id"]]["first_item"] = row["first_item_id"]
        start = min(items[n]["when"] for n in todo) - timedelta(days=self.settings.repeat_days)
        todo = set(todo)
        wanted = [n for n, i in items.items() if i["when"] >= start or n in todo]
        for row in self.conn.execute(
            "SELECT id, address, title, text, record FROM item WHERE id = ANY(%s)", (wanted,)
        ):
            items[row["id"]].update(row)
        return items

    def _stored_answers(self, todo) -> dict:
        """Answers Jev gave before for the same questions, model and text, by item. A changed bar uses them again."""
        return {
            row["item_id"]: {name: Decimal(str(value)) for name, value in row["answers"].items()}
            for row in self.conn.execute(
                "SELECT DISTINCT ON (item_id) item_id, answers FROM filter_result"
                " WHERE item_id = ANY(%s) AND questions = %s AND model = %s AND answers IS NOT NULL"
                " AND (settings->>'words_to_jev')::int = %s ORDER BY item_id, id DESC",
                (todo, self.version.questions, self.version.model, self.settings.words_to_jev),
            )
        }

    def _decide_all(self, todo, firsts, stored):
        settings = self.settings
        queue = deque(todo)
        day = self.started.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        sent_today = self.conn.execute(
            "SELECT count(*) AS n FROM filter_result WHERE tokens IS NOT NULL AND decided_at >= %s", (day,)
        ).fetchone()["n"]
        at_once, tries, jev, capped = settings.jev_at_once, Counter(), None, False
        while queue:
            batch = []
            while queue and len(batch) < at_once:
                item = queue.popleft()
                state = seen_by_jev(item, settings)
                if state is None:
                    self._write(item, Decision("routine", NOTHING_TO_READ, None))
                elif item["id"] in stored:
                    self._write(item, decide(stored[item["id"]], settings, firsts.get(item["id"])), stored[item["id"]])
                else:
                    batch.append((item, state))
            if not batch:
                continue
            room = settings.jev_daily_cap - sent_today
            if room < len(batch):
                capped = True
                queue.extendleft(reversed([item for item, _ in batch[max(room, 0):]]))
                batch = batch[: max(room, 0)]
                if not batch:
                    break
            if jev is None:
                try:
                    jev = Jev(settings, self.key, self.questions, self.transport)
                except KeyRefused as refusal:
                    self._key_refused(refusal)
                    return
            passed, failed, busy, refused = 0, [], [], None
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                asked = {pool.submit(jev.ask, state): item for item, state in batch}
                for done in as_completed(asked):
                    item = asked[done]
                    try:
                        answer = done.result()
                    except KeyRefused as refusal:
                        refused = refusal
                    except Busy as answer_was:
                        busy.append((item, answer_was.wait))
                    except Failed as failure:
                        failed.append((item, failure))
                    else:
                        passed += 1
                        sent_today += 1
                        self.tokens += answer.tokens or 0
                        decision = decide(answer.answers, settings, firsts.get(item["id"]))
                        self._write(item, decision, answer.answers, answer.tokens)
            if passed:
                problems.cleared(self.conn, problems.JEV_KEY_REFUSED, self.clock.now())
                problems.cleared(self.conn, problems.JEV_FAILING, self.clock.now())
            if refused:
                self._key_refused(refused)
                return
            if busy:
                # The items wait their turn again, and use up no try.
                queue.extendleft(reversed([item for item, _ in busy + failed]))
                wait = max((w if w is not None else settings.jev_busy_wait_seconds) for _, w in busy)
                if wait > settings.jev_busy_longest_seconds:
                    log.warning("filter: Jev asks to wait %s seconds. The rest wait for the next run", wait)
                    return
                self.clock.sleep(wait)
                at_once = max(1, at_once // 2)
                continue
            if failed and not passed and any(not tries[item["id"]] for item, _ in failed):
                # Every request of the batch failed, and an item among them had not failed before:
                # Jev is down, not these items. They wait. An item that failed before while others
                # passed fails on its own, and uses up its tries.
                log.warning("filter: Jev gave no answer, the first failure: %s", failed[0][1])
                self._maybe_failing([item for item, _ in batch])
                return
            for item, failure in failed:
                tries[item["id"]] += 1
                if tries[item["id"]] >= settings.jev_tries:
                    log.warning("filter: item %s could not be filtered: %s", item["id"], failure)
                    self._write(item, Decision("kept", COULD_NOT, None))
                else:
                    queue.append(item)
        if capped:
            problems.opened(
                self.conn, problems.JEV_DAILY_CAP, since=self.clock.now(),
                what=f"The filter sent Jev its {settings.jev_daily_cap} items for {self.started:%Y-%m-%d}, UTC.",
                to_try="Nothing: the rest wait and go to Jev the next day, UTC. If it happens often, raise jev_daily_cap.",
            )
        else:
            problems.cleared(self.conn, problems.JEV_DAILY_CAP, self.clock.now())

    def _write(self, item, decision: Decision, answers=None, tokens=None):
        """One result, at once, in its own short transaction."""
        self.conn.execute(
            "INSERT INTO filter_result (item_id, questions, model, settings, answers, tokens, total, result, reason,"
            " first_item_id, run_at, decided_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                item["id"], self.version.questions, self.version.model, Jsonb(self.version.settings),
                Jsonb({name: float(value) for name, value in answers.items()}) if answers else None,
                tokens, decision.total, decision.result, decision.reason,
                decision.first_item,
                self.started, self.clock.now(),
            ),
        )
        self.written[decision.result] += 1

    def _key_refused(self, refusal):
        log.warning("filter: %s", refusal)
        problems.opened(
            self.conn, problems.JEV_KEY_REFUSED, what=str(refusal), since=self.clock.now(),
            to_try="Put a working TYPESAFE_API_KEY in Parameter Store. The filter starts again by itself when Jev answers.",
        )

    def _maybe_failing(self, tried):
        """Jev has failed for the setting's hours when it has answered nothing for that long, and
        an item it was just asked about has waited that long. Before that, the items only wait."""
        last = self.conn.execute(
            "SELECT max(decided_at) AS at FROM filter_result WHERE tokens IS NOT NULL"
        ).fetchone()["at"]
        waited = min(item["seen"] for item in tried)
        since = max(last, waited) if last else waited
        now = self.clock.now()
        if now - since >= timedelta(hours=self.settings.jev_failing_hours):
            problems.opened(
                self.conn, problems.JEV_FAILING, since=since,
                what=f"Jev has given no answer since {since:%Y-%m-%d %H:%M UTC}.",
                to_try="Look at TypeSafe's status page. The items wait, and the filter starts again by itself when Jev answers.",
            )
