"""An article that can't be fetched: tried again by the next poll, stored without its text after three tries."""

from datetime import timedelta

import httpx

from labrador.core.settings import Settings
from labrador.fetch.run import run
from tests.made_up import (
    FEED,
    HOURLY,
    NOON,
    ONE_TRY,
    POST,
    Clock,
    Net,
    add_web_channel,
    article,
    count,
    keys,
    lab,
    one,
    polls,
    post,
    rss,
)

FINE = "https://lab.example/news/fine"


def two_posts(db):
    """A channel whose feed lists POST and FINE, both with a page that works."""
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    return net, clock


def test_an_article_that_can_not_be_fetched_is_not_written_and_the_next_poll_tries_again(db, dsn):
    net, clock = two_posts(db)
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
    net, clock = two_posts(db)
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
    net, clock = two_posts(db)
    net.put(POST, status=500)
    two = Settings(retry_waits_seconds=[], article_tries=2)

    run(dsn, two, transport=net.transport, clock=clock)
    assert keys(db) == [FINE]
    clock.forward(days=1)
    run(dsn, two, transport=net.transport, clock=clock)
    assert keys(db) == [FINE, POST]


def test_a_page_with_no_text_counts_as_a_try_and_the_page_is_kept(db, dsn):
    net, clock = two_posts(db)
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
    net, clock = two_posts(db)
    net.put(POST, status=500)
    net.put(FINE, status=404)

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert keys(db) == []
    assert polls(db) == [("failed", 0)]
    assert one(db, "SELECT failures FROM channel")["failures"] == 1

    # A poll with nothing new has no failed article, and works.
    net.put(POST, article())
    net.put(FINE, article("A fine post"))
    # An article that failed is tried again a day later.
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert polls(db) == [("failed", 0), ("ok", 2), ("ok", 0)]


def test_a_429_after_the_listing_was_read_leaves_the_poll_fine_and_uses_up_no_try(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    third = "https://lab.example/news/third"
    lab(
        net,
        post(net, "/news/fine", "A fine post"),
        post(net, "/news/new-model"),
        post(net, "/news/third", "A third post"),
    )
    net.put(POST, status=429)

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # The poll keeps what it read, and it is fine. Nothing else went to the host.
    assert keys(db) == [FINE]
    assert net.asked(third) == 0
    assert polls(db) == [("ok", 1)]
    note = one(db, 'SELECT error FROM "fetch"')["error"]
    assert "429" in note and note.endswith("and 2 articles wait for the next poll")
    assert one(db, "SELECT failures FROM channel")["failures"] == 0

    # What was not fetched uses up no try: more polls than an article has tries, and nothing
    # is stored without its text.
    for _ in range(4):
        clock.forward(days=1)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE]

    # The next poll still finds it, and it still counts as found on the first poll.
    net.put(POST, article())
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE, POST, third]
    assert {r["first_poll"] for r in db.execute("SELECT first_poll FROM sighting")} == {True}
    assert {r["error"] for r in db.execute("SELECT error FROM item")} == {None}


