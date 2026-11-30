"""Deletions on X: a post deleted on X leaves our store.

The answers are made up in the shape of X's Activity API and posts look-up. The subscription
answers, the stream's 503 while a subscription is made, its empty line every 20 seconds and
its 400 for a parameter our account may not use are the forms the one-dollar test saw. No post
was deleted during that test, so the post.delete event follows X's documentation.
"""

import json
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from psycopg.types.json import Jsonb

from labrador import deletions
from labrador.cli import main
from labrador.run import run
from labrador.settings import Settings
from tests.made_up import NOON, Clock, Net, add_channel, count, keys, one

API = "https://api.x.com/2"
STREAM = f"{API}/activity/stream"
SUBSCRIPTIONS = f"{API}/activity/subscriptions"
JSON = "application/json; charset=utf-8"
LAB_ID = "1500000000000000001"
X_ON = Settings(connectors_on=["web", "page", "openalex", "github", "huggingface", "x"], x_daily_cap_usd=1)


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "made-up-bearer")


def x_channel(db, handle="LabOne", user_id=LAB_ID, org="Lab One"):
    """An X channel whose first poll found its account."""
    channel = add_channel(db, "x", handle, org=org)
    if user_id:
        db.execute("UPDATE channel SET memory = %s WHERE id = %s", (Jsonb({"user_id": user_id}), channel))
    return channel


def hold(db, channel, post_id, seen_at=NOON - timedelta(hours=2)):
    """A post we hold, found by this channel."""
    item = db.execute(
        "INSERT INTO item (key, address, text, published_at, first_seen_at, record)"
        " VALUES (%s, %s, 'A post.', %s, %s, %s) RETURNING id",
        (f"x:post:{post_id}", f"https://x.com/LabOne/status/{post_id}", seen_at, seen_at, Jsonb({"data": {"id": post_id}})),
    ).fetchone()["id"]
    db.execute("INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, true)", (item, channel, seen_at))


def stream_from(time):
    """The stream, asked for what came since the given time."""
    return f"{STREAM}?start_time={time:%Y-%m-%dT%H:%M:%SZ}"


def opened(net):
    """How many times the stream was asked for, from any time."""
    return sum(address.startswith(STREAM) for address in net.requests)


def subscription(user_id, sub_id="2127387201873027072"):
    return {"created_at": "2026-11-30T13:00:08.000Z", "event_type": "post.delete", "filter": {"user_id": user_id},
            "subscription_id": sub_id, "tag": "labrador", "updated_at": "2026-11-30T13:00:08.000Z"}


def subscribed(net, *user_ids):
    """The subscriptions X lists for the app."""
    subs = [subscription(user_id, f"21273872018730270{n:02d}") for n, user_id in enumerate(user_ids)]
    net.put(SUBSCRIPTIONS, json.dumps({"data": subs, "meta": {"result_count": len(subs)}} if subs
                                       else {"data": [], "meta": {"result_count": 0}}), type=JSON)


def deleted(post_id, author_id=LAB_ID):
    """A post.delete event, one line of the stream."""
    return json.dumps({"data": {
        "event_uuid": "-2781149976877970683",
        "created_at": "2026-11-29T12:05:00.304Z",
        "filter": {"user_id": author_id},
        "event_type": "post.delete",
        "tag": "labrador",
        "payload": {"id": post_id, "author_id": author_id},
        "includes": {"users": [{"data": {"id": author_id, "name": "Lab One", "username": "LabOne",
                                         "protected": False, "verified": True}}]},
    }})


def stream(*lines):
    """One connection of the stream: its lines, X's newline between events, and then it ends."""
    return httpx.Response(200, content="".join(line + "\r\n" for line in lines).encode(), headers={"content-type": JSON})


def serve(dsn, net, connections=1, settings=X_ON, clock=None):
    """The service, until the stream has been opened so many times."""
    clock = clock or Clock(NOON)
    deletions.serve(dsn, settings, transport=net.transport, clock=clock, stop=lambda: opened(net) >= connections)
    return clock


def test_a_deleted_post_that_we_hold_leaves_with_its_sightings_and_nothing_else_goes(db, dsn):
    lab = x_channel(db)
    hold(db, lab, "1862000000000000400")
    hold(db, lab, "1862000000000000040")
    subscribed(net := Net(), LAB_ID)
    net.put_all(STREAM, [stream("", deleted("1862000000000000040"), "")])

    serve(dsn, net)

    assert keys(db) == ["x:post:1862000000000000400"]
    assert count(db, "sighting") == 1


