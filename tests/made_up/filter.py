"""Made-up items for the tests of the filter, and one run of it against a made-up Jev."""

import json
from datetime import timedelta

from labrador.filter.run import run
from tests.made_up import NOON, Clock
from tests.made_up.jev import QUICK


KEY = "ts-made-up-key"


def add_item(db, channel, key, title, text="", published=NOON - timedelta(days=1), seen=NOON):
    """An item seen by the channel. Its text is made from its title unless one is given, so two items do not repeat each other."""
    if text == "":
        text = f"Lab One writes about {title} in a post of its own, number {key}."
    item = db.execute(
        "INSERT INTO item (key, address, title, text, published_at, first_seen_at, record)"
        " VALUES (%s, %s, %s, %s, %s, %s, '{}') RETURNING id",
        (key, f"https://lab.example/{key}", title, text, published, seen),
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)", (item, channel, seen)
    )
    return item


def results(db):
    """Each item's result rows, by title: result and reason."""
    rows = db.execute(
        "SELECT i.title, r.result, r.reason FROM filter_result r JOIN item i ON i.id = r.item_id ORDER BY r.id"
    ).fetchall()
    out = {}
    for row in rows:
        out.setdefault(row["title"], []).append((row["result"], row["reason"]))
    return out


def go(dsn, jev, settings=QUICK, clock=None, key=KEY):
    return run(dsn, settings, key=key, transport=jev.transport, clock=clock or Clock())


def add_post(db, channel, number, handle, author, title, quotes=None, published=NOON - timedelta(days=1)):
    """A made-up post on X by handle, whose account's id is author. quotes is the number of a post it quotes."""
    data = {"id": str(number), "author_id": author, "text": title}
    if quotes:
        data["referenced_tweets"] = [{"type": "quoted", "id": str(quotes)}]
    item = db.execute(
        "INSERT INTO item (key, address, title, text, published_at, first_seen_at, record)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (f"x:post:{number}", f"https://x.com/{handle}/status/{number}", title, title, published, NOON,
         json.dumps({"data": data})),
    ).fetchone()["id"]
    db.execute("INSERT INTO sighting (item_id, channel_id, seen_at, first_poll) VALUES (%s, %s, %s, false)", (item, channel, NOON))
    return item
