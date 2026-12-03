"""The evaluation: the numbers a person reads, from made-up rows and made-up feeds."""

from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from labrador.fetch.evaluate import report
from labrador.fetch.run import run
from labrador.register.seed import cases, known, seed
from labrador.core.settings import ReadEvery, Settings
from tests.made_up import FEED, HOURLY, NOON, ONE_TRY, Clock, Net, add_channel, add_web_channel, count, entry, lab, post, rss


def section(text, title):
    """The lines of the section that starts with title, up to the next blank line."""
    return next((block for block in text.split("\n\n") if block.startswith(title)), "").splitlines()


def stored(
    db, channel, key, published, *, first_poll=False, date_only=False, text="Made-up text.", seen=NOON, error=None, record=None
):
    """An item a poll of the channel stored, at noon unless seen says when, with the poll's sighting of it."""
    item = db.execute(
        "INSERT INTO item (key, address, text, published_at, published_date_only, first_seen_at, record, error)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (key, key, text, published, date_only, seen, Jsonb(record or {}), error),
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, %s)",
        (item, channel, seen, first_poll),
    )
    return item


def polled(db, channel, at, status="ok", cost=0):
    """A poll of the channel that started and ended at that time."""
    db.execute(
        'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, cost) VALUES (%s, %s, %s, %s, %s)',
        (channel, at, at, status, cost),
    )


def hours(n):
    return NOON - timedelta(hours=n)


def day(month, day_of_month, hour=0):
    return datetime(2026, month, day_of_month, hour, tzinfo=timezone.utc)


