"""How one run works: the lock, eight polls at a time, one request at a time to a host."""

import json
import logging
import threading
import time
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from labrador.connectors import CONNECTORS
from labrador.http import KeyRefused
from labrador.poll import Found, Result
from labrador.run import CantPoll, run
from labrador.settings import Settings
from tests.made_up import (
    FEED,
    NOON,
    UTC,
    Clock,
    Net,
    add_case,
    add_channel,
    add_web_channel,
    answer,
    article,
    count,
    lab,
    one,
    post,
    rss,
)


def test_a_second_run_exits_at_once_while_a_run_holds_the_lock(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    feed = net.answers[FEED]
    entered, release = threading.Event(), threading.Event()

    def slow(request):
        entered.set()
        assert release.wait(10)
        return feed

    net.answers[FEED] = slow
    first = threading.Thread(target=run, args=(dsn, Settings()), kwargs={"transport": net.transport, "clock": Clock()})
    first.start()
    try:
        assert entered.wait(10)
        asked = len(net.requests)

        assert run(dsn, Settings(), transport=net.transport, clock=Clock()) is False
        assert len(net.requests) == asked
        assert count(db, "fetch") == 0
    finally:
        release.set()
        first.join()

    # The lock goes with the run that held it.
    assert count(db, "item") == 1
    assert run(dsn, Settings(), transport=net.transport, clock=Clock()) is True


def test_due_channels_are_polled_eight_at_a_time(db, dsn):
    net = Net()
    hosts = [f"lab{n}.example" for n in range(11)]
    together = threading.Barrier(8)
    state = {"now": 0, "most": 0, "eight_met": False}
    guard = threading.Lock()

    def slow(request):
        with guard:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
            wait = not state["eight_met"]
        if wait:
            try:
                together.wait(10)
                state["eight_met"] = True
            except threading.BrokenBarrierError:
                pass
        with guard:
            state["now"] -= 1
        return answer(rss(), type="application/rss+xml")

    for host in hosts:
        add_web_channel(db, f"https://{host}/feed.xml", org=host)
        net.answers[f"https://{host}/feed.xml"] = slow

    run(dsn, Settings(), transport=net.transport, clock=Clock())

    assert state["eight_met"], "eight polls never ran at the same time"
    assert state["most"] == 8
    assert count(db, "fetch") == 11


def test_one_request_at_a_time_goes_to_any_host(db, dsn):
    net = Net()
    state = {"now": 0, "most": 0}
    guard = threading.Lock()

    def slow(request):
        with guard:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        time.sleep(0.05)
        with guard:
            state["now"] -= 1
        return answer(rss(), type="application/rss+xml")

    for name in ("news", "research", "safety", "product"):
        add_web_channel(db, f"https://lab.example/{name}/feed.xml")
        net.answers[f"https://lab.example/{name}/feed.xml"] = slow

    run(dsn, Settings(), transport=net.transport, clock=Clock())

    assert count(db, "fetch") == 4
    assert state["most"] == 1


def made_up_connector(poll_function):
    return SimpleNamespace(HOSTS=("api.github.example",), ROBOTS=False, KEY="MADE_UP_KEY", poll=poll_function)


def test_a_connector_that_breaks_fails_its_own_poll_and_the_run_goes_on(db, dsn, monkeypatch):
    def broken(poll):
        raise RuntimeError("a made-up bug")

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(broken))
    bad = add_channel(db, "github", "org/lab-one")
    good = add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    polls = {p["channel_id"]: p for p in db.execute('SELECT * FROM "fetch"')}
    assert polls[good]["status"] == "ok"
    assert polls[bad]["status"] == "failed"
    assert "RuntimeError" in polls[bad]["error"] and "a made-up bug" in polls[bad]["error"]
    assert one(db, "SELECT failures FROM channel WHERE id = %s", bad)["failures"] == 1


