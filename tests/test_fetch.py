from datetime import datetime
from pathlib import Path

import pytest

from labrador.run import run
from labrador.settings import Settings, load
from tests.made_up import (
    FEED,
    NOON,
    PARAGRAPHS,
    POST,
    UTC,
    Clock,
    Net,
    add_web_channel,
    article,
    atom,
    atom_entry,
    count,
    entry,
    lab,
    one,
    post,
    rss,
)

def test_a_feed_and_its_article_become_one_item(db, dsn):
    channel = add_web_channel(db, FEED)
    net = Net()
    listed = POST + "?utm_source=rss"
    net.put(FEED, rss(entry(listed, "A new model", "Fri, 27 Nov 2026 09:30:00 +0100")), type="application/rss+xml")
    net.put(listed, article())

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    item = one(db, "SELECT * FROM item")
    assert item["key"] == POST
    assert item["address"] == listed
    assert item["title"] == "A new model"
    for paragraph in PARAGRAPHS:
        assert paragraph in item["text"]
    assert "Cookie settings" not in item["text"] and "Careers" not in item["text"]
    assert item["published_at"] == datetime(2026, 11, 27, 8, 30, tzinfo=UTC)
    assert item["published_date_only"] is False
    assert item["first_seen_at"] == NOON
    assert item["record"]["feed"]["title"] == "A new model"
    assert item["record"]["feed"]["link"] == listed
    assert bytes(item["raw_page"]) == article().encode()
    assert item["error"] is None

    sighting = one(db, "SELECT * FROM sighting")
    assert (sighting["item_id"], sighting["channel_id"]) == (item["id"], channel)
    assert sighting["seen_at"] == NOON
    assert sighting["first_poll"] is True

    poll = one(db, 'SELECT * FROM "fetch"')
    assert (poll["channel_id"], poll["status"], poll["new_items"], poll["error"]) == (channel, "ok", 1, None)
    assert poll["started_at"] == NOON

    row = one(db, "SELECT * FROM channel")
    assert (row["last_polled_at"], row["last_ok_at"], row["failures"]) == (NOON, NOON, 0)


def test_a_run_right_after_a_run_polls_nothing(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=clock)
    asked = len(net.requests)

    clock.forward(minutes=5)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert len(net.requests) == asked
    assert count(db, "fetch") == 1


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_a_web_channel_is_read_again_at_the_next_run_of_the_timer(db, dsn, env):
    # Web articles are read every hour, and the timer starts a run every hour. So each hour logs a poll,
    # and an hour with none is the server or its timer down: the quiet alarm in infra/env/main.tf.
    settings = load(Path(__file__).parent.parent / f"settings/{env}.toml")
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, settings, transport=net.transport, clock=clock)

    clock.forward(hours=1)
    run(dsn, settings, transport=net.transport, clock=clock)

    assert net.asked(FEED) == 2


def test_a_second_poll_of_the_same_window_adds_nothing(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"), post(net, "/news/older", "An older post", "Mon, 23 Nov 2026 10:00:00 GMT"))
    # Many feeds are served as plain XML with a charset.
    net.answers[FEED].headers["content-type"] = "text/xml; charset=UTF-8"
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert count(db, "item") == 2
    stored = db.execute("SELECT * FROM item ORDER BY id").fetchall()

    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    # An item is written once and never changed.
    assert db.execute("SELECT * FROM item ORDER BY id").fetchall() == stored
    assert count(db, "sighting") == 2
    polls = db.execute('SELECT status, new_items FROM "fetch" ORDER BY id').fetchall()
    assert [(p["status"], p["new_items"]) for p in polls] == [("ok", 2), ("ok", 0)]
    # The listing is read again. The articles are not.
    assert net.asked(FEED) == 2
    assert net.asked(POST) == 1


def test_a_paused_channel_and_a_connector_that_is_off_are_not_polled(db, dsn):
    paused = add_web_channel(db, "https://paused.example/feed.xml")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock())
    assert [r["channel_id"] for r in db.execute('SELECT channel_id FROM "fetch"')] == [paused + 1]
    assert not [a for a in net.requests if "paused.example" in a]

    off = Settings(connectors_on=["github"])
    clock = Clock()
    clock.forward(days=2)
    run(dsn, off, transport=net.transport, clock=clock)
    assert count(db, "fetch") == 1


