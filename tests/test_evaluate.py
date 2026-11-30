"""The evaluation: the numbers a person reads, from made-up rows and made-up feeds."""

from datetime import datetime, timedelta, timezone

from labrador.evaluate import report
from labrador.run import run
from labrador.seed import known
from labrador.settings import ReadEvery, Settings
from tests.made_up import FEED, NOON, ONE_TRY, Clock, Net, add_channel, add_web_channel, count, entry, lab, post, rss


def section(text, title):
    """The lines of the section that starts with title, up to the next blank line."""
    return next((block for block in text.split("\n\n") if block.startswith(title)), "").splitlines()


def stored(db, channel, key, published, *, first_poll=False, date_only=False, text="Made-up text.", seen=NOON, error=None):
    """An item a poll of the channel stored, at noon unless seen says when, with the poll's sighting of it."""
    item = db.execute(
        "INSERT INTO item (key, address, text, published_at, published_date_only, first_seen_at, record, error)"
        " VALUES (%s, %s, %s, %s, %s, %s, '{}', %s) RETURNING id",
        (key, key, text, published, date_only, seen, error),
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
investment,4,Lab One opens a second office,,https://lab.example/news/office,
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
        post(net, "/news/funding", "Lab One raises money", "Thu, 05 Nov 2026 08:00:00 GMT"),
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
        '    investment 2, 2026-11-02, "Lab One raises money, again". Stored as published 2026-11-05 08:00 UTC.',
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
        post(net, "/news/undated", "No date", None),
    )

    text = report(dsn, ONE_TRY, clock=clock, transport=net.transport)

    assert section(text, "Feeds over the last") == [
        "Feeds over the last 48 hours: 3 entries published, 1 stored",
        "  Gaps. Any difference is a bug.",
        "  https://lab.example/feed.xml: 3 published, 1 stored",
        "    Missing https://lab.example/news/waiting, published 2026-11-29 03:00 UTC. It waits for another try",
        "    Missing https://lab.example/news/late, published 2026-11-28 06:00 UTC",
        "    Not counted: 1 published since the last poll that worked, 1 with no published time",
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
        post(net, "/news/before", "Before the first poll", "Fri, 27 Nov 2026 12:00:00 GMT"),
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
        "Items added by a second poll of the same window: 2",
        "  Duplicates. Anything above zero is a bug.",
        "  Every poll after a channel's first reads its window again. There have been 8.",
        "  Counted is what such a poll added though it was published before the last poll before it that worked started.",
        "    web https://lab.example/feed.xml: https://lab.example/news/before, published 2026-11-27 12:00 UTC,"
        " first seen 2026-11-30 12:00 UTC. The last poll before it that worked started 2026-11-29 12:00 UTC.",
        "    github org/lab-one: gh:release:lab-one/tool@v1, published 2026-11-28 12:00 UTC,"
        " first seen 2026-11-30 12:01 UTC. The last poll before it that worked started 2026-11-29 12:00 UTC.",
        "  Not counted, 1 item that poll had left waiting for another try:",
        "    web https://lab.example/blog/feed.xml: https://lab.example/blog/b, published 2026-11-30 09:00 UTC,"
        " first seen 2026-12-01 12:00 UTC. The last poll before it that worked started 2026-11-30 12:00 UTC.",
        "  Not counted either: an item whose date does not say when a poll could first see it. That is a date"
        " with no time, a repository or a model, which is dated by when it was made, and an item with no date.",
        "  Stored under two keys that differ only by www.: 1",
        "    https://www.lab.example/news/x and https://lab.example/news/x",
    ]


