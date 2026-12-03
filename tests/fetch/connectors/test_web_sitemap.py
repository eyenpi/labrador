"""A web channel read by its sitemap: the new addresses under the paths that count."""

from datetime import datetime
from xml.sax.saxutils import escape

import pytest

from labrador.core.settings import Settings
from labrador.fetch.run import run
from tests.made_up import NOON, ONE_TRY, UTC, Clock, Net, add_case, add_web_channel, article, keys, one, polls

SITEMAP = "https://lab.example/sitemap.xml"
# A page's own published date, as a page states it.
PUBLISHED = '<meta property="article:published_time" content="2026-11-18T14:05:00+00:00">'


def sitemap_channel(db, paths=("/news/", "/research/")):
    channel = add_web_channel(db, SITEMAP, via="sitemap")
    db.execute("UPDATE channel SET only_paths = %s WHERE id = %s", (list(paths) if paths else None, channel))
    return channel


def urlset(*urls):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
        + "".join(urls)
        + "</urlset>"
    )


def url(path, lastmod=None):
    """lastmod is written as given, for example 2026-11-28T10:00:00.000Z."""
    address = "https://lab.example" + path
    return (
        f"<url>\n<loc>{escape(address)}</loc>\n"
        f'<xhtml:link rel="alternate" hreflang="en" href="{escape(address)}" />\n'
        + (f"<lastmod>{lastmod}</lastmod>\n" if lastmod else "")
        + "</url>\n"
    )


def pages(net, *paths, head=PUBLISHED):
    """An article page at each path, each giving its own published date."""
    for path in paths:
        net.put("https://lab.example" + path, article(path.strip("/").rsplit("/", 1)[-1], head=head))


def test_the_addresses_under_the_paths_that_count_become_items_dated_by_their_pages(db, dsn):
    channel = sitemap_channel(db)
    net = Net()
    net.put(
        SITEMAP,
        urlset(
            url("/", "2026-11-28T10:00:00.000Z"),
            url("/careers", "2026-11-28T10:00:00.000Z"),
            url("/newsroom/press-kit", "2026-11-28T10:00:00.000Z"),
            # The section's own page lists articles and is not one.
            url("/news/", "2026-11-28T10:00:00.000Z"),
            url("/research", "2026-11-28T10:00:00.000Z"),
            # Edited after it was published, so the sitemap's date is not the published date.
            url("/news/new-model", "2026-11-28T10:00:00.000Z"),
            url("/research/paper/", "2026-11-27T09:30:00-08:00"),
            url("/news/dated-by-day", "2026-11-28T10:00:00.000Z"),
        ),
        type="application/xml",
    )
    pages(net, "/news/new-model", "/research/paper/", "/careers", "/newsroom/press-kit", "/news/", "/research")
    # A page that knows only its day states midnight.
    pages(net, "/news/dated-by-day", head='<meta property="article:published_time" content="2026-11-26T00:00:00.000Z">')

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == [
        "https://lab.example/news/dated-by-day",
        "https://lab.example/news/new-model",
        "https://lab.example/research/paper",
    ]
    for path in ("/", "/careers", "/newsroom/press-kit", "/news/", "/research"):
        assert net.asked("https://lab.example" + path) == 0, path
    item = one(db, "SELECT * FROM item WHERE key = %s", "https://lab.example/news/new-model")
    assert item["title"] == "new-model"
    # The page states its time, so the time is kept.
    assert (item["published_at"], item["published_date_only"]) == (datetime(2026, 11, 18, 14, 5, tzinfo=UTC), False)
    assert item["record"] == {
        "sitemap": {"loc": "https://lab.example/news/new-model", "lastmod": "2026-11-28T10:00:00.000Z"}
    }
    # A time of exactly midnight is a date with no time, and is marked so.
    by_day = one(db, "SELECT * FROM item WHERE key = %s", "https://lab.example/news/dated-by-day")
    assert (by_day["published_at"], by_day["published_date_only"]) == (datetime(2026, 11, 26, tzinfo=UTC), True)
    assert polls(db) == [("ok", 3)]
    assert one(db, "SELECT first_poll FROM sighting WHERE item_id = %s", item["id"])["first_poll"] is True
    assert one(db, 'SELECT channel_id FROM "fetch"')["channel_id"] == channel


