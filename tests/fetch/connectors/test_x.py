"""The X connector, against made-up answers in the shape of the X API v2."""

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode

import psycopg
import pytest
from psycopg.rows import dict_row

from labrador.core.settings import Settings
from labrador.fetch.cases import pairs, period_pairs
from labrador.fetch.connectors import x
from labrador.fetch.evaluate import report
from labrador.fetch.run import CantPoll, run, x_money
from tests.made_up import NOON, UTC, Clock, Net, add_case, add_channel, count, keys, one, polls

API = "https://api.x.com/2"
JSON = "application/json; charset=utf-8"

# Every field a post has that an app's own key may read.
POST_FIELDS = (
    "article,attachments,author_id,card_uri,community_id,context_annotations,conversation_id,created_at,"
    "display_text_range,edit_controls,edit_history_tweet_ids,entities,geo,id,in_reply_to_user_id,lang,"
    "media_metadata,note_tweet,paid_partnership,possibly_sensitive,public_metrics,referenced_tweets,"
    "reply_settings,scopes,text,withheld"
)

# X is on, and a first poll reaches back a week from NOON, to 2026-11-22 12:00 UTC. No tries inside a run. X is
# read at noon, the hour these tests' days start.
X_ON = Settings(
    connectors_on=["web", "page", "openalex", "github", "huggingface", "x"],
    first_poll_days=7,
    retry_waits_seconds=[],
    x_read_hour=12,
)


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "made-up-bearer")


def user(user_id, username, name="Lab One"):
    """One user as X gives it with every field asked for."""
    return {
        "id": user_id,
        "name": name,
        "username": username,
        "created_at": "2015-03-02T17:04:11.000Z",
        "description": "A made-up lab. We build made-up models.",
        "entities": {"url": {"urls": [{"start": 0, "end": 23, "url": "https://t.co/madeup1",
                                       "expanded_url": "https://lab.example", "display_url": "lab.example"}]}},
        "location": "Nowhere",
        "most_recent_tweet_id": "1862000000000000400",
        "pinned_tweet_id": "1862000000000000100",
        "profile_image_url": "https://pbs.twimg.example/profile_images/1/made_up_normal.jpg",
        "protected": False,
        "public_metrics": {"followers_count": 123456, "following_count": 12, "tweet_count": 3456,
                           "listed_count": 789, "like_count": 10},
        "url": "https://t.co/madeup1",
        "verified": True,
        "verified_type": "business",
    }


def post(post_id, created_at, text, author_id, **more):
    """One post as X gives it with every field asked for."""
    return {
        "id": post_id,
        "text": text,
        "edit_history_tweet_ids": [post_id],
        "author_id": author_id,
        "conversation_id": post_id,
        "created_at": created_at,
        "lang": "en",
        "possibly_sensitive": False,
        "reply_settings": "everyone",
        "edit_controls": {"edits_remaining": 5, "is_edit_eligible": False, "editable_until": created_at},
        "public_metrics": {"retweet_count": 31, "reply_count": 7, "like_count": 402, "quote_count": 5,
                           "bookmark_count": 22, "impression_count": 51000},
        "entities": {
            "urls": [{"start": 50, "end": 73, "url": "https://t.co/madeup2",
                      "expanded_url": "https://lab.example/news/model-seven", "display_url": "lab.example/news/m…"}],
            "hashtags": [{"start": 0, "end": 6, "tag": "Model"}],
        },
        "context_annotations": [{"domain": {"id": "46", "name": "Business Taxonomy"},
                                 "entity": {"id": "1557697333571112960", "name": "Technology"}}],
        **more,
    }


def put(net, address, value, **how):
    net.put(address, json.dumps(value), type=JSON, **how)


def lookup_address(handle):
    """The address of the look-up of an account by its handle. Only its id is wanted, so no field is asked for."""
    return f"{API}/users/by/username/{handle}"


def lookup(net, handle, found):
    """X's answer with no field asked for: the account's id, name and handle."""
    put(net, lookup_address(handle), {"data": {name: found[name] for name in ("id", "name", "username")}})


def timeline_address(user_id, size=100, token=None, **window):
    """The address of one page of a user's timeline: original posts only, with every field and not the author."""
    query = {
        "max_results": size,
        "exclude": "retweets,replies",
        "tweet.fields": POST_FIELDS,
        **window,
    }
    if token:
        query["pagination_token"] = token
    return f"{API}/users/{user_id}/tweets?" + urlencode(query, safe=",:")


def timeline(net, author, pages, size=100, **window):
    """A user's timeline, newest first, a page at a time. Each page but the last points to the next."""
    for n, posts in enumerate(pages):
        meta = {"result_count": len(posts)}
        if posts:
            meta |= {"newest_id": posts[0]["id"], "oldest_id": posts[-1]["id"]}
        if n + 1 < len(pages):
            meta["next_token"] = f"page{n + 2}token"
        answer = {"data": posts, "meta": meta} if posts else {"meta": meta}
        put(net, timeline_address(author["id"], size, f"page{n + 1}token" if n else None, **window), answer)


def items(db):
    return {i["key"]: i for i in db.execute("SELECT * FROM item")}


LAB = user("1500000000000000001", "LabOne")
WEEK_BACK = {"start_time": "2026-11-22T12:00:00Z"}


