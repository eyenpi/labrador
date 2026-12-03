"""A web channel read by a small parser for its listing page: the articles the page links to."""

from datetime import datetime

import pytest

from labrador.fetch.run import run
from labrador.core.settings import Settings
from tests.made_up import NOON, ONE_TRY, UTC, Clock, Net, add_web_channel, article, keys, one, polls

# A page's own published date, as a page states it.
PUBLISHED = '<meta property="article:published_time" content="2026-11-18T14:05:00+00:00">'


def card(slug):
    """A card that is one link holding its date, title and summary."""
    return (
        f'<a class="card" href="/blog/{slug}"><img src="/images/{slug}.png" alt="">'
        f"<div>Nov 27</div><div>{slug}</div><p>Short summary.</p><div>Models</div></a>"
    )


def wide_card(slug):
    """A card with a link on its picture and another on its title, and its date beside them."""
    address = f"https://lab.example/blog/{slug}/"
    return (
        f'<div class="card"><a href="{address}"><img src="/images/{slug}.png" alt=""></a>'
        f'<div>Research</div><a href="{address}">{slug}</a><div>November 20, 2026</div></div>'
    )


def listing(*cards):
    """Lab One's blog: a menu, topics, the newest posts, the cards and a link to the next page."""
    return (
        "<!DOCTYPE html><html><head><title>Blog | Lab One</title>"
        '<link rel="alternate" type="application/rss+xml" href="/rss.xml"></head><body>'
        '<nav><a href="/">Lab One</a> <a href="/blog">Blog</a> <a href="/careers">Careers</a></nav>'
        '<aside><h3>Topics</h3><a href="/blog/topic/models">Models</a>'
        '<h3>Recent</h3><a href="/blog/new-model">new-model</a></aside>'
        "<main>" + "".join(cards) + "</main>"
        '<a href="https://lab.example/blog/?page=2">Next page</a>'
        '<a href="https://partner.example/blog/our-work">Our work with Lab One</a>'
        '<a href="/blog/new-model#comments">Comments</a>'
        "</body></html>"
    )


def pages(net, *slugs):
    """An article page for each slug, each giving its own published date."""
    for slug in slugs:
        for address in (f"https://lab.example/blog/{slug}", f"https://lab.example/blog/{slug}/"):
            net.put(address, article(slug, head=PUBLISHED))


@pytest.mark.parametrize("address", ["https://lab.example/blog", "https://lab.example/blog/"])
def test_the_articles_a_listing_page_links_to_become_items(db, dsn, address):
    add_web_channel(db, address, via="listing")
    net = Net()
    net.put(address, listing(card("new-model"), wide_card("fine-post")))
    pages(net, "new-model", "fine-post", "topic/models", "our-work")
    net.put("https://partner.example/blog/our-work", article("our-work"))

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://lab.example/blog/fine-post", "https://lab.example/blog/new-model"]
    assert polls(db) == [("ok", 2)]
    # Linked four times, read once.
    assert net.asked("https://lab.example/blog/new-model") == 1
    for other in (
        "https://lab.example/blog/topic/models",
        "https://lab.example/careers",
        "https://lab.example/blog/?page=2",
        "https://partner.example/blog/our-work",
    ):
        assert net.asked(other) == 0, other
    item = one(db, "SELECT * FROM item WHERE key = %s", "https://lab.example/blog/new-model")
    assert item["address"] == "https://lab.example/blog/new-model"
    assert item["title"] == "new-model"
    # The page states its time, so the time is kept.
    assert (item["published_at"], item["published_date_only"]) == (datetime(2026, 11, 18, 14, 5, tzinfo=UTC), False)
    # The links as they came. The card's own words hold the only date some listings give.
    assert {"href": "/blog/new-model", "text": "Nov 27 new-model Short summary. Models"} in item["record"]["listing"]
    wide = one(db, "SELECT address, record FROM item WHERE key = %s", "https://lab.example/blog/fine-post")
    assert wide["address"] == "https://lab.example/blog/fine-post/"
    assert {"href": "https://lab.example/blog/fine-post/", "text": "fine-post"} in wide["record"]["listing"]


