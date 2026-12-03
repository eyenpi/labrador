"""Hugging Face: the newest models of a lab's organisation, each with its model card."""

import json
from datetime import datetime

from labrador.core.settings import Settings
from labrador.fetch.run import run
from tests.made_up import NOON, ONE_TRY, UTC, Clock, Net, add_channel, keys, one, polls

ORG = "lab-one"
LISTING = "https://huggingface.co/api/models?author=lab-one&sort=createdAt&direction=-1&limit=100"


def model(name, created="2026-11-27T09:30:00.000Z"):
    """One model as the listing gives it."""
    return {
        "_id": "6a1f0c2b9e8d7c6b5a493827",
        "id": f"{ORG}/{name}",
        "likes": 12,
        "private": False,
        "downloads": 340,
        "tags": ["transformers", "safetensors", "text-generation", "license:apache-2.0", "region:us"],
        "pipeline_tag": "text-generation",
        "library_name": "transformers",
        "createdAt": created,
        "modelId": f"{ORG}/{name}",
    }


def card(name):
    return (
        "---\nlicense: apache-2.0\npipeline_tag: text-generation\n---\n\n"
        f"# {name}\n\n{name} is a made-up model from Lab One. It writes code and answers questions.\n"
    )


def card_address(name):
    return f"https://huggingface.co/{ORG}/{name}/resolve/main/README.md"


def put_card(net, name):
    """The card answers with a redirect to a cache address on the same host, as the real one does."""
    cached = f"/api/resolve-cache/models/{ORG}/{name}/7ffa9a043d54d1be65afb281eddf0ffbe629385b/README.md"
    net.put(card_address(name), "Temporary Redirect.", status=307, type="text/plain; charset=utf-8",
            headers={"location": cached})
    net.put("https://huggingface.co" + cached, card(name), type="text/plain; charset=utf-8")


def listing(net, *models, address=LISTING):
    net.put(address, json.dumps(list(models)), type="application/json; charset=utf-8")


def test_the_newest_models_and_their_cards_become_items(db, dsn):
    channel = add_channel(db, "huggingface", ORG)
    net = Net()
    listed = model("one-model-7b", "2026-11-27T09:30:00.000Z")
    listing(net, listed)
    put_card(net, "one-model-7b")

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    item = one(db, "SELECT * FROM item")
    assert item["key"] == "hf:lab-one/one-model-7b"
    assert item["address"] == "https://huggingface.co/lab-one/one-model-7b"
    assert item["title"] == "lab-one/one-model-7b"
    assert item["text"] == card("one-model-7b")
    assert item["published_at"] == datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    assert item["published_date_only"] is False
    assert item["first_seen_at"] == NOON
    # The listing's own record, with the counts and tags of that moment.
    assert item["record"] == listed
    assert item["raw_page"] is None and item["error"] is None

    sighting = one(db, "SELECT * FROM sighting")
    assert (sighting["item_id"], sighting["channel_id"], sighting["first_poll"]) == (item["id"], channel, True)
    assert polls(db) == [("ok", 1)]
    # An API is used under its own terms, not a site's robots rules.
    assert net.asked("https://huggingface.co/robots.txt") == 0


def test_the_settings_say_how_many_models_are_read_and_how_far_back_a_first_poll_reaches(db, dsn):
    add_channel(db, "huggingface", ORG)
    net = Net()
    listing(
        net,
        model("two-days", "2026-11-27T12:00:00.000Z"),
        model("ten-days", "2026-11-19T12:00:00.000Z"),
        address=LISTING.replace("limit=100", "limit=3"),
    )
    put_card(net, "two-days")
    put_card(net, "ten-days")

    run(dsn, Settings(huggingface_newest_models=3, first_poll_days=7), transport=net.transport, clock=Clock(NOON))

    assert keys(db) == ["hf:lab-one/two-days"]
    assert net.asked(card_address("ten-days")) == 0


