"""The custom tools the agents call. Each answers as of the run's time T, in its scope.

A tool's answer is text for the agent. A refusal says what to change, and the agent can ask again.
"""

import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from typesafe_sdk import Noul, NoulCriteria

from labrador.filter import jev
from labrador.filter.decide import seen_by_jev
from labrador.filter.questions import Questions
from labrador.insights import views
from labrador.insights.sec import NEW_YORK, Sec, SecFailed, document_text, filing_at


@dataclass(frozen=True)
class Answer:
    text: str
    is_error: bool = False


class Refused(Exception):
    """The call can't be answered as asked. The message says why, for the agent."""


def _query(run, agent, given) -> Answer:
    text, is_error = views.query(run.agent_dsn, run.id, _text(given, "sql"), run.settings)
    return Answer(text, is_error)


def _text(given, name) -> str:
    value = given.get(name)
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"{name} is missing. It is text.")
    return value.strip()


def _number(given, name, default=None) -> int:
    value = given.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise Refused(f"{name} is missing. It is a whole number.")
    return value


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=lambda v: v.isoformat() if isinstance(v, datetime) else str(v))


def _view(run, name: str):
    """One of the run's views, as the program reads it."""
    return sql.Identifier(views.schema_of(run.id), name)


def _seen_item(conn, run, item_id: int) -> dict:
    found = conn.execute(
        sql.SQL("SELECT id, address, title, text, time, owner FROM {} WHERE id = %s").format(_view(run, "item")),
        (item_id,),
    ).fetchone()
    if not found:
        raise Refused(f"There is no item {item_id} that this run can see.")
    return found


