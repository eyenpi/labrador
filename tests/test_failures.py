"""What fetch does when a request fails. The answers are made up."""

import httpx
import pytest

from labrador.run import run
from labrador.settings import Settings
from tests.made_up import (
    FEED,
    NOON,
    POST,
    Clock,
    Net,
    add_web_channel,
    answer,
    article,
    count,
    entry,
    lab,
    one,
    post,
    rss,
)



def good_feed(net):
    """A feed answer that would work, for a try after the failures."""
    lab(net, post(net, "/news/new-model"))
    return net.answers[FEED]


@pytest.mark.parametrize(
    "broken, said",
    [
        (answer(status=500), "500"),
        (answer(status=503), "503"),
        (httpx.ReadTimeout("made-up timeout"), "timeout"),
        (httpx.ConnectError("made-up refusal"), "connection"),
    ],
)
def test_a_5xx_a_timeout_or_a_connection_error_gets_three_more_tries_then_fails(db, dsn, broken, said):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.answers[FEED] = broken

    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert net.asked(FEED) == 4
    assert clock.sleeps == [2, 8, 30]
    poll = one(db, 'SELECT * FROM "fetch"')
    assert (poll["channel_id"], poll["status"], poll["new_items"]) == (channel, "failed", 0)
    assert said in poll["error"] and FEED in poll["error"]
    row = one(db, "SELECT * FROM channel")
    assert (row["failures"], row["last_ok_at"], row["last_polled_at"]) == (1, None, NOON)
    assert count(db, "item") == 0


