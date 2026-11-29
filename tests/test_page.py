"""Watched pages. Every page here is made up, in the shape of the real docs pages."""

from labrador.run import run
from labrador.settings import Settings
from tests.made_up import NOON, Clock, Net, add_channel, count, one, polls

CHANGELOG = "https://lab.example/docs/changelog/"

ENTRIES = (
    ("November 27, 2026", "Released <code>model-seven</code> to all paying customers."),
    ("November 20, 2026", "The batch API now takes files up to 2 GB."),
)

PRICES = (("model-seven", "$2.00", "$8.00"), ("model-six", "$1.00", "$4.00"))


def docs_page(entries=ENTRIES, prices=PRICES, *, build="a1b2c3"):
    """A docs page: a sidebar and a header around a main that holds the changelog and a price table.

    build stands for what changes on every request: a script nonce, a build id, a form token.
    """
    rows = "".join(f"<tr><td>{model}</td><td>{inp}</td><td>{out}</td></tr>" for model, inp, out in prices)
    dated = "".join(f"<section><h2>{day}</h2><ul><li>{what}</li></ul></section>" for day, what in entries)
    return (
        "<!doctype html><html><head><title>Changelog | Lab One API</title>"
        f'<script nonce="{build}">self.__build = "{build}"</script><style>.x {{ color: red }}</style></head>'
        '<body><header><a href="/">Lab One</a> <a href="/docs">Docs</a></header>'
        '<div class="sidebar"><a href="/docs/quickstart">Quickstart</a><a href="/docs/models">Models</a></div>'
        f'<main><nav aria-label="Breadcrumbs">Docs / Changelog</nav>'
        "<h1>Changelog</h1>\n<p>Updates to the\n    Lab One API.</p>"
        f"{dated}"
        f"<table><thead><tr><th>Model</th><th>Input</th><th>Output</th></tr></thead><tbody>{rows}</tbody></table>"
        f'<form><input type="hidden" name="token" value="{build}"></form>'
        f'<script nonce="{build}">self.__next_f.push([1, "{build}"])</script>'
        "<footer>Was this page helpful?</footer></main>"
        "<footer>Copyright Lab One.</footer>"
        f'<script>window.__data = {{"build": "{build}", "pages": ["Quickstart"]}}</script></body></html>'
    )


def test_a_first_poll_stores_the_page_as_one_item_with_every_line_added(db, dsn):
    channel = add_channel(db, "page", CHANGELOG)
    net = Net()
    net.put(CHANGELOG, docs_page())

    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON))

    item = one(db, "SELECT * FROM item")
    assert item["key"] == "https://lab.example/docs/changelog#2026-11-29T12:00:00Z"
    assert item["address"] == CHANGELOG
    assert item["title"] == "Changelog | Lab One API"
    # Only the text in main counts, without its nav and footer, and a table row is one line.
    assert item["text"] == (
        "+ Changelog\n"
        "+ Updates to the Lab One API.\n"
        "+ November 27, 2026\n"
        "+ Released model-seven to all paying customers.\n"
        "+ November 20, 2026\n"
        "+ The batch API now takes files up to 2 GB.\n"
        "+ Model | Input | Output\n"
        "+ model-seven | $2.00 | $8.00\n"
        "+ model-six | $1.00 | $4.00"
    )
    assert item["published_at"] is None
    assert item["first_seen_at"] == NOON
    sighting = one(db, "SELECT * FROM sighting")
    assert (sighting["channel_id"], sighting["first_poll"]) == (channel, True)
    poll = one(db, 'SELECT * FROM "fetch"')
    assert (poll["status"], poll["new_items"], poll["error"]) == ("ok", 1, None)


def test_a_second_poll_of_the_same_text_adds_nothing_though_the_bytes_changed(db, dsn):
    add_channel(db, "page", CHANGELOG)
    net, clock = Net(), Clock(NOON)
    net.put(CHANGELOG, docs_page(build="a1b2c3"))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    clock.forward(days=1)
    net.put(CHANGELOG, docs_page(build="d4e5f6"))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    assert count(db, "item") == 1
    assert polls(db) == [("ok", 1), ("ok", 0)]


def test_a_change_in_the_text_is_a_new_item_that_holds_the_lines_added_and_removed(db, dsn):
    add_channel(db, "page", CHANGELOG)
    net, clock = Net(), Clock(NOON)
    net.put(CHANGELOG, docs_page())
    run(dsn, Settings(), transport=net.transport, clock=clock)

    clock.forward(days=1)
    newer = (("December 1, 2026", "Released model-eight in preview."), *ENTRIES)
    cheaper = (PRICES[0], ("model-six", "$0.80", "$4.00"))
    net.put(CHANGELOG, docs_page(newer, cheaper, build="d4e5f6"))
    run(dsn, Settings(), transport=net.transport, clock=clock)

    item = one(db, "SELECT * FROM item WHERE first_seen_at > %s", NOON)
    assert item["key"] == "https://lab.example/docs/changelog#2026-11-30T12:00:00Z"
    assert item["text"] == (
        "+ December 1, 2026\n"
        "+ Released model-eight in preview.\n"
        "- model-six | $1.00 | $4.00\n"
        "+ model-six | $0.80 | $4.00"
    )
    assert one(db, "SELECT first_poll FROM sighting WHERE item_id = %s", item["id"])["first_poll"] is False

    # The next poll compares with the changed text.
    clock.forward(days=1)
    run(dsn, Settings(), transport=net.transport, clock=clock)
    assert polls(db) == [("ok", 1), ("ok", 1), ("ok", 0)]