def test_with_no_second_poll_yet_the_number_of_second_finds_says_nothing(db, dsn):
    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/first", "On the first poll", "Sun, 29 Nov 2026 02:00:00 GMT"))
    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert section(report(dsn, ONE_TRY, clock=Clock(NOON), transport=net.transport), "Items added by a second poll") == [
        "Items added by a second poll of the same window: 0",
        "  Duplicates. Anything above zero is a bug.",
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
        "  github: 2 items, median 35.0 hours, which is over the read interval of 24.0 hours, largest 40.0 hours",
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
    # A page the parser got nothing from is stored with its listing's summary and the reason.
    stored(db, feed, "https://lab.example/news/summary", hours(1), text="Short summary.", error="no article text")
    stored(db, github, "gh:repo:lab-one/tool", hours(1), text=None)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Items with no text") == [
        "Items with no text, and items with no published time",
        "  How well the parsers read.",
        "  web: 5 items, 2 with no text, 1 with only its listing's summary, 2 with no published time",
        "  page: no items",
        "  openalex: no items",
        "  github: 1 item, 1 with no text, 0 with only its listing's summary, 0 with no published time",
        "  huggingface: no items",
    ]


def test_a_known_event_is_found_under_the_key_its_connector_gives(db, dsn, seed_folder):
    papers = add_channel(db, "openalex", "I123")
    models = add_channel(db, "huggingface", "lab-one")
    stored(db, papers, "arxiv:2611.00002", day(11, 28), date_only=True)
    stored(db, papers, "arxiv:2611.00003", day(11, 28), date_only=True)
    # Hugging Face and GitHub spell a name in their own case, and read an address in any.
    stored(db, models, "hf:Lab-One/Model-Seven", day(11, 28, 6))
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "engineering,E1,Lab One writes a paper,2026-11-28,https://arxiv.org/abs/2611.00002v2,\n"
        # A date with no time is right only when it is the list's date.
        "engineering,E2,Lab One writes another paper,2026-11-27,https://arxiv.org/abs/2611.00003,\n"
        "engineering,E3,Lab One opens a model,2026-11-28,https://huggingface.co/lab-one/model-seven,\n"
    )
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Known events found") == [
        "Known events found: 3 of 3, 2 with the right published date",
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
    (seed_folder / "known_items.csv").write_text(
        "list,event,title,date,primary_address,other_addresses\n"
        "engineering,E1,Lab One changes its API,2026-11-28,https://lab.example/docs/release-notes,\n"
        "engineering,E2,Lab One adds a model,2026-11-20,https://lab.example/docs/models,\n"
        "engineering,E3,Lab One renames a model,2026-09-15,https://lab.example/docs/models,\n"
        # The article at its other address is the find, not the page as it stood on the first poll.
        "engineering,E4,Lab One retires a model,2026-11-27,https://lab.example/docs/models,https://lab.example/news/models\n"
        # A change stored before the event is not the event.
        "engineering,E5,Lab One changes its API again,2026-12-05,https://lab.example/docs/release-notes,\n"
    )
    known(dsn, seed_folder)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "Known events found") == [
        "Known events found: 2 of 5, 1 with the right published date",
        "  Whether we catch what we know matters. Every miss gets a reason.",
        "  A published time is right when it falls on the list's date in some time zone.",
        "  Missed:",
        '    engineering E2, 2026-11-20, "Lab One adds a model". Its address is a watched page, first polled'
        " 2026-11-01. No change to it was stored on or after the event's date.",
        '    engineering E3, 2026-09-15, "Lab One renames a model". Its address is a watched page, first polled'
        " 2026-11-01. A watched page has no past before its first poll.",
        '    engineering E5, 2026-12-05, "Lab One changes its API again". Its address is a watched page, first polled'
        " 2026-11-01. No change to it was stored on or after the event's date.",
        "  Found with no date to compare:",
        '    engineering E1, 2026-11-28, "Lab One changes its API". A change to a watched page, first seen'
        " 2026-11-28. A watched page gives no published time.",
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


def test_x_spend_is_the_sum_of_what_each_poll_cost(db, dsn):
    posts = add_channel(db, "x", "LabOne")
    feed = add_web_channel(db, FEED)
    polled(db, posts, NOON, cost="0.52")
    polled(db, posts, NOON + timedelta(days=1), cost="0.02")
    polled(db, posts, NOON + timedelta(days=2), status="failed")
    polled(db, feed, NOON)

    text = report(dsn, Settings(), clock=Clock(NOON), transport=Net().transport)

    assert section(text, "X spend") == [
        "X spend, by our own count: $0.54 over 3 polls",
        "  What X cost. The one-dollar test checks this count against X's own bill.",
    ]