def test_a_first_poll_turns_the_timeline_into_items(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    net = Net()
    lookup(net, "LabOne", LAB)
    long_text = "Model Seven is out today. " + "It reads, writes and checks code. " * 12
    newest = post("1862000000000000400", "2026-11-28T10:00:00.000Z", "Model Seven is out today. It reads…",
                  LAB["id"], note_tweet={"text": long_text})
    quote = post("1862000000000000300", "2026-11-27T09:30:00.000Z", "Our evals, in one thread below.", LAB["id"],
                 referenced_tweets=[{"type": "quoted", "id": "1861000000000000001"}])
    older = post("1862000000000000200", "2026-11-25T08:00:00.000Z", "#Model Six gets cheaper https://t.co/madeup2",
                 LAB["id"])
    oldest = post("1862000000000000100", "2026-11-23T08:00:00.000Z", "A made-up hiring post.", LAB["id"])
    timeline(net, LAB, [[newest, quote, older], [oldest]], **WEEK_BACK)

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    found = items(db)
    assert sorted(found) == [
        "x:post:1862000000000000100",
        "x:post:1862000000000000200",
        "x:post:1862000000000000300",
        "x:post:1862000000000000400",
    ]
    first = found["x:post:1862000000000000400"]
    assert first["address"] == "https://x.com/LabOne/status/1862000000000000400"
    # A long post's text is its whole text, not the cut one.
    assert first["text"] == long_text
    assert first["title"] is None
    assert first["published_at"] == datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    assert first["published_date_only"] is False
    # The record is the post as it came, and nothing else about its author.
    assert first["record"] == {"data": newest}
    assert found["x:post:1862000000000000300"]["text"] == "Our evals, in one thread below."
    assert found["x:post:1862000000000000300"]["record"]["data"]["referenced_tweets"][0]["type"] == "quoted"
    assert polls(db) == [("ok", 4)]
    # The account looked up, then four posts.
    assert one(db, 'SELECT cost FROM "fetch"')["cost"] == Decimal("0.03")
    assert {s["first_poll"] for s in db.execute("SELECT first_poll FROM sighting")} == {True}
    # Every request carried the key.
    assert {net.sent_key[address] for address in net.requests} == {"Bearer made-up-bearer"}
    # The next poll needs the account's id and the newest post held.
    memory = one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"]
    assert memory == {"user_id": "1500000000000000001", "last_post_id": "1862000000000000400"}


def test_a_second_poll_asks_only_for_what_is_newer_and_adds_nothing_twice(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    net, clock = Net(), Clock(NOON)
    lookup(net, "LabOne", LAB)
    held = post("1862000000000000400", "2026-11-28T10:00:00.000Z", "Model Seven is out.", LAB["id"])
    timeline(net, LAB, [[held]], **WEEK_BACK)
    run(dsn, X_ON, transport=net.transport, clock=clock)

    # The next day X gives one new post, and the held one again.
    new = post("1862000000000000900", "2026-11-29T18:00:00.000Z", "A made-up talk tonight.", LAB["id"])
    timeline(net, LAB, [[new, held]], since_id="1862000000000000400")
    clock.forward(days=1)
    run(dsn, X_ON, transport=net.transport, clock=clock)

    assert keys(db) == ["x:post:1862000000000000400", "x:post:1862000000000000900"]
    # The account was looked up once.
    assert net.asked(lookup_address("LabOne")) == 1
    sighted = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id ORDER BY i.key")
    assert [(s["key"], s["first_poll"]) for s in sighted] == [
        ("x:post:1862000000000000400", True),
        ("x:post:1862000000000000900", False),
    ]

    # A day with nothing new adds nothing and keeps the newest post held.
    timeline(net, LAB, [[]], since_id="1862000000000000900")
    clock.forward(days=1)
    run(dsn, X_ON, transport=net.transport, clock=clock)

    assert polls(db) == [("ok", 1), ("ok", 1), ("ok", 0)]
    # The look-up and a post, then two posts, then nothing.
    costs = [p["cost"] for p in db.execute('SELECT cost FROM "fetch" ORDER BY id')]
    assert costs == [Decimal("0.015"), Decimal("0.01"), Decimal("0")]
    assert one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"]["last_post_id"] == "1862000000000000900"


def test_x_is_read_once_a_day_by_the_timers_first_run_at_or_after_its_hour(db, dsn):
    # Ali, 5 December 2026: X is read just before the day's run at 13:00 UTC. Read at 00:00, its posts of the
    # morning waited a day and a half for a run.
    add_channel(db, "x", "LabOne")
    net, clock = Net(), Clock(datetime(2026, 11, 29, 0, 5, tzinfo=UTC))
    lookup(net, "LabOne", LAB)
    held = post("1862000000000000400", "2026-11-28T10:00:00.000Z", "Model Seven is out.", LAB["id"])
    timeline(net, LAB, [[held]], start_time="2026-11-22T00:05:00Z")
    timeline(net, LAB, [[]], since_id="1862000000000000400")
    read_at_one = X_ON.model_copy(update={"x_read_hour": 13})

    read = []
    for time in ("2026-11-29 00:05", "2026-11-29 12:05", "2026-11-29 13:05", "2026-11-29 14:05",
                 "2026-11-30 00:05", "2026-11-30 12:05", "2026-11-30 13:05", "2026-11-30 14:05"):
        clock.time = datetime.fromisoformat(time + "+00:00")
        asked = len(net.requests)
        run(dsn, read_at_one, transport=net.transport, clock=clock)
        if len(net.requests) > asked:
            read.append(time)

    # Its first poll is due at once. Then it is read at 13:00 each day, and not a day after its last read.
    assert read == ["2026-11-29 00:05", "2026-11-29 13:05", "2026-11-30 13:05"]
    assert [status for status, _ in polls(db)] == ["ok"] * 3


def test_a_refused_key_pauses_the_whole_connector_and_a_missing_key_asks_nothing(db, dsn, monkeypatch):
    add_channel(db, "x", "LabOne")
    add_channel(db, "x", "AdaExample")
    net = Net()
    for handle in ("LabOne", "AdaExample"):
        put(net, lookup_address(handle),
            {"title": "Unauthorized", "type": "about:blank", "status": 401, "detail": "Unauthorized"}, status=401)

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    # The first 401 stops the connector: the other channel is not asked.
    assert len(net.requests) == 1
    assert polls(db) == [("refused", 0)]
    problem = one(db, "SELECT kind, connector, what FROM problem WHERE kind <> 'x_stream_away'")
    assert (problem["kind"], problem["connector"]) == ("key_refused", "x")
    assert "made-up-bearer" not in json.dumps(problem)

    db.execute('DELETE FROM "fetch"')
    db.execute("DELETE FROM problem WHERE kind <> 'x_stream_away'")
    monkeypatch.delenv("X_BEARER_TOKEN")
    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    assert len(net.requests) == 1
    assert polls(db) == [("refused", 0)]
    assert "X_BEARER_TOKEN" in one(db, "SELECT what FROM problem WHERE kind <> 'x_stream_away'")["what"]


ADA = user("1550000000000000001", "AdaExample", name="Ada Example")


# A run also opens a problem while posts on X are held and the deletion stream is away. These
# tests hold posts with no stream, and are about the money problems, so they read the others.

def followed(net, clock, db, dsn):
    """Two accounts, each with its first poll done at NOON, holding one post."""
    lab = add_channel(db, "x", "LabOne")
    ada = add_channel(db, "x", "AdaExample")
    for account, post_id in ((LAB, "1862000000000000400"), (ADA, "1862000000000000410")):
        lookup(net, account["username"], account)
        timeline(net, account, [[post(post_id, "2026-11-28T10:00:00.000Z", "A made-up post.", account["id"])]],
                 **WEEK_BACK)
    run(dsn, X_ON, transport=net.transport, clock=clock)
    assert polls(db) == [("ok", 1), ("ok", 1)]
    return lab, ada


def test_the_daily_cap_stops_x_channels_until_the_next_day_and_opens_one_problem(db, dsn):
    net, clock = Net(), Clock(NOON)
    lab, ada = followed(net, clock, db, dsn)
    # The cap pays for one page of six posts. Two come, and then less than X's least page of five is left.
    capped = X_ON.model_copy(update={"x_daily_cap_usd": 0.03})
    newer = {"LabOne": "1862000000000000400", "AdaExample": "1862000000000000410"}
    for account, post_id in ((LAB, "1862000000000000500"), (ADA, "1862000000000000510")):
        two = [post(post_id, "2026-11-30T08:00:00.000Z", "A made-up post.", account["id"]),
               post(str(int(post_id) - 1), "2026-11-30T07:00:00.000Z", "Another one.", account["id"])]
        timeline(net, account, [two], size=6, since_id=newer[account["username"]])
    clock.forward(days=1)
    run(dsn, capped, transport=net.transport, clock=clock)

    # Whichever channel came first was read. The other was not asked, and is not marked.
    asked = {name: net.asked(timeline_address(a["id"], 6, since_id=newer[name]))
             for name, a in (("LabOne", LAB), ("AdaExample", ADA))}
    assert sorted(asked.values()) == [0, 1]
    today = db.execute('SELECT channel_id, cost FROM "fetch" WHERE started_at = %s', (clock.now(),)).fetchall()
    assert len(today) == 1 and today[0]["cost"] == Decimal("0.01")
    waiting = ada if asked["LabOne"] else lab
    assert one(db, "SELECT last_polled_at FROM channel WHERE id = %s", waiting)["last_polled_at"] == NOON
    problem = one(db, "SELECT * FROM problem WHERE kind <> 'x_stream_away'")
    assert (problem["kind"], problem["connector"], problem["channel_id"]) == ("x_daily_cap", "x", None)
    assert "$0.010 of its $0.030" in problem["what"] and problem["try"]
    assert problem["cleared_at"] is None

    # An hour later the channel that waits is due, and X is not asked.
    clock.forward(hours=1)
    before = len(net.requests)
    run(dsn, capped, transport=net.transport, clock=clock)
    assert len(net.requests) == before
    assert one(db, "SELECT cleared_at FROM problem WHERE kind <> 'x_stream_away'")["cleared_at"] is None

    # The next day, UTC, it is read and the problem closes.
    clock.time = datetime(2026, 12, 1, 0, 5, tzinfo=UTC)
    run(dsn, capped, transport=net.transport, clock=clock)
    assert len(net.requests) == before + 1
    assert one(db, "SELECT cleared_at FROM problem WHERE kind <> 'x_stream_away'")["cleared_at"] == clock.now()
    assert count(db, "item") == 6


def test_first_polls_pay_from_their_own_budget_and_one_cut_short_keeps_the_history_it_read(db, dsn):
    add_channel(db, "x", "LabOne")
    add_channel(db, "x", "AdaExample")
    net, clock = Net(), Clock(NOON)
    # The budget pays for the look-up and one page of eight. One poll at a time, in the channels' order.
    budget = X_ON.model_copy(update={"x_first_poll_budget_usd": 0.05, "polls_at_once": 1})
    lookup(net, "LabOne", LAB)
    lookup(net, "AdaExample", ADA)
    eight = [post(f"18620000000000008{n:02}", f"2026-11-28T{n:02}:00:00.000Z", f"Post {n}.", LAB["id"])
             for n in range(8, 0, -1)]
    older = [post("1862000000000000700", "2026-11-23T08:00:00.000Z", "An older post.", LAB["id"])]
    timeline(net, LAB, [eight, older], size=8, **WEEK_BACK)

    run(dsn, budget, transport=net.transport, clock=clock)

    assert count(db, "item") == 8
    assert polls(db) == [("ok", 8)]
    assert one(db, 'SELECT cost FROM "fetch"')["cost"] == Decimal("0.05")
    assert net.asked(timeline_address(LAB["id"], 8, "page2token", **WEEK_BACK)) == 0
    # The second account's first poll could not be paid for, so it asked nothing and waits.
    assert [a for a in net.requests if "AdaExample" in a or ADA["id"] in a] == []
    problem = one(db, "SELECT * FROM problem WHERE kind <> 'x_stream_away'")
    assert (problem["kind"], problem["connector"]) == ("x_first_poll_budget", "x")
    assert "$0.050 of its $0.050" in problem["what"]

    # The next day the first account goes on from its newest post, paid from the day's cap.
    # The older posts its first poll did not reach are not read.
    newer = post("1862000000000000900", "2026-11-29T18:00:00.000Z", "A made-up talk.", LAB["id"])
    timeline(net, LAB, [[newer]], since_id="1862000000000000808")
    clock.forward(days=1)
    run(dsn, budget, transport=net.transport, clock=clock)

    assert polls(db) == [("ok", 8), ("ok", 1)]
    assert not [a for a in net.requests if "until_id" in a or "page2token" in a]
    assert [a for a in net.requests if "AdaExample" in a] == []
    assert one(db, "SELECT kind, cleared_at FROM problem WHERE kind <> 'x_stream_away'") == {"kind": "x_first_poll_budget", "cleared_at": None}

    # With a larger budget the second account has its first poll, and the problem closes.
    timeline(net, ADA, [[post("1862000000000000950", "2026-11-29T20:00:00.000Z", "Hello.", ADA["id"])]],
             start_time="2026-11-23T13:00:00Z")
    clock.forward(hours=1)
    run(dsn, budget.model_copy(update={"x_first_poll_budget_usd": 1}), transport=net.transport, clock=clock)

    assert "x:post:1862000000000000950" in keys(db)
    assert one(db, "SELECT cleared_at FROM problem WHERE kind <> 'x_stream_away'")["cleared_at"] == clock.now()


def test_a_later_poll_cut_short_by_the_cap_is_finished_by_the_next_poll_without_asking_twice(db, dsn):
    net, clock = Net(), Clock(NOON)
    followed(net, clock, db, dsn)
    # The cap pays for one page of ten posts, and nothing more.
    capped = X_ON.model_copy(update={"x_daily_cap_usd": 0.05, "polls_at_once": 1})
    ten = [post(f"186200000000000{n}", "2026-11-30T08:00:00.000Z", f"Post {n}.", LAB["id"])
           for n in range(1010, 1000, -1)]
    timeline(net, LAB, [ten, []], size=10, since_id="1862000000000000400")
    clock.forward(days=1)
    run(dsn, capped, transport=net.transport, clock=clock)

    assert count(db, "item") == 2 + 10
    assert polls(db)[2:] == [("ok", 10)]
    assert net.asked(timeline_address(LAB["id"], 10, "page2token", since_id="1862000000000000400")) == 0
    assert one(db, "SELECT kind FROM problem WHERE kind <> 'x_stream_away'")["kind"] == "x_daily_cap"

    # The next day the posts between the last one held before and the oldest one read come first,
    # then what is new since the newest one read.
    gap = [post(f"18620000000000005{n:02}", "2026-11-29T20:00:00.000Z", f"Gap {n}.", LAB["id"]) for n in (3, 2, 1)]
    timeline(net, LAB, [gap], since_id="1862000000000000400", until_id="1862000000000001001")
    newest = post("1862000000000001100", "2026-12-01T09:00:00.000Z", "The newest.", LAB["id"])
    timeline(net, LAB, [[newest]], since_id="1862000000000001010")
    timeline(net, ADA, [[]], since_id="1862000000000000410")
    clock.forward(days=1)
    run(dsn, X_ON.model_copy(update={"polls_at_once": 1}), transport=net.transport, clock=clock)

    assert count(db, "item") == 2 + 10 + 3 + 1
    assert net.asked(timeline_address(LAB["id"], since_id="1862000000000000400", until_id="1862000000000001001")) == 1
    assert net.asked(timeline_address(LAB["id"], since_id="1862000000000001010")) == 1
    # No post was asked for twice: each address was asked once.
    assert len(net.requests) == len(set(net.requests))

    # The gap is closed. The day after, only what is newer is asked.
    timeline(net, LAB, [[]], since_id="1862000000000001100")
    clock.forward(days=1)
    run(dsn, X_ON, transport=net.transport, clock=clock)
    assert net.asked(timeline_address(LAB["id"], since_id="1862000000000001100")) == 1
    lab_pages = [address for address in net.requests if f"/users/{LAB['id']}/tweets" in address]
    assert len(lab_pages) == len(set(lab_pages))


@pytest.mark.parametrize("status", [503, 429])
def test_a_page_that_fails_fails_the_poll_and_keeps_what_was_paid_for(db, dsn, status):
    channel = add_channel(db, "x", "LabOne")
    net, clock = Net(), Clock(NOON)
    lookup(net, "LabOne", LAB)
    three = [post(f"186200000000000040{n}", "2026-11-28T10:00:00.000Z", f"Post {n}.", LAB["id"]) for n in (3, 2, 1)]
    last = post("1862000000000000300", "2026-11-27T10:00:00.000Z", "The oldest.", LAB["id"])
    timeline(net, LAB, [three, [last]], **WEEK_BACK)
    second_page = timeline_address(LAB["id"], 100, "page2token", **WEEK_BACK)
    put(net, second_page, {"title": "Service Unavailable", "status": status}, status=status)

    run(dsn, X_ON, transport=net.transport, clock=clock)

    poll = one(db, 'SELECT status, new_items, error, cost FROM "fetch"')
    assert (poll["status"], poll["new_items"]) == ("failed", 3) and str(status) in poll["error"]
    # The look-up and three posts were paid for.
    assert poll["cost"] == Decimal("0.025")
    assert count(db, "item") == 3
    # The account's id is kept. The window is not passed, so the next poll reads it again.
    assert one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"] == {"user_id": LAB["id"]}

    # An hour later the window reaches back from then.
    timeline(net, LAB, [three, [last]], start_time="2026-11-22T13:00:00Z")
    clock.forward(hours=1)
    run(dsn, X_ON, transport=net.transport, clock=clock)

    assert polls(db) == [("failed", 3), ("ok", 1)]
    assert count(db, "item") == 4
    assert {s["first_poll"] for s in db.execute("SELECT first_poll FROM sighting")} == {True}
    assert net.asked(lookup_address("LabOne")) == 1


def test_a_post_deleted_on_x_is_removed_with_its_sightings_and_nothing_else(db, dsn):
    net = Net()
    lookup(net, "LabOne", LAB)
    timeline(net, LAB, [[post("1862000000000000400", "2026-11-28T10:00:00.000Z", "Kept.", LAB["id"]),
                         post("1862000000000000040", "2026-11-27T10:00:00.000Z", "Deleted on X.", LAB["id"])]],
             **WEEK_BACK)
    add_channel(db, "x", "LabOne")
    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    assert x.remove(db, "1862000000000000040") is True

    assert keys(db) == ["x:post:1862000000000000400"]
    assert one(db, "SELECT count(*) AS n FROM sighting")["n"] == 1
    # A post that is not held, or an id that only begins like one, removes nothing.
    assert x.remove(db, "1862000000000000040") is False
    assert x.remove(db, "186200000000000040") is False
    assert keys(db) == ["x:post:1862000000000000400"]


def test_an_address_that_is_not_a_handle_fails_and_asks_nothing(db, dsn):
    for address in ("@LabOne", "https://x.com/LabOne", "AHandleTooLongForX"):
        add_channel(db, "x", address)
    net = Net()

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    assert net.requests == []
    assert [p["error"] for p in db.execute('SELECT error FROM "fetch" ORDER BY channel_id')] == [
        "@LabOne is not an X handle",
        "https://x.com/LabOne is not an X handle",
        "AHandleTooLongForX is not an X handle",
    ]


def test_a_handle_x_does_not_know_fails_the_poll(db, dsn):
    add_channel(db, "x", "NoSuchLab")
    net = Net()
    # X answers a look-up of no one with a 200 and an error.
    put(net, lookup_address("NoSuchLab"),
        {"errors": [{"value": "NoSuchLab", "detail": "Could not find user with username: [NoSuchLab].",
                     "title": "Not Found Error", "resource_type": "user", "parameter": "username",
                     "resource_id": "NoSuchLab", "type": "https://api.x.com/2/problems/resource-not-found"}]})

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT status, error, cost FROM "fetch"')
    assert poll["status"] == "failed" and "NoSuchLab" in poll["error"]
    assert poll["cost"] == 0
    assert len(net.requests) == 1


@pytest.mark.parametrize("ending", ["a body that is not what it says", "a 401"])
def test_what_was_paid_for_is_kept_however_a_later_page_ends(db, dsn, ending):
    channel = add_channel(db, "x", "LabOne")
    net = Net()
    lookup(net, "LabOne", LAB)
    three = [post(f"186200000000000040{n}", "2026-11-28T10:00:00.000Z", f"Post {n}.", LAB["id"]) for n in (3, 2, 1)]
    timeline(net, LAB, [three, []], **WEEK_BACK)
    second_page = timeline_address(LAB["id"], 100, "page2token", **WEEK_BACK)
    if ending == "a 401":
        put(net, second_page, {"title": "Unauthorized", "status": 401}, status=401)
    else:
        net.put(second_page, "<html>An error page, sent as JSON.</html>", type=JSON)

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    # The look-up and three posts were paid for, so they are stored and their cost is on the row.
    poll = one(db, 'SELECT status, new_items, cost FROM "fetch"')
    assert (poll["status"], poll["new_items"], poll["cost"]) == ("failed", 3, Decimal("0.025"))
    # The account's id is kept, so the next poll does not pay for the look-up again.
    assert one(db, "SELECT memory FROM channel WHERE id = %s", channel)["memory"] == {"user_id": LAB["id"]}


def test_the_budget_problem_closes_when_no_channel_waits_for_a_first_poll_any_more(db, dsn):
    add_channel(db, "x", "LabOne")
    net, clock = Net(), Clock(NOON)
    lookup(net, "LabOne", LAB)
    six = [post(f"186200000000000040{n}", "2026-11-28T10:00:00.000Z", f"Post {n}.", LAB["id"]) for n in (6, 5, 4, 3, 2, 1)]
    older = [post("1862000000000000300", "2026-11-27T10:00:00.000Z", "An older one.", LAB["id"])]
    # The budget pays for the look-up and one page of six posts.
    tight = X_ON.model_copy(update={"x_first_poll_budget_usd": 0.04})
    timeline(net, LAB, [six, older], size=6, **WEEK_BACK)

    run(dsn, tight, transport=net.transport, clock=clock)

    # The first poll was cut short, kept what it read, and counts as done.
    assert polls(db) == [("ok", 6)]
    assert one(db, "SELECT kind, cleared_at FROM problem WHERE kind <> 'x_stream_away'") == {"kind": "x_first_poll_budget", "cleared_at": None}

    # The next day the channel is read from the cap for the day. Nobody waits for the budget.
    timeline(net, LAB, [[]], since_id="1862000000000000406")
    clock.forward(days=1)
    run(dsn, tight, transport=net.transport, clock=clock)

    assert one(db, "SELECT cleared_at FROM problem WHERE kind <> 'x_stream_away'")["cleared_at"] == clock.now()


def test_an_account_x_refuses_to_show_fails_the_poll_and_is_not_read_as_empty(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    net, clock = Net(), Clock(NOON)
    lookup(net, "LabOne", LAB)
    # X answers 200 with an error and no posts, for an account that went protected or was suspended.
    refusal = {"errors": [{"title": "Authorization Error", "detail": f"Sorry, you are not authorized to see the user with id: [{LAB['id']}].",
                           "resource_type": "user", "parameter": "id", "resource_id": LAB["id"],
                           "type": "https://api.x.com/2/problems/not-authorized-for-resource"}]}
    put(net, timeline_address(LAB["id"], **WEEK_BACK), refusal)

    run(dsn, X_ON, transport=net.transport, clock=clock)

    poll = one(db, 'SELECT status, new_items, error FROM "fetch"')
    assert (poll["status"], poll["new_items"]) == ("failed", 0)
    assert "Authorization Error" in poll["error"]
    assert one(db, "SELECT failures FROM channel WHERE id = %s", channel)["failures"] == 1


def test_a_page_with_posts_and_an_error_beside_them_is_read(db, dsn):
    add_channel(db, "x", "LabOne")
    net = Net()
    lookup(net, "LabOne", LAB)
    one_post = post("1862000000000000400", "2026-11-28T10:00:00.000Z", "A post.", LAB["id"])
    # An error about something a post points to comes beside the posts, and is no failure.
    put(net, timeline_address(LAB["id"], **WEEK_BACK), {
        "data": [one_post], "meta": {"result_count": 1},
        "errors": [{"title": "Not Found Error", "detail": "Could not find tweet with id: [1].", "resource_type": "tweet"}],
    })

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    assert polls(db) == [("ok", 1)]


def test_a_money_problem_closes_when_x_is_switched_off(db, dsn):
    add_channel(db, "x", "LabOne")
    for kind in ("x_first_poll_budget", "x_daily_cap"):
        db.execute("INSERT INTO problem (kind, connector, what, since, try) VALUES (%s, 'x', 'spent', %s, 'raise it')", (kind, NOON))

    # X is not among the connectors that are on, so no channel waits for money any more.
    run(dsn, Settings(), transport=Net().transport, clock=Clock(NOON))

    assert [p["cleared_at"] for p in db.execute("SELECT cleared_at FROM problem WHERE kind <> 'x_stream_away'")] == [NOON, NOON]


def test_a_run_of_chosen_channels_leaves_the_money_problems_as_they_are(db, dsn):
    add_channel(db, "x", "LabOne")
    feed = add_channel(db, "web", "https://lab.example/feed.xml", via="feed")
    db.execute("INSERT INTO problem (kind, connector, what, since, try) VALUES ('x_daily_cap', 'x', 'spent', %s, 'wait')", (NOON,))
    net = Net()
    net.put("https://lab.example/feed.xml", status=404)

    # Such a run asks no X channel, so it can't know whether one still waits for money.
    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON), only=[feed])

    assert one(db, "SELECT cleared_at FROM problem WHERE kind = 'x_daily_cap'")["cleared_at"] is None


def snowflake(time):
    """An id as X makes one, which carries the time it was made."""
    return str((int(time.timestamp() * 1000) - 1288834974657) << 22)


def test_an_edited_post_is_dated_by_when_it_was_first_published_not_by_its_edit(db, dsn):
    # Seen on dev: X gives an edited post as its newest version. Its created_at is the edit's
    # time, and its edit history names the post as first published, whose id carries that time.
    first = snowflake(datetime(2026, 11, 27, 9, 30, 0, tzinfo=UTC))
    edited = snowflake(datetime(2026, 11, 27, 9, 41, 12, tzinfo=UTC))
    add_channel(db, "x", "LabOne")
    net = Net()
    lookup(net, "LabOne", LAB)
    timeline(net, LAB, [[post(edited, "2026-11-27T09:41:12.000Z", "A post, fixed.", LAB["id"],
                              edit_history_tweet_ids=[first, edited])]], **WEEK_BACK)

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    assert one(db, "SELECT published_at FROM item")["published_at"] == datetime(2026, 11, 27, 9, 30, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "settings, start",
    [
        # X's timeline gives only an account's newest posts, so a long first poll could not reach far.
        ({"first_poll_days": 110}, "2026-11-22T12:00:00Z"),
        ({"first_poll_days": 110, "x_first_poll_days": 3}, "2026-11-26T12:00:00Z"),
    ],
)
def test_xs_first_poll_reaches_back_as_far_as_its_own_setting_and_not_the_others(db, dsn, settings, start):
    add_channel(db, "x", "LabOne")
    net = Net()
    lookup(net, "LabOne", LAB)
    timeline(net, LAB, [[post("1862000000000000400", "2026-11-28T10:00:00.000Z", "Model Seven is out.", LAB["id"])]],
             start_time=start)

    run(dsn, Settings(**{**X_ON.model_dump(), **settings}), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["x:post:1862000000000000400"]
    assert polls(db) == [("ok", 1)]


def test_what_a_poll_for_a_case_paid_counts_against_the_budget_for_first_polls_and_not_the_days_cap(db, dsn):
    held = add_channel(db, "x", "LabOne")
    add_channel(db, "x", "AdaExample")
    yesterday = NOON - timedelta(days=1)
    # LabOne's first poll worked yesterday, for $0.015. A poll for a case read it again an hour ago, for $0.040.
    db.execute(
        "UPDATE channel SET last_polled_at = %s, last_ok_at = %s, memory = %s WHERE id = %s",
        (yesterday, yesterday, json.dumps({"user_id": LAB["id"], "last_post_id": "1862000000000000400"}), held),
    )
    db.execute(
        'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, new_items, cost)'
        " VALUES (%s, %s, %s, 'ok', 1, 0.015)",
        (held, yesterday, yesterday),
    )
    db.execute(
        'INSERT INTO "fetch" (channel_id, started_at, ended_at, status, new_items, cost, case_from)'
        " VALUES (%s, %s, %s, 'ok', 8, 0.040, %s)",
        (held, NOON - timedelta(hours=1), NOON - timedelta(hours=1), datetime(2026, 10, 5, tzinfo=UTC)),
    )
    net = Net()
    lookup(net, "AdaExample", ADA)
    new = post("1862000000000000900", "2026-11-29T11:00:00.000Z", "A made-up talk.", LAB["id"])
    timeline(net, LAB, [[new]], size=7, since_id="1862000000000000400")
    budgets = X_ON.model_copy(update={"x_first_poll_budget_usd": 0.06, "x_daily_cap_usd": 0.035})

    run(dsn, budgets, transport=net.transport, clock=Clock(NOON))

    # The day's cap is untouched by the poll for the case: LabOne's regular poll reads a page of seven.
    assert "x:post:1862000000000000900" in keys(db)
    # The budget for first polls has $0.005 left, too little for AdaExample's look-up and a page.
    assert net.asked(lookup_address("AdaExample")) == 0


# A made-up case: a week of October, to the US market's open.
CASE_START, CASE_END = datetime(2026, 10, 5, tzinfo=UTC), datetime(2026, 10, 12, 14, 30, tzinfo=UTC)


def search_address(size=100, token=None, end="2026-10-12T14:30:01Z", handle="LabOne"):
    """One page of X's full-archive search for LabOne's posts in the case's window. X's end is
    exclusive, so it is a second after the window's end."""
    address = (
        f"{API}/tweets/search/all?query=from:{handle}%20-is:retweet%20-is:reply"
        f"&start_time=2026-10-05T00:00:00Z&end_time={end}&max_results={size}&tweet.fields={POST_FIELDS}"
    )
    return address + (f"&next_token={token}" if token else "")


def search(net, pages, size=100, **where):
    """X's answers to the search, a page at a time, newest first. Each page but the last points to the next."""
    for n, posts in enumerate(pages):
        meta = {"result_count": len(posts)}
        if posts:
            meta |= {"newest_id": posts[0]["id"], "oldest_id": posts[-1]["id"]}
        if n + 1 < len(pages):
            meta["next_token"] = f"search{n + 2}token"
        answer = {"data": posts, "meta": meta} if posts else {"meta": meta}
        put(net, search_address(size, f"search{n + 1}token" if n else None, **where), answer)


def quoting(post_id, created_at, text, **more):
    """A quote post of LabOne's, the form most posts of a person's week took in the real search."""
    return post(post_id, created_at, text, LAB["id"], referenced_tweets=[{"type": "quoted", "id": "2110400000000000001"}], **more)


def test_a_poll_for_a_case_reads_x_by_full_archive_search_and_takes_only_what_lies_inside_its_window(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    remembered = {"user_id": LAB["id"], "last_post_id": "1862000000000000400"}
    db.execute("UPDATE channel SET last_polled_at = %s, last_ok_at = %s, memory = %s WHERE id = %s",
               (NOON, NOON, json.dumps(remembered), channel))
    add_case(db, 1, CASE_START, CASE_END, (channel, None))
    long_text = "A slower pace is the safer path. " + "A made-up sentence of a long post. " * 8
    # A post in the second after the window's end comes with X's exclusive end, and is left out.
    after = quoting("2111000000000000900", "2026-10-12T14:30:00.500Z", "One more thought.")
    at_end = quoting("2111000000000000800", "2026-10-12T14:30:00.000Z", "Right at the open.")
    agrees = quoting("2110500000000000300", "2026-10-10T09:15:20.000Z", "Lab One is right https://t.co/madeup3",
                     lang="art")
    own = post("2110500000000000400", "2026-10-10T11:40:05.000Z", "A slower pace is the safer path…", LAB["id"],
               note_tweet={"text": long_text})
    first = quoting("2110000000000000100", "2026-10-05T00:00:00.000Z", "A start of the week.")
    search(net := Net(), [[after, at_end, agrees], [own, first]])

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON), case=1)

    assert keys(db) == [
        "x:post:2110000000000000100",
        "x:post:2110500000000000300",
        "x:post:2110500000000000400",
        "x:post:2111000000000000800",
    ]
    assert items(db)["x:post:2110500000000000400"]["text"] == long_text
    # Only the search was asked, a page at a time. The account's id is not looked up.
    assert net.requests == [search_address(), search_address(token="search2token")]
    row = one(db, 'SELECT status, new_items, cost, case_from FROM "fetch"')
    assert row == {"status": "ok", "new_items": 4, "cost": Decimal("0.025"), "case_from": CASE_START}
    assert {s["first_poll"] for s in db.execute("SELECT first_poll FROM sighting")} == {True}
    # The channel is as its regular polls left it.
    left = one(db, "SELECT last_polled_at, memory FROM channel")
    assert left == {"last_polled_at": NOON, "memory": remembered}
    assert count(db, "problem") == 0


def found_on_x(db, channel):
    """The channel's first poll found its account, so the deletion service watches its posts."""
    db.execute("UPDATE channel SET last_polled_at = %s, last_ok_at = %s, memory = %s WHERE id = %s",
               (NOON, NOON, json.dumps({"user_id": LAB["id"]}), channel))


def test_a_poll_for_a_case_leaves_alone_an_x_channel_whose_account_no_poll_has_found_yet(db, dsn):
    # The deletion service subscribes by the account's id, which the first poll finds. Posts stored
    # before it would go unwatched, and X's terms want a deleted post gone within a day.
    channel = add_channel(db, "x", "LabOne")
    add_case(db, 1, CASE_START, CASE_END, (channel, None))
    net = Net()

    with pytest.raises(CantPoll, match="no channel that a poll for a case can read"):
        run(dsn, X_ON, transport=net.transport, clock=Clock(NOON), case=1)
    assert net.requests == []

    found_on_x(db, channel)
    search(net, [[quoting("2110500000000000300", "2026-10-10T09:15:20.000Z", "Lab One is right.")]])
    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON), case=1)
    assert keys(db) == ["x:post:2110500000000000300"]