def _found(text: str, words, settings) -> dict:
    """The passages of a text around each place a phrase is, with their pages, for a long item or filing. Case and
    line breaks don't matter. A passage is copied as written, so a quote taken from it passes the check."""
    if not isinstance(words, str) or not words.split():
        raise Refused("find is the words to look for, such as a name or a phrase.")
    pattern = re.compile(r"\s+".join(re.escape(w) for w in words.split()), re.IGNORECASE)
    matches = list(pattern.finditer(text))
    half = settings.find_chars // 2
    return {"pages": max(1, math.ceil(len(text) / settings.page_chars)), "matches": len(matches), "passages": [
        {"page": m.start() // settings.page_chars + 1, "text": text[max(0, m.start() - half): m.end() + half]}
        for m in matches[: settings.find_passages]]}


def _read_item(run, agent, given) -> Answer:
    item_id, page = _number(given, "item"), _number(given, "page", 1)
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        found = _seen_item(conn, run, item_id)
    text = found["text"] or ""
    about = {"item": item_id, "title": found["title"], "address": found["address"], "time": found["time"],
             "owner": found["owner"]}
    if "find" in given:
        return Answer(_json(about | _found(text, given["find"], run.settings)))
    size = run.settings.page_chars
    pages = max(1, math.ceil(len(text) / size))
    if not 1 <= page <= pages:
        raise Refused(f"Item {item_id} has {pages} pages.")
    return Answer(_json(about | {"page": page, "pages": pages, "text": text[(page - 1) * size: page * size]}))


# What each action of the thread tool needs besides its reason.
ACTIONS = {
    "open": ("title", "summary", "items"),
    "add": ("thread", "items"),
    "remove": ("thread", "item_ids"),
    "move": ("thread", "into", "item_ids"),
    "merge": ("thread", "into"),
    "split": ("thread", "items", "title", "summary"),
    "close": ("thread", "final_line"),
    "reopen": ("thread",),
}


def _seen_thread(conn, run, thread_id: int) -> dict:
    found = conn.execute(
        sql.SQL("SELECT id, title, summary, state, final_line, merged_into, last_news FROM {} WHERE id = %s").format(
            _view(run, "thread")),
        (thread_id,),
    ).fetchone()
    if not found:
        raise Refused(f"There is no thread {thread_id} that this run can see.")
    return found


def _items(conn, run, given) -> list[tuple[int, str]]:
    listed = given.get("items")
    if not isinstance(listed, list) or not listed:
        raise Refused("items is missing. It is a list of {item, why}.")
    out = []
    for entry in listed:
        if not isinstance(entry, dict):
            raise Refused("Each of items is {item, why}.")
        item_id, why = _number(entry, "item"), _text(entry, "why")
        _seen_item(conn, run, item_id)
        out.append((item_id, why))
    return out


def _item_ids(given) -> list[int]:
    listed = given.get("item_ids")
    if not isinstance(listed, list) or not listed or not all(isinstance(i, int) for i in listed):
        raise Refused("item_ids is missing. It is a list of item numbers.")
    return listed


# Whose threads each agent keeps: the lead the investment team's, the AI team's agent its own.
READERS = {"lead": "investment", "ai-team": "ai"}


class _Thread:
    """One action of the thread tool, written in one short transaction."""

    def __init__(self, conn, run, action: str, reason: str, reader: str = "investment"):
        self.conn, self.run, self.action, self.reason, self.reader = conn, run, action, reason, reader
        self.now = datetime.now(timezone.utc)

    def state(self, thread_id: int, title: str, summary: str, state: str, final_line=None, merged_into=None):
        self.conn.execute(
            "INSERT INTO thread_state (thread_id, run_id, title, summary, state, final_line, merged_into, action,"
            " reason, written_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (thread_id, self.run.id, title, summary, state, final_line, merged_into, self.action, self.reason, self.now),
        )

    def add(self, thread_id: int, items: list[tuple[int, str]]):
        for item_id, why in items:
            try:
                with self.conn.transaction():
                    self.conn.execute(
                        "INSERT INTO thread_item (thread_id, item_id, added_by, why) VALUES (%s, %s, %s, %s)",
                        (thread_id, item_id, self.run.id, why),
                    )
            except psycopg.errors.UniqueViolation:
                raise Refused(f"Item {item_id} is in thread {thread_id} already.") from None

    def remove(self, thread_id: int, item_ids: list[int]):
        for item_id in item_ids:
            gone = self.conn.execute(
                "UPDATE thread_item SET removed_by = %s WHERE thread_id = %s AND item_id = %s AND removed_by IS NULL",
                (self.run.id, thread_id, item_id),
            ).rowcount
            if not gone:
                raise Refused(f"Item {item_id} is not in thread {thread_id}.")

    def open(self, title: str, summary: str, split_from=None) -> int:
        thread_id = self.conn.execute(
            "INSERT INTO thread (simulation_id, opened_by, split_from, reader) VALUES (%s, %s, %s, %s) RETURNING id",
            (self.run.simulation_id, self.run.id, split_from, self.reader),
        ).fetchone()["id"]
        self.state(thread_id, title, summary, "open")
        return thread_id

    def members(self, thread_id: int) -> list[int]:
        return [r["item_id"] for r in self.conn.execute(
            "SELECT item_id FROM thread_item WHERE thread_id = %s AND removed_by IS NULL ORDER BY id", (thread_id,))]


def _recent(run, thread_id: int, thread: dict) -> None:
    """A thread takes news only while its own is recent. Ali, 3 December 2026: new news, such as a new product, is
    not tied to an old thread."""
    days = run.settings.thread_days
    if thread["last_news"] is not None and run.at - thread["last_news"] > timedelta(days=days):
        raise Refused(f"Thread {thread_id}'s last news is from {thread['last_news']:%Y-%m-%d}, more than {days:g} days"
                      " before T. New news opens a thread of its own.")


def _thread(run, agent, given) -> Answer:
    if agent not in READERS:
        raise Refused("Only the lead keeps threads.")
    action = given.get("action")
    if action not in ACTIONS:
        raise Refused(f"action is missing or unknown. It is one of {', '.join(ACTIONS)}.")
    reason = _text(given, "reason")
    for name in ACTIONS[action]:
        if name not in given:
            raise Refused(f"{action} needs {', '.join(ACTIONS[action])}, and {name} is missing.")
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        step = _Thread(conn, run, action, reason, READERS[agent])
        if action == "open":
            items = _items(conn, run, given)
            thread_id = step.open(_text(given, "title"), _text(given, "summary"))
            step.add(thread_id, items)
        else:
            thread_id = _number(given, "thread")
            now = _seen_thread(conn, run, thread_id)
            title = given.get("title") or now["title"]
            summary = given.get("summary") or now["summary"]
            if action in ("add", "remove", "move", "merge", "split") and now["state"] != "open":
                raise Refused(f"Thread {thread_id} is {now['state']}. Reopen it first.")
            if action in ("add", "reopen"):
                _recent(run, thread_id, now)
            if action == "add":
                step.add(thread_id, _items(conn, run, given))
                step.state(thread_id, title, summary, "open")
            elif action == "remove":
                step.remove(thread_id, _item_ids(given))
                step.state(thread_id, title, summary, "open")
            elif action in ("move", "merge"):
                into = _number(given, "into")
                target = _seen_thread(conn, run, into)
                if target["state"] != "open" or into == thread_id:
                    raise Refused(f"Thread {into} is not another open thread.")
                _recent(run, into, target)
                moved = _item_ids(given) if action == "move" else step.members(thread_id)
                step.remove(thread_id, moved)
                why = f"moved from thread {thread_id}" if action == "move" else f"merged from thread {thread_id}"
                step.add(into, [(item_id, why) for item_id in moved])
                step.state(into, target["title"], target["summary"], "open")
                if action == "merge":
                    step.state(thread_id, title, summary, "merged", merged_into=into)
                else:
                    step.state(thread_id, title, summary, "open")
            elif action == "split":
                items = _items(conn, run, given)
                step.remove(thread_id, [item_id for item_id, _ in items])
                new = step.open(_text(given, "title"), _text(given, "summary"), split_from=thread_id)
                step.add(new, items)
                step.state(thread_id, now["title"], now["summary"], "open")
                thread_id = new
            elif action == "close":
                if now["state"] != "open":
                    raise Refused(f"Thread {thread_id} is {now['state']}.")
                step.state(thread_id, title, summary, "closed", final_line=_text(given, "final_line"))
            elif action == "reopen":
                if now["state"] != "closed":
                    raise Refused(f"Thread {thread_id} is {now['state']}, not closed.")
                step.state(thread_id, title, summary, "open")
        conn.commit()
        after = _seen_thread(conn, run, thread_id)
        after["items"] = step.members(thread_id)
    return Answer(_json(after))


# Quote marks of every kind, as one of each.
QUOTE_MARKS = str.maketrans({c: "'" for c in "‘’‚‛′`"} | {c: '"' for c in "“”„‟″«»"})


def uniform(text: str) -> str:
    """Text with its spaces and quote marks made uniform. A quote matches when it is in its source after this."""
    return " ".join(text.translate(QUOTE_MARKS).split())


DIRECTIONS = ("up", "down", "unclear")
COMPANY = ("name", "ticker", "direction", "how_it_earns", "what_changes")
# How the news reaches a company, and how much of what it earns the news touches. A company with a
# probability leans up or down; readings written before probabilities came may say unclear.
TIES = ("named", "substitute", "supplier", "customer", "rival", "rules")
SIZES = ("small", "some", "large")


def _source_text(conn, run, source) -> str:
    """The text a claim quotes: an item the run can see, or a document a tool stored, public at T."""
    if not isinstance(source, dict) or len(source) != 1 or not {"item", "source"} & set(source):
        raise Refused("A claim's source is {item: number} or {source: number}.")
    if "item" in source:
        found = _seen_item(conn, run, _number(source, "item"))
        return f"{found['title'] or ''}\n{found['text'] or ''}"
    source_id = _number(source, "source")
    found = conn.execute(
        sql.SQL("SELECT text FROM {} WHERE id = %s").format(_view(run, "source")), (source_id,)).fetchone()
    if not found:
        raise Refused(f"There is no source {source_id} that was public at this run's time.")
    return found["text"]


def _holdings(conn, run) -> set[str]:
    """The tickers in each fund's newest document that was public at the run's time."""
    return {r["ticker"].upper() for r in conn.execute(sql.SQL(
        "SELECT ticker FROM {h} WHERE ticker IS NOT NULL AND (fund, public_at) IN"
        " (SELECT fund, max(public_at) FROM {h} GROUP BY fund)").format(h=_view(run, "holding")))}


def _companies(given) -> list[dict]:
    listed = given.get("companies")
    if not isinstance(listed, list):
        raise Refused("companies is missing. It is a list, empty when the reading names none.")
    out = []
    for n, company in enumerate(listed, start=1):
        if not isinstance(company, dict):
            raise Refused(f"Company {n} is {{{', '.join(COMPANY)}}}.")
        try:
            out.append({name: _text(company, name) for name in COMPANY})
        except Refused as refused:
            raise Refused(f"Company {n}: {refused} Name a company only with a line on what the news changes for what it earns.") from None
        if out[-1]["direction"] not in DIRECTIONS:
            raise Refused(f"Company {n}: direction is one of {', '.join(DIRECTIONS)}.")
        if "probability" in company:
            out[-1] |= _lean(n, company)
    return out


def _lean(n, company) -> dict:
    """A company's lean: up or down, the probability it is right, how the news reaches it and how much."""
    probability = company["probability"]
    if isinstance(probability, bool) or not isinstance(probability, (int, float)) or not 0.5 <= probability <= 1:
        raise Refused(f"Company {n}: probability is how likely its direction is right, from 0.5 to 1. Below 0.5,"
                      " the other direction is the likelier one.")
    if company["direction"] not in ("up", "down"):
        raise Refused(f"Company {n}: direction is up or down, the likelier side. When it could fairly go either way,"
                      " give a probability near 0.5.")
    if company.get("tie") not in TIES:
        raise Refused(f"Company {n}: tie is one of {', '.join(TIES)}.")
    if company.get("size") not in SIZES:
        raise Refused(f"Company {n}: size is one of {', '.join(SIZES)}: how much of the company's value the news bears on.")
    return {"probability": probability, "tie": company["tie"], "size": company["size"]}


def _claims(given) -> list[dict]:
    listed = given.get("claims")
    if not isinstance(listed, list) or not listed:
        raise Refused("claims is missing. Each fact the reading rests on is a claim: sentence, source and quote.")
    for n, claim in enumerate(listed, start=1):
        if not isinstance(claim, dict) or "source" not in claim:
            raise Refused(f"Claim {n} is {{sentence, source, quote}}.")
        _text(claim, "sentence"), _text(claim, "quote")
    return [{"sentence": c["sentence"], "source": c["source"], "quote": c["quote"]} for c in listed]


def _write_reading(run, agent, given) -> Answer:
    thread_id = _number(given, "thread")
    fields = {name: _text(given, name) for name in ("what_changed", "chain_link", "objection", "not_known", "alert_why")}
    confidence = given.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise Refused("confidence is the probability, from 0 to 1, that the main effect the reading names is real.")
    if not isinstance(given.get("alert"), bool):
        raise Refused("alert is true or false.")
    companies, claims = _companies(given), _claims(given)
    bar, sizes = run.settings.alert_probability, run.settings.alert_sizes
    leaning = [c for c in companies if "probability" in c]
    if given["alert"] and not any(c["probability"] >= bar and c["size"] in sizes for c in leaning):
        raise Refused(f"An alert needs a company whose direction has a probability of at least {bar:g} and whose"
                      f" size is {' or '.join(sizes)}. Set alert to false, or say why a company's lean is that sure.")
    refusals = run.quote_refusals.get(thread_id, 0)
    if refusals >= run.settings.quote_refusals:
        raise Refused(f"Thread {thread_id} gets no reading today: {refusals} readings were refused for their quotes."
                      " Say so in the brief.")
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        _seen_thread(conn, run, thread_id)
        shown_by = _number(given, "shown_by")
        _seen_item(conn, run, shown_by)
        for n, claim in enumerate(claims, start=1):
            try:
                text = _source_text(conn, run, claim["source"])
            except Refused as refused:
                run.quote_refusals[thread_id] = refusals + 1
                raise Refused(f"Claim {n}: {refused}") from None
            if uniform(claim["quote"]) not in uniform(text):
                run.quote_refusals[thread_id] = refusals + 1
                raise Refused(f"Claim {n}: its quote is not in its source, word for word. Quote the source as it"
                              " is written, or drop the claim.")
        held = _holdings(conn, run)
        for company in companies:
            company["holding"] = company["ticker"].upper() in held
        if not run.writes:
            return Answer(_json({"reading": None, "companies": companies}))
        try:
            reading_id = conn.execute(
                "INSERT INTO reading (thread_id, run_id, agent, what_changed, shown_by, chain_link, companies, claims,"
                " objection, confidence, not_known, alert, alert_why, written_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (thread_id, run.id, agent, fields["what_changed"], shown_by, fields["chain_link"], _json(companies),
                 _json(claims), fields["objection"], confidence, fields["not_known"], given["alert"],
                 fields["alert_why"], datetime.now(timezone.utc)),
            ).fetchone()["id"]
        except psycopg.errors.UniqueViolation:
            raise Refused(f"Thread {thread_id} has its reading for this run already.") from None
    return Answer(_json({"reading": reading_id, "companies": companies}))


