"""An article that can't be fetched: tried again by the next poll, stored without its text after three tries."""

from labrador.run import run
from labrador.settings import Settings
from tests.made_up import FEED, NOON, POST, Clock, Net, add_web_channel, answer, article, count, lab, one, post

FINE = "https://lab.example/news/fine"
# No tries inside a run, so each poll asks for an article once.
ONE_TRY = Settings(retry_waits_seconds=[])


def keys(db):
    return sorted(r["key"] for r in db.execute("SELECT key FROM item"))


def polls(db):
    return [(p["status"], p["new_items"]) for p in db.execute('SELECT status, new_items FROM "fetch" ORDER BY id')]


def test_an_article_that_can_not_be_fetched_is_not_written_and_the_next_poll_tries_again(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE]
    # One article worked, so the failed one does not count against the channel.
    assert polls(db) == [("ok", 1)]
    assert "500" in one(db, 'SELECT error FROM "fetch"')["error"]
    assert one(db, "SELECT failures FROM channel")["failures"] == 0

    net.put(POST, article())
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE, POST]
    late = one(db, "SELECT i.error, i.text, s.first_poll FROM item i JOIN sighting s ON s.item_id = i.id WHERE i.key = %s", POST)
    assert late["error"] is None and "Model Seven" in late["text"]
    # It was listed on the first poll, so it is not news.
    assert late["first_poll"] is True


def test_after_three_tries_an_article_is_stored_with_the_feeds_title_and_summary(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)

    for day in range(2):
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        assert keys(db) == [FINE], f"stored after {day + 1} tries"
        clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert net.asked(POST) == 3
    item = one(db, "SELECT * FROM item WHERE key = %s", POST)
    assert (item["title"], item["text"], item["raw_page"]) == ("A new model", "Short summary.", None)
    assert "500" in item["error"]
    assert one(db, "SELECT first_poll FROM sighting WHERE item_id = %s", item["id"])["first_poll"] is True

    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert net.asked(POST) == 3
    assert count(db, "item") == 2


def test_the_number_of_tries_is_a_setting(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)
    two = Settings(retry_waits_seconds=[], article_tries=2)

    run(dsn, two, transport=net.transport, clock=clock)
    assert keys(db) == [FINE]
    clock.forward(days=1)
    run(dsn, two, transport=net.transport, clock=clock)
    assert keys(db) == [FINE, POST]


def test_a_page_with_no_text_counts_as_a_try_and_the_page_is_kept(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    empty = "<html><head><title>Loading</title></head><body><div id='app'></div></body></html>"
    net.put(POST, empty)

    for _ in range(3):
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        clock.forward(days=1)

    item = one(db, "SELECT * FROM item WHERE key = %s", POST)
    assert (item["title"], item["text"]) == ("A new model", "Short summary.")
    assert "no text" in item["error"]
    assert bytes(item["raw_page"]) == empty.encode()


def test_failed_articles_count_against_the_channel_only_when_every_article_failed(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)
    net.put(FINE, status=404)

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert keys(db) == []
    assert polls(db) == [("failed", 0)]
    assert one(db, "SELECT failures FROM channel")["failures"] == 1

    # A poll with nothing new has no failed article, and works.
    net.put(POST, article())
    net.put(FINE, article("A fine post"))
    clock.forward(hours=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert polls(db) == [("failed", 0), ("ok", 2), ("ok", 0)]


def test_a_429_on_an_article_ends_the_poll_and_keeps_what_it_read(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(
        net,
        post(net, "/news/fine", "A fine post"),
        post(net, "/news/new-model"),
        post(net, "/news/third", "A third post"),
    )
    net.put(POST, status=429)

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE]
    assert net.asked("https://lab.example/news/third") == 0
    assert polls(db) == [("failed", 1)]
    assert "429" in one(db, 'SELECT error FROM "fetch"')["error"]

    # The next run takes up the rest. They were never tried, so no try is used up,
    # and the channel's first poll is still going.
    for _ in range(3):
        net.put(POST, status=429)
        clock.forward(hours=6)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE]
    net.put(POST, article())
    clock.forward(hours=6)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE, POST, "https://lab.example/news/third"]
    assert {r["first_poll"] for r in db.execute("SELECT first_poll FROM sighting")} == {True}
    assert {r["error"] for r in db.execute("SELECT error FROM item")} == {None}