KNOWN_ITEMS = """list,event,title,date,primary_address,other_addresses
investment,1,Lab One opens an office,2026-11-20,https://lab.example/news/office,
investment,2,"Lab One raises money, again",2026-11-02,https://news.example/lab-one-raises,https://lab.example/news/funding https://x.example/LabOne/status/1
investment,3,Lab One hires a chief scientist,2026-11-25,https://Lab.Example/news/hires/?utm_source=list#top,
investment,4,Lab One opens a second office,,https://www.lab.example/news/office,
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
        post(net, "/news/funding", "Lab One raises money", "Thu, 05 Nov 2026 08:30:00 GMT"),
        # The evening of the 25th where it was written, and the 26th in UTC.
        post(net, "/news/hires", "Lab One hires", "Wed, 25 Nov 2026 17:00:00 -0800"),
    )
    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))
    (seed_folder / "known_items.csv").write_text(KNOWN_ITEMS)
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=net.transport)

    assert section(text, "Known events found") == [
        "Known events found: 4 of 7, 2 with the right published date",
        "  Whether we catch what we know matters. Every miss gets a reason.",
        "  A published time is right when it falls on the list's date in some time zone.",
        "  Missed:",
        '    engineering E1, no date, "Lab One ships a coding tool". The list gives no address.',
        '    engineering E2, 2026-11-25, "Lab One opens its API". Channels that are on: none on docs.lab.example,'
        " none on news.example. Inside the first-poll window, which reaches back to 2026-08-31"
        " from the first poll made here.",
        '    engineering E3, 2026-07-01, "Lab One wins a prize". Channels that are on: 1 on lab.example.'
        " Older than the first-poll window, which reaches back to 2026-08-31 from the first poll made here.",
        "  Found with another published date:",
        '    investment 2, 2026-11-02, "Lab One raises money, again". Stored as published 2026-11-05 08:30 UTC.',
        "  Found with no date to compare:",
        '    investment 4, no date, "Lab One opens a second office". The list gives no date.',
    ]


def test_each_feed_is_read_now_and_its_entries_of_the_last_48_hours_are_counted_against_those_stored(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    stored = post(net, "/news/stored", "Stored", "Sun, 29 Nov 2026 02:00:00 GMT")
    old = post(net, "/news/old", "Older than 48 hours", "Thu, 26 Nov 2026 12:00:00 GMT")
    # An article that could not be read waits for another try.
    waiting = post(net, "/news/waiting", "Waiting", "Sun, 29 Nov 2026 03:00:00 GMT")
    net.put("https://lab.example/news/waiting", status=500)
    lab(net, stored, old, waiting)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    # Channels added after the run: a feed no poll has read yet, a feed that is gone, one its
    # site's robots rules close, and two that are not read now.
    add_web_channel(db, "https://new.example/feed.xml", org="New")
    net.put(
        "https://new.example/feed.xml",
        rss(entry("https://new.example/a", "A", "Sun, 29 Nov 2026 01:00:00 GMT")),
        type="application/rss+xml",
    )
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
        waiting,
        post(net, "/news/late", "Listed late", "Sat, 28 Nov 2026 06:00:00 GMT"),
        post(net, "/news/since", "Since the poll", "Sun, 29 Nov 2026 13:00:00 GMT"),
        # A date with no time, on the day of the poll: the poll may have come before it.
        post(net, "/news/today", "Dated today", "2026-11-29"),
        post(net, "/news/undated", "No date", None),
    )

    text = report(dsn, ONE_TRY, clock=clock, transport=net.transport)

    assert section(text, "Feeds over the last") == [
        "Feeds over the last 48 hours: 3 entries published, 1 stored",
        "  Gaps. Any difference is a bug.",
        "  https://lab.example/feed.xml: 3 published, 1 stored",
        "    Missing https://lab.example/news/waiting, published 2026-11-29 03:00 UTC. It waits for another try",
        "    Missing https://lab.example/news/late, published 2026-11-28 06:00 UTC",
        "    Not counted: 2 published since the last poll that worked, 1 with no published time",
        "  https://new.example/feed.xml: no poll of it has worked yet, so its 1 entry is not counted",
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


def test_what_a_later_poll_added_though_the_poll_before_it_could_have_seen_it(db, dsn):
    news = add_web_channel(db, FEED)
    research = "https://lab.example/research/feed.xml"
    add_web_channel(db, research)
    blog = "https://lab.example/blog/feed.xml"
    add_web_channel(db, blog)
    net, clock = Net(), Clock(NOON)
    first = post(net, "/news/first", "On the first poll", "Sun, 29 Nov 2026 02:00:00 GMT")
    lab(net, first)
    paper = post(net, "/research/paper", "A paper", "Sun, 29 Nov 2026 01:00:00 GMT")
    # An article the first poll can't read waits. It is still found on the first poll.
    slow = post(net, "/research/slow", "A slow paper", "Sun, 29 Nov 2026 00:30:00 GMT")
    net.put("https://lab.example/research/slow", status=500)
    net.put(research, rss(paper, slow), type="application/rss+xml")
    a = post(net, "/blog/a", "A", "Sat, 28 Nov 2026 10:00:00 GMT")
    net.put(blog, rss(a), type="application/rss+xml")
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # A day later the news feed lists one published before the first poll, and one after it.
    # The research feed fails. The blog lists two new articles, and one can't be read yet.
    clock.forward(days=1)
    lab(
        net,
        first,
        post(net, "/news/before", "Before the first poll", "Fri, 27 Nov 2026 11:30:00 GMT"),
        post(net, "/news/after", "After the first poll", "Sun, 29 Nov 2026 17:00:00 GMT"),
    )
    net.put(research, status=500)
    b = post(net, "/blog/b", "B", "Mon, 30 Nov 2026 09:00:00 GMT")
    net.put("https://lab.example/blog/b", status=500)
    c = post(net, "/blog/c", "C", "Mon, 30 Nov 2026 10:00:00 GMT")
    net.put(blog, rss(a, b, c), type="application/rss+xml")
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)

    # Another day later everything can be read. The research feed lists one more, published
    # before the poll that failed. That poll read nothing, so the item is not a second find.
    clock.forward(days=1)
    slow = post(net, "/research/slow", "A slow paper", "Sun, 29 Nov 2026 00:30:00 GMT")
    second = post(net, "/research/second", "A second paper", "Mon, 30 Nov 2026 08:00:00 GMT")
    net.put(research, rss(paper, slow, second), type="application/rss+xml")
    post(net, "/blog/b", "B")
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert count(db, "item") == 9

    # Three more channels, each with a first poll and a second one a day later.
    github = add_channel(db, "github", "org/lab-one")
    models = add_channel(db, "huggingface", "lab-one")
    papers = add_channel(db, "openalex", "I123")
    later = NOON + timedelta(days=1, minutes=1)
    for channel in (github, models, papers):
        polled(db, channel, NOON)
        polled(db, channel, later)
    # A release is dated by when it was published. The second poll should not have been the one to find it.
    stored(db, github, "gh:release:lab-one/tool@v1", hours(24), seen=later)
    # Dates that do not say when a poll could first see the thing: a repository and a model
    # made long before they were made public, a paper with a date and no time, and no date.
    stored(db, github, "gh:repo:lab-one/old", day(1, 15), seen=later)
    stored(db, models, "hf:lab-one/model-seven", day(7, 1), seen=later)
    stored(db, papers, "arxiv:2611.00009", day(11, 20), date_only=True, seen=later)
    stored(db, news, "https://lab.example/news/undated", None, seen=later)
    # One page stored under both of its hosts.
    stored(db, news, "https://www.lab.example/news/x", hours(1))
    stored(db, news, "https://lab.example/news/x", hours(1))

    assert section(report(dsn, ONE_TRY, clock=clock, transport=net.transport), "Items added by a second poll") == [
        "Items added by a second poll of the same window: 1",
        "  Duplicates. Anything above zero is a bug.",
        "  Channels that are on: 6. With no poll that worked yet: 0. With no second poll that worked yet: 0.",
        "  Every poll after a channel's first reads its window again. There have been 8.",
        "  Counted is what such a poll added though it was published before the last poll before it that worked started.",
        "    github org/lab-one: gh:release:lab-one/tool@v1, published 2026-11-28 12:00 UTC,"
        " first seen 2026-11-30 12:01 UTC. The last poll before it that worked started 2026-11-29 12:00 UTC.",
        "  Not counted, 1 item added after a poll that left things failing or waiting. That poll's note says how many:",
        "    web https://lab.example/blog/feed.xml: https://lab.example/blog/b, published 2026-11-30 09:00 UTC,"
        " first seen 2026-12-01 12:00 UTC. The last poll before it that worked started 2026-11-30 12:00 UTC."
        " Its note: 1 of 2 articles failed, the first: 500 from https://lab.example/blog/b, after 1 tries",
        # The news feed did not list it at the first poll, though it is dated before it.
        "  Not counted, 1 item its feed listed only after the date it carries:",
        "    web https://lab.example/feed.xml: https://lab.example/news/before, published 2026-11-27 11:30 UTC,"
        " first seen 2026-11-30 12:00 UTC. The last poll before it that worked started 2026-11-29 12:00 UTC.",
        "  Not counted either: an item whose date does not say when a poll could first see it. That is a date"
        " with no time, a repository or a model, which is dated by when it was made, and an item with no date.",
        "  Stored under two keys that differ only by www.: 1",
        "    https://www.lab.example/news/x and https://lab.example/news/x",
    ]


def test_with_no_second_poll_yet_the_number_of_second_finds_says_nothing(db, dsn):
    add_web_channel(db, FEED)
    # A feed that is gone: its one poll fails. A paused channel is not on.
    add_web_channel(db, "https://other.example/feed.xml", org="Other")
    paused = add_web_channel(db, "https://paused.example/feed.xml", org="Paused")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    net = Net()
    lab(net, post(net, "/news/first", "On the first poll", "Sun, 29 Nov 2026 02:00:00 GMT"))
    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert section(report(dsn, ONE_TRY, clock=Clock(NOON), transport=net.transport), "Items added by a second poll") == [
        "Items added by a second poll of the same window: 0",
        "  Duplicates. Anything above zero is a bug.",
        "  Channels that are on: 2. With no poll that worked yet: 1. With no second poll that worked yet: 2.",
        "  No channel has had a second poll that worked yet, so the zero says nothing so far.",
        "  Stored under two keys that differ only by www.: 0",
    ]


def test_the_gap_from_published_to_first_seen_on_live_items_for_each_connector(db, dsn):
    feed = add_web_channel(db, FEED)
    github = add_channel(db, "github", "org/lab-one")
    papers = add_channel(db, "openalex", "I123")
    pages = add_channel(db, "page", "https://lab.example/docs/release-notes")
    for n in (2, 4, 30):
        stored(db, feed, f"https://lab.example/news/{n}", hours(n))
    # Not live: found on a first poll.
    old = stored(db, feed, "https://lab.example/news/old", hours(500), first_poll=True)
    # A later live poll of another channel that finds the old item does not make it live.
    other = add_web_channel(db, "https://lab.example/research/feed.xml")
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)",
        (old, other, NOON + timedelta(days=1)),
    )
    # A date with no time is counted from the start of its day, and by itself.
    stored(db, feed, "https://lab.example/news/dated", day(11, 25), date_only=True)
    stored(db, feed, "https://lab.example/news/undated", None)
    for n in (30, 40):
        stored(db, github, f"gh:release:lab-one/tool@v{n}", hours(n))
    # A repository and a model are dated by when they were made, which says nothing of how late we are.
    stored(db, github, "gh:repo:lab-one/old", day(1, 15))
    models = add_channel(db, "huggingface", "lab-one")
    stored(db, models, "hf:lab-one/model-seven", day(10, 1))
    # A paper has a date and no time. A change to a watched page has no published time.
    stored(db, papers, "arxiv:2611.00001", day(11, 29), date_only=True)
    stored(db, papers, "arxiv:2611.00002", day(11, 28), date_only=True)
    stored(db, papers, "arxiv:2611.00003", day(11, 21), date_only=True)
    stored(db, pages, "https://lab.example/docs/release-notes#2026-11-29T12:00:00Z", None)

    # No feed answers. The gaps come from the database alone.
    net = Net()
    assert section(report(dsn, Settings(), clock=Clock(NOON), transport=net.transport), "Gap from published") == [
        "Gap from published to first seen, on live items",
        "  How late we are. A median over one read interval gets looked at.",
        "  web: 3 items, median 4.0 hours, largest 30.0 hours."
        " 1 item with a date and no time, from the start of that day median 108.0 hours,"
        " which is over the read interval of 24.0 hours, largest 108.0 hours. 1 item with no published time",
        "  page: 1 item with no published time",
        "  openalex: 3 items with a date and no time, from the start of that day median 36.0 hours,"
        " which is over the read interval of 24.0 hours, largest 204.0 hours",
        "  github: 2 items, median 35.0 hours, which is over the read interval of 24.0 hours, largest 40.0 hours."
        " 1 item dated by when it was made, not published",
        "  huggingface: 1 item dated by when it was made, not published",
    ]
    # The read interval is a setting of each connector.
    longer = Settings(read_every_days=ReadEvery(github=2))
    assert (
        "  github: 2 items, median 35.0 hours, largest 40.0 hours. 1 item dated by when it was made, not published"
        in report(dsn, longer, clock=Clock(NOON), transport=net.transport).splitlines()
    )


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
    # A page the parser got nothing from is stored with its listing's summary and the reason.
    stored(db, feed, "https://lab.example/news/summary", hours(1), text="Short summary.", error="no article text")
    stored(db, github, "gh:repo:lab-one/tool", hours(1), text=None)
    # A release with empty notes has no text either.
    stored(db, github, "gh:release:lab-one/tool@v1", hours(1), text="")

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Items with no text") == [
        "Items with no text, and items with no published time",
        "  How well the parsers read.",
        "  web: 5 items, 2 with no text, 1 with only its listing's summary, 2 with no published time",
        "  page: no items",
        "  openalex: no items",
        "  github: 2 items, 2 with no text, 0 with only its listing's summary, 0 with no published time",
        "  huggingface: no items",
    ]


def test_a_known_event_is_found_under_the_key_its_connector_gives(db, dsn, seed_folder):
    papers = add_channel(db, "openalex", "I123")
    models = add_channel(db, "huggingface", "lab-one")
    stored(db, papers, "arxiv:2611.00002", day(11, 28), date_only=True)
    stored(db, papers, "arxiv:2611.00003", day(11, 28), date_only=True)
    # Hugging Face and GitHub spell a name in their own case, and read an address in any.
    stored(db, models, "hf:Lab-One/Model-Seven", day(11, 28, 6))
    code = add_channel(db, "github", "org/lab-one")
    stored(db, code, "gh:repo:lab-one/tool", day(11, 20, 9))
    # A paper OpenAlex knows only by the DOI arXiv gave it is keyed by that DOI.
    stored(db, papers, "doi:10.48550/arxiv.2611.00005", day(11, 28), date_only=True)
    stored(db, add_web_channel(db, FEED), "https://lab.example/news/tool", day(11, 27, 9))
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "engineering,E1,Lab One writes a paper,2026-11-28,https://arxiv.org/abs/2611.00002v2,\n"
        # A date with no time is right only when it is the list's date.
        "engineering,E2,Lab One writes another paper,2026-11-27,https://arxiv.org/abs/2611.00003,\n"
        "engineering,E3,Lab One opens a model,2026-11-28,https://huggingface.co/lab-one/model-seven,\n"
        # The primary source decides, not a later address that happens to be spelled as stored.
        "engineering,E4,Lab One opens a tool,2026-11-20,https://github.com/Lab-One/Tool,https://lab.example/news/tool\n"
        "engineering,E5,Lab One writes a third paper,2026-11-28,https://arxiv.org/abs/2611.00005,\n"
    )
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Known events found") == [
        "Known events found: 5 of 5, 4 with the right published date",
        "  Whether we catch what we know matters. Every miss gets a reason.",
        "  A published time is right when it falls on the list's date in some time zone.",
        "  Found with another published date:",
        '    engineering E2, 2026-11-27, "Lab One writes another paper". Stored as published 2026-11-28.',
    ]


def test_a_known_event_on_a_watched_page_is_found_only_by_a_change_stored_since_its_date(db, dsn, seed_folder):
    notes = add_channel(db, "page", "https://lab.example/docs/release-notes")
    models = add_channel(db, "page", "https://lab.example/docs/models")
    feed = add_web_channel(db, FEED)
    # A watched page's item is keyed by the page and the time we saw the change, and has no
    # published time. The first poll stores the page as it stood.
    stored(db, notes, "https://lab.example/docs/release-notes#2026-11-01T12:00:00Z", None, first_poll=True, seen=day(11, 1, 12))
    stored(db, notes, "https://lab.example/docs/release-notes#2026-11-28T12:00:00Z", None, seen=day(11, 28, 12))
    stored(db, models, "https://lab.example/docs/models#2026-11-01T12:00:00Z", None, first_poll=True, seen=day(11, 1, 12))
    stored(db, feed, "https://lab.example/news/models", day(11, 27, 9))
    # A page first polled at one in the morning of the 11th, UTC, and changed three hours later.
    pricing = add_channel(db, "page", "https://lab.example/pricing")
    stored(db, pricing, "https://lab.example/pricing#2026-11-11T01:00:00Z", None, first_poll=True, seen=day(11, 11, 1))
    stored(db, pricing, "https://lab.example/pricing#2026-11-11T04:00:00Z", None, seen=day(11, 11, 4))
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "engineering,E1,Lab One changes its API,2026-11-28,https://lab.example/docs/release-notes,\n"
        "engineering,E2,Lab One adds a model,2026-11-20,https://lab.example/docs/models,\n"
        "engineering,E3,Lab One renames a model,2026-09-15,https://lab.example/docs/models,\n"
        # The article at its other address is the find, not the page as it stood on the first poll.
        "engineering,E4,Lab One retires a model,2026-11-27,https://lab.example/docs/models,https://lab.example/news/models\n"
        # A change stored before the event is not the event.
        "engineering,E5,Lab One changes its API again,2026-12-05,https://lab.example/docs/release-notes,\n"
        # Nor is a change that came long after it, or after an event from before the first poll.
        "engineering,E6,Lab One removes a model,2026-11-10,https://lab.example/docs/release-notes,\n"
        "engineering,E7,Lab One writes its first notes,2026-09-15,https://lab.example/docs/release-notes,\n"
        # The 10th had not ended everywhere when the page was first polled, so the change may be the event.
        "engineering,E8,Lab One changes its prices,2026-11-10,https://lab.example/pricing,\n"
        # With no date, no change can be told to be the event.
        "engineering,E9,Lab One changes its prices again,,https://lab.example/pricing,\n"
    )
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Known events found") == [
        "Known events found: 3 of 9, 1 with the right published date",
        "  Whether we catch what we know matters. Every miss gets a reason.",
        "  A published time is right when it falls on the list's date in some time zone.",
        "  Missed:",
        '    engineering E2, 2026-11-20, "Lab One adds a model". Its address is a watched page, first polled'
        " 2026-11-01. No change to it was stored on or after the event's date.",
        '    engineering E3, 2026-09-15, "Lab One renames a model". Its address is a watched page, first polled'
        " 2026-11-01. A watched page has no past before its first poll.",
        '    engineering E5, 2026-12-05, "Lab One changes its API again". Its address is a watched page, first polled'
        " 2026-11-01. No change to it was stored on or after the event's date.",
        '    engineering E6, 2026-11-10, "Lab One removes a model". Its address is a watched page, first polled'
        " 2026-11-01. The first change stored after the event's date was seen on 2026-11-28,"
        " more than one read interval after it.",
        '    engineering E7, 2026-09-15, "Lab One writes its first notes". Its address is a watched page, first polled'
        " 2026-11-01. A watched page has no past before its first poll.",
        '    engineering E9, no date, "Lab One changes its prices again". Its address is a watched page, first polled'
        " 2026-11-11. The list gives no date, so no change to it can be told to be the event.",
        "  Found with no date to compare:",
        '    engineering E1, 2026-11-28, "Lab One changes its API". A change to a watched page, first seen'
        " 2026-11-28. A watched page gives no published time.",
        '    engineering E8, 2026-11-10, "Lab One changes its prices". A change to a watched page, first seen'
        " 2026-11-11. A watched page gives no published time.",
    ]


def test_a_miss_counts_the_channels_of_the_connector_that_reads_its_host(db, dsn, seed_folder):
    add_channel(db, "openalex", "I123")
    add_channel(db, "openalex", "A456")
    add_channel(db, "github", "org/lab-one")
    paused = add_channel(db, "github", "org/lab-two")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    add_channel(db, "huggingface", "lab-one")
    # X is off in the settings.
    add_channel(db, "x", "LabOne")
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "engineering,E1,A paper,,https://arxiv.org/abs/2611.99999,https://doi.org/10.1234/lab.one-9\n"
        "engineering,E2,A release,,https://github.com/lab-one/tool/releases/tag/v9,\n"
        "engineering,E3,A model,,https://huggingface.co/lab-one/model-nine,\n"
        "engineering,E4,A post,,https://x.com/LabOne/status/1234567890,\n"
    )
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Known events found")[3:] == [
        "  Missed:",
        '    engineering E1, no date, "A paper". Channels that are on: 2 on arxiv.org, 2 on doi.org.',
        '    engineering E2, no date, "A release". Channels that are on: 1 on github.com.',
        '    engineering E3, no date, "A model". Channels that are on: 1 on huggingface.co.',
        '    engineering E4, no date, "A post". Channels that are on: none on x.com.',
    ]


def test_x_spend_is_the_sum_of_what_each_poll_and_each_look_up_of_held_posts_cost(db, dsn):
    posts = add_channel(db, "x", "LabOne")
    feed = add_web_channel(db, FEED)
    polled(db, posts, NOON, cost="0.52")
    polled(db, posts, NOON + timedelta(days=1), cost="0.02")
    polled(db, posts, NOON + timedelta(days=2), status="failed")
    polled(db, feed, NOON)
    # The deletion service looked up 7 held posts again, and X gave 6 of them.
    db.execute("INSERT INTO x_lookup (at, asked, gone, cost) VALUES (%s, 7, 1, 0.03)", (NOON,))

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "X spend") == [
        "X spend, by our own count: $0.57: $0.54 over 3 polls and $0.03 over 1 look-up of held posts",
        "  What X cost. X's own count is in its console, and at /2/usage/credits.",
    ]


def test_the_runs_of_the_last_48_hours_show_whether_the_timer_runs_with_no_help(db, dsn):
    def ran(started, by="timer", minutes=5):
        db.execute(
            "INSERT INTO run (started_at, ended_at, started_by, commit) VALUES (%s, %s, %s, '3f2c1ab')",
            (started, started + timedelta(minutes=minutes) if minutes else None, by),
        )

    # Before the 48 hours, so not counted.
    ran(NOON - timedelta(hours=60))
    for ago in (40, 39, 36, 2):
        ran(NOON - timedelta(hours=ago))
    ran(NOON - timedelta(hours=1), minutes=None)
    ran(NOON - timedelta(hours=38), by="person")

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Runs over the last") == [
        "Runs over the last 48 hours: 5 started by the timer, 1 by a person",
        "  Whether the timer runs with no help. The longest time with no start by the timer: 34.0 hours."
        " 1 run has not finished.",
    ]
    # The 48 hours is the same setting as for the feeds.
    text = report(dsn, Settings(evaluate_feed_hours=3), clock=Clock(NOON), transport=Net().transport)
    assert section(text, "Runs over the last")[0] == "Runs over the last 3 hours: 2 started by the timer, 0 by a person"


def test_with_fewer_than_two_runs_by_the_timer_there_is_no_time_between_them(db, dsn):
    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Runs over the last") == [
        "Runs over the last 48 hours: 0 started by the timer, 0 by a person",
        "  Whether the timer runs with no help. The timer has started no run in that time.",
    ]


def test_a_timer_that_stopped_shows_in_the_time_since_its_last_start(db, dsn):
    # The timer ran every hour, and stopped forty hours ago.
    for ago in range(40, 48):
        db.execute(
            "INSERT INTO run (started_at, ended_at, started_by, commit) VALUES (%s, %s, 'timer', '3f2c1ab')",
            (NOON - timedelta(hours=ago), NOON - timedelta(hours=ago)),
        )

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Runs over the last") == [
        "Runs over the last 48 hours: 8 started by the timer, 0 by a person",
        "  Whether the timer runs with no help. The longest time with no start by the timer: 40.0 hours.",
    ]


def test_a_feed_entry_dated_the_day_before_an_early_poll_may_have_come_after_it(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(day(11, 29, 1))
    lab(net, post(net, "/news/stored", "Stored", "Sat, 28 Nov 2026 20:00:00 GMT"))
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    # The 28th had not ended everywhere when the poll ran at one in the morning, UTC.
    clock.forward(hours=3)
    lab(
        net,
        post(net, "/news/stored", "Stored", "Sat, 28 Nov 2026 20:00:00 GMT"),
        post(net, "/news/dated", "A date and no time", "2026-11-28"),
        post(net, "/news/older", "A day too old to be new", "2026-11-27"),
    )

    four_days = Settings(retry_waits_seconds=[], evaluate_feed_hours=96)
    text = report(dsn, four_days, clock=clock, transport=net.transport)

    assert section(text, "Feeds over the last")[2:] == [
        "  https://lab.example/feed.xml: 2 published, 1 stored",
        "    Missing https://lab.example/news/older, published 2026-11-27 00:00 UTC",
        "    Not counted: 1 published since the last poll that worked",
    ]


def case_blocks(text):
    """The block of each case, by its number."""
    return {int(block.split(":")[0].removeprefix("Case ")): block.splitlines() for block in text.split("\n\n") if block.startswith("Case ")}


def test_one_block_for_each_case_says_what_we_hold_of_its_events_and_whether_it_can_run(db, dsn, seed_folder):
    sitemap = add_web_channel(db, "https://lab.example/sitemap.xml", via="sitemap")
    feed = add_web_channel(db, FEED)
    posts = add_channel(db, "x", "LabOne")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (posts,))
    other = add_web_channel(db, "https://lab.example/research/feed.xml")
    # The essay has no date of its own, and its sitemap's date is from a later rebuild. The case gives its time.
    stored(db, sitemap, "https://lab.example/news/essay", None, first_poll=True, text="An essay. " * 10,
           record={"sitemap": {"loc": "https://lab.example/news/essay", "lastmod": "2026-11-25"}})
    stored(db, feed, "https://lab.example/news/office", day(11, 13, 9), first_poll=True, text="A new office.")
    # Inside the window of 9 to 16 November, 14:30: a published time, a published date whose day
    # has ended, a sitemap's date, and the time we first saw an item after the first poll.
    stored(db, feed, "https://lab.example/news/inside", day(11, 10, 10), first_poll=True)
    stored(db, feed, "https://lab.example/news/the-day-before", day(11, 15), date_only=True, first_poll=True)
    stored(db, sitemap, "https://lab.example/news/by-its-sitemap", None, first_poll=True,
           record={"sitemap": {"loc": "https://lab.example/news/by-its-sitemap", "lastmod": "2026-11-12T08:00:00Z"}})
    stored(db, sitemap, "https://lab.example/news/seen-live", None, seen=day(11, 11, 12))
    # Not in it: too early, a date whose day ends after the window, no time at all, and another channel's item.
    stored(db, feed, "https://lab.example/news/too-early", day(11, 8, 23), first_poll=True)
    stored(db, feed, "https://lab.example/news/the-day-before-the-start", day(11, 8), date_only=True, first_poll=True)
    stored(db, feed, "https://lab.example/news/the-last-day", day(11, 16), date_only=True, first_poll=True)
    stored(db, sitemap, "https://lab.example/news/no-time", None, first_poll=True)
    stored(db, other, "https://lab.example/research/paper", day(11, 12, 9), first_poll=True)
    cases(dsn, seed_folder)

    blocks = case_blocks(report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport))

    assert blocks[1] == [
        "Case 1: Lab One's essay moves two groups of shares",
        "  The window: 2026-11-09 00:00 UTC to 2026-11-16 14:30 UTC. It must name: widget makers, up | gadget makers, down.",
        "  Its events:",
        "    2026-11-14 16:20 UTC. Lab One's essay asks for a slower pace",
        "      Held, with 100 characters of text. Its time is 2026-11-14 16:20 UTC, given by the case. Inside the window.",
        "    2026-11-14. Lab One agrees with itself on X",
        "      Not held. Its channel, x LabOne, is paused.",
        "    2026-11-13 09:00 UTC. Lab One opens an office",
        "      Held, with 13 characters of text. Its time is 2026-11-13 09:00 UTC, its published time. Inside the window.",
        "  Items in the window: 6.",
        "  Events on a source we follow, held: 2 of 3.",
        # No poll for the case has read its channels yet.
        "  Pairs of the case and a channel, polled over its whole window: 0 of 3.",
        "    web https://lab.example/sitemap.xml: waiting, not polled yet.",
        "    web https://lab.example/feed.xml: waiting, not polled yet.",
        "    x LabOne: can't, it is paused.",
        "  Can run: yes.",
    ]
    assert blocks[2] == [
        "Case 2: Check Co's model and a made-up share",
        "  The window: from the oldest item we hold to 2026-11-20 14:30 UTC, the time of the fact."
        " What it must name is left to a person.",
        "  Its events:",
        "    2026-11-19. Check Co announces a model. Not on a channel we follow",
        "      No channel.",
        "  Items in the window: 0.",
        "  Events on a source we follow, held: 0 of 0.",
        "  Pairs of the case and a channel, polled over its whole window: 0 of 0.",
        "  Can run: no. It has no channel.",
    ]


def test_a_case_cant_run_while_an_event_on_our_channels_is_not_held_has_no_text_or_falls_outside_its_window(db, dsn, seed_folder):
    feed = add_web_channel(db, FEED)
    add_web_channel(db, "https://lab.example/sitemap.xml", via="sitemap")
    stored(db, feed, "https://lab.example/news/no-text", day(11, 12, 9), text=None, error="no article text")
    stored(db, feed, "https://lab.example/news/summary", day(11, 12, 9), text="Short summary.", error="500 from the page, on try 3")
    stored(db, feed, "https://lab.example/news/elsewhere", day(11, 12, 9))
    stored(db, feed, "https://lab.example/news/late", day(11, 17, 9))
    stored(db, feed, "https://lab.example/news/undated", None, first_poll=True)
    (seed_folder / "cases.csv").write_text(
        "case,title,fact,fact_time,start,end,must_name,kind,sure\n"
        "7,A case that is not ready,A fact.,2026-11-16T14:30:00Z,2026-11-09T00:00:00Z,,\"Lab One, up\",came from,solid\n"
    )
    (seed_folder / "case_events.csv").write_text(
        "case,time,time_from,address,connector,channel,what\n"
        "7,2026-11-12T09:00:00Z,the feed,https://lab.example/news/missing,web,https://lab.example/feed.xml,A post we do not hold\n"
        "7,2026-11-12T09:00:00Z,the feed,https://lab.example/news/no-text,web,https://lab.example/feed.xml,A post with no text\n"
        "7,2026-11-12T09:00:00Z,the feed,https://lab.example/news/late,web,https://lab.example/feed.xml,A post dated after the fact\n"
        "7,2026-11-12T09:00:00Z,the feed,https://lab.example/news/undated,web,https://lab.example/feed.xml,A post with no time\n"
        "7,2026-11-12T09:00:00Z,the feed,https://lab.example/news/summary,web,https://lab.example/feed.xml,A post we could not read\n"
        "7,2026-11-12T09:00:00Z,the page,https://lab.example/news/elsewhere,web,https://lab.example/sitemap.xml,A post only another channel found\n"
        "7,2026-11-12,the press,,x,LabOne,A post on X\n"
    )
    add_channel(db, "x", "LabOne")
    cases(dsn, seed_folder)

    blocks = case_blocks(report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport))

    assert blocks[7] == [
        "Case 7: A case that is not ready",
        # With no end, the window ends at the time of the fact.
        "  The window: 2026-11-09 00:00 UTC to 2026-11-16 14:30 UTC, the time of the fact. It must name: Lab One, up.",
        "  Its events:",
        "    2026-11-12 09:00 UTC. A post we do not hold",
        "      Not held.",
        "    2026-11-12 09:00 UTC. A post with no text",
        "      Held, with no text. Its time is 2026-11-12 09:00 UTC, its published time. Inside the window.",
        "    2026-11-12 09:00 UTC. A post dated after the fact",
        "      Held, with 13 characters of text. Its time is 2026-11-17 09:00 UTC, its published time. Outside the window.",
        "    2026-11-12 09:00 UTC. A post with no time",
        "      Held, with 13 characters of text. It has no time.",
        "    2026-11-12 09:00 UTC. A post we could not read",
        "      Held, with only its listing's summary. Its time is 2026-11-12 09:00 UTC, its published time. Inside the window.",
        "    2026-11-12 09:00 UTC. A post only another channel found",
        "      Held through another channel, not through its own, web https://lab.example/sitemap.xml.",
        "    2026-11-12. A post on X",
        "      Not held. Its channel, x LabOne, reads x, which is switched off in the settings.",
        "  Items in the window: 3.",
        "  Events on a source we follow, held: 0 of 7.",
        "  Pairs of the case and a channel, polled over its whole window: 0 of 3.",
        "    web https://lab.example/feed.xml: waiting, not polled yet.",
        "    web https://lab.example/sitemap.xml: waiting, not polled yet.",
        "    x LabOne: can't, it reads x, which is switched off in the settings.",
        "  Can run: no. 6 of its 6 events on channels that are on are not ready.",
    ]


def test_a_poll_for_a_case_brings_its_event_and_the_block_then_says_the_case_can_run(db, dsn, seed_folder):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(
        net,
        post(net, "/news/new-model"),
        post(net, "/news/summer", "A post from the summer", "Sat, 01 Aug 2026 09:00:00 GMT"),
    )
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    (seed_folder / "cases.csv").write_text(
        "case,title,fact,fact_time,start,end,must_name,kind,sure\n"
        "3,A case from the summer,A fact.,2026-08-03T14:30:00Z,2026-07-27T00:00:00Z,,\"Lab One, up\",came from,solid\n"
    )
    (seed_folder / "case_events.csv").write_text(
        "case,time,time_from,address,connector,channel,what\n"
        "3,2026-08-01T09:00:00Z,the feed,https://lab.example/news/summer,web,https://lab.example/feed.xml,Lab One's post of the summer\n"
    )
    cases(dsn, seed_folder)
    # The first poll reached back 90 days, which is not as far as the summer.
    before = case_blocks(report(dsn, ONE_TRY, clock=clock, transport=net.transport))[3]
    assert before[-6:] == [
        "      Not held.",
        "  Items in the window: 0.",
        "  Events on a source we follow, held: 0 of 1.",
        "  Pairs of the case and a channel, polled over its whole window: 0 of 1.",
        "    web https://lab.example/feed.xml: waiting, not polled yet.",
        "  Can run: no. 1 of its 1 event on channels that are on is not ready.",
    ]

    clock.forward(hours=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock, case=3)
    # One more poll for the case fails. It is no part of the channel's regular polls.
    feed_as_it_was = net.answers[FEED]
    net.put(FEED, status=404)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock, case=3)
    net.answers[FEED] = feed_as_it_was

    text = report(dsn, ONE_TRY, clock=clock, transport=net.transport)

    block = case_blocks(text)[3]
    assert block[-7] == "    2026-08-01 09:00 UTC. Lab One's post of the summer"
    assert block[-6].startswith("      Held, with ") and block[-6].endswith(
        " characters of text. Its time is 2026-08-01 09:00 UTC, its published time. Inside the window."
    )
    # The pair is done by the poll that worked. The one that failed after it takes nothing away.
    assert block[-5:] == [
        "  Items in the window: 1.",
        "  Events on a source we follow, held: 1 of 1.",
        "  Pairs of the case and a channel, polled over its whole window: 1 of 1.",
        "    web https://lab.example/feed.xml: done.",
        "  Can run: yes.",
    ]
    # The one regular poll worked. The polls for the case are not counted with it.
    assert "  web: 0 of 1 (0.0%)" in section(text, "Polls that failed")
    assert "  Channels that are on: 1. With no poll that worked yet: 0. With no second poll that worked yet: 1." in section(
        text, "Items added by a second poll"
    )
    assert [r["status"] for r in db.execute('SELECT status FROM "fetch" WHERE case_from IS NOT NULL ORDER BY id')] == ["ok", "failed"]


def test_the_time_a_case_gives_by_hand_counts_however_by_hand_is_written(db, dsn, seed_folder):
    feed = add_web_channel(db, FEED)
    stored(db, feed, "https://lab.example/news/essay", None, first_poll=True)
    (seed_folder / "cases.csv").write_text(
        "case,title,fact,fact_time,start,end,must_name,kind,sure\n"
        "8,A case with a time given by hand,A fact.,2026-11-16T14:30:00Z,2026-11-09T00:00:00Z,,,came from,solid\n"
    )
    (seed_folder / "case_events.csv").write_text(
        "case,time,time_from,address,connector,channel,what\n"
        "8,2026-11-14T16:20:07Z,By hand: a made-up archive,https://lab.example/news/essay,web,https://lab.example/feed.xml,An essay\n"
    )
    cases(dsn, seed_folder)

    block = case_blocks(report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport))[8]

    assert block[2:] == [
        "  Its events:",
        "    2026-11-14 16:20 UTC. An essay",
        "      Held, with 13 characters of text. Its time is 2026-11-14 16:20 UTC, given by the case. Inside the window.",
        "  Items in the window: 1.",
        "  Events on a source we follow, held: 1 of 1.",
        "  Pairs of the case and a channel, polled over its whole window: 0 of 1.",
        "    web https://lab.example/feed.xml: waiting, not polled yet.",
        "  Can run: yes.",
    ]


def test_a_known_post_on_x_that_is_missed_is_judged_by_how_far_xs_own_first_poll_reaches(db, dsn, seed_folder):
    # On prod the first poll reaches back 110 days and X's 7. A post on X of 50 days before is
    # older than X's reach, though inside the other connectors'.
    feed = add_web_channel(db, FEED)
    posts = add_channel(db, "x", "LabOne")
    polled(db, feed, NOON - timedelta(days=2))
    polled(db, posts, NOON - timedelta(days=1))
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "investment,1,Lab One posts about a model,2026-10-10,https://x.com/LabOne/status/1990000000000000101,\n"
        "investment,2,Lab One posts again,2026-11-25,https://x.com/LabOne/status/1990000000000000102,\n"
        "investment,3,Lab One posts its paper,2026-10-10,https://lab.example/news/paper,"
        "https://x.com/LabOne/status/1990000000000000103\n"
    )
    known(dsn, seed_folder)
    settings = Settings(connectors_on=["web", "x"], first_poll_days=110, x_first_poll_days=7)

    text = report(dsn, settings, clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Known events found")[4:7] == [
        '    investment 1, 2026-10-10, "Lab One posts about a model". Channels that are on: 1 on x.com.'
        " Older than X's first poll, which reaches back to 2026-11-21 from the first poll of X made here.",
        '    investment 2, 2026-11-25, "Lab One posts again". Channels that are on: 1 on x.com.'
        " Inside X's first poll, which reaches back to 2026-11-21 from the first poll of X made here.",
        '    investment 3, 2026-10-10, "Lab One posts its paper". Channels that are on: 1 on lab.example, 1 on x.com.'
        " Inside the first-poll window, which reaches back to 2026-08-09 from the first poll made here."
        " Older than X's first poll, which reaches back to 2026-11-21 from the first poll of X made here.",
    ]


def test_an_article_stored_a_day_after_it_failed_is_not_counted_as_a_second_find(db, dsn):
    # Read every hour, an article that fails is tried again a day later. The polls between say it waits.
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    fine = post(net, "/news/fine", "A fine post", "Sat, 28 Nov 2026 09:00:00 GMT")
    lab(net, fine)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    office = post(net, "/news/office", "Lab One opens an office", "Sun, 29 Nov 2026 12:30:00 GMT")
    net.put("https://lab.example/news/office", status=500)
    lab(net, office, fine)
    for _ in range(24):
        clock.forward(hours=1)
        run(dsn, HOURLY, transport=net.transport, clock=clock)
    post(net, "/news/office", "Lab One opens an office", "Sun, 29 Nov 2026 12:30:00 GMT")
    clock.forward(hours=1)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    assert count(db, "item") == 2

    lines = section(report(dsn, HOURLY, clock=clock, transport=net.transport), "Items added by a second poll")
    assert lines[0] == "Items added by a second poll of the same window: 0"
    assert any("news/office" in line and "Its note: 1 article waits for its next try" in line for line in lines)


CANONICAL_KNOWN = """list,event,title,date,primary_address,other_addresses,out_of_reach
investment,1,Lab One opens an office,2026-11-13,https://lab.example/news/office,,
investment,2,Lab One hires,2026-11-02,https://lab.example/news/hires,,
investment,3,Lab One's old prize,2026-07-01,https://lab.example/news/prize,,
investment,4,A made-up report,2026-11-20,https://news.example/report,,
investment,5,Lab One posts a note,2026-11-14,https://lab.example/news/note,,
investment,6,A paper of a broad institute,2026-11-10,https://lab.example/research/broad,,"OpenAlex files it only under a made-up broad institute, which the register leaves out as too broad"
engineering,E1,Lab One ships a tool,,,,
"""


def test_the_canonical_test_is_three_lines_at_the_top_with_the_misses_named_and_what_fetch_cant_reach_apart(
    db, dsn, seed_folder
):
    # The register of the seed: Lab One's feed and sitemap, its account on X, and more.
    seed(dsn, seed_folder)
    cases(dsn, seed_folder)
    (seed_folder / "known_items.csv").write_text(CANONICAL_KNOWN)
    known(dsn, seed_folder)
    net = Net()
    lab(
        net,
        # The case says the office opened at 09:00. Its feed says 10:30.
        post(net, "/news/office", "Lab One opens an office", "Fri, 13 Nov 2026 10:30:00 GMT"),
        post(net, "/news/hires", "Lab One hires", "Thu, 05 Nov 2026 08:30:00 GMT"),
        # Neither the feed nor the page gives a date.
        post(net, "/news/note", "Lab One posts a note", None),
    )
    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    top = report(dsn, Settings(), clock=Clock(NOON), transport=net.transport).split("\n\n")[0].splitlines()

    assert top == [
        # The run was a regular one, so no pair is read yet. The channels are in the order of their numbers.
        "Pairs of a case and a channel of its events, polled over the case's whole window: 0 of 3",
        "  Not done:",
        "    Case 1, web https://lab.example/feed.xml: waiting, not polled yet.",
        "    Case 1, web https://lab.example/sitemap.xml: waiting, not polled yet.",
        "    Case 1, x LabOne: can't, it is paused.",
        "Events of the cases on a source we follow, held with their text and a time inside their window: 1 of 3",
        "  Not held:",
        '    Case 1, 2026-11-14 16:20 UTC, "Lab One\'s essay asks for a slower pace". Not held.',
        # The seed's channels on X are paused.
        '    Case 1, 2026-11-14, "Lab One agrees with itself on X". Not held. Its channel, x LabOne, is paused.',
        "Their items with the right time: 0 of 1",
        "  Why not:",
        '    Case 1, 2026-11-13 09:00 UTC, "Lab One opens an office". Its item\'s time is 2026-11-13 10:30 UTC, the'
        " time its feed gives.",
        "Known items that a source we follow lists, found: 3 of 4",
        "  Missed:",
        '    investment 3, 2026-07-01, "Lab One\'s old prize". Channels that are on: 2 on lab.example. Older than'
        " the first-poll window, which reaches back to 2026-08-31 from the first poll made here.",
        "Found known items with the right date: 1 of 3",
        "  Why not:",
        '    investment 2, 2026-11-02, "Lab One hires". Stored as published 2026-11-05 08:30 UTC, the time its'
        " feed gives.",
        '    investment 5, 2026-11-14, "Lab One posts a note". Stored with no published time. Fetch found none'
        " in its feed or in its page's markup.",
        "What fetch can't reach, by name. It is no failure:",
        '    Case 2, 2026-11-19, "Check Co announces a model. Not on a channel we follow". On no source we follow.',
        '    investment 4, 2026-11-20, "A made-up report". On no source we follow: news.example.',
        # A person decided that fetch can't reach it, and wrote why in the list.
        '    investment 6, 2026-11-10, "A paper of a broad institute". OpenAlex files it only under a made-up'
        " broad institute, which the register leaves out as too broad.",
        '    engineering E1, no date, "Lab One ships a tool". The list gives no address.',
    ]


def test_an_entry_a_feed_lists_only_after_the_date_it_carries_is_counted_apart_from_repeats(db, dsn):
    # Seen on prod: a feed put up an entry dated hours before the poll that last read it.
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    first = post(net, "/news/first", "First", "Sun, 29 Nov 2026 08:00:00 GMT")
    lab(net, first)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    clock.forward(hours=1)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    late = post(net, "/news/late", "Late", "Sun, 29 Nov 2026 11:30:00 GMT")
    lab(net, late, first)
    clock.forward(hours=1)
    run(dsn, HOURLY, transport=net.transport, clock=clock)

    note = db.execute('SELECT error FROM "fetch" ORDER BY id DESC LIMIT 1').fetchone()["error"]
    assert note == "1 entry the feed lists only after the date it carries: https://lab.example/news/late"
    lines = section(report(dsn, HOURLY, clock=clock, transport=net.transport), "Items added by a second poll")
    assert lines[0] == "Items added by a second poll of the same window: 0"
    assert "  Not counted, 1 item its feed listed only after the date it carries:" in lines


def test_an_entry_dated_by_its_day_alone_is_never_called_late(db, dsn):
    # Its day counts from its first moment, before any poll that day, so the date says nothing late.
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    first = post(net, "/news/first", "First", "Sun, 29 Nov 2026 08:00:00 GMT")
    lab(net, first)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    clock.forward(hours=1)
    run(dsn, HOURLY, transport=net.transport, clock=clock)
    lab(net, post(net, "/news/a-day", "A day", "Sun, 29 Nov 2026"), first)
    clock.forward(hours=1)
    run(dsn, HOURLY, transport=net.transport, clock=clock)

    assert db.execute('SELECT error FROM "fetch" ORDER BY id DESC LIMIT 1').fetchone()["error"] is None


def test_a_poll_whose_note_only_names_late_entries_hides_no_repeat_after_it(db, dsn):
    news = add_web_channel(db, FEED)
    late_note = "1 entry the feed lists only after the date it carries: https://lab.example/news/late"
    for at, note in ((hours(26), None), (hours(2), late_note), (NOON, None)):
        db.execute('INSERT INTO "fetch" (channel_id, started_at, ended_at, status, error) VALUES (%s, %s, %s, %s, %s)',
                   (news, at, at, "ok", note))
    stored(db, news, "https://lab.example/news/late", hours(3), seen=hours(2))
    # Published before the poll whose note named only a late entry: that poll should have found it.
    stored(db, news, "https://lab.example/news/missed", hours(3), seen=NOON)

    lines = section(report(dsn, ONE_TRY, clock=Clock(NOON), transport=Net().transport), "Items added by a second poll")
    assert lines[0] == "Items added by a second poll of the same window: 1"
    assert any("news/missed" in line for line in lines[4:6])


def test_an_item_stored_before_the_rules_on_days_counts_as_a_day_when_its_feed_wrote_one(db, dsn):
    # Stored before the noon rule: its feed wrote a day as noon, and the row keeps the hour.
    news = add_web_channel(db, FEED)
    for at in (hours(26), hours(2), NOON):
        polled(db, news, at)
    stored(db, news, "https://lab.example/news/noon", hours(3), seen=NOON,
           record={"feed": {"published": "Sun, 29 Nov 2026 09:00:00 GMT"}})
    stored(db, news, "https://lab.example/news/a-day", hours(3), seen=NOON,
           record={"feed": {"published": "Sun, 29 Nov 2026 12:00:00 GMT"}})

    lines = section(report(dsn, ONE_TRY, clock=Clock(NOON), transport=Net().transport), "Items added by a second poll")
    assert lines[0] == "Items added by a second poll of the same window: 1"
    assert not any("news/a-day" in line for line in lines)
