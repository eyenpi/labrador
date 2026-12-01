"""The filter, step 2: every item gets one of four results, and the reason.

Models observe, code decides. Jev answers eleven yes-or-no questions about the text, each
with the probability of yes, and the result is arithmetic on those answers here.
"""

import bisect
import logging
import re
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import timedelta
from itertools import islice
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from labrador import problems
from labrador.cases import TIMED, item_time, window_of
from labrador.keys import forms, item_key
from labrador.clock import Clock, utc_day
from labrador.jev import Busy, Down, Failed, Jev, KeyRefused
from labrador.questions import EFFECTS, load
from labrador.repeats import first_items

log = logging.getLogger("labrador")

# The database lock that one run of the filter holds. It is a name, not a limit.
LOCK = 2_060_611
# The settings that decide a result. A change to any of them is a new version of the settings.
DECIDING = (
    "off_topic_below", "says_nothing_below", "keep_from", "named_from", "repeat_overlap", "link_repeat_from",
    "repeat_run_words", "repeat_days", "words_to_jev", "prereleases_routine", "apart_by_key",
    "x_reactions_never_repeat", "x_reactions_kept",
)
# How the reason of a reaction kept for the item it quotes begins.
REACTION = "kept: a reaction to item"
# The SQL for each post on X, x, and a post we hold that it quotes, quoted: the tables, and the conditions.
QUOTED_FROM = (
    "item x, LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(x.record->'data'->'referenced_tweets') = 'array'"
    " THEN x.record->'data'->'referenced_tweets' ELSE '[]' END) ref, item quoted"
)
QUOTED_WHERE = (
    "x.key LIKE 'x:post:%%' AND ref->>'type' = 'quoted' AND quoted.key = 'x:post:' || (ref->>'id')"
    # Another account's post: the same account's quote of its own post is no reaction.
    " AND quoted.record->'data'->>'author_id' <> x.record->'data'->>'author_id'"
)
# Whether an item is a GitHub release that GitHub marks as a pre-release, from its record.
PRERELEASE = "(key LIKE 'gh:release:%%' AND coalesce((record->>'prerelease')::boolean, false))"
# What the filter reads of the items it decides: the text, the record of a post on X, the one record
# repeats take links from, and whether the item is a pre-release.
READ = (
    "SELECT id, address, title, text, CASE WHEN key LIKE 'x:post:%%' THEN record ELSE '{}' END AS record,"
    f" {PRERELEASE} AS prerelease FROM item WHERE id = ANY(%s)"
)
NOTHING_TO_READ = "routine: nothing to read"
COULD_NOT = "kept: could not be filtered"
# How a repeat's reason ends, by how code found it.
BY_TEXT, BY_LINK = "its text", "points to it"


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


