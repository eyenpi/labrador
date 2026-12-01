from datetime import datetime, timedelta, timezone

from labrador.repeats import first_items
from labrador.settings import Settings

DAY0 = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
WORDS = [f"w{n}" for n in range(40)]


def item(id, key, text="", days=0, record=None, first_item=None, title=None):
    return {"id": id, "key": key, "title": title, "text": text, "record": record or {},
            "when": DAY0 + timedelta(days=days), "first_item": first_item}


def run(todo, *items, settings=Settings()):
    return first_items(todo, {i["id"]: i for i in items}, settings)


POST = "https://lab.example/news/model-two"


def test_an_item_that_links_to_an_earlier_one_may_be_its_repeat():
    first = item(1, POST, "Lab One ships Model Two.")
    # A markdown link, written with www. and a last slash, still names the stored page.
    pointer = item(2, "x:post:9", "Read it here [link](https://www.lab.example/news/model-two/)", days=1)
    assert run([2], first, pointer) == {2: (1, "link")}


def test_a_bare_link_and_a_paper_link_count():
    paper = item(1, "arxiv:2611.00001", "An abstract.")
    post = item(2, "https://lab.example/news/paper", "Our paper: https://arxiv.org/abs/2611.00001v2.", days=1)
    assert run([2], paper, post) == {2: (1, "link")}


def test_a_link_to_a_later_item_makes_no_repeat():
    # An old launch page updated with a link to the next launch is not a repeat of it.
    old = item(1, "https://lab.example/news/one", f"Update: see {POST}")
    new = item(2, POST, "Lab One ships Model Two.", days=60)
    assert run([1, 2], old, new) == {}


def test_a_link_to_itself_makes_no_repeat():
    assert run([1], item(1, POST, f"Share this: {POST}")) == {}


def test_a_post_on_x_links_through_its_record():
    first = item(1, POST, "Lab One ships Model Two.")
    record = {"data": {"text": "New model https://t.co/abc", "entities": {"urls": [{"expanded_url": POST + "?utm_source=x"}]}}}
    post = item(2, "x:post:9", "New model https://t.co/abc", days=1, record=record)
    assert run([2], first, post) == {2: (1, "link")}


def text(n):
    return " ".join(WORDS[:n])


def test_a_text_that_mostly_appears_in_an_earlier_one_is_its_repeat():
    # 24 words make 20 five-word runs. 21 shared words hold 17 of them, 85%, which is not more
    # than the bar. 22 hold 18, 90%.
    copy = " ".join(WORDS[:24])
    assert run([2], item(1, "a", text(21) + " other words here", days=0), item(2, "b", copy, days=1)) == {}
    assert run([2], item(1, "a", text(22) + " other words here", days=0), item(2, "b", copy, days=1)) == {2: (1, "overlap")}


def test_overlap_is_looked_for_only_in_the_days_before():
    copy = text(30)
    assert run([2], item(1, "a", copy), item(2, "b", copy, days=14)) == {2: (1, "overlap")}
    assert run([2], item(1, "a", copy), item(2, "b", copy, days=14.5)) == {}
    # An item from after it is not its first item, whatever the order they were stored in.
    assert run([1], item(1, "a", copy, days=3), item(2, "b", copy)) == {1: (2, "overlap")}


def test_a_short_text_is_compared_whole_with_its_title():
    assert run([2], item(1, "a", "Release 1.2"), item(2, "b", "release   1.2", days=1)) == {2: (1, "overlap")}
    assert run([2], item(1, "a", "Release 1.2"), item(2, "b", "Release 1.3", days=1)) == {}
    # Two repositories' releases that both say "Bug fixes." are not repeats.
    tool = item(1, "gh:release:lab/tool@v2", "Bug fixes.", title="v2")
    cli = item(2, "gh:release:lab/cli@v7", "Bug fixes.", days=1, title="v7")
    assert run([2], tool, cli) == {}
    # Nor, since 1 December 2026, are two tags of one repository with the same title and text: each
    # key is its own release. The same release seen twice has one key, and fetch holds it once.
    again = item(3, "gh:release:lab/tool@v2.0", "Bug fixes.", days=2, title="v2")
    assert run([3], tool, cli, again) == {}
    # With no platform set apart, the short text and its title still make the repeat.
    assert run([3], tool, cli, again, settings=Settings(apart_by_key=[])) == {3: (1, "overlap")}