def test_a_deleted_post_that_we_never_held_changes_nothing(db, dsn):
    lab = x_channel(db)
    hold(db, lab, "1862000000000000400")
    subscribed(net := Net(), LAB_ID)
    before = db.execute("SELECT * FROM item").fetchall(), db.execute("SELECT * FROM sighting").fetchall()
    # Another account's id, and an id that only begins like the one we hold.
    net.put_all(STREAM, [stream(deleted("1862000000000000999"), deleted("186200000000000040"))])

    serve(dsn, net)

    assert (db.execute("SELECT * FROM item").fetchall(), db.execute("SELECT * FROM sighting").fetchall()) == before


def test_each_account_we_know_gets_one_subscription_and_a_paused_one_keeps_its_own(db, dsn):
    x_channel(db, "LabOne", LAB_ID)
    x_channel(db, "LabTwo", "1500000000000000002", org="Lab Two")
    paused = x_channel(db, "LabThree", "1500000000000000003", org="Lab Three")
    db.execute("UPDATE channel SET paused = true WHERE id = %s", (paused,))
    # A channel whose first poll has not looked its account up yet has no id to follow.
    x_channel(db, "LabFour", None, org="Lab Four")
    made = []

    def listed_or_made(request):
        if request.method == "POST":
            made.append(json.loads(request.content))
            return httpx.Response(200, json={"data": {"subscription": subscription(made[-1]["filter"]["user_id"])},
                                             "meta": {"total_subscriptions": 2}})
        # LabOne has its subscription. Another app's, or one for another event, does not count.
        return httpx.Response(200, json={"data": [
            subscription(LAB_ID),
            {**subscription("1500000000000000002"), "tag": "someone-else"},
            {**subscription("1500000000000000002"), "event_type": "post.create"},
        ], "meta": {"result_count": 3}})

    net = Net()
    net.answers[SUBSCRIPTIONS] = listed_or_made
    net.put_all(STREAM, [stream("")])

    serve(dsn, net)

    assert made == [
        {"event_type": "post.delete", "filter": {"user_id": "1500000000000000002"}, "tag": "labrador"},
        {"event_type": "post.delete", "filter": {"user_id": "1500000000000000003"}, "tag": "labrador"},
    ]


class Breaks(httpx.SyncByteStream):
    """A stream that gives its lines and then breaks, as a connection does when it is reset."""

    def __init__(self, *lines, error=httpx.ReadError("[Errno 54] Connection reset by peer")):
        self.lines, self.error = lines, error

    def __iter__(self):
        for line in self.lines:
            yield (line + "\r\n").encode()
        raise self.error


# What X answered while a new subscription was being made, as the one-dollar test saw it.
PROVISIONING = httpx.Response(503, json={
    "title": "ConnectionException",
    "detail": "Your subscription change is currently being provisioned, please try again in a minute.",
    "connection_issue": "ProvisioningSubscription",
    "type": "https://api.twitter.com/2/problems/streaming-connection",
})


def test_a_stream_that_breaks_is_opened_again_after_a_wait_that_doubles(db, dsn):
    lab = x_channel(db)
    hold(db, lab, "1862000000000000400")
    hold(db, lab, "1862000000000000040")
    subscribed(net := Net(), LAB_ID)
    net.put_all(STREAM, [httpx.Response(200, stream=Breaks("", ""), headers={"content-type": JSON})])
    # Back, X is asked for what came since a minute before the last line it sent.
    net.put_all(stream_from(NOON - timedelta(minutes=1)), [PROVISIONING, stream("", deleted("1862000000000000040"))])

    clock = serve(dsn, net, connections=3)

    # The event that came after the stream was back did its work.
    assert keys(db) == ["x:post:1862000000000000400"]
    assert clock.sleeps == [5, 10]
    # Two connections opened, and each says how it ended.
    ended = [row["why"] for row in db.execute("SELECT why FROM x_stream ORDER BY id")]
    assert ended == ["ReadError: [Errno 54] Connection reset by peer", "it ended"]
    # Away for seconds only, which is no problem.
    assert count(db, "problem") == 0


def was_away(db, since):
    """The stream's last connection, whose last line came at since."""
    db.execute(
        "INSERT INTO x_stream (connected_at, alive_at, ended_at, why) VALUES (%s, %s, %s, 'it ended')",
        (since - timedelta(hours=3), since, since),
    )


def look_up(*post_ids):
    return f"{API}/tweets?ids=" + ",".join(post_ids)


def gone(post_id):
    """X's answer about a post it no longer gives, in the shape of its documentation."""
    return {"value": post_id, "detail": f"Could not find tweet with ids: [{post_id}].", "title": "Not Found Error",
            "resource_type": "tweet", "parameter": "ids", "resource_id": post_id,
            "type": "https://api.x.com/2/problems/resource-not-found"}