def _lines(given, name, key) -> list[dict]:
    listed = given.get(name)
    if not isinstance(listed, list):
        raise Refused(f"{name} is missing. It is a list, empty when there is none.")
    out = []
    for entry in listed:
        if not isinstance(entry, dict):
            raise Refused(f"Each of {name} is {{{key}, line}}.")
        out.append({key: _number(entry, key), "line": _text(entry, "line")})
    return out


def _stories(given, most: int) -> list[dict]:
    listed = given.get("stories")
    if not isinstance(listed, list) or not all(isinstance(e, dict) for e in listed):
        raise Refused("stories is missing. It is a list of {reading, title, text, highlight}, empty on a day with none.")
    if len(listed) > most:
        raise Refused(f"A report tells at most {most} stories. Keep the ones that matter most.")
    stories = []
    for entry in listed:
        if not isinstance(entry.get("highlight"), bool):
            raise Refused("Each story's highlight is true or false.")
        stories.append({"reading": _number(entry, "reading"), "title": _text(entry, "title"),
                        "text": _text(entry, "text"), "highlight": entry["highlight"]})
    readings = [s["reading"] for s in stories]
    if twice := sorted({n for n in readings if readings.count(n) > 1}):
        raise Refused(f"Reading {twice[0]} is told twice. A reading is one story.")
    return stories


