import json
from datetime import timedelta
from decimal import Decimal

import psycopg

from labrador.filter.run import run
from labrador.core.settings import Settings
from tests.made_up import NOON, Clock, add_channel, count
from tests.made_up_jev import KEPT, OFF_TOPIC, QUICK, ROUTINE, Jev

KEY = "ts-made-up-key"


def add_item(db, channel, key, title, text="", published=NOON - timedelta(days=1), seen=NOON):
    """An item seen by the channel. Its text is made from its title unless one is given, so two items do not repeat each other."""
    if text == "":
        text = f"Lab One writes about {title} in a post of its own, number {key}."
    item = db.execute(
        "INSERT INTO item (key, address, title, text, published_at, first_seen_at, record)"
        " VALUES (%s, %s, %s, %s, %s, %s, '{}') RETURNING id",
        (key, f"https://lab.example/{key}", title, text, published, seen),
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)", (item, channel, seen)
    )
    return item


def results(db):
    """Each item's result rows, by title: result and reason."""
    rows = db.execute(
        "SELECT i.title, r.result, r.reason FROM filter_result r JOIN item i ON i.id = r.item_id ORDER BY r.id"
    ).fetchall()
    out = {}
    for row in rows:
        out.setdefault(row["title"], []).append((row["result"], row["reason"]))
    return out


def go(dsn, jev, settings=QUICK, clock=None, key=KEY):
    return run(dsn, settings, key=key, transport=jev.transport, clock=clock or Clock())


def test_a_run_gives_every_item_one_result_with_its_reason(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, web, "a", "Model Two")
    add_item(db, web, "b", "Office move", published=NOON - timedelta(days=2))
    add_item(db, web, "c", "A cooking show", published=NOON - timedelta(days=3))
    add_item(db, web, "d", None, text=None)
    jev = Jev()
    jev.put("Model Two", KEPT)
    jev.put("Office move", ROUTINE)
    jev.put("A cooking show", OFF_TOPIC)

    assert go(dsn, jev)

    assert results(db) == {
        "Model Two": [("kept", "kept: done, first hand, measured")],
        "Office move": [("routine", "routine: done")],
        "A cooking show": [("not information", "not information: off topic")],
        # No title and no text: Jev is not asked.
        None: [("routine", "routine: nothing to read")],
    }
    assert sorted(jev.asked) == ["A cooking show", "Model Two", "Office move"]
    row = db.execute(
        "SELECT r.* FROM filter_result r JOIN item i ON i.id = r.item_id WHERE i.title = 'Model Two'"
    ).fetchone()
    assert (row["questions"], row["model"], row["tokens"], row["total"]) == (2, "jev-1.14.0", 4321, Decimal("2.89"))
    assert row["answers"]["first_hand"] == 0.98 and len(row["answers"]) == 11
    assert row["settings"] == {
        "off_topic_below": 0.3, "says_nothing_below": 0.3, "keep_from": 1.5, "named_from": 0.5,
        "repeat_overlap": 0.85, "link_repeat_from": 0.5, "repeat_run_words": 5, "repeat_days": 14, "words_to_jev": 1500,
        "prereleases_routine": True, "apart_by_key": ["gh:", "hf:"], "x_reactions_never_repeat": True,
        "x_reactions_kept": True,
    }


def test_jev_is_asked_the_eleven_questions_about_the_item_and_nothing_more(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, web, "a", "Model Two", text="Lab One ships Model Two today.")
    jev = Jev()
    go(dsn, jev)
    sent = jev.bodies[0]
    assert sent["model"] == "jev-1.14.0"
    assert sent["state"] == {"item": {"title": "Model Two", "address": "https://lab.example/a", "text": "Lab One ships Model Two today."}}
    assert len(sent["questions"]) == 11
    assert sent["questions"]["about_ai"]["instructions"]["inspect"] == "`item`"