def decide(answers: dict[str, Decimal], settings, repeat: tuple[int, str] | None = None, prerelease=False) -> Decision:
    """The page's decision, in its order. repeat is the first item code found and how: by
    "overlap", a copy, or by "link", which makes a repeat only of an item that mainly points.
    prerelease says the item is a GitHub pre-release, which is routine after the repeats.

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
            return Decision("repeat", f"repeat of item {first}: {BY_TEXT}", None, first)
        if answers["pointer_only"] >= Decimal(str(settings.link_repeat_from)):
            return Decision("repeat", f"repeat of item {first}: {BY_LINK}", None, first)
    total = sum((answers[name] for name in EFFECTS), Decimal(0))
    if prerelease and settings.prereleases_routine:
        return Decision("routine", "routine: a pre-release", total)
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
        last = next(islice(re.finditer(r"\S+", text), settings.words_to_jev - 1, None), None)
        seen["text"] = text if last is None else text[: last.end()]
    return {"item": seen}


def repeat_of(row) -> tuple[int, str] | None:
    """The repeat a stored result names, as decide takes it: the first item, and how it was found."""
    if not row["first_item_id"]:
        return None
    return row["first_item_id"], "overlap" if row["reason"].endswith(BY_TEXT) else "link"


@dataclass(frozen=True)
class Versions:
    questions: int
    model: str
    settings: dict

    @classmethod
    def of(cls, settings, questions):
        return cls(questions.version, settings.jev_model, {name: getattr(settings, name) for name in DECIDING})

    def picks(self, alias="r") -> tuple[str, tuple]:
        """The SQL that picks a result of these versions, and its parameters."""
        return (f"{alias}.questions = %s AND {alias}.model = %s AND {alias}.settings = %s",
                (self.questions, self.model, Jsonb(self.settings)))

    def answered_alike(self, settings, alias="r") -> tuple[str, tuple]:
        """The SQL that picks a result whose answers serve these versions: the same questions,
        model and words of text, whatever the bars. And its parameters."""
        return (f"{alias}.questions = %s AND {alias}.model = %s AND ({alias}.settings->>'words_to_jev')::int = %s",
                (self.questions, self.model, settings.words_to_jev))


def connector_of(item_id: str) -> str:
    """The SQL for the connector that found an item, the first by name when several did."""
    return f"(SELECT min(c.connector) FROM sighting s JOIN channel c ON c.id = s.channel_id WHERE s.item_id = {item_id})"


def when(item, zones):
    """The item's time, as a case reads it, for its order and for the days before it. An item
    with no time, such as one a first poll found with no date, goes by when we first saw it."""
    time = item_time(item, zones=zones)
    return time[0] if time else item["first_seen_at"]


def last_answer(conn):
    """When Jev last answered an item."""
    return conn.execute("SELECT max(decided_at) AS at FROM filter_result WHERE tokens IS NOT NULL").fetchone()["at"]


def waiting(conn, settings, questions, seen_before=None) -> list[int]:
    """The items with no result under the current versions, of the connectors whose items go
    to Jev. An item no channel has seen is in, and one seen only through a connector that is
    left out is not. With seen_before, only those first seen before that time."""
    picks, params = Versions.of(settings, questions).picks()
    return [row["id"] for row in conn.execute(
        f"""
        SELECT i.id FROM item i
        WHERE NOT EXISTS (SELECT 1 FROM filter_result r WHERE r.item_id = i.id AND {picks})
          AND NOT (EXISTS (SELECT 1 FROM sighting s WHERE s.item_id = i.id)
                   AND NOT EXISTS (SELECT 1 FROM sighting s JOIN channel c ON c.id = s.channel_id
                                   WHERE s.item_id = i.id AND c.connector = ANY(%s)))
          AND (%s::timestamptz IS NULL OR i.first_seen_at < %s)
        """,
        (*params, settings.jev_connectors, seen_before, seen_before),
    )]


def run(dsn, settings, *, key, transport=None, clock=None, questions=None, only=None) -> bool:
    """One run of the filter: every item with no result under the current versions, oldest first.

    False when another run holds the lock, and then nothing is done. Each result is written
    as soon as it is decided, so a run that stops in the middle loses nothing. With only, the
    numbers of items, it takes those of them that wait and no other.
    """
    clock = clock or Clock()
    questions = questions or load()
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s) AS mine", (LOCK,)).fetchone()["mine"]:
            return False
        if not settings.filter_on:
            log.info("filter: off in the settings")
            # Nothing would ever close the filter's problems while it is off.
            for kind in (problems.JEV_KEY_REFUSED, problems.JEV_FAILING, problems.JEV_DAILY_CAP):
                problems.cleared(conn, kind, clock.now())
            return True
        conn.execute("SET TIME ZONE 'UTC'")
        Run(conn, settings, key, transport, clock, questions).go(only)
    return True


class Run:
    def __init__(self, conn, settings, key, transport, clock, questions):
        self.conn, self.settings, self.key, self.transport, self.clock = conn, settings, key, transport, clock
        self.questions = questions
        self.version = Versions.of(settings, questions)
        self.started = clock.now()
        self.written = Counter()
        self.tokens = 0

    def go(self, only=None):
        todo_ids = waiting(self.conn, self.settings, self.questions)
        if only is not None:
            only = set(only)
            todo_ids = [n for n in todo_ids if n in only]
        if not todo_ids:
            log.info("filter: no item waits")
            return
        items = self._items(todo_ids)
        todo = sorted((items[n] for n in todo_ids), key=lambda i: (i["when"], i["id"]))
        firsts = first_items(todo_ids, items, self.settings)
        stored = stored_answers(self.conn, todo_ids, self.version, self.settings)
        self._decide_all(todo, firsts, stored)
        if self.settings.x_reactions_kept:
            self._reactions()
        log.info(
            "filter: %s results, %s, %s tokens read by Jev",
            sum(self.written.values()), ", ".join(f"{n} {r}" for r, n in sorted(self.written.items())), self.tokens,
        )

    def _items(self, todo) -> dict:
        """Every item, with its time and the first item its result names, and the text and record
        of those that can be compared with the items that wait: these and the days before them."""
        items = {}
        for row in self.conn.execute(TIMED):
            items[row["id"]] = {**row, "when": when(row, self.settings.day_zones), "text": None, "record": {}, "first_item": None}
        picks, params = self.version.picks()
        for row in self.conn.execute(f"SELECT item_id, first_item_id FROM filter_result r WHERE result = 'repeat' AND {picks}", params):
            items[row["item_id"]]["first_item"] = row["first_item_id"]
        # An item can be compared with one that waits when it lies in the days before it. Only
        # those texts are read, so an old item that waits does not bring the whole table with it.
        window = timedelta(days=self.settings.repeat_days)
        ends = sorted(items[n]["when"] for n in todo)
        todo = set(todo)

        def near(i):
            after = bisect.bisect_left(ends, i["when"])
            return after < len(ends) and ends[after] - window <= i["when"]

        wanted = [n for n, i in items.items() if n in todo or near(i)]
        for row in self.conn.execute(READ, (wanted,)):
            items[row["id"]].update(row)
        return items

    def _decide_all(self, todo, firsts, stored):
        settings = self.settings
        queue = deque(todo)
        day = utc_day(self.started)
        sent_today = self.conn.execute(
            "SELECT count(*) AS n FROM filter_result WHERE tokens IS NOT NULL AND decided_at >= %s", (day,)
        ).fetchone()["n"]
        at_once, jev, capped = settings.jev_at_once, None, False
        # Requests in this run that Jev answered with a refusal of the item, the items whose tries ran
        # out, how many items Jev had answered when each was first refused, and refusals in a row.
        tries, spent, refused_at, in_a_row = Counter(), [], {}, 0
        # How many items Jev answered in this run, the items it was asked about, and the time waited for 429s.
        answered, tried, waited, last_failure = 0, [], 0.0, None
        while queue:
            batch = []
            while queue and len(batch) < at_once:
                item = queue.popleft()
                state = seen_by_jev(item, settings)
                if state is None:
                    self._write(item, Decision("routine", NOTHING_TO_READ, None))
                elif item["id"] in stored:
                    self._write(item, decide(stored[item["id"]], settings, firsts.get(item["id"]), item["prerelease"]),
                                stored[item["id"]])
                elif sent_today + len(batch) >= settings.jev_daily_cap:
                    # It waits for the next day. The items that need no request go on.
                    capped = True
                else:
                    batch.append((item, state))
            if not batch:
                continue
            if jev is None:
                try:
                    jev = Jev(settings, self.key, self.questions, self.transport)
                except KeyRefused as refusal:
                    self._key_refused(refusal)
                    return
            tried += [item for item, _ in batch]
            # Every request counts against the day's cap, also one whose answer can't be used.
            sent_today += len(batch)
            passed, refusals, down, busy, refused = 0, [], [], [], None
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
                    except Down as failure:
                        down.append((item, failure))
                    except Failed as failure:
                        refusals.append((item, failure))
                    else:
                        passed += 1
                        self.tokens += answer.tokens or 0
                        decision = decide(answer.answers, settings, firsts.get(item["id"]), item["prerelease"])
                        self._write(item, decision, answer.answers, answer.tokens)
            # Items answered in the same batch as a refusal count as answered while it failed.
            before = answered
            if passed:
                answered += passed
                problems.cleared(self.conn, problems.JEV_KEY_REFUSED, self.clock.now())
                problems.cleared(self.conn, problems.JEV_FAILING, self.clock.now())
            if refused:
                self._key_refused(refused)
                return
            last_failure = next((str(f) for _, f in down + refusals), last_failure)
            if busy:
                # The items Jev refused or was too busy for come again, and use up no try.
                queue.extendleft(reversed([item for item, _ in busy + refusals]))
                wait = max((w if w is not None else settings.jev_busy_wait_seconds) for _, w in busy)
                # A round counts as the setting's wait at least, so 429s that ask for no wait end too.
                counted = max(wait, settings.jev_busy_wait_seconds)
                if wait > settings.jev_busy_longest_seconds or waited + counted > settings.jev_busy_run_seconds:
                    log.warning("filter: Jev asks to wait %s seconds. The rest wait for the next run", wait)
                    break
                self.clock.sleep(wait)
                waited += counted
                at_once = max(1, int(at_once * settings.jev_busy_share))
                continue
            if down and not passed and not refusals:
                # No request of the batch got an answer: Jev is down. The run ends and the items wait.
                log.warning("filter: Jev gave no answer, the first failure: %s", down[0][1])
                break
            # An item with no answer while others got one waits for the next run. An item Jev
            # refused comes again at the end of the queue, until its tries run out.
            for item, failure in refusals:
                tries[item["id"]] += 1
                refused_at.setdefault(item["id"], before)
                if tries[item["id"]] < settings.jev_tries:
                    queue.append(item)
                else:
                    spent.append((item, failure))
            in_a_row = 0 if passed else in_a_row + len(refusals)
            if in_a_row >= settings.jev_at_once * settings.jev_tries:
                # More refusals in a row than one round of tries for a full batch: Jev refuses
                # everything now, for no fault of the items. The run ends and they wait.
                log.warning("filter: Jev refused %s requests in a row, the last: %s", in_a_row, last_failure)
                break
        # An item Jev refused at every try is kept with no answers, when Jev answered other items
        # after it first refused this one. Otherwise the refusals are no fault of the item: it waits.
        for item, failure in spent:
            if answered > refused_at[item["id"]]:
                log.warning("filter: item %s could not be filtered: %s", item["id"], failure)
                self._write(item, Decision("kept", COULD_NOT, None))
        if tried and not answered:
            self._maybe_failing(tried, last_failure)
        if capped:
            problems.opened(
                self.conn, problems.JEV_DAILY_CAP, since=self.clock.now(),
                what=f"The filter sent Jev its {settings.jev_daily_cap} items for {self.started:%Y-%m-%d}, UTC.",
                to_try="Nothing: the rest wait and go to Jev the next day, UTC. If it happens often, raise jev_daily_cap.",
            )
        else:
            problems.cleared(self.conn, problems.JEV_DAILY_CAP, self.clock.now())

    def _reactions(self):
        """A post on X that quotes a kept item of another account is kept too, as a reaction to it.

        It is read from the stored results of this version, after the run has decided, so it holds
        whatever order the items were decided in, and a reaction to a reaction is kept in turn.
        """
        mine, params = self.version.picks("r")
        theirs, _ = self.version.picks("q")
        while True:
            moved = self.conn.execute(
                f"UPDATE filter_result r SET result = 'kept', reason = '{REACTION} ' || quoted.id, first_item_id = NULL"
                f" FROM {QUOTED_FROM}, filter_result q WHERE {QUOTED_WHERE}"
                f" AND r.item_id = x.id AND {mine} AND r.result <> 'kept'"
                f" AND q.item_id = quoted.id AND {theirs} AND q.result = 'kept'",
                (*params, *params),
            ).rowcount
            if not moved:
                break
            self.written["kept as a reaction"] += moved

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

    def _maybe_failing(self, tried, failure):
        """Jev has failed for the setting's hours when it has answered nothing for that long, and
        an item it was just asked about has waited that long. Before that, the items only wait."""
        last = last_answer(self.conn)
        waited = min(item["first_seen_at"] for item in tried)
        since = max(last, waited) if last else waited
        now = self.clock.now()
        if now - since >= timedelta(hours=self.settings.jev_failing_hours):
            problems.opened(
                self.conn, problems.JEV_FAILING, since=since,
                what=f"Jev has answered no item since {since:%Y-%m-%d %H:%M UTC}. The last failure: {failure or 'a 429'}.",
                to_try="Look at TypeSafe's status page. The items wait, and the filter starts again by itself when Jev answers.",
            )


def carried(decided: dict, number: int) -> bool:
    """Whether an item of a case reaches step 3: kept, or a repeat whose first item is kept.

    Ali decided on 1 December 2026 that an event that is a repeat counts as kept when its first
    item is: a post that says only "Dario is right" is carried by the post it points to."""
    decision = decided[number]
    if decision.result == "repeat":
        first = decided.get(decision.first_item)
        return first is not None and first.result == "kept"
    return decision.result == "kept"


def stored_answers(conn, numbers, version, settings) -> dict:
    """Answers Jev gave before for the same questions, model and words of text, by item number."""
    alike, params = version.answered_alike(settings)
    return {
        row["item_id"]: {name: Decimal(str(value)) for name, value in row["answers"].items()}
        for row in conn.execute(
            "SELECT DISTINCT ON (item_id) item_id, answers FROM filter_result r"
            f" WHERE item_id = ANY(%s) AND answers IS NOT NULL AND {alike} ORDER BY item_id, id DESC",
            (list(numbers), *params),
        )
    }


def on_case(dsn, settings, number, *, key, transport=None, clock=None, questions=None) -> tuple[list[str], bool]:
    """The filter on a case: its items only, as 0-overview.md says what a case holds.

    Jev's stored answers are used again. An item of the case with no answers yet goes through
    the regular run first, which asks Jev and keeps the answers, as it would at the next hour.
    Then code decides again, with repeats looked for among the case's items only, and nothing
    is written for the case. Returns the lines to print, and whether every event was kept.
    """
    questions = questions or load()
    version = Versions.of(settings, questions)
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("SET TIME ZONE 'UTC'")
        case = conn.execute('SELECT * FROM "case" WHERE id = %s', (number,)).fetchone()
        if case is None:
            return [f"There is no case {number}."], False
        events = conn.execute("SELECT * FROM case_event WHERE case_id = %s ORDER BY id", (number,)).fetchall()
        window = window_of(case, events, settings.day_zones)
        channels = sorted({event["channel_id"] for event in events if event["channel_id"]})
        inside = {}
        for row in conn.execute(
            TIMED + " WHERE EXISTS (SELECT 1 FROM sighting s WHERE s.item_id = i.id AND s.channel_id = ANY(%s))",
            (channels,),
        ):
            timed = item_time(row, window.named.get(row["key"]), settings.day_zones)
            if timed and window.holds(timed[0]):
                inside[row["id"]] = {**row, "when": timed[0], "first_item": None}
    asked = run(dsn, settings, key=key, transport=transport, clock=clock, questions=questions, only=list(inside))
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        for row in conn.execute(READ, (list(inside),)):
            inside[row["id"]].update(row)
        answers = stored_answers(conn, inside, version, settings)
        # An item Jev was not asked about has its regular result's reason: nothing to read, or
        # could not be filtered. With no result at all, it still waits for Jev.
        regular = {
            row["item_id"]: row
            for row in conn.execute(
                "SELECT DISTINCT ON (item_id) item_id, result, reason FROM filter_result WHERE item_id = ANY(%s)"
                " AND questions = %s AND model = %s ORDER BY item_id, id DESC",
                (list(inside), version.questions, version.model),
            )
        }
        # What each post on X of the case quotes of another account, and the regular result of the
        # quoted item, for one that lies outside the case's window.
        quotes = {}
        if settings.x_reactions_kept:
            picks, params = version.picks("q")
            for row in conn.execute(
                f"SELECT x.id AS item_id, quoted.id AS quoted_id, q.result FROM {QUOTED_FROM}"
                f" LEFT JOIN filter_result q ON q.item_id = quoted.id AND {picks} WHERE {QUOTED_WHERE} AND x.id = ANY(%s)",
                (*params, list(inside)),
            ):
                quotes.setdefault(row["item_id"], []).append(row)
    firsts = first_items(list(inside), inside, settings)
    decided, lines = {}, []
    for item in sorted(inside.values(), key=lambda i: (i["when"], i["id"])):
        if item["id"] in answers:
            decision = decide(answers[item["id"]], settings, firsts.get(item["id"]), item["prerelease"])
            # A reaction to a kept item of another account is kept too. An item of the case was decided before it.
            kept = next(
                (q["quoted_id"] for q in quotes.get(item["id"], [])
                 if (decided[q["quoted_id"]].result if q["quoted_id"] in decided else q["result"]) == "kept"),
                None,
            )
            if decision.result != "kept" and kept is not None:
                decision = Decision("kept", f"{REACTION} {kept}", decision.total)
        elif item["id"] in regular and regular[item["id"]]["reason"] in (NOTHING_TO_READ, COULD_NOT):
            decision = Decision(regular[item["id"]]["result"], regular[item["id"]]["reason"], None)
        else:
            decision = Decision("waits", "waits: Jev has given no answer for it yet", None)
        decided[item["id"]] = decision
        lines.append(f"{item['when']:%Y-%m-%d %H:%M} UTC  {decision.reason}  item {item['id']}, {item['title'] or item['key']}")
    by_key = {form: n for n, item in inside.items() for form in forms(item["key"])}
    if not asked:
        lines.append("Another run of the filter holds the lock, so Jev was not asked about items with no answers.")
    ours = [event for event in events if event["address"] and event["channel_id"]]
    # Events the filter can't check, which the last line names: one on our channels that the case
    # gives no address for, and one on no channel we follow.
    unaddressed = [event["what"] for event in events if event["channel_id"] and not event["address"]]
    elsewhere = [event["what"] for event in events if not event["channel_id"]]
    unchecked = (f" Not checked, since the case gives no address: {'; '.join(unaddressed)}." if unaddressed else "") + (
        f" Not on a channel we follow: {'; '.join(elsewhere)}." if elsewhere else ""
    )
    if not ours:
        if unaddressed:
            lines.append(f"No event of case {number} could be checked.{unchecked}")
        else:
            lines.append(f"Case {number} has no event on a channel we follow, so there is nothing for the filter to keep.")
        return lines, False
    missed = []
    for event in ours:
        held = next((by_key[k] for k in forms(item_key(event["address"])) if k in by_key), None)
        if held is None:
            missed.append(f"{event['what']}, not held inside the window")
        elif not carried(decided, held):
            missed.append(f"{event['what']}, {decided[held].reason}")
    if missed:
        lines.append(f"Not kept: {'; '.join(missed)}.{unchecked}")
    elif unchecked:
        lines.append(f"Every event of case {number} that the filter can check was kept.{unchecked}")
    else:
        lines.append(f"Every event of case {number} was kept.")
    return lines, not missed
