"""The first message of a run's session: the day's items with the filter's result as a hint, the open
threads, and each fund's positions in its newest document public by T. And the view day_item, where every agent
reads the day's items by the same rule."""

from datetime import datetime, timedelta, timezone

from labrador.core.settings import Settings
from labrador.insights import ai, day
from labrador.insights.tools import answer
from labrador.register import agent as register_agent
from tests.made_up.day import HOUR, T, item, rows, sim_run, simulation

DAY = timedelta(days=1)
AGENTS = {"lead": {"id": "agent_lead", "version": 1}}


def holding(db, document, public, name, ticker):
    db.execute(
        "INSERT INTO holding (fund, document, kind, data_as_of, public_at, public_from, name, ticker, exchange,"
        " weight_pct, address) VALUES ('Fund One', %s, 'full', '2026-06-30', %s, 'made up', %s, %s, 'US', 4.1, 'https://f.example')",
        (document, public, name, ticker),
    )


def test_a_simulated_day_lists_what_came_since_the_day_before_its_threads_and_its_holdings(db, dsn):
    yesterday = item(db, "https://lab.example/yesterday", title="Yesterday's post", published=T - DAY - HOUR)
    today = item(db, "https://lab.example/today", title="Today's post", published=T - HOUR)
    item(db, "https://lab.example/tomorrow", title="Tomorrow's post", published=T + HOUR)
    db.execute(
        "INSERT INTO filter_result (item_id, questions, model, settings, result, reason, run_at, decided_at)"
        " VALUES (%s, 2, 'jev', '{}', 'kept', 'kept: first hand', now(), now())", (today,))
    holding(db, "Old report", T - 60 * DAY, "Old Holding Inc", "OLD")
    holding(db, "New report", T - 10 * DAY, "Chip Maker Inc", "CHIP")
    holding(db, "Later report", T + DAY, "Later Holding Inc", "LATER")
    scope = simulation(dsn)
    with day.begin(dsn, T - DAY, scope, Settings(), AGENTS) as before:
        answer(before, "lead", "thread", {"action": "open", "title": "A launch", "summary": "A lab launched a model.",
                                          "items": [{"item": yesterday, "why": "w"}], "reason": "r"})

    with day.begin(dsn, T, scope, Settings(), AGENTS) as run:
        message = day.first_message(run)

    assert "2026-09-28 13:00 UTC" in message
    assert f"[{today}] 2026-09-28 12:00 UTC | Lab One, web | Today's post | filter: kept (kept: first hand)" in message
    assert f"[{yesterday}]" not in message.split("Open threads")[0]
    assert "Tomorrow's post" not in message
    assert "A launch | A lab launched a model. | opened 2026-09-27, last news 2026-09-27, 1 item" in message
    assert "Chip Maker Inc (CHIP, US) 4.1%" in message
    assert "Old Holding Inc" not in message and "Later Holding Inc" not in message


def test_a_live_run_lists_what_was_first_seen_since_the_last_finished_live_run_and_not_old_news(db, dsn):
    done = day.begin(dsn, T - DAY, None, Settings(), AGENTS)
    done.close()
    db.execute("UPDATE day_run SET status = 'finished'")
    before = item(db, "https://lab.example/before", title="Seen before", seen=T - DAY - HOUR, first_poll=False)
    fresh = item(db, "https://lab.example/fresh", title="Fresh", seen=T - HOUR, first_poll=False)
    old_news = item(db, "https://lab.example/old", title="Old news", seen=T - HOUR, first_poll=True)

    with day.begin(dsn, T, None, Settings(), AGENTS) as run:
        listed = day.first_message(run).split("Open threads")[0]

    assert f"[{fresh}]" in listed
    assert f"[{before}]" not in listed and f"[{old_news}]" not in listed


def test_a_long_title_is_cut_at_the_setting_in_the_first_message(db, dsn):
    from labrador.core.settings import Settings
    from tests.made_up.day import HOUR, T, item, sim_run

    item(db, "https://lab.example/long", title="Word " * 30, published=T - HOUR)
    with sim_run(dsn, settings=Settings(first_message_title_chars=20)) as run:
        message = day.first_message(run)

    assert "Word Word Word Word " in message and "Word Word Word Word Word" not in message


def test_an_item_with_no_title_such_as_a_post_shows_the_start_of_its_text(db, dsn):
    # X gives a post no title. Without its words the lead can't tell one post from another without reading each.
    from tests.made_up.day import sim_run

    post = item(db, "https://x.example/lab/status/1", title=None, text="Our agent now books\nand pays for you. " + "More " * 40,
                published=T - HOUR)
    with sim_run(dsn, settings=Settings(first_message_title_chars=40)) as run:
        message = day.first_message(run)

    assert f"[{post}] 2026-09-28 12:00 UTC | Lab One, web | Our agent now books and pays for you. Mo |" in message


