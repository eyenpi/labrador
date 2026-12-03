from decimal import Decimal

import pytest

from labrador.filter.decide import decide, seen_by_jev
from labrador.core.settings import Settings

# Every answer low: on topic is the one sign that must be high for anything to get past rule 1.
QUIET = {
    "states_fact": 0.9, "about_ai": 0.9, "joke_or_banter": 0.0, "promotion": 0.0, "pointer_only": 0.0,
    "done": 0.0, "first_hand": 0.0, "measured": 0.0, "names_others": 0.0, "changes_terms": 0.0, "unplanned": 0.0,
}


def answers(**these):
    return {name: Decimal(str(value)) for name, value in {**QUIET, **these}.items()}


CASES = [
    # (what the page says, answers, first item, result, reason, sum)
    ("about_ai below 0.3 is off topic", {"about_ai": 0.29}, None, "not information", "not information: off topic", None),
    ("about_ai of exactly 0.3 is not below the bar", {"about_ai": 0.3}, None, "routine", "routine: no sign", "0.0"),
    ("no fact and no pointer says nothing", {"states_fact": 0.29, "pointer_only": 0.29}, None,
     "not information", "not information: says nothing", None),
    ("a pointer with no fact of its own is not dropped", {"states_fact": 0.1, "pointer_only": 0.3}, None,
     "routine", "routine: no sign", "0.0"),
    ("the reason is promotion from 0.5", {"states_fact": 0.1, "promotion": 0.5}, None,
     "not information", "not information: promotion", None),
    ("the reason is joke or banter, and both when both", {"states_fact": 0.1, "joke_or_banter": 0.6, "promotion": 0.9}, None,
     "not information", "not information: joke or banter, promotion", None),
    ("a promotion that states a fact is not dropped by it", {"promotion": 0.95}, None, "routine", "routine: no sign", "0.0"),
    ("off topic comes before says nothing", {"about_ai": 0.1, "states_fact": 0.1}, None,
     "not information", "not information: off topic", None),
    ("not information comes before a repeat", {"about_ai": 0.1}, (7, "overlap"), "not information", "not information: off topic", None),
    ("a copy is a repeat of its first item", {"done": 1.0, "first_hand": 1.0}, (7, "overlap"), "repeat", "repeat of item 7: its text", None),
    ("an item that mainly points to one we hold is its repeat", {"states_fact": 0.1, "pointer_only": 0.5}, (7, "link"),
     "repeat", "repeat of item 7: points to it", None),
    ("an item that links to one we hold and says more is no repeat", {"pointer_only": 0.49, "done": 1.0, "first_hand": 1.0},
     (7, "link"), "kept", "kept: done, first hand", "2.0"),
    ("a sum of 2 is kept, as two-decimal answers add up", {"done": 0.7, "first_hand": 0.6, "measured": 0.7}, None,
     "kept", "kept: done, first hand, measured", "2.0"),
    # Python's sum() of these floats is 1.9999999999999998, where a plain loop gives 2.0. The row above is the other way round.
    ("a sum of 2 is kept, whichever way floats would add it", {"done": 0.57, "first_hand": 0.57, "measured": 0.57, "names_others": 0.29}, None,
     "kept", "kept: done, first hand, measured", "2.0"),
    ("a sum just under 2 is routine", {"done": 0.7, "first_hand": 0.6, "measured": 0.69}, None,
     "routine", "routine: done, first hand, measured", "1.99"),
    ("the reason names the signs from 0.5, in the page's order",
     {"changes_terms": 0.9, "first_hand": 0.5, "measured": 0.8, "names_others": 0.49, "done": 0.3}, None,
     "kept", "kept: first hand, measured, changes terms", "2.99"),
    ("all six signs count the same", {"unplanned": 1.0, "names_others": 1.0}, None,
     "kept", "kept: names others, unplanned", "2.0"),
]


@pytest.mark.parametrize("what, these, first, result, reason, total", CASES, ids=[c[0] for c in CASES])
def test_the_decision_follows_the_page(what, these, first, result, reason, total):
    # The page's examples are at its starting bars, 0.3 and 2. The tuning set moved keep_from since.
    got = decide(answers(**these), Settings(keep_from=2), repeat=first)
    assert (got.result, got.reason, got.total) == (result, reason, None if total is None else Decimal(total))
    assert got.first_item == (first[0] if result == "repeat" else None)


def test_the_pointer_bar_for_a_link_is_a_setting():
    pointer = answers(states_fact=0.1, pointer_only=0.6)
    assert decide(pointer, Settings(), repeat=(7, "link")).result == "repeat"
    assert decide(pointer, Settings(link_repeat_from=0.7), repeat=(7, "link")).result == "routine"


def test_a_changed_bar_changes_the_result_and_nothing_else():
    two = answers(done=0.9, first_hand=0.9, measured=0.4)
    assert decide(two, Settings()).result == "kept"
    assert decide(two, Settings(keep_from=2.5)).result == "routine"


def test_the_same_answers_give_the_same_result():
    one = answers(done=0.81, first_hand=0.77, unplanned=0.52)
    assert decide(one, Settings()) == decide(dict(one), Settings())


ITEM = {"title": "Lab One ships Model Two", "address": "https://lab.example/news/model-two"}


def test_jev_reads_the_title_the_address_and_the_first_words():
    text = "One two\nthree  four.\n\nfive six"
    state = seen_by_jev({**ITEM, "text": text}, Settings(words_to_jev=4))
    # The text is cut after its fourth word, with its own line breaks and spaces.
    assert state == {"item": {**ITEM, "text": "One two\nthree  four."}}
    assert seen_by_jev({**ITEM, "text": text}, Settings(words_to_jev=6))["item"]["text"] == text


@pytest.mark.parametrize("text", [None, "", " \n "])
def test_an_item_with_no_text_is_read_by_its_title(text):
    assert seen_by_jev({**ITEM, "text": text}, Settings()) == {"item": ITEM}


def test_an_item_with_no_text_and_no_title_has_nothing_to_read():
    assert seen_by_jev({"title": " ", "address": "https://lab.example/x", "text": None}, Settings()) is None


def test_a_pre_release_is_routine_whatever_its_sum():
    # GitHub marks nightlies, alphas and release candidates as pre-releases. Set on the tuning set on
    # 1 December 2026: the labeller wanted none of them, and they are about a seventh of what dev keeps.
    strong = answers(done=0.99, first_hand=0.99, measured=0.99)
    assert (decide(strong, Settings(), prerelease=True).result, decide(strong, Settings(), prerelease=True).reason) == (
        "routine", "routine: a pre-release")
    assert decide(strong, Settings(), prerelease=True).total == Decimal("2.97")
    # Off topic and repeats come first, as the page orders them.
    assert decide(answers(about_ai=0.1), Settings(), prerelease=True).result == "not information"
    assert decide(strong, Settings(), repeat=(7, "overlap"), prerelease=True).result == "repeat"
    # The rule is a setting, and the default keeps it on.
    assert decide(strong, Settings(prereleases_routine=False), prerelease=True).result == "kept"