def _write_report(run, given, briefs: str, readings: str) -> Answer:
    """The day's report of a team, written once, last: its headline, its stories in order, each on a reading of
    this run, and the threads to watch. A highlight is a story whose reading is an alert."""
    headline = _text(given, "headline")
    stories = _stories(given, run.settings.report_stories)
    watching = _lines(given, "watching", "thread")
    listed = given.get("instructions")
    if not isinstance(listed, list) or not all(isinstance(e, dict) for e in listed):
        raise Refused("instructions is missing. It is a list of {item, what}, empty when no item carried any.")
    instructions = [{"item": _number(e, "item"), "what": _text(e, "what")} for e in listed]
    could_not = _text(given, "could_not")
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        doing = "companies" if readings == "reading" else "what_to_do"
        mine = {r["id"]: r for r in conn.execute(
            f"SELECT id, thread_id, alert, shown_by, {doing} AS doing FROM {readings} WHERE run_id = %s ORDER BY id",
            (run.id,))}
        # An item of the day is new news, as is one published at most report_fresh_days before T.
        shown = {r["id"]: r for r in conn.execute(
            sql.SQL("SELECT id, time, id IN (SELECT id FROM {}) AS today FROM {} WHERE id = ANY(%s)").format(
                _view(run, "day_item"), _view(run, "item")),
            ([r["shown_by"] for r in mine.values()],))}
        for story in stories:
            _fits(run, story, mine.get(story["reading"]), shown, readings)
        for entry in watching:
            _seen_thread(conn, run, entry["thread"])
        for entry in instructions:
            _seen_item(conn, run, entry["item"])
        untold, titles = [], {}
        if readings == "reading":
            # Ali, 5 December 2026: every alert reaches the PMs' email. A story on an alert is a highlight, and an
            # alert that no story tells is one under its thread's title.
            for story in stories:
                story["highlight"] = story["highlight"] or mine[story["reading"]]["alert"]
            told = {s["reading"] for s in stories}
            untold = [r for r in mine.values() if r["alert"] and r["id"] not in told]
            titles = {t["id"]: t["title"] for t in conn.execute(
                sql.SQL("SELECT id, title FROM {} WHERE id = ANY(%s)").format(_view(run, "thread")),
                ([r["thread_id"] for r in untold],))}
        highlights = [{"reading": s["reading"], "line": s["title"]} for s in stories if s["highlight"]]
        highlights += [{"reading": r["id"], "line": titles[r["thread_id"]]} for r in untold]
        try:
            conn.execute(
                f"INSERT INTO {briefs} (run_id, headline, stories, watching, alerts, moved, closed, instructions, could_not,"
                " written_at) VALUES (%s, %s, %s, %s, %s, '[]', '[]', %s, %s, %s)",
                (run.id, headline, _json(stories), _json(watching), _json(highlights), _json(instructions), could_not,
                 datetime.now(timezone.utc)),
            )
        except psycopg.errors.UniqueViolation:
            raise Refused("This run has its report already.") from None
    return Answer(_json({"report": run.id, "stories": len(stories), "highlights": len(highlights)}))