def test_two_channels_that_find_one_article_make_one_item_and_two_sightings(db, dsn):
    first = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    # A second feed of the same lab lists the same page, with a tracking parameter.
    second = add_web_channel(db, "https://lab.example/research/feed.xml")
    net.put(
        "https://lab.example/research/feed.xml",
        rss(entry(POST + "/?utm_medium=feed", "A new model", "Fri, 27 Nov 2026 09:30:00 +0100")),
        type="application/rss+xml",
    )
    clock.forward(hours=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    item = one(db, "SELECT id FROM item")
    sightings = db.execute("SELECT item_id, channel_id FROM sighting ORDER BY channel_id").fetchall()
    assert [(s["item_id"], s["channel_id"]) for s in sightings] == [(item["id"], first), (item["id"], second)]
    assert one(db, 'SELECT new_items FROM "fetch" WHERE channel_id = %s', second)["new_items"] == 0
    assert len([a for a in net.requests if a.startswith(POST)]) == 1


def test_a_first_poll_reaches_back_as_far_as_the_setting_says(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(
        net,
        post(net, "/news/two-days", published="Fri, 27 Nov 2026 12:00:00 GMT"),
        post(net, "/news/ten-days", published="Thu, 19 Nov 2026 12:00:00 GMT"),
        post(net, "/news/hundred-days", published="Fri, 21 Aug 2026 12:00:00 GMT"),
    )

    run(dsn, Settings(first_poll_days=7), transport=net.transport, clock=Clock(NOON))
    assert [r["key"] for r in db.execute("SELECT key FROM item")] == ["https://lab.example/news/two-days"]
    assert net.asked("https://lab.example/news/ten-days") == 0


def test_the_default_first_poll_reaches_back_90_days(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(
        net,
        post(net, "/news/ten-days", published="Thu, 19 Nov 2026 12:00:00 GMT"),
        post(net, "/news/hundred-days", published="Fri, 21 Aug 2026 12:00:00 GMT"),
    )

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))
    assert [r["key"] for r in db.execute("SELECT key FROM item")] == ["https://lab.example/news/ten-days"]


def test_only_what_a_first_poll_finds_is_marked_as_found_on_a_first_poll(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    old = post(net, "/news/old", published="Fri, 27 Nov 2026 12:00:00 GMT")
    lab(net, old)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    clock.forward(days=1)
    lab(net, post(net, "/news/fresh", published="Mon, 30 Nov 2026 09:00:00 GMT"), old)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    marks = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert {m["key"]: m["first_poll"] for m in marks} == {
        "https://lab.example/news/old": True,
        "https://lab.example/news/fresh": False,
    }


def test_the_published_time_comes_only_from_the_source(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    meta = '<meta property="article:published_time" content="2026-11-18T14:05:00+00:00">'
    lab(
        net,
        post(net, "/news/with-time", published="Fri, 27 Nov 2026 23:30:00 -0800"),
        post(net, "/news/time-with-no-zone", published="2026-11-27T09:30:00"),
        post(net, "/news/date-only", published="2026-11-20"),
        # A source that knows only the day often writes midnight. That is a date with no time.
        post(net, "/news/midnight", published="Mon, 23 Nov 2026 00:00:00 GMT"),
        post(net, "/news/midnight-in-its-own-zone", published="Tue, 24 Nov 2026 00:00:00 -0800"),
        post(net, "/news/midnight-another-way", published="2026-11-25T00:00:00Z"),
        post(net, "/news/a-second-past-midnight", published="Thu, 26 Nov 2026 00:00:01 GMT"),
        # Some feeds write a day as noon. That is a date with no time too.
        post(net, "/news/noon", published="Sat, 21 Nov 2026 12:00:00 GMT"),
        post(net, "/news/noon-in-its-own-zone", published="Sun, 22 Nov 2026 12:00:00 -0800"),
        post(net, "/news/a-second-past-noon", published="Sat, 21 Nov 2026 12:00:01 GMT"),
        post(net, "/news/half-past-noon", published="Sat, 21 Nov 2026 12:30:00 GMT"),
        # Some feeds write a day as midnight in Los Angeles, given in GMT: 07:00 in summer, 08:00 in winter.
        post(net, "/news/la-summer", published="Wed, 23 Sep 2026 07:00:00 GMT"),
        post(net, "/news/la-winter", published="Mon, 16 Nov 2026 08:00:00 GMT"),
        post(net, "/news/la-one-in-the-morning", published="Wed, 23 Sep 2026 08:00:00 GMT"),
        # Written in another zone, the hour is the source's own, whatever it is in Los Angeles.
        post(net, "/news/la-midnight-written-in-berlin", published="Wed, 23 Sep 2026 09:00:00 +0200"),
        post(net, "/news/no-date", published=None),
        post(net, "/news/date-on-the-page", published=None, head=meta),
    )

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    rows = db.execute("SELECT key, published_at, published_date_only FROM item").fetchall()
    assert {r["key"].rsplit("/", 1)[1]: (r["published_at"], r["published_date_only"]) for r in rows} == {
        "with-time": (datetime(2026, 11, 28, 7, 30, tzinfo=UTC), False),
        # A time with no zone is taken as UTC, since the feed says no more.
        "time-with-no-zone": (datetime(2026, 11, 27, 9, 30, tzinfo=UTC), False),
        "date-only": (datetime(2026, 11, 20, tzinfo=UTC), True),
        "midnight": (datetime(2026, 11, 23, tzinfo=UTC), True),
        # The day is the one the feed wrote, not the day that midnight falls on in UTC.
        "midnight-in-its-own-zone": (datetime(2026, 11, 24, tzinfo=UTC), True),
        "midnight-another-way": (datetime(2026, 11, 25, tzinfo=UTC), True),
        "a-second-past-midnight": (datetime(2026, 11, 26, 0, 0, 1, tzinfo=UTC), False),
        "noon": (datetime(2026, 11, 21, tzinfo=UTC), True),
        "noon-in-its-own-zone": (datetime(2026, 11, 22, tzinfo=UTC), True),
        "a-second-past-noon": (datetime(2026, 11, 21, 12, 0, 1, tzinfo=UTC), False),
        "half-past-noon": (datetime(2026, 11, 21, 12, 30, tzinfo=UTC), False),
        "la-summer": (datetime(2026, 9, 23, tzinfo=UTC), True),
        "la-winter": (datetime(2026, 11, 16, tzinfo=UTC), True),
        "la-one-in-the-morning": (datetime(2026, 9, 23, 8, 0, tzinfo=UTC), False),
        "la-midnight-written-in-berlin": (datetime(2026, 9, 23, 7, 0, tzinfo=UTC), False),
        "no-date": (None, False),
        "date-on-the-page": (datetime(2026, 11, 18, 14, 5, tzinfo=UTC), False),
    }


def test_a_feed_entry_dated_past_the_end_of_the_calendar_does_not_fail_the_poll(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # The last evening a calendar holds, in a zone behind UTC. Moved to UTC it is no date at all.
    lab(net, post(net, "/news/forever", published="9999-12-31T23:30:00-01:00"), post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    # The entry is stored with no published time, like one that gives none. The other is stored too.
    assert one(db, 'SELECT status, new_items FROM "fetch"') == {"status": "ok", "new_items": 2}
    assert one(db, "SELECT published_at FROM item WHERE key = 'https://lab.example/news/forever'")["published_at"] is None


def test_a_feed_entry_with_no_address_is_left_out(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, "<item><title>No link here</title><description>Words.</description></item>", post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert one(db, "SELECT key FROM item")["key"] == POST
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"


def test_the_window_goes_by_when_an_entry_was_published_not_when_it_was_last_changed(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    for name in ("old-but-edited", "recent", "only-a-recent-change", "only-an-old-change"):
        net.put(f"https://lab.example/news/{name}", article(name))
    net.put(
        FEED,
        atom(
            atom_entry("https://lab.example/news/old-but-edited", "Old", "2026-08-01T10:00:00Z", "2026-11-28T10:00:00Z"),
            atom_entry("https://lab.example/news/recent", "Recent", "2026-11-27T09:30:00+01:00", "2026-11-28T10:00:00Z"),
            atom_entry("https://lab.example/news/only-a-recent-change", "Changed", updated="2026-11-28T10:00:00Z"),
            atom_entry("https://lab.example/news/only-an-old-change", "Unchanged", updated="2026-08-01T10:00:00Z"),
        ),
        type="application/atom+xml",
    )

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    rows = db.execute("SELECT key, published_at FROM item").fetchall()
    assert {r["key"].rsplit("/", 1)[1]: r["published_at"] for r in rows} == {
        "recent": datetime(2026, 11, 27, 8, 30, tzinfo=UTC),
        # The feed says when it changed, not when it was published, so that stays empty.
        "only-a-recent-change": None,
    }


def test_a_feed_entry_with_an_address_that_can_not_be_read_is_left_out(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, entry("https://lab.example:abc/typo", "A typo in the port", "Fri, 27 Nov 2026 09:30:00 +0100"), post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert one(db, "SELECT key FROM item")["key"] == POST
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"


def test_a_time_the_article_page_states_is_kept_with_its_time(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    json_ld = '<script type="application/ld+json">{"@type": "NewsArticle", "datePublished": "2026-11-18T22:05:00-08:00"}</script>'
    lab(
        net,
        post(net, "/news/meta-with-time", published=None,
             head='<meta property="article:published_time" content="2026-11-18T14:05:00+00:00">'),
        post(net, "/news/json-ld-with-time", published=None, head=json_ld),
        post(net, "/news/meta-with-date", published=None,
             head='<meta property="article:published_time" content="2026-11-18">'),
        # A page that knows only the day often states midnight. That is a date with no time.
        post(net, "/news/meta-at-midnight", published=None,
             head='<meta property="article:published_time" content="2026-11-19T00:00:00+00:00">'),
        post(net, "/news/json-ld-at-midnight", published=None,
             head='<script type="application/ld+json">{"@type": "NewsArticle", "datePublished": "2026-11-20T00:00:00.000Z"}</script>'),
        post(net, "/news/midnight-in-its-own-zone", published=None,
             head='<meta property="article:published_time" content="2026-11-21T00:00:00-08:00">'),
        post(net, "/news/midnight-with-no-zone", published=None,
             head='<meta property="article:published_time" content="2026-11-22T00:00:00">'),
        post(net, "/news/a-second-past-midnight", published=None,
             head='<meta property="article:published_time" content="2026-11-23T00:00:01+00:00">'),
        post(net, "/news/meta-at-noon", published=None,
             head='<meta property="article:published_time" content="2026-11-17T12:00:00+00:00">'),
    )

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    rows = db.execute("SELECT key, published_at, published_date_only FROM item").fetchall()
    assert {r["key"].rsplit("/", 1)[1]: (r["published_at"], r["published_date_only"]) for r in rows} == {
        "meta-with-time": (datetime(2026, 11, 18, 14, 5, tzinfo=UTC), False),
        # 22:05 in a zone eight hours behind is the next day in UTC.
        "json-ld-with-time": (datetime(2026, 11, 19, 6, 5, tzinfo=UTC), False),
        "meta-with-date": (datetime(2026, 11, 18, tzinfo=UTC), True),
        "meta-at-midnight": (datetime(2026, 11, 19, tzinfo=UTC), True),
        "json-ld-at-midnight": (datetime(2026, 11, 20, tzinfo=UTC), True),
        # The day is the one the page wrote, not the day that midnight falls on in UTC.
        "midnight-in-its-own-zone": (datetime(2026, 11, 21, tzinfo=UTC), True),
        "midnight-with-no-zone": (datetime(2026, 11, 22, tzinfo=UTC), True),
        "a-second-past-midnight": (datetime(2026, 11, 23, 0, 0, 1, tzinfo=UTC), False),
        "meta-at-noon": (datetime(2026, 11, 17, tzinfo=UTC), True),
    }


def test_a_feed_entry_with_an_address_that_can_not_be_joined_is_left_out(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, entry("http://[::1/broken", "A broken address", "Fri, 27 Nov 2026 09:30:00 +0100"), post(net, "/news/new-model"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert one(db, "SELECT key FROM item")["key"] == POST
    assert one(db, 'SELECT status FROM "fetch"')["status"] == "ok"


def test_a_link_with_no_host_is_read_from_where_the_feed_was_found(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    net.put(FEED, status=301, headers={"Location": "/blog/feed.xml"})
    net.put("https://lab.example/blog/feed.xml", rss(entry("post-1", "A new model", "Fri, 27 Nov 2026 09:30:00 +0100")), type="application/rss+xml")
    net.put("https://lab.example/blog/post-1", article())

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    item = one(db, "SELECT key, error FROM item")
    assert (item["key"], item["error"]) == ("https://lab.example/blog/post-1", None)


def test_a_date_that_is_not_stated_as_the_published_one_is_not_taken_for_it(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    # The page says when it was last changed, and its menu links to an older post by date.
    changed = '<script type="application/ld+json">{"@type": "WebPage", "dateModified": "2026-11-25T10:00:00Z"}</script>'
    lab(net, post(net, "/news/new-model", published=None, head=changed))
    page = net.answers[POST].content.decode().replace(
        "<nav>", '<nav><a href="/news/2025/09/22/older" title="2025-09-22">An older post</a> '
    )
    net.put(POST, page)

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    item = one(db, "SELECT published_at, published_date_only FROM item")
    assert (item["published_at"], item["published_date_only"]) == (None, False)


def page_with(times_in_main, time_outside=None):
    """An article page with these <time> elements in its main text, and maybe one in its footer."""
    times = "".join(f'<time datetime="{when}">{when}</time>' for when in times_in_main)
    footer = f'<footer><time datetime="{time_outside}">{time_outside}</time></footer>' if time_outside else ""
    return (
        "<!doctype html><html><head><title>A model | Lab One</title></head><body>"
        f"<main><article><h1>A model</h1>{times}"
        "<p>Lab One today released Model Eight to all paying customers, with a larger context.</p>"
        "<p>It scores 74 percent on the lab's own coding benchmark, up from 71 percent for Model Seven.</p>"
        f"</article></main>{footer}</body></html>"
    )


def test_a_page_that_dates_itself_only_with_one_time_element_in_its_main_text_is_dated_by_it(db, dsn):
    # Some pages, such as a lab's model pages, state their day only in one <time> in the main text.
    add_web_channel(db, FEED)
    net = Net()
    for path, page in {
        "/models/one-time": page_with(["2026-11-09"]),
        "/models/two-times": page_with(["2026-11-09", "2026-11-12"]),
        "/models/time-in-footer": page_with([], time_outside="2026-11-10"),
    }.items():
        net.put("https://lab.example" + path, page)
    lab(net, *(entry("https://lab.example" + path, path) for path in
               ("/models/one-time", "/models/two-times", "/models/time-in-footer")))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    rows = db.execute("SELECT key, published_at, published_date_only FROM item").fetchall()
    assert {r["key"].rsplit("/", 1)[1]: (r["published_at"], r["published_date_only"]) for r in rows} == {
        "one-time": (datetime(2026, 11, 9, tzinfo=UTC), True),
        # Two times in the main text: which one is the publication is not known.
        "two-times": (None, False),
        # A time in the footer is no part of the article.
        "time-in-footer": (None, False),
    }