def test_text_that_the_database_can_not_hold_is_cleaned_and_stored(db, dsn, monkeypatch):
    def nul(poll):
        return Result(found=[Found(key="gh:repo:lab-one/x", address="https://github.example/x",
                                   title="A\x00 title", text="Some\x00 text", record={"note": "a\x00b"})])

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(nul))
    add_channel(db, "github", "org/lab-one")

    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))

    item = one(db, "SELECT title, text, record FROM item")
    assert (item["title"], item["text"], item["record"]) == ("A title", "Some text", {"note": "ab"})
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"


def test_a_refused_key_pauses_the_whole_connector_and_opens_one_problem(db, dsn, monkeypatch):
    def keyed(poll):
        poll.get("https://api.github.example/" + poll.channel["address"], bearer=poll.key)
        return Result()

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(keyed))
    monkeypatch.setenv("MADE_UP_KEY", "made-up-key")
    repos = [add_channel(db, "github", f"org/lab-{n}") for n in range(3)]
    web = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    for n in range(3):
        net.put(f"https://api.github.example/org/lab-{n}", status=401)
    one_at_a_time = Settings(polls_at_once=1)

    def asked_api():
        return [a for a in net.requests if "api.github.example" in a]

    run(dsn, one_at_a_time, transport=net.transport, clock=clock)

    # The first 401 stops the connector. The other connector goes on.
    assert asked_api() == ["https://api.github.example/org/lab-0"]
    # The connector was given its key from the environment, and a web page was sent none.
    assert net.sent_key["https://api.github.example/org/lab-0"] == "Bearer made-up-key"
    assert net.sent_key[FEED] is None
    polls = [(p["channel_id"], p["status"]) for p in db.execute('SELECT * FROM "fetch" ORDER BY channel_id')]
    assert polls == [(repos[0], "refused"), (web, "ok")]
    problem = one(db, "SELECT * FROM problem")
    assert (problem["kind"], problem["connector"], problem["channel_id"]) == ("key_refused", "github", None)
    assert (problem["times"], problem["since"], problem["cleared_at"]) == (1, NOON, None)
    assert "401" in problem["what"] and problem["try"]
    # A refused key is not the channel's failure.
    assert {r["failures"] for r in db.execute("SELECT failures FROM channel")} == {0}
    everything = json.dumps(db.execute('SELECT error FROM "fetch"').fetchall() + [problem], default=str)
    assert "made-up-key" not in everything

    # While the problem is open, one channel tries the key in each run.
    clock.forward(hours=1)
    run(dsn, one_at_a_time, transport=net.transport, clock=clock)
    assert len(asked_api()) == 2
    assert one(db, "SELECT times FROM problem")["times"] == 2

    # The key works again: the problem closes by itself and the connector goes on.
    for n in range(3):
        net.put(f"https://api.github.example/org/lab-{n}", "[]", type="application/json")
    clock.forward(hours=1)
    run(dsn, one_at_a_time, transport=net.transport, clock=clock)
    assert one(db, "SELECT cleared_at FROM problem")["cleared_at"] == clock.now()
    clock.forward(hours=1)
    run(dsn, one_at_a_time, transport=net.transport, clock=clock)
    ok = db.execute('SELECT channel_id FROM "fetch" WHERE status = %s AND channel_id = ANY(%s)', ("ok", repos))
    assert sorted(r["channel_id"] for r in ok) == repos


def test_a_401_on_a_request_with_no_key_is_a_failure_like_any_other(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    net.put(FEED, status=401)

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert one(db, 'SELECT status FROM "fetch"')["status"] == "failed"
    assert one(db, "SELECT failures FROM channel")["failures"] == 1
    assert count(db, "problem") == 0


def test_a_connector_can_ask_for_a_pause_between_its_requests_to_a_host(db, dsn, monkeypatch):
    def polite(poll):
        for paper in ("1", "2", "3"):
            poll.get("https://api.github.example/paper/" + paper, pause=3)
        return Result()

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(polite))
    add_channel(db, "github", "org/lab-one")
    net, clock = Net(), Clock(NOON)
    for paper in ("1", "2", "3"):
        net.put("https://api.github.example/paper/" + paper, "{}", type="application/json")

    run(dsn, Settings(), transport=net.transport, clock=clock)

    # No wait before the first request to the host, three seconds before each one after.
    assert clock.sleeps == [3, 3]
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"