def test_a_poll_for_a_case_on_x_stops_when_the_money_for_first_polls_runs_out_and_keeps_what_it_read(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    found_on_x(db, channel)
    add_case(db, 1, CASE_START, CASE_END, (channel, None))
    # $0.10 pays for one page of 20 posts. Then not even X's least page of a search, 10 posts, is left.
    budget = X_ON.model_copy(update={"x_first_poll_budget_usd": 0.10})
    twenty = [quoting(f"21105500000000001{n:02}", f"2026-10-11T{n:02}:00:00.000Z", f"Post {n}.") for n in range(20, 0, -1)]
    search(net := Net(), [twenty, [quoting("2110200000000000100", "2026-10-08T08:00:00.000Z", "Older.")]], size=20)

    run(dsn, budget, transport=net.transport, clock=Clock(NOON), case=1)

    assert count(db, "item") == 20
    assert net.requests == [search_address(size=20)]
    row = one(db, 'SELECT status, cost, error FROM "fetch"')
    assert (row["status"], row["cost"]) == ("ok", Decimal("0.10"))
    # Its row says that it was cut short, so the case's missing posts have a reason.
    assert row["error"] == "The money for first polls ran out after 20 posts. What was read is kept."
    # A poll for a case opens no problem, also when the money runs out.
    assert count(db, "problem") == 0

    # With $0.045 left, which can't pay for 10 posts, a second poll for the case asks nothing.
    run(dsn, budget.model_copy(update={"x_first_poll_budget_usd": 0.145}), transport=net.transport,
        clock=Clock(NOON), case=1)
    assert net.requests == [search_address(size=20)]
    assert count(db, "fetch") == 1


def test_in_cases_mode_a_pair_on_x_that_the_money_cut_short_goes_on_from_where_it_stopped(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    found_on_x(db, channel)
    add_case(db, 1, CASE_START, CASE_END, (channel, None))
    # $0.10 pays for one page of 20 posts, the newest of the window. Then nothing is left.
    budget = X_ON.model_copy(update={"run_polls": "cases", "x_first_poll_budget_usd": 0.10})
    twenty = [quoting(f"21105500000000001{n:02}", f"2026-10-11T{n:02}:00:00.000Z", f"Post {n}.") for n in range(20, 0, -1)]
    older = quoting("2110200000000000100", "2026-10-08T08:00:00.000Z", "Older.")
    search(net := Net(), [twenty, [older]], size=20)
    clock = Clock(NOON)

    run(dsn, budget, transport=net.transport, clock=clock, started_by="timer")

    # Its row says it read back from the window's end to the oldest post it reached.
    row = one(db, 'SELECT case_id, case_from, case_until FROM "fetch"')
    assert row == {"case_id": 1, "case_from": datetime(2026, 10, 11, 1, tzinfo=UTC), "case_until": CASE_END}
    assert count(db, "item") == 20
    # The timer's run says the budget for first polls ran out, so a person can raise it.
    assert one(db, "SELECT cleared_at FROM problem WHERE kind = 'x_first_poll_budget'")["cleared_at"] is None

    # With no money left, the next run asks nothing and writes no poll.
    clock.forward(hours=1)
    run(dsn, budget, transport=net.transport, clock=clock, started_by="timer")
    assert (len(net.requests), count(db, "fetch")) == (1, 1)

    # With the budget raised, the next run reads the rest: from the window's start to the oldest post it read.
    rest = search_address(size=100, end="2026-10-11T01:00:01Z")
    put(net, rest, {"data": [twenty[-1], older], "meta": {"result_count": 2}})
    raised = budget.model_copy(update={"x_first_poll_budget_usd": 1})
    clock.forward(hours=1)
    run(dsn, raised, transport=net.transport, clock=clock, started_by="timer")
    assert net.requests[1:] == [rest]
    assert count(db, "item") == 21
    assert one(db, "SELECT cleared_at FROM problem WHERE kind = 'x_first_poll_budget'")["cleared_at"] == clock.now()

    # The pair is done, and the next run asks X nothing.
    clock.forward(hours=1)
    run(dsn, raised, transport=net.transport, clock=clock, started_by="timer")
    assert len(net.requests) == 2


# Step 3's periods. Each is whole days, UTC, so X's end is the first moment of the day after the last.
PERIOD = (date(2026, 10, 5), date(2026, 10, 12))
PERIOD_END = "2026-10-13T00:00:00Z"
# A run of the cases reads them, from a budget of their own: none is left for first polls.
PERIODS_ON = X_ON.model_copy(
    update={"run_polls": "cases", "periods": [PERIOD], "x_periods_budget_usd": 1, "x_first_poll_budget_usd": 0}
)


def period_states(dsn, settings=PERIODS_ON):
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return [(pair.period, pair.channel["address"], pair.state, pair.why) for pair in period_pairs(conn, settings)]


def states(dsn, settings):
    """Each case pair's state and why, by its case and channel."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return {(pair.case, pair.channel["id"]): (pair.state, pair.why) for pair in pairs(conn, settings)}


def test_a_run_of_the_cases_reads_each_x_account_over_each_period_once_and_a_listed_company_not_at_all(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    remembered = {"user_id": LAB["id"], "last_post_id": "1862000000000000400"}
    db.execute("UPDATE channel SET last_polled_at = %s, last_ok_at = %s, memory = %s WHERE id = %s",
               (NOON, NOON, json.dumps(remembered), channel))
    # A listed company's account is followed for step 3's cases, and its pairs are theirs.
    shop = add_channel(db, "x", "ShopOne", org="Shop One")
    db.execute("UPDATE org SET kind = 'company' WHERE name = 'Shop One'")
    found_on_x(db, shop)
    last = quoting("2110900000000000100", "2026-10-12T23:59:59.000Z", "Late on the last day.")
    first = quoting("2110000000000000100", "2026-10-05T00:00:00.000Z", "A start of the week.")
    search(net := Net(), [[last], [first]], end=PERIOD_END)
    clock = Clock(NOON)

    run(dsn, PERIODS_ON, transport=net.transport, clock=clock, started_by="timer")

    assert net.requests == [search_address(end=PERIOD_END), search_address(token="search2token", end=PERIOD_END)]
    assert keys(db) == ["x:post:2110000000000000100", "x:post:2110900000000000100"]
    # Its row says it read the whole period for the periods, and no case.
    row = one(db, 'SELECT channel_id, case_id, for_period, case_from, case_until, cost FROM "fetch"')
    assert row == {
        "channel_id": channel, "case_id": None, "for_period": True, "case_from": datetime(2026, 10, 5, tzinfo=UTC),
        "case_until": datetime(2026, 10, 13, tzinfo=UTC) - timedelta(microseconds=1), "cost": Decimal("0.010"),
    }
    # What it stored was found on a first poll, and the channel is as its regular polls left it.
    assert {s["first_poll"] for s in db.execute("SELECT first_poll FROM sighting")} == {True}
    assert one(db, "SELECT last_polled_at, memory FROM channel WHERE id = %s", channel) == {
        "last_polled_at": NOON, "memory": remembered,
    }
    assert period_states(dsn) == [(PERIOD, "LabOne", "done", None)]

    # The pair is done, and the next run asks X nothing.
    clock.forward(hours=1)
    run(dsn, PERIODS_ON, transport=net.transport, clock=clock, started_by="timer")
    assert (len(net.requests), count(db, "fetch")) == (2, 1)
    # A regular run reads no period, also one that grew.
    run(dsn, PERIODS_ON.model_copy(update={"run_polls": "regular", "periods": [(date(2026, 10, 1), PERIOD[1])]}),
        transport=net.transport, clock=clock, started_by="timer")
    assert (len(net.requests), count(db, "fetch")) == (2, 1)


def test_a_case_pair_on_x_inside_a_period_its_account_was_read_over_is_done_without_a_read(db, dsn):
    # The polls for the period hold every post of the account in it, so a case inside it has them all.
    channel = add_channel(db, "x", "LabOne")
    found_on_x(db, channel)
    search(net := Net(), [[quoting("2110500000000000300", "2026-10-10T09:15:20.000Z", "Lab One is right.")]], end=PERIOD_END)
    clock = Clock(NOON)
    run(dsn, PERIODS_ON, transport=net.transport, clock=clock, started_by="timer")
    assert period_states(dsn) == [(PERIOD, "LabOne", "done", None)]

    # A case from 5 October to 12 October 14:30 lies inside the period, and is done with nothing asked.
    add_case(db, 1, CASE_START, CASE_END, (channel, "https://x.com/LabOne/status/2110500000000000300"))
    with_cases = PERIODS_ON.model_copy(update={"x_first_poll_budget_usd": 1})
    clock.forward(hours=1)
    run(dsn, with_cases, transport=net.transport, clock=clock, started_by="timer")
    assert (len(net.requests), count(db, "fetch")) == (1, 1)
    assert states(dsn, with_cases) == {
        (1, channel): ("done", "its window lies inside the period 2026-10-05 to 2026-10-12, which the polls for the periods read whole"),
    }

    # A case that reaches past the period's end is read as before.
    later = datetime(2026, 10, 14, tzinfo=UTC)
    db.execute('UPDATE "case" SET ends_at = %s WHERE id = 1', (later,))
    search(net, [[]], end="2026-10-14T00:00:01Z")
    clock.forward(hours=1)
    run(dsn, with_cases, transport=net.transport, clock=clock, started_by="timer")
    assert net.requests[1:] == [search_address(end="2026-10-14T00:00:01Z")]
    assert states(dsn, with_cases) == {(1, channel): ("done", None)}


def test_the_periods_pay_from_their_own_budget_read_the_busiest_account_last_and_go_on_where_the_money_stopped(db, dsn):
    # BusyOne holds a post already and LabOne none, so LabOne is read first, though BusyOne came first.
    busy = add_channel(db, "x", "BusyOne", org="Busy One")
    found_on_x(db, busy)
    held = db.execute("INSERT INTO item (key, address, first_seen_at, record) VALUES"
                      " ('x:post:1', 'https://x.com/BusyOne/status/1', %s, '{}') RETURNING id", (NOON,)).fetchone()["id"]
    db.execute("INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)", (held, busy, NOON))
    channel = add_channel(db, "x", "LabOne")
    found_on_x(db, channel)
    # $0.11 pays for LabOne's two posts, a page that may hold 22, and then for one page of BusyOne's
    # 20 newest. The budget for first polls is left whole.
    budget = PERIODS_ON.model_copy(update={"x_periods_budget_usd": 0.11, "x_first_poll_budget_usd": 0.5})
    net = Net()
    search(net, [[quoting("2110900000000000100", "2026-10-12T09:00:00.000Z", "Lab One's post."),
                  quoting("2110000000000000100", "2026-10-05T09:00:00.000Z", "Lab One's first.")]],
           size=22, end=PERIOD_END)
    busy_posts = [post(f"21105500000000002{n:02}", f"2026-10-11T{n:02}:00:00.000Z", f"Busy post {n}.", "1600000000000000001")
                  for n in range(20, 0, -1)]
    older = post("2110200000000000200", "2026-10-08T08:00:00.000Z", "Busy and older.", "1600000000000000001")
    search(net, [busy_posts, [older]], size=20, end=PERIOD_END, handle="BusyOne")
    clock = Clock(NOON)

    run(dsn, budget, transport=net.transport, clock=clock, started_by="timer")

    assert net.requests == [search_address(size=22, end=PERIOD_END),
                            search_address(size=20, end=PERIOD_END, handle="BusyOne")]
    assert count(db, "item") == 1 + 2 + 20
    # BusyOne's row says it read back from the period's end to the oldest post it reached.
    row = one(db, 'SELECT case_from, cost, error FROM "fetch" WHERE channel_id = %s', busy)
    assert row == {"case_from": datetime(2026, 10, 11, 1, tzinfo=UTC), "cost": Decimal("0.10"),
                   "error": "The money for the periods ran out after 20 posts. What was read is kept."}
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        purses = x_money(conn, budget, clock.now())
    assert (purses[True].left, purses["periods"].left) == (Decimal("0.5"), Decimal("0"))
    assert period_states(dsn, budget) == [
        (PERIOD, "LabOne", "done", None),
        (PERIOD, "BusyOne", "waiting", "X's money ran out, and its polls have read back to 2026-10-11 01:00 UTC"),
    ]
    text = report(dsn, budget, clock=clock, transport=net.transport).splitlines()
    at = text.index("X over the periods, each account read once over each: 1 of 2 pairs done. $0.11 of $0.11 spent.")
    assert text[at + 1:at + 3] == [
        "  2026-10-05 to 2026-10-12: 1 of 2.",
        "    x BusyOne: waiting, X's money ran out, and its polls have read back to 2026-10-11 01:00 UTC.",
    ]
    # The periods open no problem when their money runs out: the pair says why it waits.
    assert count(db, "problem") == 0

    # With no money left, the next run asks nothing and writes no poll.
    clock.forward(hours=1)
    run(dsn, budget, transport=net.transport, clock=clock, started_by="timer")
    assert (len(net.requests), count(db, "fetch")) == (2, 2)

    # With the budget raised, the next run reads the rest, from the period's start to the oldest post it read.
    rest = search_address(end="2026-10-11T01:00:01Z", handle="BusyOne")
    put(net, rest, {"data": [busy_posts[-1], older], "meta": {"result_count": 2}})
    raised = budget.model_copy(update={"x_periods_budget_usd": 1})
    clock.forward(hours=1)
    run(dsn, raised, transport=net.transport, clock=clock, started_by="timer")
    assert net.requests[2:] == [rest]
    assert count(db, "item") == 1 + 2 + 21
    assert {state for _, _, state, _ in period_states(dsn, raised)} == {"done"}


def test_a_time_goes_to_x_in_utc_whatever_zone_it_was_read_in():
    # A database session in another zone gives a case's start in that zone. X reads the Z as UTC.
    two_ahead = timezone(timedelta(hours=2))
    assert x.iso(datetime(2026, 10, 5, 2, 0, tzinfo=two_ahead)) == "2026-10-05T00:00:00Z"


def lookup_posts_address(*ids):
    """X's lookup of posts by their ids, with every field and not the author."""
    return f"{API}/tweets?ids={','.join(ids)}&tweet.fields={POST_FIELDS}"


def test_posts_looked_up_by_their_addresses_are_stored_as_found_on_a_first_poll(db, dsn):
    # Two known posts older than X's first poll reaches, looked up once by their ids. An id of X's
    # carries the time it was made, which is the post's created_at.
    channel = add_channel(db, "x", "LabOne")
    found_on_x(db, channel)
    older = post("2113800000000000100", "2026-10-24T01:09:27.000Z", "A made-up farewell post.", LAB["id"])
    newer = post("2117700000000000200", "2026-11-03T19:26:39.000Z", "A made-up move.", LAB["id"],
                 note_tweet={"text": "A made-up move, with the whole text of a long post."})
    net = Net()
    put(net, lookup_posts_address("2113800000000000100", "2117700000000000200"), {"data": [older, newer]})

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON), posts=[
        "https://x.com/LabOne/status/2113800000000000100", "https://twitter.com/labone/status/2117700000000000200",
    ])

    found = items(db)
    assert sorted(found) == ["x:post:2113800000000000100", "x:post:2117700000000000200"]
    assert found["x:post:2117700000000000200"]["text"] == "A made-up move, with the whole text of a long post."
    assert found["x:post:2113800000000000100"]["published_at"] == datetime(2026, 10, 24, 1, 9, 27, tzinfo=UTC)
    assert {s["first_poll"] for s in db.execute("SELECT first_poll FROM sighting")} == {True}
    # Its row says that it was a lookup, from the time of the oldest post, and what it cost.
    row = one(db, 'SELECT status, new_items, cost, looked_up, case_from FROM "fetch"')
    assert row == {"status": "ok", "new_items": 2, "cost": Decimal("0.01"), "looked_up": True,
                   "case_from": datetime(2026, 10, 24, 1, 9, 27, 161000, tzinfo=UTC)}
    # The channel is as its regular polls left it.
    assert one(db, "SELECT last_polled_at, memory FROM channel")["memory"] == {"user_id": LAB["id"]}
    assert count(db, "problem") == 0