@pytest.mark.parametrize(
    "body",
    [
        # The list is built by scripts that a plain request does not run.
        '<!DOCTYPE html><html><head><title>Blog | Lab One</title></head><body><div id="root"></div>'
        '<script>window.__DATA__ = {"posts": [{"slug": "new-model"}]}</script></body></html>',
        # Links, and none to an article.
        '<!DOCTYPE html><html><body><nav><a href="/">Lab One</a> <a href="/blog">Blog</a></nav>'
        '<a href="/blog/topic/models">Models</a><a href="https://lab.example/blog/?page=2">Next page</a>'
        '<a href="https://partner.example/blog/our-work">Our work with Lab One</a></body></html>',
    ],
)
def test_a_listing_page_that_links_to_no_article_fails_and_is_kept(db, dsn, body):
    add_web_channel(db, "https://lab.example/blog", via="listing")
    net = Net()
    net.put("https://lab.example/blog", body)
    pages(net, "new-model")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT * FROM "fetch"')
    assert poll["status"] == "failed" and "found nothing" in poll["error"]
    assert bytes(poll["kept_page"]) == body.encode()


def test_a_second_poll_reads_only_the_article_the_page_added(db, dsn):
    add_web_channel(db, "https://lab.example/blog", via="listing")
    net, clock = Net(), Clock(NOON)
    pages(net, "new-model", "fine-post", "newest")
    net.put("https://lab.example/blog", listing(card("new-model"), card("fine-post")))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    # A new post on top, and the page now writes its links with a last slash.
    net.put("https://lab.example/blog", listing(wide_card("newest"), wide_card("new-model"), wide_card("fine-post")))
    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert polls(db) == [("ok", 2), ("ok", 1)]
    assert net.asked("https://lab.example/blog/new-model/") == 0
    marks = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert {m["key"]: m["first_poll"] for m in marks} == {
        "https://lab.example/blog/new-model": True,
        "https://lab.example/blog/fine-post": True,
        "https://lab.example/blog/newest": False,
    }


def test_a_link_that_can_not_be_read_as_an_address_is_left_out(db, dsn):
    add_web_channel(db, "https://lab.example/blog", via="listing")
    net = Net()
    broken = '<a class="card" href="https://lab.example:{{port}}/blog/typo"><div>typo</div></a>'
    net.put("https://lab.example/blog", listing(broken, card("new-model")))
    pages(net, "new-model")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://lab.example/blog/new-model"]
    assert polls(db) == [("ok", 1)]


def test_a_listing_at_the_top_of_a_site_does_not_take_itself_or_its_next_page(db, dsn):
    top = "https://blog.lab.example/"
    add_web_channel(db, top, via="listing")
    net = Net()
    net.put(
        top,
        "<!DOCTYPE html><html><body>"
        '<a href="/">Home</a> <a href="/?page=2">Older posts</a> <a href="/a-post">A post</a>'
        "</body></html>",
    )
    net.put("https://blog.lab.example/a-post", article("a-post", head=PUBLISHED))

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["https://blog.lab.example/a-post"]
    assert net.asked("https://blog.lab.example/?page=2") == 0


def test_after_the_first_poll_an_old_post_the_page_starts_to_link_to_is_not_news(db, dsn):
    add_web_channel(db, "https://lab.example/blog", via="listing")
    net, clock = Net(), Clock(NOON)
    week = Settings(first_poll_days=7, retry_waits_seconds=[])
    pages(net, "new-model")
    net.put("https://lab.example/blog", listing(card("new-model")))
    # The first poll takes what the page lists, whatever its age.
    run(dsn, week, transport=net.transport, clock=clock)
    assert keys(db) == ["https://lab.example/blog/new-model"]

    # The page adds a link to a favourite from 2024, and a post from today.
    from_2024 = '<meta property="article:published_time" content="2024-01-10T09:00:00+00:00">'
    today = '<meta property="article:published_time" content="2026-11-30T09:00:00+00:00">'
    net.put("https://lab.example/blog/favourite", article("favourite", head=from_2024))
    net.put("https://lab.example/blog/today", article("today", head=today))
    net.put("https://lab.example/blog", listing(card("today"), card("new-model"), card("favourite")))
    for _ in range(2):
        clock.forward(days=1)
        run(dsn, week, transport=net.transport, clock=clock)

    assert keys(db) == ["https://lab.example/blog/new-model", "https://lab.example/blog/today"]
    # The old post is read once, to learn its date.
    assert net.asked("https://lab.example/blog/favourite") == 1
