"""The evaluation: the numbers a person reads, from made-up rows and made-up feeds."""

from datetime import timedelta

from labrador.evaluate import report
from labrador.run import run
from labrador.seed import known
from labrador.settings import ReadEvery, Settings
from tests.made_up import FEED, NOON, ONE_TRY, Clock, Net, add_channel, add_web_channel, count, lab, post, rss


def section(text, title):
    """The lines of the section that starts with title, up to the next blank line."""
    return next((block for block in text.split("\n\n") if block.startswith(title)), "").splitlines()


KNOWN_ITEMS = """list,event,title,date,primary_address,other_addresses
investment,1,Lab One opens an office,2026-11-20,https://lab.example/news/office,
investment,2,"Lab One raises money, again",2026-11-02,https://news.example/lab-one-raises,https://lab.example/news/funding https://x.example/LabOne/status/1
investment,3,Lab One hires a chief scientist,2026-11-25,https://Lab.Example/news/hires/?utm_source=list#top,
engineering,E1,Lab One ships a coding tool,,,
engineering,E2,Lab One opens its API,2026-11-25,https://docs.lab.example/api,https://news.example/lab-one-api
engineering,E3,Lab One wins a prize,2026-07-01,https://lab.example/news/prize,
"""


def test_known_events_found_with_the_right_date_and_what_the_data_shows_for_each_miss(db, dsn, seed_folder):
    add_web_channel(db, FEED)
    # A channel that is paused reads nothing, so it does not count.
    paused = add_web_channel(db, "https://news.example/feed.xml", org="News")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    net = Net()
    lab(
        net,
        post(net, "/news/office", "Lab One opens an office", "Fri, 20 Nov 2026 09:30:00 GMT"),
        post(net, "/news/funding", "Lab One raises money", "Tue, 03 Nov 2026 08:00:00 GMT"),
        post(net, "/news/hires", "Lab One hires", "Wed, 25 Nov 2026 16:00:00 GMT"),
    )
    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))
    (seed_folder / "known_items.csv").write_text(KNOWN_ITEMS)
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=net.transport)

    assert section(text, "Known events found") == [
        "Known events found: 3 of 6, 2 with the right published date",
        "  Whether we catch what we know matters. Every miss gets a reason.",
        "  Missed:",
        '    engineering E1, no date, "Lab One ships a coding tool". The list gives no address.',
        '    engineering E2, 2026-11-25, "Lab One opens its API". Channels that are on: none on docs.lab.example,'
        " none on news.example. Inside the first-poll window, which reaches back to 2026-08-31.",
        '    engineering E3, 2026-07-01, "Lab One wins a prize". Channels that are on: 1 on lab.example.'
        " Older than the first-poll window, which reaches back to 2026-08-31.",
        "  Found with another published date:",
        '    investment 2, 2026-11-02, "Lab One raises money, again". Stored as published 2026-11-03.',
    ]