def found(post_id):
    return {"id": post_id, "text": "A post.", "edit_history_tweet_ids": [post_id]}


def test_after_a_long_absence_every_held_post_is_looked_up_again_and_those_x_no_longer_gives_go(db, dsn):
    lab = x_channel(db)
    hold(db, lab, "1862000000000000400", seen_at=NOON - timedelta(days=1))
    hold(db, lab, "1862000000000000040", seen_at=NOON - timedelta(hours=2))
    hold(db, lab, "1862000000000000900", seen_at=NOON - timedelta(minutes=2))
    # Away for 10 minutes, longer than the gap X's own sending again is trusted for.
    was_away(db, NOON - timedelta(minutes=10))
    subscribed(net := Net(), LAB_ID)
    net.put(look_up("1862000000000000040", "1862000000000000400"),
            json.dumps({"data": [found("1862000000000000400")], "errors": [gone("1862000000000000040")]}), type=JSON)
    net.put_all(stream_from(NOON - timedelta(minutes=11)), [stream("")])

    serve(dsn, net)

    # The post stored 2 minutes ago went unwatched for less than the gap, and is not looked up.
    assert keys(db) == ["x:post:1862000000000000400", "x:post:1862000000000000900"]
    assert count(db, "x_recheck") == 0
    # X charges for a post once in a UTC day. The one given was first read yesterday, so it is paid for.
    assert one(db, "SELECT asked, gone, cost FROM x_lookup") == {"asked": 2, "gone": 1, "cost": Decimal("0.005")}


def test_a_post_first_read_today_costs_nothing_to_look_up_again(db, dsn):
    lab = x_channel(db)
    hold(db, lab, "1862000000000000400", seen_at=NOON - timedelta(hours=1))
    was_away(db, NOON - timedelta(minutes=30))
    subscribed(net := Net(), LAB_ID)
    net.put(look_up("1862000000000000400"), json.dumps({"data": [found("1862000000000000400")]}), type=JSON)
    net.put_all(stream_from(NOON - timedelta(minutes=31)), [stream("")])

    serve(dsn, net)

    assert one(db, "SELECT asked, gone, cost FROM x_lookup") == {"asked": 1, "gone": 0, "cost": Decimal("0")}


def test_after_a_short_absence_x_is_asked_for_what_came_and_nothing_is_looked_up(db, dsn):
    lab = x_channel(db)
    hold(db, lab, "1862000000000000400")
    was_away(db, NOON - timedelta(minutes=4))
    subscribed(net := Net(), LAB_ID)
    net.put_all(stream_from(NOON - timedelta(minutes=5)), [stream("")])

    serve(dsn, net)

    assert not [address for address in net.requests if "/tweets?" in address]
    assert keys(db) == ["x:post:1862000000000000400"]
    assert count(db, "x_lookup") == 0
    assert net.asked(stream_from(NOON - timedelta(minutes=5))) == 1


def test_a_look_up_spends_only_the_cap_of_the_day_and_the_rest_waits_for_the_next_day(db, dsn):
    lab = x_channel(db)
    for post_id in ("1862000000000000400", "1862000000000000300", "1862000000000000040"):
        hold(db, lab, post_id, seen_at=NOON - timedelta(days=1))
    was_away(db, NOON - timedelta(hours=1))
    subscribed(net := Net(), LAB_ID)
    net.put_all(stream_from(NOON - timedelta(minutes=61)), [stream("")])
    net.put(look_up("1862000000000000040"), json.dumps({"data": [found("1862000000000000040")]}), type=JSON)
    net.put(look_up("1862000000000000040", "1862000000000000300", "1862000000000000400"),
            json.dumps({"data": [found(p) for p in ("1862000000000000040", "1862000000000000300", "1862000000000000400")]}),
            type=JSON)
    net.put_all(STREAM, [stream("")])

    # The cap of the day pays for one post.
    serve(dsn, net, settings=X_ON.model_copy(update={"x_daily_cap_usd": 0.005}), clock=Clock(NOON))

    assert count(db, "x_recheck") == 2
    waits = one(db, "SELECT kind, what, cleared_at FROM problem")
    assert waits["kind"] == "x_recheck_waits" and waits["cleared_at"] is None
    assert waits["what"].startswith("2 held posts on X wait to be looked up again")

    # The next day the stream was away for a day, longer than X is asked to reach back, so
    # every held post is looked up again.
    serve(dsn, net, connections=2, settings=X_ON.model_copy(update={"x_daily_cap_usd": 0.015}),
          clock=Clock(NOON + timedelta(days=1)))

    assert count(db, "x_recheck") == 0
    assert one(db, "SELECT cleared_at FROM problem")["cleared_at"] == NOON + timedelta(days=1)
    assert [r["cost"] for r in db.execute("SELECT cost FROM x_lookup ORDER BY id")] == [Decimal("0.005"), Decimal("0.015")]
    assert keys(db) == ["x:post:1862000000000000040", "x:post:1862000000000000300", "x:post:1862000000000000400"]