def test_an_address_changed_before_the_window_is_not_read_and_one_with_no_date_is(db, dsn):
    sitemap_channel(db)
    net = Net()
    net.put(
        SITEMAP,
        urlset(
            url("/news/two-days", "2026-11-27T12:00:00.000Z"),
            url("/news/date-only", "2026-11-28"),
            url("/news/ten-days", "2026-11-19T12:00:00.000Z"),
            url("/news/no-date"),
        ),
        type="application/xml",
    )
    # Each page states a published time inside the window, two days before NOON.
    recent = '<meta property="article:published_time" content="2026-11-27T10:00:00+00:00">'
    pages(net, "/news/two-days", "/news/date-only", "/news/ten-days", "/news/no-date", head=recent)

    run(dsn, Settings(first_poll_days=7), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == [
        "https://lab.example/news/date-only",
        "https://lab.example/news/no-date",
        "https://lab.example/news/two-days",
    ]
    assert net.asked("https://lab.example/news/ten-days") == 0
    assert polls(db) == [("ok", 3)]


def sitemap_index(*children):
    """children are (address, lastmod) pairs."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"<sitemap><loc>{escape(a)}</loc><lastmod>{m}</lastmod></sitemap>\n" for a, m in children)
        + "</sitemapindex>"
    )


def test_a_sitemap_that_is_an_index_is_read_through_every_sitemap_it_names(db, dsn):
    sitemap_channel(db)
    net = Net()
    net.put(
        SITEMAP,
        sitemap_index(
            ("https://lab.example/sitemap-pages.xml", "2026-11-28T10:00:00Z"),
            # A sitemap file's own date need not follow the addresses in it.
            ("https://lab.example/sitemap-news.xml", "2026-06-01T10:00:00Z"),
        ),
        type="application/xml",
    )
    net.put(
        "https://lab.example/sitemap-pages.xml",
        urlset(url("/research/paper", "2026-11-28T10:00:00Z"), url("/careers", "2026-11-28T10:00:00Z")),
        type="application/xml",
    )
    net.put(
        "https://lab.example/sitemap-news.xml",
        urlset(url("/news/new-model", "2026-11-27T10:00:00Z")),
        type="text/xml",
    )
    pages(net, "/research/paper", "/news/new-model")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://lab.example/news/new-model", "https://lab.example/research/paper"]
    assert polls(db) == [("ok", 2)]


@pytest.mark.parametrize(
    "body",
    [
        # The site moved its articles, so no address is under the paths any more.
        urlset(url("/", "2026-11-28T10:00:00Z"), url("/blog/new-model", "2026-11-28T10:00:00Z")),
        urlset(),
        # An error page sent as a 200.
        "<!DOCTYPE html><html><head><title>Lab One</title></head><body><p>Something went wrong<br></p></body></html>",
    ],
)
def test_a_sitemap_with_nothing_under_the_paths_fails_and_is_kept(db, dsn, body):
    sitemap_channel(db)
    net = Net()
    net.put(SITEMAP, body, type="application/xml")
    pages(net, "/blog/new-model")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "found nothing" in poll["error"]
    assert bytes(poll["kept_page"]) == body.encode()
    assert keys(db) == []


def test_a_sitemap_with_nothing_changed_inside_the_window_is_not_a_failure(db, dsn):
    sitemap_channel(db)
    net = Net()
    net.put(SITEMAP, urlset(url("/news/old", "2026-06-01T10:00:00Z")), type="application/xml")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert polls(db) == [("ok", 0)]
    assert one(db, 'SELECT kept_page FROM "fetch"')["kept_page"] is None


def test_a_sitemap_channel_with_no_paths_reads_every_address_but_the_home_page(db, dsn):
    sitemap_channel(db, paths=None)
    net = Net()
    net.put(
        SITEMAP,
        urlset(url("/", "2026-11-28T10:00:00Z"), url("/updates", "2026-11-28T10:00:00Z"), url("/news/new-model")),
        type="application/xml",
    )
    pages(net, "/", "/updates", "/news/new-model")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://lab.example/news/new-model", "https://lab.example/updates"]
    assert net.asked("https://lab.example/") == 0


def test_a_second_poll_reads_only_the_new_address(db, dsn):
    sitemap_channel(db)
    net, clock = Net(), Clock(NOON)
    pages(net, "/news/first", "/news/second")
    net.put(SITEMAP, urlset(url("/news/first", "2026-11-28T10:00:00Z")), type="application/xml")
    run(dsn, Settings(), transport=net.transport, clock=clock)

    # The first article was edited and a second one came out.
    net.put(
        SITEMAP,
        urlset(url("/news/first", "2026-11-29T15:00:00Z"), url("/news/second", "2026-11-30T08:00:00Z")),
        type="application/xml",
    )
    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert polls(db) == [("ok", 1), ("ok", 1)]
    assert net.asked(SITEMAP) == 2
    assert net.asked("https://lab.example/news/first") == 1
    marks = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert {m["key"]: m["first_poll"] for m in marks} == {
        "https://lab.example/news/first": True,
        "https://lab.example/news/second": False,
    }


def test_a_sitemap_an_index_names_that_can_not_be_read_fails_the_poll(db, dsn):
    sitemap_channel(db)
    net = Net()
    net.put(
        SITEMAP,
        sitemap_index(("https://lab.example/sitemap-news.xml", "2026-11-28T10:00:00Z")),
        type="application/xml",
    )

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "404 from https://lab.example/sitemap-news.xml" in poll["error"]


OLD = '<meta property="article:published_time" content="2024-01-10T09:00:00+00:00">'


def test_an_old_article_that_a_sitemap_starts_to_list_with_a_new_date_is_not_news(db, dsn):
    sitemap_channel(db)
    net, clock = Net(), Clock(NOON)
    pages(net, "/news/new-model")
    net.put("https://lab.example/news/from-2024", article("from-2024", head=OLD))
    net.put(SITEMAP, urlset(url("/news/new-model", "2026-11-28T10:00:00.000Z")), type="application/xml")
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert keys(db) == ["https://lab.example/news/new-model"]

    # The site puts an old article into its sitemap, dated today.
    net.put(SITEMAP, urlset(url("/news/new-model", "2026-11-30T10:00:00.000Z"), url("/news/from-2024", "2026-11-30T10:00:00.000Z")), type="application/xml")
    for _ in range(2):
        clock.forward(days=1)
        run(dsn, Settings(), transport=net.transport, clock=clock)

    # The page says it is from 2024, so it is not stored, and it is read once to learn that.
    assert keys(db) == ["https://lab.example/news/new-model"]
    assert net.asked("https://lab.example/news/from-2024") == 1
    assert polls(db) == [("ok", 1), ("ok", 0), ("ok", 0)]


def test_a_first_poll_does_not_store_a_page_that_states_a_date_before_its_reach(db, dsn):
    sitemap_channel(db)
    net = Net()
    # The sitemap gives no dates at all.
    net.put("https://lab.example/news/from-2024", article("from-2024", head=OLD))
    pages(net, "/news/new-model")
    net.put("https://lab.example/news/undated", article("undated"))
    net.put(SITEMAP, urlset(url("/news/from-2024"), url("/news/new-model"), url("/news/undated")), type="application/xml")

    run(dsn, Settings(first_poll_days=30), transport=net.transport, clock=Clock(NOON))

    # A page that states no date can't be placed, so it is kept.
    assert keys(db) == ["https://lab.example/news/new-model", "https://lab.example/news/undated"]


def test_a_sitemap_address_that_can_not_be_read_as_one_is_left_out(db, dsn):
    sitemap_channel(db)
    net = Net()
    pages(net, "/news/new-model")
    broken = "<url>\n<loc>https://lab.example:80a/news/typo</loc>\n<lastmod>2026-11-28T10:00:00.000Z</lastmod>\n</url>\n"
    net.put(SITEMAP, urlset(broken, url("/news/new-model", "2026-11-28T10:00:00.000Z")), type="application/xml")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://lab.example/news/new-model"]
    assert polls(db) == [("ok", 1)]


def test_an_address_the_sitemap_listed_before_is_not_new_when_its_date_moves(db, dsn):
    sitemap_channel(db)
    net, clock = Net(), Clock(NOON)
    pages(net, "/news/new", "/news/newer")
    # An old page that states no date of its own, last changed long before the first poll's reach.
    pages(net, "/news/old-undated", head="")
    net.put(SITEMAP, urlset(url("/news/new", "2026-11-28"), url("/news/old-undated", "2025-03-01")), type="application/xml")
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == ["https://lab.example/news/new"]

    # The site writes today's date on every address, and adds one. Only the new address is news.
    net.put(
        SITEMAP,
        urlset(url("/news/new", "2026-11-30"), url("/news/old-undated", "2026-11-30"), url("/news/newer", "2026-11-30")),
        type="application/xml",
    )
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert keys(db) == ["https://lab.example/news/new", "https://lab.example/news/newer"]
    assert net.asked("https://lab.example/news/old-undated") == 0


def test_an_article_that_waits_is_still_read_though_the_sitemap_listed_it_before(db, dsn):
    sitemap_channel(db)
    net, clock = Net(), Clock(NOON)
    pages(net, "/news/fine")
    net.put("https://lab.example/news/slow", status=500)
    net.put(SITEMAP, urlset(url("/news/fine", "2026-11-28"), url("/news/slow", "2026-11-28")), type="application/xml")
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == ["https://lab.example/news/fine"]

    pages(net, "/news/slow")
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert keys(db) == ["https://lab.example/news/fine", "https://lab.example/news/slow"]


def test_a_path_that_counts_is_a_folder_and_not_the_start_of_a_longer_name(db, dsn):
    sitemap_channel(db, paths=("/news",))
    net = Net()
    pages(net, "/news/new-model", "/newsletter/signup", "/newsroom-archive/old")
    net.put(
        SITEMAP,
        urlset(url("/news/new-model", "2026-11-28"), url("/newsletter/signup", "2026-11-28"), url("/newsroom-archive/old", "2026-11-28")),
        type="application/xml",
    )

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://lab.example/news/new-model"]


def test_an_address_that_dropped_out_of_the_sitemap_for_a_day_is_not_new_when_it_comes_back(db, dsn):
    sitemap_channel(db)
    net, clock = Net(), Clock(NOON)
    pages(net, "/news/new")
    pages(net, "/news/old-undated", head="")
    net.put(SITEMAP, urlset(url("/news/new", "2026-11-28"), url("/news/old-undated", "2025-03-01")), type="application/xml")
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # One day the sitemap leaves the old page out. The next day it is back, dated today.
    for listed in (
        [url("/news/new", "2026-11-28")],
        [url("/news/new", "2026-11-28"), url("/news/old-undated", "2026-12-01")],
    ):
        net.put(SITEMAP, urlset(*listed), type="application/xml")
        clock.forward(days=1)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert keys(db) == ["https://lab.example/news/new"]
    assert net.asked("https://lab.example/news/old-undated") == 0


# The window of a made-up case.
SEPTEMBER = (datetime(2026, 9, 1, tzinfo=UTC), datetime(2026, 9, 14, 13, 30, tzinfo=UTC))


def test_a_poll_for_a_case_takes_what_changed_inside_its_window_though_the_sitemap_listed_it_before(db, dsn):
    channel = sitemap_channel(db)
    net, clock = Net(), Clock(NOON)
    week = Settings(first_poll_days=7, retry_waits_seconds=[])
    pages(net, "/news/new", head='<meta property="article:published_time" content="2026-11-27T10:00:00+00:00">')
    pages(net, "/news/september", head='<meta property="article:published_time" content="2026-09-10T15:00:00+00:00">')
    net.put(SITEMAP, urlset(url("/news/new", "2026-11-28"), url("/news/september", "2026-09-10T15:30:00Z")), type="application/xml")
    # The regular first poll reaches back a week, and remembers both addresses.
    run(dsn, week, transport=net.transport, clock=clock)
    assert keys(db) == ["https://lab.example/news/new"]
    remembered = one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"]

    add_case(db, 2, *SEPTEMBER, (channel, "https://lab.example/news/september"))
    clock.forward(hours=1)
    run(dsn, week, transport=net.transport, clock=clock, case=2)

    # The page from September is inside the case's window, so it is read and stored, as found on a first poll.
    assert keys(db) == ["https://lab.example/news/new", "https://lab.example/news/september"]
    september = one(db, "SELECT i.published_at, s.first_poll FROM item i JOIN sighting s ON s.item_id = i.id WHERE i.key LIKE %s", "%september")
    assert (september["published_at"], september["first_poll"]) == (datetime(2026, 9, 10, 15, 0, tzinfo=UTC), True)
    # What the channel remembers for its regular polls is as it was.
    assert one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"] == remembered


def test_a_poll_for_a_case_reads_a_page_that_a_regular_poll_judged_too_old(db, dsn):
    channel = sitemap_channel(db)
    net, clock = Net(), Clock(NOON)
    week = Settings(first_poll_days=7, retry_waits_seconds=[])
    # The page was changed last week, and states that it is from September.
    pages(net, "/news/september", head='<meta property="article:published_time" content="2026-09-10T15:00:00+00:00">')
    pages(net, "/news/new", head='<meta property="article:published_time" content="2026-11-27T10:00:00+00:00">')
    net.put(SITEMAP, urlset(url("/news/new", "2026-11-28"), url("/news/september", "2026-11-27T12:00:00Z")), type="application/xml")
    run(dsn, week, transport=net.transport, clock=clock)
    # The regular poll read it, found it older than its week, and remembers not to read it again.
    assert keys(db) == ["https://lab.example/news/new"]
    assert one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"]["old"] == ["https://lab.example/news/september"]

    add_case(db, 2, *SEPTEMBER, (channel, "https://lab.example/news/september"))
    clock.forward(hours=1)
    run(dsn, week, transport=net.transport, clock=clock, case=2)

    # For a window that starts in September it is not too old.
    assert keys(db) == ["https://lab.example/news/new", "https://lab.example/news/september"]


def test_a_path_ending_in_a_star_is_the_start_of_a_name(db, dsn):
    # A lab's model pages sit at the top of its site, as /model-seven-launch, beside its other pages.
    sitemap_channel(db, paths=("/news/", "/model-*"))
    net = Net()
    pages(net, "/news/new-model", "/model-seven-launch", "/model-eight-launch", "/models", "/pricing", "/model-seven-launch/faq")
    net.put(
        SITEMAP,
        urlset(*(url(path, "2026-11-28") for path in
                 ("/news/new-model", "/model-seven-launch", "/model-eight-launch", "/models", "/pricing",
                  "/model-seven-launch/faq"))),
        type="application/xml",
    )

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    # Only the top level: a page below one of them is not a name that starts so.
    assert keys(db) == [
        "https://lab.example/model-eight-launch",
        "https://lab.example/model-seven-launch",
        "https://lab.example/news/new-model",
    ]