def test_a_second_poll_adds_only_what_is_new_and_reads_no_card_twice(db, dsn):
    add_channel(db, "huggingface", ORG)
    net, clock = Net(), Clock(NOON)
    old = model("old", "2026-11-27T12:00:00.000Z")
    listing(net, old)
    put_card(net, "old")
    run(dsn, Settings(), transport=net.transport, clock=clock)

    clock.forward(days=1)
    listing(net, model("fresh", "2026-11-30T08:00:00.000Z"), old)
    put_card(net, "fresh")
    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert polls(db) == [("ok", 1), ("ok", 1)]
    assert net.asked(LISTING) == 2
    assert net.asked(card_address("old")) == 1
    marks = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert {m["key"]: m["first_poll"] for m in marks} == {"hf:lab-one/old": True, "hf:lab-one/fresh": False}


def test_a_model_with_no_card_or_a_card_that_can_not_be_read_is_stored_without_text(db, dsn):
    add_channel(db, "huggingface", ORG)
    net = Net()
    listing(net, model("no-card"), model("closed"), model("elsewhere"), model("open"))
    net.put(card_address("no-card"), "Entry not found", status=404, type="text/plain; charset=utf-8",
            headers={"x-error-code": "EntryNotFound"})
    net.put(card_address("closed"), "Access to model lab-one/closed is restricted.", status=401,
            type="text/plain; charset=utf-8", headers={"x-error-code": "GatedRepo"})
    net.put(card_address("elsewhere"), status=302, headers={"location": "https://files.hf.example/elsewhere/README.md"})
    put_card(net, "open")

    run(dsn, ONE_TRY, transport=net.transport, clock=Clock(NOON))

    assert polls(db) == [("ok", 4)]
    rows = {r["key"]: r for r in db.execute("SELECT key, text, error FROM item")}
    assert rows["hf:lab-one/open"]["text"] == card("open")
    assert rows["hf:lab-one/no-card"]["text"] is None
    assert "no model card" in rows["hf:lab-one/no-card"]["error"]
    assert rows["hf:lab-one/closed"]["text"] is None
    assert "401" in rows["hf:lab-one/closed"]["error"]
    assert rows["hf:lab-one/elsewhere"]["text"] is None
    assert "files.hf.example" in rows["hf:lab-one/elsewhere"]["error"]


def test_an_empty_listing_fails_the_poll_and_keeps_the_answer(db, dsn):
    # Hugging Face answers an organisation name it does not know with an empty list.
    add_channel(db, "huggingface", ORG)
    net = Net()
    listing(net)

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    poll = one(db, 'SELECT status, error, kept_page FROM "fetch"')
    assert poll["status"] == "failed"
    assert bytes(poll["kept_page"]) == b"[]"


def test_a_card_that_can_not_be_fetched_is_not_written_and_the_next_poll_tries_again(db, dsn):
    add_channel(db, "huggingface", ORG)
    net, clock = Net(), Clock(NOON)
    listing(net, model("flaky"), model("fine"))
    net.put(card_address("flaky"), status=500)
    put_card(net, "fine")

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == ["hf:lab-one/fine"]
    # One card was read, so the one that failed does not count against the channel.
    assert polls(db) == [("ok", 1)]
    assert "500" in one(db, 'SELECT error FROM "fetch"')["error"]

    put_card(net, "flaky")
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    late = one(db, "SELECT i.text, i.error, s.first_poll FROM item i JOIN sighting s ON s.item_id = i.id"
                   " WHERE i.key = %s", "hf:lab-one/flaky")
    assert (late["text"], late["error"]) == (card("flaky"), None)
    # It was listed on the first poll, so it is not news.
    assert late["first_poll"] is True


def test_after_the_tries_a_model_is_stored_without_its_card_and_a_poll_where_every_card_failed_fails(db, dsn):
    add_channel(db, "huggingface", ORG)
    net, clock = Net(), Clock(NOON)
    listing(net, model("flaky"))
    net.put(card_address("flaky"), status=500)

    two_tries = Settings(retry_waits_seconds=[], article_tries=2)
    for _ in range(2):
        run(dsn, two_tries, transport=net.transport, clock=clock)
        clock.forward(days=1)

    assert polls(db) == [("failed", 0), ("failed", 1)]
    item = one(db, "SELECT * FROM item")
    assert (item["key"], item["text"]) == ("hf:lab-one/flaky", None)
    assert "500" in item["error"]
    assert one(db, "SELECT first_poll FROM sighting")["first_poll"] is True