def test_each_feed_is_read_now_and_its_entries_of_the_last_48_hours_are_counted_against_those_stored(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    stored = post(net, "/news/stored", "Stored", "Sun, 29 Nov 2026 02:00:00 GMT")
    old = post(net, "/news/old", "Older than 48 hours", "Thu, 26 Nov 2026 12:00:00 GMT")
    lab(net, stored, old)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    # Channels added after the run: a feed that is gone, one its site's robots rules close,
    # and two that are not read now.
    add_web_channel(db, "https://other.example/feed.xml", org="Other")
    add_web_channel(db, "https://closed.example/feed.xml", org="Closed")
    net.put("https://closed.example/robots.txt", "User-agent: *\nDisallow: /\n", type="text/plain")
    paused = add_web_channel(db, "https://paused.example/feed.xml", org="Paused")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    add_web_channel(db, "https://lab.example/sitemap.xml", via="sitemap")
    before = [count(db, table) for table in ("item", "sighting", "fetch", "run", "channel")]
    # Three hours later the feed lists one it did not list before, one published since the
    # poll, and one with no date.
    clock.forward(hours=3)
    lab(
        net,
        stored,
        old,
        post(net, "/news/late", "Listed late", "Sat, 28 Nov 2026 06:00:00 GMT"),
        post(net, "/news/since", "Since the poll", "Sun, 29 Nov 2026 13:00:00 GMT"),
        post(net, "/news/undated", "No date", None),
    )

    text = report(dsn, Settings(), clock=clock, transport=net.transport)

    assert section(text, "Feeds over the last") == [
        "Feeds over the last 48 hours: 3 entries published, 1 stored",
        "  Gaps. Any difference is a bug.",
        "  https://lab.example/feed.xml: 3 published, 1 stored",
        "    Missing https://lab.example/news/late, published 2026-11-28 06:00 UTC",
        "    Missing https://lab.example/news/since, published 2026-11-29 13:00 UTC, after the last poll that worked",
        "  https://other.example/feed.xml: could not be read. 404 from https://other.example/feed.xml",
        "  https://closed.example/feed.xml: could not be read."
        " robots.txt of closed.example does not allow https://closed.example/feed.xml",
    ]
    assert net.asked("https://closed.example/feed.xml") == 0
    assert net.asked("https://paused.example/feed.xml") == 0
    assert net.asked("https://lab.example/sitemap.xml") == 0
    # The articles are not read, and nothing is written.
    assert net.asked("https://lab.example/news/late") == 0
    assert [count(db, table) for table in ("item", "sighting", "fetch", "run", "channel")] == before

    # The 48 hours is a setting.
    text = report(dsn, Settings(evaluate_feed_hours=24), clock=clock, transport=net.transport)
    assert "Feeds over the last 24 hours: 2 entries published, 1 stored" in text


def test_items_a_later_poll_added_though_they_were_published_before_the_poll_before_it_are_listed(db, dsn):
    add_web_channel(db, FEED)
    research = "https://lab.example/research/feed.xml"
    add_web_channel(db, research)
    net, clock = Net(), Clock(NOON)
    first = post(net, "/news/first", "On the first poll", "Sun, 29 Nov 2026 02:00:00 GMT")
    lab(net, first)
    paper = post(net, "/research/paper", "A paper", "Sun, 29 Nov 2026 01:00:00 GMT")
    net.put(research, rss(paper), type="application/rss+xml")
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # A day later the feed lists one published before the first poll, and one after it.
    # The research feed fails.
    clock.forward(days=1)
    lab(
        net,
        first,
        post(net, "/news/before", "Before the first poll", "Fri, 27 Nov 2026 12:00:00 GMT"),
        post(net, "/news/after", "After the first poll", "Sun, 29 Nov 2026 17:00:00 GMT"),
    )
    net.put(research, status=500)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # An hour later the research feed works again, with one published before the poll that
    # failed. That poll read nothing, so the item is not a second find.
    clock.forward(hours=1)
    net.put(
        research,
        rss(paper, post(net, "/research/second", "A second paper", "Mon, 30 Nov 2026 08:00:00 GMT")),
        type="application/rss+xml",
    )
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    assert section(report(dsn, ONE_TRY, clock=clock, transport=net.transport), "Items added by a second poll") == [
        "Items added by a second poll of the same window: 1",
        "  Duplicates. Anything above zero is a bug.",
        "    web https://lab.example/feed.xml: https://lab.example/news/before, published 2026-11-27 12:00 UTC,"
        " first seen 2026-11-30 12:00 UTC. The last poll before it that worked started 2026-11-29 12:00 UTC.",
    ]


def stored(db, channel, key, published, *, first_poll=False, date_only=False, text="Made-up text."):
    """An item a poll of the channel stored at noon, with the poll's sighting of it."""
    item = db.execute(
        "INSERT INTO item (key, address, text, published_at, published_date_only, first_seen_at, record)"
        " VALUES (%s, %s, %s, %s, %s, %s, '{}') RETURNING id",
        (key, key, text, published, date_only, NOON),
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, %s)",
        (item, channel, NOON, first_poll),
    )
    return item


def hours(n):
    return NOON - timedelta(hours=n)