def _fits(run, story: dict, reading: dict | None, shown: dict, readings: str) -> None:
    """A story is on a reading of this run, and on new news. A highlight's reading is an alert. A PM story moves a
    listed company, and a developer's has something to do."""
    n, settings = story["reading"], run.settings
    if reading is None:
        raise Refused(f"There is no reading {n} of this run.")
    if story["highlight"] and not reading["alert"]:
        raise Refused(f"Reading {n} is not an alert. A highlight is a story whose reading was written with alert true.")
    item = shown.get(reading["shown_by"])
    time = item and item["time"]
    if time is None or not item["today"] and run.at - time > timedelta(days=settings.report_fresh_days):
        raise Refused(f"Reading {n} is on news from {time:%Y-%m-%d}, more than {settings.report_fresh_days:g} days"
                      " before T. A report tells the new news: leave it out." if time else
                      f"Reading {n} is shown by an item this run can't date. Leave it out.")
    if readings == "reading":
        bar = settings.report_call_probability
        if not any(c.get("direction") in ("up", "down") and float(c.get("probability") or 0) >= bar
                   for c in reading["doing"] or []):
            raise Refused(f"Reading {n} moves no listed company {bar:.0%} sure or more, so it is no story for the PM"
                          " report. Leave it out, or watch its thread.")
    elif reading["doing"] == "nothing":
        raise Refused(f"Reading {n} says there is nothing to do for the platform, so it is no story for the dev report."
                      " Leave it out, or watch its thread.")


def _write_brief(run, agent, given) -> Answer:
    if agent != "lead":
        raise Refused("Only the lead writes the report.")
    return _write_report(run, given, "brief", "reading")


def _sec(run) -> Sec:
    if run.sec is None:
        contact = os.environ.get("SEC_CONTACT")
        if not contact:
            raise Refused("The SEC can't be asked from here: the contact it asks for is missing.")
        run.sec = Sec(run.settings, contact)
    return run.sec


def _date(given, name, default: date) -> date:
    value = given.get(name)
    if value is None:
        return default
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise Refused(f"{name} is a date, YYYY-MM-DD.") from None


def _search_filings(run, agent, given) -> Answer:
    words = _text(given, "words")
    forms = given.get("forms") or []
    if not isinstance(forms, list) or not all(isinstance(f, str) for f in forms):
        raise Refused("forms is a list of forms, such as 8-K.")
    company = given.get("company")
    day = run.at.date()
    # The SEC accepts a filing by the end of its filing day in New York. So one filed before T's day there was
    # public at T, and only a filing of T's day needs its exact time.
    t_day = run.at.astimezone(NEW_YORK).date()
    start, end = _date(given, "from", date(2001, 1, 1)), min(_date(given, "to", day), day)
    sec = _sec(run)
    try:
        found = sec.search(words, company if isinstance(company, str) else None, forms, start, end)
    except SecFailed as failed:
        raise Refused(f"{failed} Say in the reading what could not be checked.") from None
    hits, later, unknown = [], 0, 0
    for hit in found[: run.settings.sec_hits]:
        try:
            filed = date.fromisoformat(hit["file_date"])
        except (TypeError, ValueError):
            filed = None
        if filed and filed < t_day:
            accepted = filed.isoformat()
        else:
            try:
                accepted, _ = sec.accepted(hit["filing"])
            except SecFailed:
                # Without its time, a hit of T's day can't be shown to be public at T. It goes, not the search.
                unknown += 1
                continue
            if accepted > run.at:
                later += 1
                continue
        hits.append({"company": hit["company"], "form": hit["form"], "document": hit["document"],
                     "items": hit["items"], "accepted": accepted, "address": hit["filing"].address})
    note = {"more": f"The search found {len(found)}; these are the first {run.settings.sec_hits}."} if len(found) > run.settings.sec_hits else {}
    if unknown:
        note["time_unknown"] = unknown
    return Answer(_json({"hits": hits, "accepted_after_t": later} | note))


def _read_filing(run, agent, given) -> Answer:
    address, page = _text(given, "address"), _number(given, "page", 1)
    filing = filing_at(address)
    if filing is None:
        raise Refused("The address is not a document on the SEC's archive, https://www.sec.gov/Archives/edgar/data/....")
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        stored = conn.execute("SELECT id, text, public_at FROM source WHERE address = %s", (filing.address,)).fetchone()
    if stored is None:
        sec = _sec(run)
        try:
            accepted, form = sec.accepted(filing)
            if accepted > run.at:
                raise Refused(f"The SEC accepted this filing at {accepted:%Y-%m-%d %H:%M} UTC, after T.")
            text = document_text(sec.get(filing.address).content)
        except SecFailed as failed:
            raise Refused(f"{failed} Say in the reading what could not be checked.") from None
        with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
            conn.execute(
                "INSERT INTO source (kind, address, title, text, public_at, stored_at, record)"
                " VALUES ('filing', %s, %s, %s, %s, %s, %s) ON CONFLICT (address) DO NOTHING",
                (filing.address, f"{form} {filing.file}", text, accepted, datetime.now(timezone.utc),
                 _json({"cik": filing.cik, "adsh": filing.adsh, "file": filing.file, "form": form})),
            )
            stored = conn.execute("SELECT id, text, public_at FROM source WHERE address = %s", (filing.address,)).fetchone()
    if stored["public_at"] > run.at:
        raise Refused(f"The SEC accepted this filing at {stored['public_at']:%Y-%m-%d %H:%M} UTC, after T.")
    if "find" in given:
        return Answer(_json({"source": stored["id"], "address": filing.address, "accepted": stored["public_at"]}
                            | _found(stored["text"], given["find"], run.settings)))
    size = run.settings.page_chars
    pages = max(1, math.ceil(len(stored["text"]) / size))
    if not 1 <= page <= pages:
        raise Refused(f"The document has {pages} pages.")
    return Answer(_json({"source": stored["id"], "address": filing.address, "accepted": stored["public_at"],
                         "page": page, "pages": pages, "text": stored["text"][(page - 1) * size: page * size]}))