def test_two_items_with_no_text_are_not_repeats():
    assert run([2], item(1, "a", ""), item(2, "b", None, days=1)) == {}


def test_a_repeat_of_a_repeat_names_the_first_item():
    copy = text(30)
    found = run([2, 3], item(1, "a", copy), item(2, "b", copy, days=1), item(3, "c", copy, days=2))
    assert found == {2: (1, "overlap"), 3: (1, "overlap")}


def test_an_earlier_result_names_the_first_item():
    # Item 2 was found to repeat item 1 in an earlier run. A link to item 2 leads to item 1.
    found = run([3], item(1, "a", "One."), item(2, "https://lab.example/b", "Two.", days=1, first_item=1),
                item(3, "c", "See https://lab.example/b", days=2))
    assert found == {3: (1, "link")}


def test_a_text_that_repeats_one_item_and_links_to_another_is_a_repeat_by_its_text():
    # A copy is a repeat whatever Jev says. A link counts only when Jev says the item mainly points.
    copy = text(30)
    found = run([3], item(1, POST, "Lab One ships Model Two."), item(2, "b", copy, days=1),
                item(3, "c", copy + f" {POST}", days=2))
    assert found == {3: (2, "overlap")}


def test_a_link_to_an_item_that_only_may_be_a_repeat_names_that_item():
    # Whether item 2 is a repeat by its link depends on Jev's answer, so item 3 does not follow it.
    found = run([2, 3], item(1, POST, "Lab One ships Model Two."),
                item(2, "https://lab.example/b", f"See {POST}", days=1),
                item(3, "c", "See https://lab.example/b", days=2))
    assert found == {2: (1, "link"), 3: (2, "link")}


def test_a_post_whose_record_has_links_in_another_shape_is_read_without_them():
    # A record keeps what X sent. A shape the filter does not know gives no link, and stops nothing.
    first = item(1, POST, "Lab One ships Model Two.")
    for odd in ({"data": {"entities": {"urls": "https://lab.example"}}}, {"data": {"entities": {"urls": [POST]}}},
                {"data": "text"}, {"data": {"entities": None}}):
        assert run([2], first, item(2, "x:post:9", "New model", days=1, record=odd)) == {}


# Release notes from one template, as a bot writes them for each version.
TEMPLATE = "## What's Changed * Bump the version * Update the changelog * Fix the build on the release branch by the release bot in this repository"


def test_two_github_releases_from_one_template_are_not_repeats():
    # Decided on 1 December 2026: a release of another version, or another repository, is its own
    # thing, whatever its text shares with the one before. Of 50 repeats labelled, 18 such carried a fact.
    one = item(1, "gh:release:lab-one/sdk@v0.1.9", TEMPLATE)
    two = item(2, "gh:release:lab-one/sdk@v0.1.10", TEMPLATE, days=1)
    other = item(3, "gh:release:lab-one/sdk-go@v2.0.0", TEMPLATE, days=2)
    assert run([2, 3], one, two, other) == {}


def test_two_hugging_face_models_with_one_card_are_not_repeats():
    card = text(40)
    assert run([2], item(1, "hf:lab-one/model-5m", card), item(2, "hf:lab-one/model-123m", card, days=1)) == {}


def test_a_github_release_that_copies_another_source_is_still_a_repeat():
    copy = text(30)
    assert run([2], item(1, POST, copy), item(2, "gh:release:lab-one/sdk@v1.0.0", copy, days=1)) == {2: (1, "overlap")}


def test_a_github_release_that_links_to_an_item_we_hold_may_still_be_its_repeat():
    release = item(2, "gh:release:lab-one/sdk@v1.0.1", f"{TEMPLATE} See {POST}", days=1)
    assert run([2], item(1, POST, text(30)), release) == {2: (1, "link")}


def test_with_no_platform_set_apart_two_releases_from_one_template_are_repeats():
    one = item(1, "gh:release:lab-one/sdk@v0.1.9", TEMPLATE)
    two = item(2, "gh:release:lab-one/sdk@v0.1.10", TEMPLATE, days=1)
    assert run([2], one, two, settings=Settings(apart_by_key=[])) == {2: (1, "overlap")}


def test_one_model_on_github_and_on_hugging_face_with_one_readme_is_a_repeat():
    readme = text(40)
    assert run([2], item(1, "gh:repo:lab-one/model", readme), item(2, "hf:lab-one/model", readme, days=1)) == {2: (1, "overlap")}