def test_what_a_poll_cost_is_written_on_its_row(db, dsn, monkeypatch):
    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(lambda poll: Result(cost=0.25)))
    add_channel(db, "github", "org/lab-one")

    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))

    assert float(one(db, 'SELECT cost FROM "fetch"')["cost"]) == 0.25


def test_a_record_with_the_text_of_a_nul_escape_in_it_is_stored_as_it_came(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    title = "Why JSON escapes like \\u0000 break a database"
    lab(net, post(net, "/news/new-model", title=title))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    item = one(db, "SELECT title, record FROM item")
    assert item["title"] == title == item["record"]["feed"]["title"]
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"


def test_a_record_the_database_can_not_take_fails_its_own_poll_and_the_run_goes_on(db, dsn, monkeypatch):
    def odd(poll):
        return Result(found=[Found(key="gh:repo:lab-one/x", address="https://github.example/x", record={"when": {1, 2}})])

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(odd))
    bad = add_channel(db, "github", "org/lab-one")
    good = add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    polls = {p["channel_id"]: p for p in db.execute('SELECT * FROM "fetch"')}
    assert polls[good]["status"] == "ok"
    assert polls[bad]["status"] == "failed" and "could not be stored" in polls[bad]["error"]


def test_a_refused_key_is_sent_once_even_with_eight_polls_at_once(db, dsn, monkeypatch):
    def keyed(poll):
        poll.get("https://api.github.example/" + poll.channel["address"], bearer=poll.key)
        return Result()

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(keyed))
    monkeypatch.setenv("MADE_UP_KEY", "made-up-key")
    net = Net()
    for n in range(6):
        add_channel(db, "github", f"org/lab-{n}")
        net.put(f"https://api.github.example/org/lab-{n}", status=401)

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert len([a for a in net.requests if "api.github.example" in a]) == 1
    assert one(db, "SELECT times FROM problem")["times"] == 1
    assert count(db, "fetch") == 1


def test_two_polls_that_store_the_same_new_things_in_another_order_both_work(db, dsn, monkeypatch):
    barrier = threading.Barrier(2)

    def both(poll):
        names = ["a", "b", "c", "d"] if poll.channel["address"].endswith("one") else ["d", "c", "b", "a"]
        barrier.wait(10)
        return Result(found=[Found(key=f"gh:repo:shared/{n}", address=f"https://github.example/{n}", record={}) for n in names])

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(both))
    add_channel(db, "github", "org/lab-one")
    add_channel(db, "github", "org/lab-two")

    for _ in range(5):
        db.execute('TRUNCATE item, sighting, "fetch" RESTART IDENTITY CASCADE')
        db.execute("UPDATE channel SET last_polled_at = NULL, last_ok_at = NULL, failures = 0")
        barrier.reset()
        run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))
        assert [p["status"] for p in db.execute('SELECT status FROM "fetch"')] == ["ok", "ok"]
    assert count(db, "item") == 4 and count(db, "sighting") == 8


@pytest.mark.parametrize("ending, status", [(RuntimeError("a made-up bug"), "failed"), (KeyRefused("401"), "refused")])
def test_what_a_paid_poll_spent_is_on_its_row_however_it_ended(db, dsn, monkeypatch, ending, status):
    def pays_then_ends(poll):
        poll.purse.left -= Decimal("0.25")
        raise ending

    monkeypatch.setitem(CONNECTORS, "x", made_up_connector(pays_then_ends))
    add_channel(db, "x", "LabOne")
    x_on = Settings(connectors_on=["x"])

    run(dsn, x_on, transport=Net().transport, clock=Clock(NOON))

    poll = one(db, 'SELECT status, cost FROM "fetch"')
    assert (poll["status"], poll["cost"]) == (status, Decimal("0.25"))


