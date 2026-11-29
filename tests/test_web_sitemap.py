"""A web channel read by its sitemap: the new addresses under the paths that count."""

from datetime import datetime
from xml.sax.saxutils import escape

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