@pytest.mark.parametrize(
    "address, why",
    [
        ("https://x.com/SomeoneElse/status/2113800000000000100", "No X channel follows SomeoneElse"),
        ("https://x.com/LabOne/status/2113800000000000100", "its first poll has not found its account"),
        ("https://lab.example/news/a-post", "is not a post on X"),
    ],
)
def test_a_lookup_that_cant_be_made_is_refused_and_asks_nothing(db, dsn, address, why):
    add_channel(db, "x", "LabOne")
    net = Net()

    with pytest.raises(CantPoll, match=why):
        run(dsn, X_ON, transport=net.transport, clock=Clock(NOON), posts=[address])
    assert net.requests == []
    assert count(db, "run") == 0


def test_a_lookup_the_money_for_first_polls_cant_pay_for_asks_nothing(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    found_on_x(db, channel)
    net = Net()

    run(dsn, X_ON.model_copy(update={"x_first_poll_budget_usd": 0.004}), transport=net.transport, clock=Clock(NOON),
        posts=["https://x.com/LabOne/status/2113800000000000100"])

    assert net.requests == []
    assert count(db, "fetch") == 0


def test_a_post_named_twice_is_looked_up_once_and_more_than_one_answer_holds_is_refused(db, dsn):
    channel = add_channel(db, "x", "LabOne")
    found_on_x(db, channel)
    net = Net()
    one_post = post("2113800000000000100", "2026-10-24T01:09:27.000Z", "A made-up farewell post.", LAB["id"])
    put(net, lookup_posts_address("2113800000000000100"), {"data": [one_post]})

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON), posts=[
        "https://x.com/LabOne/status/2113800000000000100", "https://x.com/LabOne/status/2113800000000000100",
    ])
    assert net.requests == [lookup_posts_address("2113800000000000100")]

    # X answers at most x_page_size posts at once.
    many = [f"https://x.com/LabOne/status/21138000000000{n:05}" for n in range(6)]
    with pytest.raises(CantPoll, match="at most 5"):
        run(dsn, X_ON.model_copy(update={"x_page_size": 5}), transport=net.transport, clock=Clock(NOON), posts=many)