def test_the_gap_from_published_to_first_seen_on_live_items_for_each_connector(db, dsn):
    feed = add_web_channel(db, FEED)
    github = add_channel(db, "github", "org/lab-one")
    for n in (2, 4, 30):
        stored(db, feed, f"https://lab.example/news/{n}", hours(n))
    # Not live: found on a first poll, a date with no time, and no published time.
    old = stored(db, feed, "https://lab.example/news/old", hours(500), first_poll=True)
    stored(db, feed, "https://lab.example/news/dated", hours(100), date_only=True)
    stored(db, feed, "https://lab.example/news/undated", None)
    # A later live poll of another channel that finds the old item does not make it live.
    other = add_web_channel(db, "https://lab.example/research/feed.xml")
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)",
        (old, other, NOON + timedelta(days=1)),
    )
    for n in (30, 40):
        stored(db, github, f"gh:release:lab-one/tool@v{n}", hours(n))

    # No feed answers. The gaps come from the database alone.
    net = Net()
    assert section(report(dsn, Settings(), clock=Clock(NOON), transport=net.transport), "Gap from published") == [
        "Gap from published to first seen, on live items",
        "  How late we are. A median over one read interval gets looked at.",
        "  web: 3 items, median 4.0 hours, largest 30.0 hours",
        "  page: no live items",
        "  openalex: no live items",
        "  github: 2 items, median 35.0 hours, largest 40.0 hours. The median is over the read interval of 24.0 hours",
        "  huggingface: no live items",
    ]
    # The read interval is a setting of each connector.
    longer = Settings(read_every_days=ReadEvery(github=2))
    assert "  github: 2 items, median 35.0 hours, largest 40.0 hours" in report(
        dsn, longer, clock=Clock(NOON), transport=net.transport
    ).splitlines()


def test_the_share_of_polls_that_failed_for_each_connector(db, dsn):
    feed = add_web_channel(db, FEED)
    github = add_channel(db, "github", "org/lab-one")
    # A poll whose key was refused did not work either.
    for channel, status in [(feed, "ok"), (feed, "failed"), (feed, "ok"), (feed, "ok"), (github, "refused"), (github, "ok")]:
        db.execute(
            'INSERT INTO "fetch" (channel_id, started_at, ended_at, status) VALUES (%s, %s, %s, %s)',
            (channel, NOON, NOON, status),
        )

    assert section(report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport), "Polls that failed") == [
        "Polls that failed",
        "  Health. A connector that fails often gets looked at.",
        "  web: 1 of 4 (25.0%)",
        "  page: no polls",
        "  openalex: no polls",
        "  github: 1 of 2 (50.0%)",
        "  huggingface: no polls",
    ]


def test_items_with_no_text_and_items_with_no_published_time_for_each_connector(db, dsn):
    feed = add_web_channel(db, FEED)
    github = add_channel(db, "github", "org/lab-one")
    stored(db, feed, "https://lab.example/news/whole", hours(1))
    no_text = stored(db, feed, "https://lab.example/news/no-text", hours(1), text=None)
    stored(db, feed, "https://lab.example/news/neither", None, text=None)
    stored(db, feed, "https://lab.example/news/no-time", None)
    # An item two channels found is counted once.
    other = add_web_channel(db, "https://lab.example/research/feed.xml")
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)",
        (no_text, other, NOON),
    )
    stored(db, github, "gh:repo:lab-one/tool", hours(1), text=None)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Items with no text") == [
        "Items with no text, and items with no published time",
        "  How well the parsers read.",
        "  web: 4 items, 2 with no text, 2 with no published time",
        "  page: no items",
        "  openalex: no items",
        "  github: 1 item, 1 with no text, 0 with no published time",
        "  huggingface: no items",
    ]


def test_a_known_event_is_found_under_the_key_its_connector_gives_and_on_a_watched_page(db, dsn, seed_folder):
    papers = add_channel(db, "openalex", "I123")
    pages = add_channel(db, "page", "https://lab.example/docs/release-notes")
    stored(db, papers, "arxiv:2611.00002", hours(30), date_only=True)
    # A watched page's item is keyed by the page and the time we saw the change, and has no published time.
    stored(db, pages, "https://lab.example/docs/release-notes#2026-11-28T12:00:00Z", None)
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "engineering,E1,Lab One writes a paper,2026-11-28,https://arxiv.org/abs/2611.00002v2,\n"
        "engineering,E2,Lab One changes its API,2026-11-28,https://lab.example/docs/release-notes,\n"
    )
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Known events found")[0] == "Known events found: 2 of 2, 1 with the right published date"