def test_a_nul_character_in_a_key_an_address_or_an_error_is_cleaned_and_the_poll_is_stored(db, dsn, monkeypatch):
    def nul(poll):
        found = Found(key="gh:repo:lab-one/a\x00b", address="https://github.example/a\x00b", record={}, error="odd\x00 answer")
        return Result(found=[found], error="1 of 1 odd\x00 things")

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(nul))
    add_channel(db, "github", "org/lab-one")

    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))

    poll = one(db, 'SELECT status, error FROM "fetch"')
    assert (poll["status"], poll["error"]) == ("ok", "1 of 1 odd things")
    item = one(db, "SELECT key, address, error FROM item")
    assert (item["key"], item["address"], item["error"]) == ("gh:repo:lab-one/ab", "https://github.example/ab", "odd answer")


def test_what_a_paid_poll_spent_is_on_a_row_even_when_another_poll_was_refused_first(db, dsn, monkeypatch):
    import psycopg

    def keyed(poll):
        if poll.first:
            raise KeyRefused("401 from a made-up address: the key is wrong or expired")
        # A later poll has paid for a page. Then the other poll is refused, and then this one.
        poll.purse.left -= Decimal("0.25")
        with psycopg.connect(dsn, autocommit=True) as peek:
            for _ in range(200):
                if peek.execute('SELECT count(*) FROM "fetch" WHERE status = %s', ("refused",)).fetchone()[0]:
                    break
                time.sleep(0.05)
        raise KeyRefused("401 from a made-up address: the key is wrong or expired")

    monkeypatch.setitem(CONNECTORS, "x", made_up_connector(keyed))
    later = add_channel(db, "x", "LabOne")
    db.execute("UPDATE channel SET last_ok_at = %s, last_polled_at = %s WHERE id = %s", (NOON, NOON, later))
    add_channel(db, "x", "AdaExample")
    clock = Clock(NOON)
    clock.forward(days=1)

    run(dsn, Settings(connectors_on=["x"]), transport=Net().transport, clock=clock)

    rows = db.execute('SELECT channel_id, status, cost FROM "fetch" ORDER BY cost').fetchall()
    assert [(r["status"], r["cost"]) for r in rows] == [("refused", Decimal("0")), ("refused", Decimal("0.25"))]
    assert rows[1]["channel_id"] == later
    # It is still one refusal of one key.
    assert one(db, "SELECT times FROM problem WHERE kind = 'key_refused'")["times"] == 1


def test_a_poll_that_could_not_be_stored_leaves_what_its_channel_remembers_as_it_was(db, dsn, monkeypatch):
    def odd(poll):
        found = Found(key="gh:repo:lab-one/x", address="https://github.example/x", record={"when": {1, 2}})
        # The connector has moved on to the second thing it read.
        return Result(found=[found], memory={"last": 2})

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(odd))
    channel = add_channel(db, "github", "org/lab-one")
    db.execute("UPDATE channel SET memory = '{\"last\": 1}' WHERE id = %s", (channel,))

    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))

    assert "could not be stored" in one(db, 'SELECT error FROM "fetch"')["error"]
    # Nothing was stored, so the next poll must start from where the last stored thing stands.
    assert one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"] == {"last": 1}


def test_half_of_a_character_pair_which_json_can_carry_and_the_database_cant_is_stored_as_a_mark(db, dsn, monkeypatch):
    half = "A post that ends in half an emoji \ud83d"

    def cut(poll):
        return Result(found=[Found(key="gh:repo:lab-one/x", address="https://github.example/x", record={"text": half}, title=half, text=half)])

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(cut))
    add_channel(db, "github", "org/lab-one")

    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))

    assert one(db, 'SELECT status, new_items FROM "fetch"') == {"status": "ok", "new_items": 1}
    item = one(db, "SELECT title, text, record FROM item")
    assert item["title"] == item["text"] == item["record"]["text"]
    assert item["text"].startswith("A post that ends in half an emoji ") and "\ud83d" not in item["text"]


