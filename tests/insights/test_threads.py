"""The lead's tools for threads, and read_item. Each action carries a reason, and none can reach an item
the run can't see."""

import json

import pytest

from labrador.core.settings import Settings
from labrador.insights.tools import answer
from tests.made_up.day import HOUR, T, item, rows, sim_run, simulation


def thread(run, **given):
    return answer(run, "lead", "thread", given)


def ok(found):
    assert not found.is_error, found.text
    return json.loads(found.text)


def test_read_item_gives_the_text_in_pages(db, dsn):
    post = item(db, "https://lab.example/a", title="A model", text="0123456789abcdefghijKLMNO", published=T - HOUR)

    with sim_run(dsn, settings=Settings(page_chars=10)) as run:
        page = ok(answer(run, "analyst", "read_item", {"item": post, "page": 2}))

    assert (page["title"], page["page"], page["pages"], page["text"]) == ("A model", 2, 3, "abcdefghij")


def test_read_item_finds_words_and_gives_the_passages_around_them_with_their_pages(db, dsn):
    # An analyst paged through a 79-page filing for two figures and used up the run's calls before its reading.
    text = "Intro. " + "x" * 40 + " We commit $110 billion\nto Amazon Web Services. " + "y" * 40 + " The amazon deal runs to 2036. " + "z" * 40
    post = item(db, "https://lab.example/long", title="A filing", text=text, published=T - HOUR)

    with sim_run(dsn, settings=Settings(page_chars=50, find_chars=30, find_passages=5)) as run:
        found = ok(answer(run, "analyst", "read_item", {"item": post, "find": "Amazon"}))
        across = ok(answer(run, "analyst", "read_item", {"item": post, "find": "billion to amazon"}))
        none = ok(answer(run, "analyst", "read_item", {"item": post, "find": "Google"}))
    with sim_run(dsn, at=T + 24 * HOUR, settings=Settings(page_chars=50, find_chars=30, find_passages=1)) as run:
        capped = ok(answer(run, "analyst", "read_item", {"item": post, "find": "amazon"}))

    assert (found["matches"], found["pages"]) == (2, 5)
    assert found["passages"] == [{"page": 2, "text": "110 billion\nto Amazon Web Services. "},
                                 {"page": 3, "text": "yyyyyyyyyy The amazon deal runs to 2"}]
    # A phrase matches across a line break, and its case does not matter.
    assert (across["matches"], [p["page"] for p in across["passages"]]) == (1, [2])
    assert (none["matches"], none["passages"]) == (0, [])
    # Past the setting, the answer says how many there are and gives the first ones.
    assert (capped["matches"], len(capped["passages"])) == (2, 1)


def test_read_item_refuses_an_item_the_run_can_not_see(db, dsn):
    later = item(db, "https://lab.example/later", published=T + HOUR)

    with sim_run(dsn) as run:
        refused = answer(run, "lead", "read_item", {"item": later})

    assert refused.is_error
    assert f"item {later}" in refused.text


def test_a_thread_is_opened_with_its_items_and_takes_more_later(db, dsn):
    first = item(db, "https://lab.example/a", published=T - 2 * HOUR)
    second = item(db, "https://lab.example/b", published=T - HOUR)

    with sim_run(dsn) as run:
        opened = ok(thread(run, action="open", title="A launch", summary="A lab launched a model.",
                           items=[{"item": first, "why": "the launch post"}], reason="new subject"))
        added = ok(thread(run, action="add", thread=opened["id"], items=[{"item": second, "why": "a second source"}],
                          summary="A lab launched a model, and a partner confirmed it.", reason="same launch"))
        seen = rows(answer(run, "lead", "query", {"sql": "SELECT item_id, why FROM thread_item ORDER BY item_id"}))

    assert (added["title"], added["summary"], added["state"]) == (
        "A launch", "A lab launched a model, and a partner confirmed it.", "open")
    assert seen == [[first, "the launch post"], [second, "a second source"]]


def test_a_thread_refuses_an_item_the_run_can_not_see(db, dsn):
    later = item(db, "https://lab.example/later", published=T + HOUR)

    with sim_run(dsn) as run:
        refused = thread(run, action="open", title="A launch", summary="s", items=[{"item": later, "why": "w"}], reason="r")
        threads = rows(answer(run, "lead", "query", {"sql": "SELECT count(*) FROM thread"}))

    assert refused.is_error and f"item {later}" in refused.text
    assert threads == [[0]]


