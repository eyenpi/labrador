"""After the seed, a lab, a person or a channel is added or paused through a small command."""

import pytest

from labrador.cli import main
from labrador.register.edit import RegisterError, add_channel, add_org, add_person, pause, resume
from labrador.fetch.run import run
from labrador.core.settings import Settings
from tests.made_up import FEED, NOON, Clock, Net, add_web_channel, count, lab, one, post, rss


def test_a_lab_a_person_and_their_channels_are_added(db, dsn):
    add_org(dsn, "Lab One", "lab")
    add_person(dsn, "Ada Example")
    first = add_channel(dsn, "Lab One", "web", "https://lab.example/sitemap.xml", via="sitemap", only=["/news/"])
    second = add_channel(dsn, "Ada Example", "github", "user/ada")

    rows = db.execute(
        "SELECT c.id, o.name AS org, p.name AS person, c.connector, c.address, c.via, c.only_paths, c.paused"
        " FROM channel c LEFT JOIN org o ON o.id = c.org_id LEFT JOIN person p ON p.id = c.person_id ORDER BY c.id"
    ).fetchall()
    assert [tuple(r.values()) for r in rows] == [
        (first, "Lab One", None, "web", "https://lab.example/sitemap.xml", "sitemap", ["/news/"], False),
        (second, None, "Ada Example", "github", "user/ada", None, None, False),
    ]


def test_a_listed_company_is_added_as_an_org_of_its_own_kind_with_its_channel(db, dsn):
    # Step 3 follows a company only where a case or a holding needs it, such as a company's
    # investor feed or its account on X.
    add_org(dsn, "Chip Tools Inc", "company")
    add_channel(dsn, "Chip Tools Inc", "x", "chiptools")

    row = db.execute(
        "SELECT o.kind, c.connector, c.address FROM channel c JOIN org o ON o.id = c.org_id"
    ).fetchone()
    assert tuple(row.values()) == ("company", "x", "chiptools")


@pytest.mark.parametrize(
    "what, add, said",
    [
        ("an owner nobody has added", lambda dsn: add_channel(dsn, "Nobody Known", "github", "user/x"), "Nobody Known"),
        ("the same channel again", lambda dsn: add_channel(dsn, "Lab One", "web", FEED, via="feed"), "already"),
        ("the same lab again", lambda dsn: add_org(dsn, "Lab One", "lab"), "already"),
        ("a lab of an unknown kind", lambda dsn: add_org(dsn, "Lab Two", "shop"), "lab or evaluator"),
        ("a web channel that does not say how it is read", lambda dsn: add_channel(dsn, "Lab One", "web", "https://lab.example/x"), "feed, sitemap or listing"),
        ("paths that count on a channel that is no sitemap", lambda dsn: add_channel(dsn, "Lab One", "github", "org/x", only=["/a/"]), "Only a sitemap"),
    ],
)
def test_what_does_not_fit_is_refused_with_the_reason_and_nothing_is_written(db, dsn, what, add, said):
    add_web_channel(db, FEED)   # Lab One and its feed are there already
    before = (count(db, "org"), count(db, "channel"))

    with pytest.raises(RegisterError, match=said):
        add(dsn)

    assert (count(db, "org"), count(db, "channel")) == before