def test_a_run_asked_to_poll_now_polls_every_channel_that_is_on_due_or_not(db, dsn):
    add_web_channel(db, FEED)
    # Not polled, asked for or not: a paused channel, and one whose connector is switched off.
    paused = add_web_channel(db, "https://paused.example/feed.xml", org="Paused")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    add_channel(db, "x", "LabOne")
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    # An hour later the channel is not due: a web channel is read once a day.
    clock.forward(hours=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert net.asked(FEED) == 1

    lab(net, post(net, "/news/new-model"), post(net, "/news/second", "A second post"))
    assert run(dsn, Settings(), transport=net.transport, clock=clock, every=True) is True

    # It is a poll like any other: it has its row, it stores what is new, and the channel's day starts again.
    assert net.asked(FEED) == 2
    assert [(p["status"], p["new_items"]) for p in db.execute('SELECT status, new_items FROM "fetch" ORDER BY id')] == [("ok", 1), ("ok", 1)]
    assert one(db, "SELECT last_polled_at FROM channel WHERE address = %s", FEED)["last_polled_at"] == clock.now()
    assert one(db, "SELECT started_by FROM run ORDER BY id DESC LIMIT 1")["started_by"] == "person"
    assert net.asked("https://paused.example/feed.xml") == 0
    assert [a for a in net.requests if "api.x.com" in a] == []


def test_a_run_asked_for_one_channel_polls_that_channel_due_or_not_and_no_other(db, dsn):
    news = add_web_channel(db, FEED)
    research = "https://lab.example/research/feed.xml"
    add_web_channel(db, research)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    net.put(research, rss(post(net, "/research/paper", "A paper")), type="application/rss+xml")
    run(dsn, Settings(), transport=net.transport, clock=clock)
    # A channel added since then has never been polled, so it is due.
    waiting = "https://lab.example/blog/feed.xml"
    add_web_channel(db, waiting)
    net.put(waiting, rss(post(net, "/blog/a", "A")), type="application/rss+xml")

    clock.forward(hours=1)
    assert run(dsn, Settings(), transport=net.transport, clock=clock, only=[news]) is True

    assert (net.asked(FEED), net.asked(research), net.asked(waiting)) == (2, 1, 0)
    assert [p["channel_id"] for p in db.execute('SELECT channel_id FROM "fetch" ORDER BY id DESC LIMIT 1')] == [news]
    assert count(db, "fetch") == 3


@pytest.mark.parametrize(
    "which, said",
    [
        ("a number no channel has", "There is no channel 999"),
        ("a paused channel", "is paused"),
        ("a channel of a connector that is off", "x, which is switched off"),
    ],
)
def test_one_channel_that_cant_be_polled_is_refused_with_the_reason_and_nothing_is_done(db, dsn, which, said):
    feed = add_web_channel(db, FEED)
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (feed,))
    posts = add_channel(db, "x", "LabOne")
    number = {"a number no channel has": 999, "a paused channel": feed, "a channel of a connector that is off": posts}[which]
    net = Net()

    with pytest.raises(CantPoll, match=said):
        run(dsn, Settings(), transport=net.transport, clock=Clock(NOON), only=[number])

    assert net.requests == []
    assert (count(db, "run"), count(db, "fetch")) == (0, 0)


# The window of a made-up case, which starts long before a first poll's 90 days.
SUMMER = (datetime(2026, 7, 27, tzinfo=UTC), datetime(2026, 8, 3, 14, 30, tzinfo=UTC))
AS_IT_WAS = "SELECT last_polled_at, last_ok_at, failures, memory FROM channel WHERE id = %s"


def marks(db):
    """Each item by the last part of its key, with whether its sighting says it was found on a first poll."""
    rows = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    return {row["key"].rsplit("/", 1)[1]: row["first_poll"] for row in rows}