def test_a_429_on_a_card_leaves_the_poll_fine_and_keeps_what_it_read(db, dsn):
    add_channel(db, "huggingface", ORG)
    net, clock = Net(), Clock(NOON)
    listing(net, model("first"), model("flaky"), model("second"))
    put_card(net, "first")
    net.put(card_address("flaky"), status=500)
    net.put(card_address("second"), status=429)

    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert keys(db) == ["hf:lab-one/first"]
    # The listing was read, so a 429 after it leaves the poll fine.
    assert polls(db) == [("ok", 1)]
    assert "429" in one(db, 'SELECT error FROM "fetch"')["error"]

    # A 429 uses up no try: after more of them than the tries, the card is still read.
    for _ in range(3):
        clock.forward(days=1)
        run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    put_card(net, "second")
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=net.transport, clock=clock)
    assert one(db, "SELECT text FROM item WHERE key = %s", "hf:lab-one/second")["text"] == card("second")


def test_a_model_made_public_late_is_found_though_it_was_created_before_the_window(db, dsn):
    add_channel(db, "huggingface", ORG)
    net, clock = Net(), Clock(NOON)
    week = Settings(first_poll_days=7, retry_waits_seconds=[])
    for name in ("fresh", "old", "late"):
        put_card(net, name)
    # The first poll lists a fresh model and one created a month ago, which is older than its reach.
    listing(net, model("fresh"), model("old", "2026-10-30T09:30:00.000Z"))
    run(dsn, week, transport=net.transport, clock=clock)
    assert keys(db) == ["hf:lab-one/fresh"]

    # A model created three weeks ago now appears in the list: it was private until today.
    listing(net, model("fresh"), model("late", "2026-11-08T09:30:00.000Z"), model("old", "2026-10-30T09:30:00.000Z"))
    clock.forward(days=1)
    run(dsn, week, transport=net.transport, clock=clock)

    # It is new. The old one the first poll left out is still not.
    assert keys(db) == ["hf:lab-one/fresh", "hf:lab-one/late"]
    assert one(db, "SELECT s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id WHERE i.key = 'hf:lab-one/late'")["first_poll"] is False


def test_an_old_model_that_slides_into_the_newest_ones_is_not_news(db, dsn):
    add_channel(db, "huggingface", ORG)
    net, clock = Net(), Clock(NOON)
    three = Settings(first_poll_days=7, huggingface_newest_models=3, retry_waits_seconds=[])
    newest_three = LISTING.replace("limit=100", "limit=3")
    for name in ("new-1", "new-2", "late", "old-4"):
        put_card(net, name)
    listing(
        net,
        model("new-1", "2026-11-27T09:30:00.000Z"),
        model("new-2", "2026-11-26T09:30:00.000Z"),
        model("gone", "2026-11-10T09:30:00.000Z"),
        address=newest_three,
    )
    run(dsn, three, transport=net.transport, clock=clock)
    assert keys(db) == ["hf:lab-one/new-1", "hf:lab-one/new-2"]

    # One model was deleted, so a model from 2024 slides into the newest three. It was
    # public all along, below what the last poll's list reached.
    listing(
        net,
        model("new-1", "2026-11-27T09:30:00.000Z"),
        model("new-2", "2026-11-26T09:30:00.000Z"),
        model("old-4", "2024-05-02T09:30:00.000Z"),
        address=newest_three,
    )
    clock.forward(days=1)
    run(dsn, three, transport=net.transport, clock=clock)
    assert keys(db) == ["hf:lab-one/new-1", "hf:lab-one/new-2"]

    # A model made public late sits inside what the last list reached, and is news.
    listing(
        net,
        model("new-1", "2026-11-27T09:30:00.000Z"),
        model("new-2", "2026-11-26T09:30:00.000Z"),
        model("late", "2026-11-12T09:30:00.000Z"),
        address=newest_three,
    )
    clock.forward(days=1)
    run(dsn, three, transport=net.transport, clock=clock)
    assert keys(db) == ["hf:lab-one/late", "hf:lab-one/new-1", "hf:lab-one/new-2"]
