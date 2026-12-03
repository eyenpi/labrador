"""The filter on a case: the case's items only, Jev's stored answers, and nothing written for the case."""

from datetime import datetime, timedelta

from labrador.filter.run import on_case, run
from tests.made_up import UTC, Clock, add_case, add_channel, count
from tests.made_up_jev import KEPT, OFF_TOPIC, QUICK, Jev
from tests.test_filter_run import add_item, results

START, END = datetime(2026, 11, 9, tzinfo=UTC), datetime(2026, 11, 16, 14, 30, tzinfo=UTC)
WORDS = " ".join(f"word{n}" for n in range(40))


def lab(db):
    """A case with two events on Lab One's sitemap, and items inside and outside its window."""
    sitemap = add_channel(db, "web", "https://lab.example/sitemap.xml", "sitemap")
    other = add_channel(db, "web", "https://other.example/feed.xml", "feed", org="Other Lab")
    add_item(db, sitemap, "https://lab.example/news/essay", "The essay", published=None, seen=END + timedelta(days=9))
    add_item(db, sitemap, "https://lab.example/news/office", "The office", published=END - timedelta(days=3))
    add_item(db, sitemap, "https://lab.example/news/old", "Too old", published=START - timedelta(days=1))
    add_item(db, other, "https://other.example/news/rival", "A rival's post", published=END - timedelta(days=2))
    add_case(
        db, 1, START, END,
        # Fetch could not date the essay. The case gives its time by hand.
        (sitemap, "https://lab.example/news/essay", END - timedelta(days=2)),
        (sitemap, "https://lab.example/news/office"),
    )
    return sitemap, other


def go(dsn, jev, number=1, clock=None):
    return on_case(dsn, QUICK, number, key="k", transport=jev.transport, clock=clock or Clock())


def test_a_case_decides_its_own_items_and_says_every_event_was_kept(dsn, db):
    lab(db)
    jev = Jev()
    run(dsn, QUICK, key="k", transport=jev.transport, clock=Clock())
    asked, rows = len(jev.asked), count(db, "filter_result")

    lines, every = go(dsn, jev)

    text = "\n".join(lines)
    assert every
    assert "The essay" in text and "The office" in text
    # Before its window, and on a channel that is not the case's.
    assert "Too old" not in text and "A rival's post" not in text
    assert lines[-1] == "Every event of case 1 was kept."
    # Jev's stored answers were used, and nothing was written for the case.
    assert (len(jev.asked), count(db, "filter_result")) == (asked, rows)


def test_a_case_names_each_event_that_was_not_kept(dsn, db):
    lab(db)
    jev = Jev()
    jev.put("The office", OFF_TOPIC)
    lines, every = go(dsn, jev)
    assert not every
    assert lines[-1] == "Not kept: An event, not information: off topic."


def test_an_item_of_the_case_with_no_answers_is_asked_first_and_its_answers_are_kept(dsn, db):
    lab(db)
    jev = Jev()
    lines, every = go(dsn, jev)
    # Only the case's two items were sent, and their regular results hold the answers for next time.
    assert sorted(jev.asked) == ["The essay", "The office"]
    assert sorted(results(db)) == ["The essay", "The office"]
    go(dsn, jev)
    assert len(jev.asked) == 2


def test_a_repeat_is_looked_for_among_the_case_s_items_only(dsn, db):
    sitemap, other = lab(db)
    # The rival's post came first with the same text. It is not one of the case's items.
    add_item(db, other, "https://other.example/news/copy", "The first copy", text=WORDS, published=END - timedelta(days=6))
    add_item(db, sitemap, "https://lab.example/news/copy", "Our copy", text=WORDS, published=END - timedelta(days=5))
    jev = Jev()
    run(dsn, QUICK, key="k", transport=jev.transport, clock=Clock())
    assert results(db)["Our copy"][0][0] == "repeat"

    lines, every = go(dsn, jev)

    ours = next(line for line in lines if "Our copy" in line)
    assert "kept" in ours and "repeat" not in ours


def test_a_case_that_does_not_exist_says_so(dsn, db):
    lines, every = go(dsn, Jev(), number=9)
    assert (lines, every) == (["There is no case 9."], False)