def test_a_try_that_works_ends_the_tries(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    good = good_feed(net)
    net.put_all(FEED, [answer(status=500), httpx.ReadTimeout("made-up timeout"), good])

    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert clock.sleeps == [2, 8]
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"
    assert one(db, "SELECT key FROM item")["key"] == POST


def test_the_waits_between_tries_are_a_setting(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.answers[FEED] = answer(status=500)

    run(dsn, Settings(retry_waits_seconds=[1]), transport=net.transport, clock=clock)

    assert clock.sleeps == [1]
    assert net.asked(FEED) == 2


@pytest.mark.parametrize("status", [403, 404, 410])
def test_a_403_404_or_410_on_the_channels_own_address_is_a_failure_with_no_more_tries(db, dsn, status):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.answers[FEED] = answer(status=status)

    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert net.asked(FEED) == 1
    assert clock.sleeps == []
    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and str(status) in poll["error"]
    assert one(db, "SELECT failures FROM channel")["failures"] == 1


@pytest.mark.parametrize(
    "retry_after, waited",
    [
        ("5", 5),
        # The wait may also be given as the time to come back at. NOON is 12:00:00 on this day.
        ("Sun, 29 Nov 2026 12:00:30 GMT", 30),
    ],
)
def test_a_429_with_a_short_wait_is_waited_out(db, dsn, retry_after, waited):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    good = good_feed(net)
    net.put_all(FEED, [answer(status=429, headers={"Retry-After": retry_after}), good])

    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert clock.sleeps == [waited]
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"
    assert count(db, "item") == 1


@pytest.mark.parametrize("headers", [{"Retry-After": "120"}, {}])
def test_a_429_with_a_long_wait_or_none_given_leaves_the_host_for_the_run(db, dsn, headers):
    first = add_web_channel(db, FEED)
    second = add_web_channel(db, "https://lab.example/research/feed.xml")
    other = add_web_channel(db, "https://other.example/feed.xml", org="Other Lab")
    net, clock = Net(), Clock(NOON)
    net.answers[FEED] = answer(status=429, headers=headers)
    net.put("https://other.example/feed.xml", status=404)

    run(dsn, Settings(polls_at_once=1), transport=net.transport, clock=clock)

    assert clock.sleeps == []
    # One request met the 429. Nothing else went to that host in this run.
    assert [a for a in net.requests if "lab.example" in a and "robots" not in a] == [FEED]
    assert net.asked("https://other.example/feed.xml") == 1
    polls = db.execute('SELECT channel_id, status, error FROM "fetch" ORDER BY channel_id').fetchall()
    # The channel whose own listing met the 429 failed, like any other failure.
    # The channel on that host that was never asked is not marked at all, and stays due.
    assert [(p["channel_id"], p["status"]) for p in polls] == [(first, "failed"), (other, "failed")]
    assert "429" in polls[0]["error"] and "404" in polls[1]["error"]
    untouched = one(db, "SELECT last_polled_at, failures FROM channel WHERE id = %s", second)
    assert (untouched["last_polled_at"], untouched["failures"]) == (None, 0)

    # The next run goes to the host again.
    good_feed(net)
    clock.forward(hours=1)
    run(dsn, Settings(polls_at_once=1), transport=net.transport, clock=clock)
    assert net.asked(FEED) == 2
    assert one(db, 'SELECT status FROM "fetch" WHERE channel_id = %s ORDER BY id DESC LIMIT 1', first)["status"] == "ok"


def test_a_page_that_loads_and_gives_the_parser_nothing_is_a_failure_and_the_page_is_kept(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    broken = "<html><body><h1>Down for maintenance</h1></body></html>"
    net.put(FEED, broken)

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "found nothing" in poll["error"]
    assert bytes(poll["kept_page"]) == broken.encode()
    assert one(db, "SELECT failures FROM channel")["failures"] == 1


def test_a_listing_over_the_largest_body_is_not_read(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, *[post(net, f"/news/{n}") for n in range(40)])
    assert len(net.answers[FEED].content) > 2048

    run(dsn, Settings(largest_body_mb=2 / 1024), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "over" in poll["error"]
    assert count(db, "item") == 0


def stored_without_its_page(db):
    """The one item of these tests, which must hold the feed's title and summary and say why."""
    item = one(db, "SELECT * FROM item")
    assert (item["title"], item["text"], item["raw_page"]) == ("A new model", "Short summary.", None)
    assert one(db, "SELECT first_poll FROM sighting")["first_poll"] is True
    return item["error"]


def test_an_article_over_the_largest_body_is_skipped_and_recorded(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    net.put(POST, "<html><body>" + "<p>Many words.</p>" * 400 + "</body></html>")

    run(dsn, Settings(largest_body_mb=2 / 1024), transport=net.transport, clock=Clock(NOON))

    assert "over" in stored_without_its_page(db)
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"
    assert one(db, "SELECT failures FROM channel")["failures"] == 0


def test_an_article_of_an_unknown_type_is_skipped_and_recorded(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    net.put(POST, b"%PDF-1.7 made-up bytes", type="application/pdf")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert "application/pdf" in stored_without_its_page(db)
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"


def test_a_request_goes_only_to_the_channels_own_host(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    elsewhere = "https://elsewhere.example/news/new-model"
    net.put(FEED, rss(entry(elsewhere, "A new model", "Fri, 27 Nov 2026 09:30:00 +0100")), type="application/rss+xml")
    net.put(elsewhere, article())

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert not [a for a in net.requests if "elsewhere.example" in a]
    assert "elsewhere.example" in stored_without_its_page(db)
    assert one(db, "SELECT key FROM item")["key"] == elsewhere


def test_www_and_no_www_are_one_host(db, dsn):
    add_web_channel(db, "https://www.lab.example/feed.xml")
    net = Net()
    net.put("https://www.lab.example/feed.xml", rss(post(net, "/news/new-model")), type="application/rss+xml")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert one(db, "SELECT error FROM item")["error"] is None
    assert net.asked(POST) == 1


def test_a_redirect_is_followed_on_the_same_host_and_refused_to_another(db, dsn):
    moved = add_web_channel(db, FEED)
    away = add_web_channel(db, "https://away.example/feed.xml", org="Away Lab")
    net = Net()
    net.put(FEED, status=301, headers={"Location": "/news/feed.xml"})
    net.put("https://lab.example/news/feed.xml", rss(post(net, "/news/new-model")), type="application/rss+xml")
    net.put("https://away.example/feed.xml", status=302, headers={"Location": "https://cdn.example/feed.xml"})
    net.put("https://cdn.example/feed.xml", rss(), type="application/rss+xml")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert one(db, 'SELECT status FROM "fetch" WHERE channel_id = %s', moved)["status"] == "ok"
    assert one(db, "SELECT key FROM item")["key"] == POST
    refused = one(db, 'SELECT status, error FROM "fetch" WHERE channel_id = %s', away)
    assert refused["status"] == "failed" and "cdn.example" in refused["error"]
    assert not [a for a in net.requests if "cdn.example" in a]


def test_robots_rules_are_followed(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    net.put("https://lab.example/robots.txt", "User-agent: *\nDisallow: /private/\n", type="text/plain")
    private = "https://lab.example/private/new-model"
    net.put(private, article())
    lab(net, entry(private, "A new model", "Fri, 27 Nov 2026 09:30:00 +0100"), post(net, "/news/open", "An open post"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert net.asked(private) == 0
    assert net.asked("https://lab.example/robots.txt") == 1
    errors = {r["title"]: r["error"] for r in db.execute("SELECT title, error FROM item")}
    assert errors["An open post"] is None
    assert "robots" in errors["A new model"]


@pytest.mark.parametrize(
    "robots, status",
    [
        ("User-agent: labrador\nDisallow: /\n", 200),
        ("User-agent: *\nDisallow: /feed.xml\n", 200),
        ("No robots file for you", 403),
        ("The server is down", 503),
    ],
)
def test_a_channel_that_robots_rules_close_is_not_requested(db, dsn, robots, status):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    net.put("https://lab.example/robots.txt", robots, status=status, type="text/plain")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert net.asked(FEED) == 0
    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "robots" in poll["error"]


def test_an_article_behind_robots_rules_that_can_not_be_read_is_a_failure_and_not_stored(db, dsn):
    # The feed is on www, its articles are not, so the articles have a robots.txt of their own.
    add_web_channel(db, "https://www.lab.example/feed.xml")
    net = Net()
    net.put("https://www.lab.example/feed.xml", rss(post(net, "/news/new-model")), type="application/rss+xml")
    net.put("https://lab.example/robots.txt", b"\x00\x01", type="application/octet-stream")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert net.asked(POST) == 0
    assert count(db, "item") == 0
    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "robots.txt could not be read" in poll["error"]


def test_a_web_channel_read_another_way_is_not_read_as_a_feed(db, dsn):
    add_web_channel(db, "https://lab.example/sitemap.xml", via="sitemap")
    net = Net()
    net.put("https://lab.example/sitemap.xml", "<urlset></urlset>", type="application/xml")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "sitemap" in poll["error"] and "not built" in poll["error"]
    assert net.requests == []


def test_a_3xx_that_names_no_other_address_is_a_failure(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    net.put(FEED, status=300)

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT status, error FROM "fetch"')
    assert poll["status"] == "failed" and f"300 from {FEED}" in poll["error"]


def test_a_429_leaves_the_host_under_both_its_names(db, dsn):
    add_web_channel(db, "https://www.lab.example/feed.xml")
    add_web_channel(db, "https://lab.example/research/feed.xml")
    net = Net()
    net.put("https://www.lab.example/feed.xml", status=429)
    net.put("https://lab.example/research/feed.xml", rss(post(net, "/news/new-model")), type="application/rss+xml")

    run(dsn, Settings(polls_at_once=1), transport=net.transport, clock=Clock(NOON))

    assert net.asked("https://www.lab.example/feed.xml") == 1
    assert net.asked("https://lab.example/research/feed.xml") == 0
    assert count(db, "item") == 0
    assert count(db, "fetch") == 1


def test_a_429_that_keeps_coming_ends_with_the_host_left(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=429, headers={"Retry-After": "5"})

    run(dsn, Settings(), transport=net.transport, clock=clock)

    # A short wait is waited out on each of the three more tries, and then the host is left.
    assert clock.sleeps == [5, 5, 5]
    assert net.asked(FEED) == 4
    assert "429" in one(db, 'SELECT error FROM "fetch"')["error"]