def test_a_second_run_adds_nothing_and_asks_jev_nothing(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, web, "a", "Model Two")
    add_item(db, web, "b", "Office move")
    jev = Jev()
    go(dsn, jev)
    asked, rows = len(jev.asked), count(db, "filter_result")
    go(dsn, jev)
    assert (len(jev.asked), count(db, "filter_result")) == (asked, rows) == (2, 2)


class Stop(BaseException):
    """The process is stopped in the middle of a run."""


def test_a_run_stopped_in_the_middle_loses_nothing(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    for n in range(6):
        add_item(db, web, f"k{n}", f"Post {n}", published=NOON - timedelta(days=10 - n))
    jev = Jev()
    jev.put("Post 2", Stop())
    try:
        go(dsn, jev, Settings(jev_at_once=1, jev_retry_seconds=0))
    except Stop:
        pass
    # The two oldest were written before the stop, as soon as each was decided.
    assert sorted(results(db)) == ["Post 0", "Post 1"]
    jev.put("Post 2", KEPT)
    go(dsn, jev)
    assert sorted(results(db)) == [f"Post {n}" for n in range(6)]
    assert all(len(rows) == 1 for rows in results(db).values())


def test_items_go_to_jev_oldest_first(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, web, "new", "Newest", published=NOON - timedelta(days=1))
    add_item(db, web, "old", "Oldest", published=NOON - timedelta(days=9))
    # No published time and no other date: it goes by when we first saw it.
    add_item(db, web, "mid", "Undated", published=None, seen=NOON - timedelta(days=5))
    jev = Jev()
    go(dsn, jev, Settings(jev_at_once=1, jev_retry_seconds=0))
    assert jev.asked == ["Oldest", "Undated", "Newest"]


def test_items_go_to_jev_the_setting_s_number_at_a_time(dsn, db):
    from tests.made_up_jev import slow

    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    jev = Jev()
    for n in range(10):
        add_item(db, web, f"k{n}", f"Post {n}")
        jev.put(f"Post {n}", slow(KEPT))
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_at_once=4))
    assert jev.most_in_flight == 4
    assert count(db, "filter_result") == 10


def test_a_changed_bar_takes_no_request_and_leaves_the_old_rows(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, web, "a", "Model Two")
    add_item(db, web, "b", "Office move")
    jev = Jev()
    jev.put("Model Two", {**KEPT, "measured": 0.2})
    go(dsn, jev)
    assert results(db)["Model Two"] == [("kept", "kept: done, first hand")]
    go(dsn, jev, Settings(keep_from=2.5, jev_retry_seconds=0))
    assert len(jev.asked) == 2
    assert results(db)["Model Two"] == [("kept", "kept: done, first hand"), ("routine", "routine: done, first hand")]
    new = db.execute("SELECT tokens, answers FROM filter_result ORDER BY id DESC LIMIT 1").fetchone()
    # The answers came from the first row, and Jev read nothing for them.
    assert new["tokens"] is None and len(new["answers"]) == 11


def test_an_item_of_a_connector_the_settings_leave_out_is_not_sent_to_jev(dsn, db):
    x = add_channel(db, "x", "LabOne")
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, x, "x:post:1", "A post")
    add_item(db, web, "a", "Model Two")
    jev = Jev()
    go(dsn, jev, Settings(jev_retry_seconds=0, jev_connectors=["web"]))
    assert jev.asked == ["Model Two"] and list(results(db)) == ["Model Two"]
    # Every connector is in by default, posts on X too.
    go(dsn, jev)
    assert sorted(results(db)) == ["A post", "Model Two"]


def test_a_repeat_is_attached_to_its_first_item(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    words = " ".join(f"word{n}" for n in range(40))
    first = add_item(db, web, "a", "Model Two", text=words, published=NOON - timedelta(days=3))
    add_item(db, web, "b", "Model Two again", text=words, published=NOON - timedelta(days=1))
    jev = Jev()
    go(dsn, jev)
    assert results(db)["Model Two again"] == [("repeat", f"repeat of item {first}: its text")]
    assert db.execute("SELECT first_item_id FROM filter_result WHERE result = 'repeat'").fetchone()["first_item_id"] == first


def test_the_filter_does_nothing_when_it_is_off(dsn, db):
    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, web, "a", "Model Two")
    jev = Jev()
    assert go(dsn, jev, Settings(filter_on=False))
    assert jev.asked == [] and count(db, "filter_result") == 0