def test_a_case_says_so_when_another_run_holds_the_lock(dsn, db):
    import psycopg

    from labrador.filter.run import LOCK

    lab(db)
    with psycopg.connect(dsn, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        lines, every = go(dsn, Jev())
    assert "Another run of the filter holds the lock, so Jev was not asked about items with no answers." in lines


def test_a_case_with_no_event_on_our_channels_says_it_can_not_run(dsn, db):
    # As case 4: its events are on a site we do not follow.
    add_case(db, 4, START, END, (None, "https://investor.example/news/model"), (None, None))
    lines, every = go(dsn, Jev(), number=4)
    assert (lines[-1], every) == ("Case 4 has no event on a channel we follow, so there is nothing for the filter to keep.", False)


def test_an_event_that_repeats_a_kept_item_of_the_case_counts_as_kept(dsn, db):
    # Ali's decision of 1 December 2026: an event that is a repeat counts as kept when its first item
    # is kept. A post that says only "Dario is right" and points to Dario's post is carried by that post.
    from tests.made_up_jev import OFF_TOPIC

    x = add_channel(db, "x", "LabOne")
    add_item(db, x, "x:post:1", "Lab One's post", text="We will slow our next training run while evaluators test it.",
             published=END - timedelta(days=3))
    add_item(db, x, "x:post:2", "A reply", text="Lab One is right https://x.com/LabOne/status/1", published=END - timedelta(days=2))
    add_case(db, 6, START, END, (x, "https://x.com/LabTwo/status/2"))
    jev = Jev()
    jev.put("A reply", {"states_fact": 0.08, "about_ai": 0.6, "pointer_only": 0.88, "names_others": 0.92})

    lines, every = go(dsn, jev, number=6)
    reply = next(line for line in lines if "A reply" in line)
    assert "repeat of item" in reply and every
    assert lines[-1] == "Every event of case 6 was kept."

    # When the first item is not kept, neither is the repeat.
    jev.put("Lab One's post", OFF_TOPIC)
    db.execute("DELETE FROM filter_result")
    lines, every = go(dsn, jev, number=6)
    assert not every and lines[-1].startswith("Not kept: An event, repeat of item")


def test_the_last_line_names_an_event_on_our_channels_that_the_case_gives_no_address_for(dsn, db):
    sitemap, other = lab(db)
    db.execute(
        "INSERT INTO case_event (case_id, public_at, time_from, address, channel_id, what)"
        " VALUES (1, %s, 'the press', NULL, %s, 'A post the essay is quoted in')",
        (END - timedelta(days=2), sitemap),
    )
    lines, every = go(dsn, Jev())
    assert lines[-1] == (
        "Every event of case 1 that the filter can check was kept."
        " Not checked, since the case gives no address: A post the essay is quoted in."
    )
    assert every


def test_the_last_line_names_an_event_on_no_channel_we_follow(dsn, db):
    lab(db)
    db.execute(
        "INSERT INTO case_event (case_id, public_at, time_from, address, channel_id, what)"
        " VALUES (1, %s, 'the press', NULL, NULL, 'A filing elsewhere')",
        (END - timedelta(days=2),),
    )
    lines, every = go(dsn, Jev())
    assert lines[-1] == "Every event of case 1 that the filter can check was kept. Not on a channel we follow: A filing elsewhere."


def test_a_case_whose_events_on_our_channels_have_no_address_says_nothing_could_be_checked(dsn, db):
    sitemap = add_channel(db, "web", "https://lab.example/sitemap.xml", "sitemap")
    add_case(db, 7, START, END)
    db.execute(
        "INSERT INTO case_event (case_id, public_at, time_from, address, channel_id, what)"
        " VALUES (7, %s, 'the press', NULL, %s, 'A post with no known address')",
        (END - timedelta(days=2), sitemap),
    )
    lines, every = go(dsn, Jev(), number=7)
    assert (lines[-1], every) == (
        "No event of case 7 could be checked. Not checked, since the case gives no address: A post with no known address.",
        False,
    )


def test_a_pre_release_of_a_case_is_routine(dsn, db):
    github = add_channel(db, "github", "lab-one")
    nightly = add_item(db, github, "gh:release:lab-one/tool@v2.0.0-nightly.1", "Nightly", published=END - timedelta(days=1))
    db.execute("""UPDATE item SET record = '{"prerelease": true}' WHERE id = %s""", (nightly,))
    add_case(db, 8, START, END, (github, "https://github.com/lab-one/tool/releases/tag/v2.0.0-nightly.1"))
    jev = Jev()
    jev.put("Nightly", KEPT)
    lines, every = go(dsn, jev, number=8)
    assert any("routine: a pre-release" in line and "Nightly" in line for line in lines)


def test_a_reaction_on_x_to_a_kept_item_of_another_account_is_kept_in_the_case_too(dsn, db):
    from tests.made_up_jev import ROUTINE
    from tests.test_filter_run import add_post

    lead = add_channel(db, "x", "LabLead")
    other = add_channel(db, "x", "OtherBoss")
    essay = add_post(db, lead, 101, "LabLead", "1", "The essay", published=END - timedelta(days=3))
    add_post(db, other, 201, "OtherBoss", "2", "Right", quotes=101, published=END - timedelta(days=2))
    add_case(db, 1, START, END, (lead, "https://x.com/LabLead/status/101"), (other, "https://x.com/OtherBoss/status/201"))
    jev = Jev()
    jev.put("The essay", KEPT)
    jev.put("Right", ROUTINE)

    lines, every = go(dsn, jev)

    assert every and lines[-1] == "Every event of case 1 was kept."
    assert any(f"kept: a reaction to item {essay}" in line and "Right" in line for line in lines)
