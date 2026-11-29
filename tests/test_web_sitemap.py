"""A web channel read by its sitemap: the new addresses under the paths that count."""

from datetime import datetime
from xml.sax.saxutils import escape

import pytest

from labrador.run import run
from labrador.settings import Settings
from tests.made_up import NOON, PARAGRAPHS, UTC, Clock, Net, add_web_channel, article, keys, one, polls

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


def pages(net, *paths):
    """An article page at each path, each giving its own published date."""
    for path in paths:
        net.put("https://lab.example" + path, article(path.strip("/").rsplit("/", 1)[-1], head=PUBLISHED))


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
        ),
        type="application/xml",
    )
    pages(net, "/news/new-model", "/research/paper/", "/careers", "/newsroom/press-kit", "/news/", "/research")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://lab.example/news/new-model", "https://lab.example/research/paper"]
    for path in ("/", "/careers", "/newsroom/press-kit", "/news/", "/research"):
        assert net.asked("https://lab.example" + path) == 0, path
    item = one(db, "SELECT * FROM item WHERE key = %s", "https://lab.example/news/new-model")
    assert item["address"] == "https://lab.example/news/new-model"
    assert item["title"] == "new-model"
    for paragraph in PARAGRAPHS:
        assert paragraph in item["text"]
    assert (item["published_at"], item["published_date_only"]) == (datetime(2026, 11, 18, tzinfo=UTC), True)
    assert item["record"] == {
        "sitemap": {"loc": "https://lab.example/news/new-model", "lastmod": "2026-11-28T10:00:00.000Z"}
    }
    assert polls(db) == [("ok", 2)]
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
    pages(net, "/news/two-days", "/news/date-only", "/news/ten-days", "/news/no-date")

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
        sitemap_index(
            ("https://lab.example/sitemap-pages.xml", "2026-11-28T10:00:00Z"),
            ("https://lab.example/sitemap-news.xml", "2026-11-28T10:00:00Z"),
        ),
        type="application/xml",
    )
    net.put("https://lab.example/sitemap-pages.xml", urlset(url("/research/paper")), type="application/xml")
    pages(net, "/research/paper")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "404 from https://lab.example/sitemap-news.xml" in poll["error"]