def test_a_second_run_exits_at_once_while_one_holds_the_lock(dsn, db):
    from labrador.filter.run import LOCK

    web = add_channel(db, "web", "https://lab.example/feed.xml", "feed")
    add_item(db, web, "a", "Model Two")
    with psycopg.connect(dsn, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        jev = Jev()
        assert go(dsn, jev) is False
    assert jev.asked == [] and count(db, "filter_result") == 0


def test_a_github_pre_release_is_routine_and_a_release_is_decided_by_its_sum(dsn, db):
    github = add_channel(db, "github", "lab-one", None)
    nightly = add_item(db, github, "gh:release:lab-one/tool@v2.0.0-nightly.1", "Nightly")
    add_item(db, github, "gh:release:lab-one/tool@v2.0.0", "Release")
    db.execute("""UPDATE item SET record = '{"tag_name": "v2.0.0-nightly.1", "prerelease": true}' WHERE id = %s""", (nightly,))
    jev = Jev()
    jev.put("Nightly", KEPT)
    jev.put("Release", KEPT)
    assert go(dsn, jev)
    assert results(db) == {"Nightly": [("routine", "routine: a pre-release")], "Release": [("kept", "kept: done, first hand, measured")]}
    # A changed bar decides again from the stored answers, and the pre-release stays routine.
    run(dsn, QUICK.model_copy(update={"keep_from": 1.0}), key="k", transport=jev.transport, clock=Clock())
    assert results(db)["Nightly"][-1] == ("routine", "routine: a pre-release") and len(jev.asked) == 2


def add_post(db, channel, number, handle, author, title, quotes=None, published=NOON - timedelta(days=1)):
    """A made-up post on X by handle, whose account's id is author. quotes is the number of a post it quotes."""
    data = {"id": str(number), "author_id": author, "text": title}
    if quotes:
        data["referenced_tweets"] = [{"type": "quoted", "id": str(quotes)}]
    item = db.execute(
        "INSERT INTO item (key, address, title, text, published_at, first_seen_at, record)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (f"x:post:{number}", f"https://x.com/{handle}/status/{number}", title, title, published, NOON,
         json.dumps({"data": data})),
    ).fetchone()["id"]
    db.execute("INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)", (item, channel, NOON))
    return item


def test_a_post_on_x_that_quotes_a_kept_item_of_another_account_is_kept_as_a_reaction(dsn, db):
    # Who reacts to something that matters is news, and three words give the sum nothing to see.
    lead = add_channel(db, "x", "LabLead")
    other = add_channel(db, "x", "OtherBoss")
    essay = add_post(db, lead, 101, "LabLead", "1", "The essay", published=NOON - timedelta(days=2))
    add_post(db, lead, 102, "LabLead", "1", "A routine note", published=NOON - timedelta(days=2))
    add_post(db, other, 201, "OtherBoss", "2", "Right", quotes=101)
    add_post(db, other, 202, "OtherBoss", "2", "Hm", quotes=102)
    add_post(db, lead, 103, "LabLead", "1", "See above", quotes=101)
    jev = Jev()
    jev.put("The essay", KEPT)
    for title in ("A routine note", "Right", "Hm", "See above"):
        jev.put(title, ROUTINE)

    assert go(dsn, jev)

    got = results(db)
    assert got["Right"] == [("kept", f"kept: a reaction to item {essay}")]
    # A quote of a routine item, and a quote of the account's own post, keep their own results.
    assert got["Hm"] == [("routine", "routine: done")]
    assert got["See above"] == [("routine", "routine: done")]
    # Jev was asked once about each, and a second run decides nothing again.
    assert sorted(jev.asked) == sorted(["The essay", "A routine note", "Right", "Hm", "See above"])
    assert go(dsn, jev)
    assert count(db, "filter_result") == 5