def _screen(run, agent, given) -> Answer:
    question, yes, no = _text(given, "question"), _text(given, "yes"), _text(given, "no")
    listed = given.get("items")
    if not isinstance(listed, list) or not listed or not all(isinstance(i, int) and not isinstance(i, bool) for i in listed):
        raise Refused("items is a list of item numbers.")
    if len(listed) > run.settings.screen_items:
        raise Refused(f"screen takes at most {run.settings.screen_items} item{'s' if run.settings.screen_items != 1 else ''} a call.")
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        items = {i: _seen_item(conn, run, i) for i in dict.fromkeys(listed)}
    asked = Questions(0, {"screen": Noul(
        instructions={"question": question, "inspect": "`item`"},
        criteria=NoulCriteria(true={"what": yes}, false={"what": no}),
    )})
    try:
        model = jev.Jev(run.settings, os.environ.get("TYPESAFE_API_KEY"), asked, transport=run.jev_transport)
    except jev.KeyRefused as refused:
        raise Refused(f"Jev can't be asked: {str(refused).rstrip(".")}. Read the items instead.") from None

    def one(item_id):
        state = seen_by_jev(items[item_id], run.settings)
        if state is None:
            return item_id, None, "nothing to read"
        try:
            return item_id, float(model.ask(state).answers["screen"]), None
        except (jev.Busy, jev.Down, jev.Failed, jev.KeyRefused) as failed:
            return item_id, None, f"{type(failed).__name__}: {failed}"

    with ThreadPoolExecutor(max_workers=run.settings.jev_at_once) as pool:
        found = list(pool.map(one, items))
    answers = [{"item": i, "yes": p} for i, p, _ in found if p is not None]
    missed = [{"item": i, "why": why} for i, p, why in found if p is None]
    if not answers:
        raise Refused(f"Jev answered no item: {missed[0]['why']}. Read the items instead.")
    return Answer(_json({"answers": answers} | ({"not_answered": missed} if missed else {})))


# The AI team's readings and brief. Its design is docs/prompts/3-ai-team.md.
AI_KINDS = ("model", "technique", "tool", "paper", "dataset", "benchmark")
AI_ACTIONS = ("adopt", "try", "watch", "nothing")
AI_TEXT = ("what_it_is", "made_by", "what_changed", "evidence", "platform_part", "for_platform", "first_step",
           "objection", "alert_why")


def _check_quotes(conn, run, thread_id: int, claims: list[dict]) -> None:
    """Refuse the first claim whose quote is not in its source, word for word, and count the refusal for its thread.
    The same check as a reading of the investment team's."""
    refusals = run.quote_refusals.get(thread_id, 0)
    for n, claim in enumerate(claims, start=1):
        try:
            text = _source_text(conn, run, claim["source"])
        except Refused as refused:
            run.quote_refusals[thread_id] = refusals + 1
            raise Refused(f"Claim {n}: {refused}") from None
        if uniform(claim["quote"]) not in uniform(text):
            run.quote_refusals[thread_id] = refusals + 1
            raise Refused(f"Claim {n}: its quote is not in its source, word for word. Quote the source as it"
                          " is written, or drop the claim.")


def _write_ai_reading(run, agent, given) -> Answer:
    thread_id = _number(given, "thread")
    fields = {name: _text(given, name) for name in AI_TEXT}
    if given.get("kind") not in AI_KINDS:
        raise Refused(f"kind is one of {', '.join(AI_KINDS)}.")
    if given.get("what_to_do") not in AI_ACTIONS:
        raise Refused(f"what_to_do is one of {', '.join(AI_ACTIONS)}.")
    confidence = given.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise Refused("confidence is the probability, from 0 to 1, that acting as the reading says is right.")
    if not isinstance(given.get("alert"), bool):
        raise Refused("alert is true or false.")
    bar = run.settings.ai_alert_confidence
    if given["alert"] and given["what_to_do"] not in ("adopt", "try"):
        raise Refused("An alert needs what_to_do to be adopt or try. Set alert to false.")
    if given["alert"] and confidence < bar:
        raise Refused(f"An alert needs a confidence of at least {bar:g}. Set alert to false, or say why acting is"
                      " that likely to be right.")
    claims = _claims(given)
    refusals = run.quote_refusals.get(thread_id, 0)
    if refusals >= run.settings.quote_refusals:
        raise Refused(f"Thread {thread_id} gets no reading today: {refusals} readings were refused for their quotes."
                      " Say so in the brief.")
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        _seen_thread(conn, run, thread_id)
        shown_by = _number(given, "shown_by")
        _seen_item(conn, run, shown_by)
        _check_quotes(conn, run, thread_id, claims)
        if not run.writes:
            return Answer(_json({"reading": None}))
        try:
            reading_id = conn.execute(
                "INSERT INTO ai_reading (thread_id, run_id, agent, kind, what_it_is, made_by, what_changed, shown_by,"
                " evidence, platform_part, for_platform, what_to_do, first_step, claims, objection, confidence, alert,"
                " alert_why, written_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                " %s, %s) RETURNING id",
                (thread_id, run.id, agent, given["kind"], fields["what_it_is"], fields["made_by"],
                 fields["what_changed"], shown_by, fields["evidence"], fields["platform_part"], fields["for_platform"],
                 given["what_to_do"], fields["first_step"], _json(claims), fields["objection"], confidence,
                 given["alert"], fields["alert_why"], datetime.now(timezone.utc)),
            ).fetchone()["id"]
        except psycopg.errors.UniqueViolation:
            raise Refused(f"Thread {thread_id} has its reading for this run already.") from None
    return Answer(_json({"reading": reading_id}))