def test_the_feeds_summary_is_stored_as_words_with_its_markup_taken_out(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    summary = "<p>First paragraph.</p><p>Second, with a <a href='https://lab.example/x'>link</a>.</p>"
    lab(net, post(net, "/news/new-model", summary=summary))
    net.put(POST, b"%PDF-1.7 made-up bytes", type="application/pdf")

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert one(db, "SELECT text FROM item")["text"] == "First paragraph. Second, with a link."


def test_an_article_that_was_skipped_is_not_one_that_failed(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)
    net.put(FINE, b"%PDF-1.7 made-up bytes", type="application/pdf")

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # One was skipped and stored, one failed. Not every article failed, so the channel did not.
    assert polls(db) == [("ok", 1)]
    assert one(db, "SELECT failures FROM channel")["failures"] == 0


def test_a_429_on_the_robots_rules_of_the_articles_host_uses_up_no_try(db, dsn):
    # The feed is on www, its articles are not, so the articles have a robots.txt of their own.
    add_web_channel(db, "https://www.lab.example/feed.xml")
    net, clock = Net(), Clock(NOON)
    net.put("https://www.lab.example/feed.xml", rss(post(net, "/news/new-model")), type="application/rss+xml")
    net.put("https://lab.example/robots.txt", status=429)
    hosts_differ = Settings(retry_waits_seconds=[])

    for _ in range(4):
        run(dsn, hosts_differ, transport=net.transport, clock=clock)
        clock.forward(days=1)
    assert count(db, "item") == 0

    net.put("https://lab.example/robots.txt", "User-agent: *\nAllow: /\n", type="text/plain")
    run(dsn, hosts_differ, transport=net.transport, clock=clock)
    assert one(db, "SELECT error FROM item")["error"] is None


def test_a_429_after_an_article_that_failed_still_leaves_the_poll_fine(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)
    net.put(FINE, status=429)

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # The article the 429 cut off did not fail, so not every article failed.
    assert polls(db) == [("ok", 0)]
    assert one(db, "SELECT failures FROM channel")["failures"] == 0


def test_an_article_that_waits_is_still_found_when_the_feed_no_longer_lists_it(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    waiting = post(net, "/news/new-model", published="Fri, 27 Nov 2026 09:30:00 +0100")
    lab(net, waiting)
    net.put(POST, status=429)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == []

    # The feed moves on: it lists only a newer post now.
    net.put(POST, article())
    lab(net, post(net, "/news/newer", "A newer post", "Mon, 30 Nov 2026 08:00:00 GMT"))
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert keys(db) == ["https://lab.example/news/new-model", "https://lab.example/news/newer"]
    kept = one(db, "SELECT i.title, i.published_at, i.record, s.first_poll FROM item i JOIN sighting s ON s.item_id = i.id WHERE i.key = %s", POST)
    # It is stored as the feed gave it when it was listed, and as found on the first poll.
    assert (kept["title"], kept["first_poll"]) == ("A new model", True)
    assert kept["published_at"].isoformat() == "2026-11-27T08:30:00+00:00"
    assert kept["record"]["feed"]["title"] == "A new model"


def test_an_article_that_failed_is_still_tried_when_the_feed_no_longer_lists_it(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    lab(net, post(net, "/news/fine", "A fine post"))   # the failed one has left the feed
    for _ in range(2):
        clock.forward(days=1)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert net.asked(POST) == 3
    stored = one(db, "SELECT title, text, error FROM item WHERE key = %s", POST)
    assert (stored["title"], stored["text"]) == ("A new model", "Short summary.") and "500" in stored["error"]


def test_the_tries_inside_one_run_are_one_try_of_the_article(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.answers[POST] = httpx.ReadTimeout("made-up timeout")

    # With the default waits, one poll asks four times. That is one try of the article, not four.
    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert net.asked(POST) == 4 and clock.sleeps == [2, 8, 30]
    assert keys(db) == [FINE]
    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert keys(db) == [FINE]


def test_a_page_whose_body_can_not_be_decoded_is_that_articles_failure_only(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    # The answer says its body is gzip, and it is not.
    net.answers[POST] = lambda request: httpx.Response(
        200,
        headers={"content-type": "text/html", "content-encoding": "gzip"},
        stream=httpx.ByteStream(b"this is not gzip"),
    )

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert keys(db) == [FINE]
    assert polls(db) == [("ok", 1)]


def test_an_article_page_that_breaks_the_reader_is_that_articles_failure_only(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    # A date no calendar holds once it is moved to UTC.
    odd = '<meta property="article:published_time" content="0001-01-01T00:00:00+01:00">'
    lab(net, post(net, "/news/new-model", published=None, head=odd), post(net, "/news/fine", "A fine post"))

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # The page's text is fine. Only its date can't be read, so it is stored with no date.
    assert keys(db) == [FINE, POST]
    assert one(db, "SELECT published_at FROM item WHERE key = %s", POST)["published_at"] is None
    assert polls(db) == [("ok", 2)]


def test_an_error_nobody_foresaw_while_reading_one_article_counts_as_a_try_of_that_article(db, dsn, monkeypatch):
    import labrador.fetch.article

    real = labrador.fetch.article.read_article

    def breaks_on_one(body, address, *rest):
        if address == POST:
            raise RecursionError("a made-up fault deep in a library")
        return real(body, address, *rest)

    monkeypatch.setattr(labrador.fetch.article, "read_article", breaks_on_one)
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))

    for _ in range(3):
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        clock.forward(days=1)

    # The other article is stored at once, and the broken one after its three tries. In the
    # two later polls it is the only new article, so every article of those polls failed.
    assert polls(db) == [("ok", 1), ("failed", 0), ("failed", 1)]
    stored = one(db, "SELECT text, error FROM item WHERE key = %s", POST)
    assert stored["text"] == "Short summary." and "RecursionError" in stored["error"]


def test_an_article_from_a_first_poll_stays_marked_so_when_another_channel_stores_it_first(db, dsn):
    first = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/fine", "A fine post"))
    net.put(POST, status=500)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)   # the first poll: POST waits

    # Another channel, which has polled before, stores POST in between.
    second = add_web_channel(db, "https://lab.example/research/feed.xml")
    db.execute("UPDATE channel SET last_ok_at = %s WHERE id = %s", (NOON, second))
    net.put("https://lab.example/research/feed.xml", rss(post(net, "/news/new-model")), type="application/rss+xml")
    clock.forward(hours=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    marks = db.execute(
        "SELECT s.channel_id, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id WHERE i.key = %s", (POST,)
    ).fetchall()
    assert {m["channel_id"]: m["first_poll"] for m in marks} == {first: True, second: False}


def test_a_403_that_names_a_wait_is_a_failure_like_any_other_on_a_site(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/open"), post(net, "/news/closed"))
    net.put("https://lab.example/news/closed", status=403, headers={"retry-after": "3600"})

    # Only a 429 leaves a host. A 403 uses up a try, so the article does not wait for ever.
    for _ in range(Settings().article_tries):
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
        clock.forward(days=1)

    assert keys(db) == ["https://lab.example/news/closed", "https://lab.example/news/open"]
    closed = one(db, "SELECT text, error FROM item WHERE key = 'https://lab.example/news/closed'")
    assert "403" in closed["error"] and closed["text"] == "Short summary."



def test_an_article_that_failed_is_tried_again_once_a_day_however_often_its_channel_is_read(db, dsn):
    # Read every hour, three tries in three hours would give up on a page that is down for an afternoon.
    net, clock = two_posts(db)
    net.put(POST, status=500)

    def hour(n):
        # The timer's runs start a little after the hour, never at the same second.
        clock.time = NOON + timedelta(hours=n, seconds=9 if n % 2 else 2)
        run(dsn, HOURLY, transport=net.transport, clock=clock)

    for n in range(48):
        hour(n)
    # The first try, a day later the second, and nothing in between.
    assert net.asked(POST) == 2
    assert keys(db) == [FINE]
    # An article that waits for its day neither works nor fails. The second try failed, and it was
    # all that poll tried, so it counts once against the channel, too few for a problem.
    assert one(db, "SELECT failures FROM channel")["failures"] == 1
    assert count(db, "problem") == 0

    hour(48)
    assert net.asked(POST) == 3
    assert keys(db) == [FINE, POST]
    assert "on try 3" in one(db, "SELECT error FROM item WHERE key = %s", POST)["error"]


def test_an_article_that_waits_with_no_time_of_its_last_try_is_tried_at_the_next_poll(db, dsn):
    # What a channel remembers from before the daily rule has no time of the last try.
    net, clock = two_posts(db)
    net.put(POST, status=500)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    db.execute("UPDATE channel SET memory = %s", ('{"failed": {"%s": {"tries": 1, "first_poll": true}}}' % POST,))

    clock.forward(hours=1)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    assert net.asked(POST) == 2


def test_an_article_that_a_429_cut_off_is_read_at_the_next_poll_and_not_a_day_later(db, dsn):
    # It used up no try, so it does not wait for its day.
    net, clock = two_posts(db)
    net.put(POST, status=429)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    assert keys(db) == []

    net.put(POST, article())
    clock.forward(hours=1)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    assert keys(db) == [FINE, POST]


def test_a_channel_whose_articles_all_fail_opens_its_problem_though_they_wait_a_day_between_tries(db, dsn):
    # Read every hour, the polls between two tries try nothing. They must not count as polls that
    # worked, or the count of failures would start again each hour and no problem would ever open.
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    net.put(POST, status=500)

    for n in range(49):
        clock.time = NOON + timedelta(hours=n, seconds=9 if n % 2 else 2)
        run(dsn, HOURLY, transport=net.transport, clock=clock)

    assert net.asked(POST) == 3
    problem = one(db, "SELECT kind, times, cleared_at FROM problem")
    assert (problem["kind"], problem["times"], problem["cleared_at"]) == ("channel_failing", 3, None)
    # A poll between two tries says what waits.
    between = one(db, 'SELECT status, error FROM "fetch" ORDER BY id OFFSET 1 LIMIT 1')
    assert between["status"] == "ok" and "1 article waits for its next try" in between["error"]