def test_a_poll_for_a_case_takes_what_its_channel_published_inside_its_window(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    old = [
        post(net, "/news/summer", "A post from the summer", "Sat, 01 Aug 2026 09:00:00 GMT"),
        # After the window, and still before the 90 days a first poll reaches back.
        post(net, "/news/late-summer", "A post from late summer", "Thu, 20 Aug 2026 09:00:00 GMT"),
    ]
    lab(net, post(net, "/news/new-model"), *old)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert count(db, "item") == 1
    before = one(db, AS_IT_WAS, channel)
    add_case(db, 3, *SUMMER, (channel, "https://lab.example/news/summer"))

    # Since the regular poll a post has come out.
    lab(net, post(net, "/news/fresh", "A fresh post", "Sun, 29 Nov 2026 12:30:00 GMT"), post(net, "/news/new-model"), *old)
    clock.forward(hours=1)
    assert run(dsn, Settings(), transport=net.transport, clock=clock, case=3) is True

    # It brings what the window holds, marked as found on a first poll. What is dated after
    # the window's end is left, and what we hold already is not written or read again.
    assert marks(db) == {"new-model": True, "summer": True}
    polls = db.execute('SELECT status, new_items, case_from FROM "fetch" ORDER BY id').fetchall()
    assert [(p["status"], p["new_items"], p["case_from"]) for p in polls] == [("ok", 1, None), ("ok", 1, SUMMER[0])]
    assert net.asked("https://lab.example/news/new-model") == 1
    # The channel is left as it was, so its regular polls go on as if this had not happened.
    assert one(db, AS_IT_WAS, channel) == before

    # A second poll for the case adds nothing.
    run(dsn, Settings(), transport=net.transport, clock=clock, case=3)
    assert (count(db, "item"), count(db, "sighting")) == (2, 2)
    assert one(db, 'SELECT new_items, case_from FROM "fetch" ORDER BY id DESC LIMIT 1') == {"new_items": 0, "case_from": SUMMER[0]}

    # The fresh post is still the regular poll's to find, as a find of a later poll.
    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert marks(db) == {"new-model": True, "summer": True, "fresh": False}


def test_a_poll_for_a_case_takes_an_item_with_no_date_only_when_the_case_names_it(db, dsn):
    sitemap = "https://lab.example/sitemap.xml"
    channel = add_web_channel(db, sitemap, via="sitemap")
    net, clock = Net(), Clock(NOON)

    def listing(*pages):
        urls = "".join(
            f"<url><loc>https://lab.example{path}</loc>" + (f"<lastmod>{changed}</lastmod>" if changed else "") + "</url>"
            for path, changed in pages
        )
        net.put(sitemap, f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>')

    def page(path, published=None):
        head = f'<meta property="article:published_time" content="{published}">' if published else ""
        net.put("https://lab.example" + path, article(path.rsplit("/", 1)[1], head=head))

    # The site was rebuilt on 10 November, so its sitemap dates most pages then.
    rebuilt = "2026-11-10T08:00:00Z"
    pages = [
        # No page of these three states a date. The case names the first one, and gives its time.
        ("/post/essay", rebuilt),
        ("/post/other-essay", rebuilt),
        # Last changed inside the window, so it was public then.
        ("/post/listed-in-the-window", "2026-07-30"),
        # These two state their own dates: inside the window, and before it.
        ("/post/dated-in-the-window", rebuilt),
        ("/post/dated-before", rebuilt),
    ]
    page("/post/essay")
    page("/post/other-essay")
    page("/post/listed-in-the-window")
    page("/post/dated-in-the-window", "2026-07-29T10:00:00+00:00")
    page("/post/dated-before", "2026-06-01T10:00:00+00:00")
    listing(*pages)
    # The regular first poll reaches back a week, and nothing changed in it.
    a_week = Settings(first_poll_days=7)
    run(dsn, a_week, transport=net.transport, clock=clock)
    assert count(db, "item") == 0
    add_case(db, 1, *SUMMER, (channel, "https://lab.example/post/essay", datetime(2026, 8, 1, 15, 3, tzinfo=UTC)))

    # A new page comes out, with no date anywhere.
    page("/post/new")
    listing(*pages, ("/post/new", None))
    clock.forward(hours=1)
    run(dsn, a_week, transport=net.transport, clock=clock, case=1)

    # A page with no date may be from any day. Only the one the case names is taken.
    assert marks(db) == {"essay": True, "listed-in-the-window": True, "dated-in-the-window": True}

    # The new page is the regular poll's to find, which saw it come out.
    clock.forward(days=1)
    run(dsn, a_week, transport=net.transport, clock=clock)
    assert marks(db) == {"essay": True, "listed-in-the-window": True, "dated-in-the-window": True, "new": False}


def test_a_poll_for_a_case_gives_its_channel_a_sighting_only_of_what_the_window_holds(db, dsn):
    other_feed = "https://lab.example/research/feed.xml"
    other = add_web_channel(db, other_feed)
    net, clock = Net(), Clock(NOON)
    entries = [
        post(net, "/news/new-model"),
        post(net, "/news/summer", "A post from the summer", "Sat, 01 Aug 2026 09:00:00 GMT"),
    ]
    net.put(other_feed, rss(*entries))
    # We hold both posts already, through another channel.
    run(dsn, Settings(first_poll_days=200), transport=net.transport, clock=clock)
    assert count(db, "item") == 2
    channel = add_web_channel(db, FEED)
    lab(net, *entries)
    add_case(db, 3, *SUMMER, (channel, "https://lab.example/news/summer"))

    run(dsn, Settings(), transport=net.transport, clock=clock, case=3)

    # The post of the window is now held through the case's channel too. The newer one is
    # left for that channel's regular poll to find.
    sightings = db.execute("SELECT i.key, s.channel_id FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert sorted((row["key"].rsplit("/", 1)[1], row["channel_id"]) for row in sightings) == [
        ("new-model", other), ("summer", other), ("summer", channel),
    ]
    assert count(db, "item") == 2


def test_a_poll_for_a_case_that_fails_is_not_counted_against_the_channel(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    one_failure_opens_a_problem = Settings(failures_before_problem=1, retry_waits_seconds=[])
    run(dsn, one_failure_opens_a_problem, transport=net.transport, clock=clock)
    before = one(db, AS_IT_WAS, channel)
    add_case(db, 3, *SUMMER, (channel, None))

    net.put(FEED, status=500)
    clock.forward(hours=1)
    run(dsn, one_failure_opens_a_problem, transport=net.transport, clock=clock, case=3)

    # The poll for the case failed, and its row says so.
    polls = db.execute('SELECT status, case_from FROM "fetch" ORDER BY id').fetchall()
    assert [(p["status"], p["case_from"]) for p in polls] == [("ok", None), ("failed", SUMMER[0])]
    assert one(db, AS_IT_WAS, channel) == before
    assert count(db, "problem") == 0


def test_a_poll_for_a_case_whose_key_is_refused_opens_no_problem(db, dsn, monkeypatch):
    def keyed(poll):
        poll.get("https://api.github.example/" + poll.channel["address"], bearer=poll.key)
        return Result()

    monkeypatch.setitem(CONNECTORS, "github", made_up_connector(keyed))
    monkeypatch.setenv("MADE_UP_KEY", "made-up-key")
    repos = add_channel(db, "github", "org/lab-one")
    add_case(db, 3, *SUMMER, (repos, None))
    net = Net()
    net.put("https://api.github.example/org/lab-one", status=401)

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON), case=3)

    assert one(db, 'SELECT status, case_from FROM "fetch"') == {"status": "refused", "case_from": SUMMER[0]}
    assert count(db, "problem") == 0


def test_a_poll_for_a_case_that_works_closes_no_problem(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=clock)
    add_case(db, 3, *SUMMER, (channel, None))
    # Three open problems that a regular poll that works, or the end of a regular run, would close.
    for kind, where in (("channel_failing", channel), ("site_quiet", channel), ("key_refused", None)):
        db.execute(
            "INSERT INTO problem (kind, channel_id, connector, what, since, try) VALUES (%s, %s, %s, 'made up', %s, 'look')",
            (kind, where, None if where else "web", NOON),
        )

    clock.forward(hours=1)
    run(dsn, Settings(), transport=net.transport, clock=clock, case=3)

    assert one(db, 'SELECT status FROM "fetch" WHERE case_from IS NOT NULL')["status"] == "ok"
    assert [p["cleared_at"] for p in db.execute("SELECT cleared_at FROM problem")] == [None, None, None]
    # The regular poll does close them.
    run(dsn, Settings(), transport=net.transport, clock=clock, only=[channel])
    assert [p["cleared_at"] for p in db.execute("SELECT cleared_at FROM problem")] == [clock.now()] * 3


def test_a_poll_for_a_case_leaves_alone_the_channels_it_cant_read_and_says_so(db, dsn, caplog):
    feed = add_web_channel(db, FEED)
    notes_address = "https://lab.example/docs/release-notes"
    notes = add_channel(db, "page", notes_address)
    blog_address = "https://lab.example/blog"
    blog = add_web_channel(db, blog_address, via="listing")
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    net.put(notes_address, article("Release notes"))
    net.put(blog_address, '<html><body><a href="/blog/a-post">A post</a></body></html>')
    net.put("https://lab.example/blog/a-post", article("A post"))
    x_is_on = Settings(connectors_on=["web", "page", "x"])
    run(dsn, x_is_on, transport=net.transport, clock=clock)
    posts = add_channel(db, "x", "LabOne")
    resting = add_web_channel(db, "https://lab.example/research/feed.xml")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (resting,))
    papers = add_channel(db, "openalex", "I123")
    add_case(db, 3, *SUMMER, *((channel, None) for channel in (feed, posts, notes, blog, resting, papers)))
    # The page has changed since its last poll. A poll for a case must not store that change,
    # or the regular poll would store it a second time.
    net.put(notes_address, article("Release notes, with a new line"))

    clock.forward(hours=1)
    with caplog.at_level(logging.INFO):
        assert run(dsn, x_is_on, transport=net.transport, clock=clock, case=3) is True

    # The feed is read again. X costs money, a watched page and a listing page have no past,
    # one channel is paused and one reads a connector that is switched off. None of them is asked.
    assert (net.asked(FEED), net.asked(notes_address), net.asked(blog_address)) == (2, 1, 1)
    assert [a for a in net.requests if "api.x.com" in a or "openalex" in a or "/research/" in a] == []
    polled = [p["channel_id"] for p in db.execute('SELECT channel_id FROM "fetch" ORDER BY id')]
    # The first run polled the three it had, in any order. Then the feed alone, for the case.
    assert (sorted(polled[:3]), polled[3:]) == ([feed, notes, blog], [feed])
    said = [record.getMessage() for record in caplog.records]
    for left in (posts, notes, blog, resting, papers):
        assert any(f"channel {left} " in line and "left alone" in line for line in said)


def test_a_case_with_nothing_to_poll_is_refused_and_nothing_is_done(db, dsn):
    feed = add_web_channel(db, FEED)
    posts = add_channel(db, "x", "LabOne")
    # No channel at all, only a channel on X, and a window with no start: it begins at the
    # oldest item we hold, so there is nothing to reach back for.
    add_case(db, 4, *SUMMER, (None, "https://investor.example/news/model"))
    add_case(db, 5, *SUMMER, (posts, None))
    add_case(db, 6, None, SUMMER[1], (feed, None))
    net = Net()

    for number, why in ((4, "Case 4 has no channel"), (5, "Case 5 has no channel that"), (6, "Case 6 has no start"), (9, "There is no case 9")):
        with pytest.raises(CantPoll, match=why):
            run(dsn, Settings(connectors_on=["web", "x"]), transport=net.transport, clock=Clock(NOON), case=number)

    assert net.requests == []
    assert (count(db, "run"), count(db, "fetch")) == (0, 0)
