"""screen: one yes-or-no question over many items, answered by Jev with the probability of yes."""

import json

import httpx2

from labrador.core.settings import Settings
from labrador.insights.tools import answer
from tests.made_up_day import HOUR, T, item, sim_run
from tests.made_up_jev import MODEL, QUICK, Jev, down


def yes(p):
    return httpx2.Response(200, json={"model": MODEL, "answers": {"screen": {"type": "noul", "noul": p}},
                                      "usage": {"input_tokens": 120, "output_tokens": 4}})


ASK = {"question": "Does it announce a price change?", "yes": "It says a price goes up or down.", "no": "It does not."}


def test_each_item_gets_the_probability_of_yes(db, dsn, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "made-up-key")
    a = item(db, "https://lab.example/a", title="Prices go down", published=T - HOUR)
    b = item(db, "https://lab.example/b", title="A new office", published=T - HOUR)
    jev = Jev()
    jev.put("Prices go down", yes(0.97))
    jev.put("A new office", yes(0.03))
    with sim_run(dsn, settings=QUICK) as run:
        run.jev_transport = jev.transport
        found = answer(run, "analyst", "screen", ASK | {"items": [a, b]})

    assert not found.is_error, found.text
    assert json.loads(found.text)["answers"] == [{"item": a, "yes": 0.97}, {"item": b, "yes": 0.03}]
    assert jev.bodies[0]["questions"]["screen"]["instructions"]["question"] == "Does it announce a price change?"


def test_screen_refuses_an_item_the_run_can_not_see_and_more_items_than_the_setting(db, dsn, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "made-up-key")
    a = item(db, "https://lab.example/a", published=T - HOUR)
    later = item(db, "https://lab.example/later", published=T + HOUR)
    with sim_run(dsn, settings=Settings(screen_items=1)) as run:
        unseen = answer(run, "lead", "screen", ASK | {"items": [later]})
        too_many = answer(run, "lead", "screen", ASK | {"items": [a, a]})

    assert unseen.is_error and f"item {later}" in unseen.text
    assert too_many.is_error and "1 item" in too_many.text


def test_when_jev_is_down_screen_says_so(db, dsn, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "made-up-key")
    a = item(db, "https://lab.example/a", title="A post", published=T - HOUR)
    jev = Jev()
    jev.put("A post", down())
    with sim_run(dsn, settings=QUICK) as run:
        run.jev_transport = jev.transport
        found = answer(run, "lead", "screen", ASK | {"items": [a]})

    assert found.is_error and "Jev" in found.text