def _write_ai_brief(run, agent, given) -> Answer:
    return _write_report(run, given, "ai_brief", "ai_reading")


# The tools the AI team's agent calls in place of the lead's.
AI_TOOLS = {"write_reading": _write_ai_reading, "write_brief": _write_ai_brief}


# The register agent's proposals and brief. A proposal changes nothing in the register: a person accepts or refuses
# it on the register page.
REGISTER_FIELDS = ("person", "org", "org_kind", "left_org", "joined_org", "on_date", "connector", "address", "via")
# The fields each kind of change has. Any other field given is dropped.
REGISTER_KINDS = {
    "move": ("person", "left_org", "joined_org", "on_date"),
    "person": ("person", "joined_org", "on_date"),
    "org": ("org", "org_kind"),
    "channel": ("person", "org", "connector", "address", "via"),
}
ORG_KINDS = ("lab", "evaluator", "company")
# The connectors a channel may have. The press has one channel, which the program makes.
CONNECTORS = ("web", "page", "openalex", "github", "huggingface", "x")
VIAS = ("feed", "sitemap", "listing")
ON_DATE = re.compile(r"\d{4}-\d{2}(-\d{2})?")


def _named(conn, run, table: str, name: str | None) -> str | None:
    """The register's own spelling of a name, as of T, or None when it has none."""
    if not name:
        return None
    found = conn.execute(sql.SQL("SELECT name FROM {} WHERE lower(name) = lower(%s)").format(_view(run, table)),
                         (name,)).fetchone()
    return found["name"] if found else None


def _waiting(conn, run, kind: str, column: str, value: str) -> dict | None:
    """A change of the kind that still waits for a person, as of T, whose column holds the value."""
    return conn.execute(sql.SQL("SELECT id, {c} AS name FROM {v} WHERE status = 'proposed' AND kind = %s"
                                " AND lower({c}) = lower(%s) ORDER BY id LIMIT 1").format(
        c=sql.Identifier(column), v=_view(run, "register_change")), (kind, value)).fetchone()


def _known(conn, run, kind: str, name: str | None) -> str:
    """A person or an org that is in the register, or proposed and still waiting, in its spelling there."""
    found = _named(conn, run, kind, name) or (_waiting(conn, run, kind, kind, name) or {}).get("name")
    if not found:
        raise Refused(f"No {kind} named {name} is in the register or proposed. Propose the {kind} first.")
    return found


def _new(conn, run, kind: str, name: str | None) -> str:
    """The name of a person or an org to add: not in the register, and not proposed already."""
    if not name:
        raise Refused(f"{kind} is missing: the name of the {kind} to follow.")
    if _named(conn, run, kind, name):
        raise Refused(f"{_named(conn, run, kind, name)} is already in the register.")
    if waiting := _waiting(conn, run, kind, kind, name):
        raise Refused(f"Change {waiting['id']} already proposes {waiting['name']}.")
    return name


def _ties_open(conn, run, person: str) -> set[str]:
    return {r["name"] for r in conn.execute(sql.SQL(
        "SELECT o.name FROM {a} a JOIN {p} p ON p.id = a.person_id JOIN {o} o ON o.id = a.org_id"
        " WHERE p.name = %s AND a.until_date IS NULL").format(
        a=_view(run, "affiliation"), p=_view(run, "person"), o=_view(run, "org")), (person,))}


def _on_date(value: str | None, needed: bool) -> None:
    if (value or needed) and not ON_DATE.fullmatch(value or ""):
        raise Refused("on_date is YYYY-MM-DD or YYYY-MM: the day it happened, or its month when the source gives no"
                      " day.")


def _move(conn, run, fields: dict) -> None:
    person = _named(conn, run, "person", fields["person"])
    if not person:
        raise Refused(f"No person named {fields['person']} is in the register. To follow someone new, propose the"
                      " kind person.")
    if not fields["left_org"] and not fields["joined_org"]:
        raise Refused("A move names left_org, joined_org or both.")
    _on_date(fields["on_date"], needed=True)
    ties = _ties_open(conn, run, person)
    fields["person"] = person
    if fields["left_org"]:
        fields["left_org"] = _named(conn, run, "org", fields["left_org"]) or fields["left_org"]
        if fields["left_org"] not in ties:
            raise Refused(f"{person} has no open tie with {fields['left_org']} in the register. Its open ties: "
                          f"{', '.join(sorted(ties)) or 'none'}.")
    if fields["joined_org"]:
        fields["joined_org"] = _known(conn, run, "org", fields["joined_org"])
        if fields["joined_org"] in ties:
            raise Refused(f"{person} is already at {fields['joined_org']} in the register.")
    same = conn.execute(sql.SQL(
        "SELECT id FROM {} WHERE status = 'proposed' AND kind = 'move' AND person = %s"
        " AND left_org IS NOT DISTINCT FROM %s AND joined_org IS NOT DISTINCT FROM %s").format(
        _view(run, "register_change")), (person, fields["left_org"], fields["joined_org"])).fetchone()
    if same:
        raise Refused(f"Change {same['id']} already proposes this move.")