def test_close_merge_split_and_reopen(db, dsn):
    a, b, c = (item(db, f"https://lab.example/{n}", published=T - HOUR) for n in "abc")

    with sim_run(dsn) as run:
        one = ok(thread(run, action="open", title="One", summary="s1", items=[{"item": a, "why": "w"}, {"item": b, "why": "w"}], reason="r"))
        two = ok(thread(run, action="open", title="Two", summary="s2", items=[{"item": c, "why": "w"}], reason="r"))
        merged = ok(thread(run, action="merge", thread=two["id"], into=one["id"], reason="one subject opened twice"))
        split = ok(thread(run, action="split", thread=one["id"], items=[{"item": b, "why": "another subject"}],
                          title="Three", summary="s3", reason="drifted"))
        closed = ok(thread(run, action="close", thread=split["id"], final_line="It played out.", reason="done"))
        reopened = ok(thread(run, action="reopen", thread=split["id"], reason="news again"))
        members = rows(answer(run, "lead", "query", {"sql": "SELECT thread_id, item_id FROM thread_item ORDER BY item_id"}))
        states = rows(answer(run, "lead", "query", {"sql": "SELECT id, state, merged_into, split_from FROM thread ORDER BY id"}))

    assert (merged["state"], closed["state"], closed["final_line"], reopened["state"]) == ("merged", "closed", "It played out.", "open")
    assert members == [[one["id"], a], [split["id"], b], [one["id"], c]]
    assert states == [[one["id"], "open", None, None], [two["id"], "merged", one["id"], None], [split["id"], "open", None, one["id"]]]


def test_only_the_lead_keeps_threads(db, dsn):
    a = item(db, "https://lab.example/a", published=T - HOUR)

    with sim_run(dsn) as run:
        refused = answer(run, "analyst", "thread", {"action": "open", "title": "t", "summary": "s",
                                                     "items": [{"item": a, "why": "w"}], "reason": "r"})

    assert refused.is_error and "lead" in refused.text


def test_a_thread_of_another_simulation_is_not_seen(db, dsn):
    a = item(db, "https://lab.example/a", published=T - HOUR)
    with sim_run(dsn) as run:
        other = ok(thread(run, action="open", title="Elsewhere", summary="s", items=[{"item": a, "why": "w"}], reason="r"))

    with sim_run(dsn, at=T + 24 * HOUR, simulation_id=simulation(dsn)) as run:
        refused = thread(run, action="add", thread=other["id"], items=[{"item": a, "why": "w"}], reason="r")
        seen = rows(answer(run, "lead", "query", {"sql": "SELECT count(*) FROM thread"}))

    assert refused.is_error and f"thread {other['id']}" in refused.text
    assert seen == [[0]]


@pytest.mark.parametrize("missing", ["action", "reason"])
def test_an_action_without_its_reason_or_its_name_is_refused(db, dsn, missing):
    a = item(db, "https://lab.example/a", published=T - HOUR)
    given = {"action": "open", "title": "t", "summary": "s", "items": [{"item": a, "why": "w"}], "reason": "r"}
    del given[missing]

    with sim_run(dsn) as run:
        refused = thread(run, **given)

    assert refused.is_error and missing in refused.text


def test_a_thread_whose_newest_news_is_older_than_the_setting_takes_no_new_item_and_is_not_reopened(db, dsn):
    # Ali, 3 December 2026: new news is not tied to an old thread. A new product opens a thread of its own.
    old = item(db, "https://lab.example/old", published=T - 9 * 24 * HOUR)
    new = item(db, "https://lab.example/new", published=T - HOUR)
    scope = simulation(dsn)
    with sim_run(dsn, at=T - 8 * 24 * HOUR, simulation_id=scope) as before:
        stale = ok(thread(before, action="open", title="An old launch", summary="s",
                          items=[{"item": old, "why": "w"}], reason="r"))["id"]
        closed = ok(thread(before, action="open", title="An old deal", summary="s",
                           items=[{"item": old, "why": "w"}], reason="r"))["id"]
        ok(thread(before, action="close", thread=closed, final_line="done", reason="r"))
    with sim_run(dsn, at=T, simulation_id=scope) as run:
        added = thread(run, action="add", thread=stale, items=[{"item": new, "why": "w"}], reason="r")
        reopened = thread(run, action="reopen", thread=closed, reason="r")
        opened = thread(run, action="open", title="A new launch", summary="s", items=[{"item": new, "why": "w"}], reason="r")
        moved = thread(run, action="move", thread=ok(opened)["id"], into=stale, item_ids=[new], reason="r")

    for refused in (added, reopened, moved):
        assert refused.is_error and "more than 7 days before T" in refused.text, refused.text
    assert not opened.is_error