def test_a_stream_away_for_long_opens_a_problem_that_closes_when_it_is_back(db, dsn):
    x_channel(db)
    was_away(db, NOON - timedelta(minutes=20))
    subscribed(net := Net(), LAB_ID)
    net.put_all(stream_from(NOON - timedelta(minutes=21)), [PROVISIONING, stream("")])

    serve(dsn, net, connections=2)

    away = one(db, "SELECT kind, what, since, cleared_at FROM problem")
    assert away["kind"] == "x_stream_away"
    assert away["since"] == NOON - timedelta(minutes=20)
    assert "ProvisioningSubscription" in away["what"]
    # Back after the first wait.
    assert away["cleared_at"] == NOON + timedelta(seconds=5)


class Lines(httpx.SyncByteStream):
    """A stream that stays open: its lines, and things that happen between them."""

    def __init__(self, *steps):
        self.steps = steps

    def __iter__(self):
        for step in self.steps:
            if callable(step):
                step()
            else:
                yield (step + "\r\n").encode()


def test_an_open_stream_subscribes_to_an_account_whose_first_poll_came_after_it_opened(db, dsn):
    x_channel(db)
    two = x_channel(db, "LabTwo", None, org="Lab Two")
    clock = Clock(NOON)
    made = []

    def listed_or_made(request):
        if request.method == "POST":
            made.append(json.loads(request.content)["filter"]["user_id"])
            return httpx.Response(200, json={"data": {"subscription": subscription(made[-1])}})
        return httpx.Response(200, json={"data": [subscription(LAB_ID)], "meta": {"result_count": 1}})

    def first_poll_of_lab_two():
        db.execute("UPDATE channel SET memory = %s WHERE id = %s", (Jsonb({"user_id": "1500000000000000002"}), two))
        clock.forward(minutes=11)

    net = Net()
    net.answers[SUBSCRIPTIONS] = listed_or_made
    net.put_all(STREAM, [httpx.Response(200, stream=Lines("", first_poll_of_lab_two, ""), headers={"content-type": JSON})])

    serve(dsn, net, clock=clock)

    assert made == ["1500000000000000002"]
    assert net.asked(STREAM) == 1


def test_a_look_up_of_held_posts_pays_from_the_same_cap_as_the_polls_of_the_day(db, dsn):
    lab = x_channel(db)
    yesterday = NOON - timedelta(days=1)
    db.execute(
        "UPDATE channel SET last_polled_at = %s, last_ok_at = %s, memory = %s WHERE id = %s",
        (yesterday, yesterday, Jsonb({"user_id": LAB_ID, "last_post_id": "1862000000000000400"}), lab),
    )
    db.execute('INSERT INTO "fetch" (channel_id, started_at, ended_at, status, new_items, cost)'
               " VALUES (%s, %s, %s, 'ok', 0, 0)", (lab, yesterday, yesterday))
    # Today the deletion service has spent all but half a cent of the day's dollar.
    db.execute("INSERT INTO x_lookup (at, asked, gone, cost) VALUES (%s, 199, 0, 0.995)", (NOON - timedelta(hours=1),))
    net = Net()

    run(dsn, X_ON, transport=net.transport, clock=Clock(NOON))

    # Too little is left for X's least page, so the timeline was not asked.
    assert not [address for address in net.requests if "/tweets" in address]


def test_the_command_without_an_x_key_ends_at_once_and_asks_nothing(dsn, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("X_BEARER_TOKEN")
    settings = tmp_path / "settings.toml"
    settings.write_text("")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", str(settings))

    assert main(["deletions"]) == 0

    assert "X_BEARER_TOKEN" in capsys.readouterr().out


def test_a_stream_away_for_longer_than_x_is_asked_to_reach_back_is_opened_from_now(db, dsn):
    lab = x_channel(db)
    was_away(db, NOON - timedelta(hours=3))
    subscribed(net := Net(), LAB_ID)
    net.put_all(STREAM, [stream("")])

    serve(dsn, net)

    assert net.asked(STREAM) == 1