def test_what_the_run_before_could_not_do_is_in_the_next_days_first_message(db, dsn):
    # A run's brief said a thread should get a reading first thing next run. The next day's lead never saw it.
    from tests.made_up.day import sim_run

    scope = simulation(dsn)
    for at, could_not in ((T - 2 * DAY, "Nothing."), (T - DAY, "Thread 82 got no reading: the run's calls ran out.")):
        with sim_run(dsn, at=at, simulation_id=scope) as before:
            answer(before, "lead", "write_brief", {"headline": "A quiet day.", "stories": [], "watching": [], "instructions": [],
                                                   "could_not": could_not})
    with sim_run(dsn, at=T, simulation_id=scope) as run:
        message = day.first_message(run)
    with sim_run(dsn, at=T + DAY, simulation_id=simulation(dsn)) as other:
        elsewhere = day.first_message(other)

    assert "What the run of 2026-09-27 13:00 UTC could not do: Thread 82 got no reading: the run's calls ran out." in message
    assert "could not do" not in elsewhere


def test_a_live_run_lists_no_item_published_long_before_t_and_no_thread_quiet_for_long(db, dsn):
    # Ali, 3 December 2026: the agents read the new news. An old article that a channel shows only now is not news.
    stale = item(db, "https://lab.example/stale", title="An old article", published=T - 30 * DAY, seen=T - HOUR,
                 first_poll=False)
    fresh = item(db, "https://lab.example/fresh", title="Fresh", published=T - 2 * HOUR, seen=T - HOUR, first_poll=False)
    launch = item(db, "https://lab.example/launch", title="A launch", published=T - 11 * DAY, seen=T - 11 * DAY,
                  first_poll=False)
    with day.begin(dsn, T - 10 * DAY, None, Settings(), AGENTS) as before:
        opened = answer(before, "lead", "thread", {"action": "open", "title": "A quiet launch", "summary": "s",
                                                   "items": [{"item": launch, "why": "w"}], "reason": "r"})
        assert not opened.is_error, opened.text
    db.execute("UPDATE day_run SET status = 'finished'")

    with day.begin(dsn, T, None, Settings(), AGENTS) as run:
        message = day.first_message(run)

    listed, threads = message.split("Open threads")
    assert f"[{fresh}]" in listed and f"[{stale}]" not in listed
    assert "A quiet launch" not in threads


def test_a_live_runs_agents_read_the_days_items_from_the_view_day_item_by_the_rule_of_the_list(db, dsn):
    # Ali, 3 December 2026: the agents query the day's items, rather than get all of them in the first message.
    done = day.begin(dsn, T - DAY, None, Settings(), AGENTS)
    done.close()
    db.execute("UPDATE day_run SET status = 'finished'")
    item(db, "https://lab.example/before", seen=T - DAY - HOUR, first_poll=False)
    fresh = item(db, "https://lab.example/fresh", seen=T - HOUR, first_poll=False)
    item(db, "https://lab.example/old", seen=T - HOUR, first_poll=True)
    item(db, "https://lab.example/stale", published=T - 30 * DAY, seen=T - HOUR, first_poll=False)
    item(db, "https://lab.example/later", seen=T + HOUR, first_poll=False)
    # Ali, 5 December 2026: a page dated with no time can go up days after its date, as Dario Amodei's essay dated
    # 30 November went up on 3 December. A regular poll that first saw it today says it is new. A page dated long
    # before, a first poll's find, or an item with a time of its own was only listed late.
    on_the_25th = datetime(2026, 9, 25, tzinfo=timezone.utc)
    dated = item(db, "https://lab.example/dated", published=on_the_25th, seen=T - HOUR, first_poll=False)
    item(db, "https://lab.example/dated-first-poll", published=on_the_25th, seen=T - HOUR, first_poll=True)
    item(db, "https://lab.example/listed-late", published=on_the_25th - 30 * DAY, seen=T - HOUR, first_poll=False)
    item(db, "https://lab.example/timed", published=T - 3 * DAY, seen=T - HOUR, first_poll=False)
    db.execute("UPDATE item SET published_date_only = true WHERE key LIKE '%dated%' OR key LIKE '%listed-late'")

    with day.begin(dsn, T, None, Settings(), AGENTS) as run:
        listed = rows(answer(run, "lead", "query", {"sql": "SELECT id FROM day_item ORDER BY id"}))

    assert listed == [[fresh], [dated]]


def test_a_simulated_days_items_are_in_day_item_with_the_filters_hint_for_each_team_and_the_register_agent(db, dsn):
    item(db, "https://lab.example/yesterday", published=T - DAY - HOUR)
    today = item(db, "https://lab.example/today", title="Today's post", published=T - HOUR)
    item(db, "https://lab.example/tomorrow", published=T + HOUR)
    db.execute(
        "INSERT INTO filter_result (item_id, questions, model, settings, result, reason, run_at, decided_at)"
        " VALUES (%s, 2, 'jev', '{}', 'kept', 'kept: first hand', now(), now())", (today,))
    asked = {"sql": "SELECT id, time, owner, connector, title, filter, filter_reason FROM day_item ORDER BY id"}

    with sim_run(dsn) as run:
        lead = rows(answer(run, "lead", "query", asked))
    with ai.ai_views(dsn, run.id) as ai_run:
        ai_team = rows(answer(ai_run, ai.AGENT, "query", asked))
    with register_agent.views(dsn, run.id) as register_run:
        register = rows(answer(register_run, register_agent.AGENT, "query", asked))

    expected = [[today, "2026-09-28T12:00:00+00:00", "Lab One", "web", "Today's post", "kept", "kept: first hand"]]
    assert (lead, ai_team, register) == (expected, expected, expected)