def test_a_paused_channel_is_not_polled_and_keeps_its_items_until_it_is_resumed(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    pause(dsn, channel)
    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert net.asked(FEED) == 1
    assert count(db, "item") == 1

    resume(dsn, channel)
    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert net.asked(FEED) == 2

    with pytest.raises(RegisterError, match="no channel 999"):
        pause(dsn, 999)


def test_what_a_channel_added_later_finds_first_is_marked_as_found_on_a_first_poll(db, dsn):
    add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    added = add_channel(dsn, "Lab One", "web", "https://lab.example/research/feed.xml", via="feed")
    net.put("https://lab.example/research/feed.xml", rss(post(net, "/research/a-paper", "A paper")), type="application/rss+xml")
    clock.forward(hours=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert one(db, "SELECT first_poll FROM sighting WHERE channel_id = %s", added)["first_poll"] is True


def test_the_commands_from_the_command_line(db, dsn, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", dsn)

    assert main(["add-org", "Lab One", "lab"]) == 0
    assert main(["add-person", "Ada Example"]) == 0
    assert main(["add-channel", "Lab One", "web", "https://lab.example/sitemap.xml", "--via", "sitemap", "--only", "/news/", "/research/"]) == 0
    channel = one(db, "SELECT id, only_paths FROM channel")
    assert channel["only_paths"] == ["/news/", "/research/"]
    assert f"channel {channel['id']}" in capsys.readouterr().out

    assert main(["pause", str(channel["id"])]) == 0
    assert one(db, "SELECT paused FROM channel")["paused"] is True
    # The channels and their numbers, which pause and resume take.
    assert main(["channels"]) == 0
    assert capsys.readouterr().out.splitlines() == [f"{channel['id']} web sitemap https://lab.example/sitemap.xml, paused"]
    assert main(["resume", str(channel["id"])]) == 0
    assert one(db, "SELECT paused FROM channel")["paused"] is False
    main(["channels"])
    assert capsys.readouterr().out.splitlines() == [f"{channel['id']} web sitemap https://lab.example/sitemap.xml"]

    # What does not fit ends with an error code and the reason.
    assert main(["add-channel", "Nobody Known", "github", "user/x"]) == 1
    assert "Nobody Known" in capsys.readouterr().err


def test_pausing_a_channel_closes_its_open_problems(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)
    run(dsn, Settings(failures_before_problem=1, retry_waits_seconds=[]), transport=net.transport, clock=clock)
    assert one(db, "SELECT cleared_at FROM problem")["cleared_at"] is None

    # A paused channel is not polled, so nothing would ever close its problem.
    pause(dsn, channel)

    assert one(db, "SELECT cleared_at FROM problem")["cleared_at"] is not None


def test_an_x_channel_is_added_as_paused_like_the_seeded_ones(db, dsn):
    add_org(dsn, "Lab One", "lab")

    added = add_channel(dsn, "Lab One", "x", "LabOne")

    assert one(db, "SELECT paused FROM channel WHERE id = %s", added)["paused"] is True


def test_a_channel_that_is_resumed_starts_its_count_of_failures_again(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)
    three = Settings(retry_waits_seconds=[])
    for _ in range(8):
        run(dsn, three, transport=net.transport, clock=clock)
        clock.forward(hours=1)
    assert one(db, "SELECT times FROM problem WHERE cleared_at IS NULL")["times"] == 4
    pause(dsn, channel)

    # A month later it is resumed, and its first poll fails. That is one failure, not the fifth.
    clock.forward(days=30)
    resume(dsn, channel)
    resumed = clock.now()
    run(dsn, three, transport=net.transport, clock=clock)
    assert db.execute("SELECT 1 FROM problem WHERE cleared_at IS NULL").fetchall() == []

    # Two more in a row open a new problem, counted from the resume.
    for _ in range(3):
        clock.forward(hours=1)
        run(dsn, three, transport=net.transport, clock=clock)
    problem = one(db, "SELECT times, since FROM problem WHERE cleared_at IS NULL")
    assert (problem["times"], problem["since"]) == (3, resumed)


def test_resuming_a_channel_that_is_not_paused_changes_nothing(db, dsn):
    channel = add_web_channel(db, FEED)
    net, clock = Net(), Clock(NOON)
    net.put(FEED, status=404)
    three = Settings(retry_waits_seconds=[])
    for _ in range(8):
        run(dsn, three, transport=net.transport, clock=clock)
        clock.forward(hours=1)
    before = one(db, "SELECT failures, last_polled_at FROM channel WHERE id = %s", channel)
    assert before["failures"] == 4

    resume(dsn, channel)

    # Its failures in a row and its open problem stand, so the page goes on showing one problem.
    assert one(db, "SELECT failures, last_polled_at FROM channel WHERE id = %s", channel) == before
    assert [p["kind"] for p in db.execute("SELECT kind FROM problem WHERE cleared_at IS NULL")] == ["channel_failing"]


SITE_MAP = "https://lab.example/sitemap.xml"


def map_of(*paths):
    """Lab One's sitemap, with each page under the paths, changed on 28 November."""
    urls = "".join(f"<url><loc>https://lab.example{path}</loc><lastmod>2026-11-28</lastmod></url>" for path in paths)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'


def test_new_paths_of_a_sitemap_channel_are_read_from_its_next_poll_as_a_first_poll(db, dsn, monkeypatch):
    # A lab's model pages sit at the top of its site. Taken in later, they are old news we only just read.
    monkeypatch.setenv("DATABASE_URL", dsn)
    add_org(dsn, "Lab One", "lab")
    channel = add_channel(dsn, "Lab One", "web", SITE_MAP, via="sitemap", only=["/news/"])
    net, clock = Net(), Clock(NOON)
    net.put(SITE_MAP, map_of("/news/new-model", "/model-seven-launch"), type="application/xml")
    for path in ("/news/new-model", "/model-seven-launch"):
        post(net, path, published=None)
    run(dsn, Settings(retry_waits_seconds=[]), transport=net.transport, clock=clock)
    assert [r["key"] for r in db.execute("SELECT key FROM item")] == ["https://lab.example/news/new-model"]

    assert main(["paths", str(channel), "/news/", "/model-*"]) == 0
    clock.forward(days=1)
    run(dsn, Settings(retry_waits_seconds=[]), transport=net.transport, clock=clock)

    sighted = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id ORDER BY i.key")
    assert [(s["key"], s["first_poll"]) for s in sighted] == [
        ("https://lab.example/model-seven-launch", True),
        ("https://lab.example/news/new-model", True),
    ]
    assert one(db, "SELECT only_paths FROM channel")["only_paths"] == ["/news/", "/model-*"]


def test_paths_are_refused_for_a_channel_that_is_not_a_sitemap_and_for_no_channel(db, dsn, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", dsn)
    feed = add_web_channel(db, FEED)

    assert main(["paths", str(feed), "/news/"]) == 1
    assert "is not read by its sitemap" in capsys.readouterr().err
    assert main(["paths", "999", "/news/"]) == 1
    assert "There is no channel 999." in capsys.readouterr().err


def test_paths_wait_for_no_run_and_are_refused_while_one_is_going(db, dsn, capsys, monkeypatch):
    # A poll of the channel that is going would write its memory over the change when it ends.
    import psycopg

    from labrador.fetch.run import LOCK

    monkeypatch.setenv("DATABASE_URL", dsn)
    add_org(dsn, "Lab One", "lab")
    channel = add_channel(dsn, "Lab One", "web", SITE_MAP, via="sitemap", only=["/news/"])
    with psycopg.connect(dsn, autocommit=True) as run_going:
        run_going.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        assert main(["paths", str(channel), "/news/", "/model-*"]) == 1
        assert "A run of fetch is going" in capsys.readouterr().err
    assert one(db, "SELECT only_paths FROM channel")["only_paths"] == ["/news/"]