def _channel(conn, run, fields: dict) -> None:
    if bool(fields["person"]) == bool(fields["org"]):
        raise Refused("A channel belongs to a person or an org, not both: give person or org.")
    owner = "person" if fields["person"] else "org"
    fields[owner] = _known(conn, run, owner, fields[owner])
    if fields["connector"] not in CONNECTORS:
        raise Refused(f"connector is one of {', '.join(CONNECTORS)}.")
    if not fields["address"]:
        raise Refused("address is missing: the channel's address, as add-channel takes it.")
    if (fields["connector"] == "web") != bool(fields["via"]) or fields["via"] not in (None, *VIAS):
        raise Refused("A web channel says how it is read: via is feed, sitemap or listing. No other channel has via.")
    there = conn.execute(sql.SQL("SELECT id FROM {} WHERE connector = %s AND address = %s").format(
        _view(run, "channel")), (fields["connector"], fields["address"])).fetchone()
    if there:
        raise Refused(f"The {fields['connector']} channel {fields['address']} is already in the register, as channel"
                      f" {there['id']}.")
    same = conn.execute(sql.SQL("SELECT id FROM {} WHERE status = 'proposed' AND kind = 'channel' AND connector = %s"
                                " AND address = %s").format(_view(run, "register_change")),
                        (fields["connector"], fields["address"])).fetchone()
    if same:
        raise Refused(f"Change {same['id']} already proposes this channel.")


def _checked(conn, run, kind: str, fields: dict) -> None:
    """Refuse a change that could not apply to the register as it stands at T, with the proposals that wait. Names
    are put in the register's own spelling."""
    if kind == "move":
        _move(conn, run, fields)
    elif kind == "person":
        fields["person"] = _new(conn, run, "person", fields["person"])
        if fields["joined_org"]:
            fields["joined_org"] = _known(conn, run, "org", fields["joined_org"])
        _on_date(fields["on_date"], needed=False)
    elif kind == "org":
        fields["org"] = _new(conn, run, "org", fields["org"])
        if fields["org_kind"] not in ORG_KINDS:
            raise Refused(f"org_kind is one of {', '.join(ORG_KINDS)}. A new lab or startup is a lab.")
    else:
        _channel(conn, run, fields)


def _propose_change(run, agent, given) -> Answer:
    kind = given.get("kind")
    if kind not in REGISTER_KINDS:
        raise Refused(f"kind is one of {', '.join(REGISTER_KINDS)}.")
    why, claims = _text(given, "why"), _claims(given)
    if not all(isinstance(c["source"], dict) and set(c["source"]) == {"item"} for c in claims):
        raise Refused("A claim's source is {item: number}: one of our items.")
    fields = {name: given[name].strip() if name in REGISTER_KINDS[kind] and isinstance(given.get(name), str)
              and given[name].strip() else None for name in REGISTER_FIELDS}
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        _checked(conn, run, kind, fields)
        _check_quotes(conn, run, "register", claims)
        if not run.writes:
            return Answer(_json({"change": None}))
        change_id = conn.execute(
            "INSERT INTO register_change (run_id, kind, person, org, org_kind, left_org, joined_org, on_date, connector,"
            " address, via, why, claims, written_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " RETURNING id",
            (run.id, given["kind"], *(fields[name] for name in REGISTER_FIELDS), why, _json(claims),
             datetime.now(timezone.utc)),
        ).fetchone()["id"]
    return Answer(_json({"change": change_id}))


def _write_register_brief(run, agent, given) -> Answer:
    summary, could_not = _text(given, "summary"), _text(given, "could_not")
    listed = given.get("instructions")
    if not isinstance(listed, list) or not all(isinstance(e, dict) for e in listed):
        raise Refused("instructions is missing. It is a list of {item, what}, empty when no item carried any.")
    instructions = [{"item": _number(e, "item"), "what": _text(e, "what")} for e in listed]
    with psycopg.connect(run.dsn, row_factory=dict_row) as conn:
        for entry in instructions:
            _seen_item(conn, run, entry["item"])
        try:
            conn.execute("INSERT INTO register_brief (run_id, summary, instructions, could_not, written_at)"
                         " VALUES (%s, %s, %s, %s, %s)",
                         (run.id, summary, _json(instructions), could_not, datetime.now(timezone.utc)))
        except psycopg.errors.UniqueViolation:
            raise Refused("This run has its brief already.") from None
        proposed = conn.execute("SELECT count(*) AS n FROM register_change WHERE run_id = %s", (run.id,)).fetchone()
    return Answer(_json({"brief": run.id, "proposed": proposed["n"]}))


REGISTER_TOOLS = {"propose_change": _propose_change, "write_brief": _write_register_brief}


TOOLS = {
    "screen": _screen,
    "search_filings": _search_filings,
    "read_filing": _read_filing,
    "query": _query,
    "read_item": _read_item,
    "thread": _thread,
    "write_reading": _write_reading,
    "write_brief": _write_brief,
}


# The team tools the register agent may call besides its own: it reads, and writes nothing a team keeps.
REGISTER_READS = ("query", "read_item", "screen")


def answer(run, agent: str, tool: str, given: dict) -> Answer:
    if agent == "register":
        handler = REGISTER_TOOLS.get(tool) or (TOOLS[tool] if tool in REGISTER_READS else None)
    else:
        handler = (AI_TOOLS.get(tool) if agent == "ai-team" else None) or TOOLS.get(tool)
    if handler is None:
        return Answer(f"There is no tool named {tool}.", True)
    try:
        return handler(run, agent, given)
    except Refused as refused:
        return Answer(str(refused), True)
