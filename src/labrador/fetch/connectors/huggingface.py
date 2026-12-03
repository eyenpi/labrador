"""Hugging Face: the newest models of an organisation, each with its model card."""

import json
from datetime import datetime
from urllib.parse import urlencode

from labrador.fetch.article import read_each
from labrador.fetch.http import Failed
from labrador.fetch.poll import Found, NothingFound, Poll, Result

SITE = "https://huggingface.co"

# Hugging Face's own API, used under its own terms, with no key.
HOSTS = ("huggingface.co",)
ROBOTS = False
KEY = None


def poll(poll: Poll) -> Result:
    query = urlencode(
        {
            "author": poll.channel["address"],
            "sort": "createdAt",
            "direction": -1,
            "limit": poll.settings.huggingface_newest_models,
        }
    )
    listing = poll.get(f"{SITE}/api/models?{query}")
    models = json.loads(listing.body)
    # An organisation name Hugging Face does not know gives an empty list.
    if not models:
        raise NothingFound(listing)
    # A model's time is when its repository was made, which can be long before it goes
    # public. So a model that was not in the list at the last poll is new whatever its
    # time. The channel remembers the list for that, and how far back a full list reached:
    # a model from before that was below the list all along, and only slid into it.
    memory = poll.channel["memory"]
    last_list = memory.get("listed")
    reach = memory.get("reach")
    waiting = memory.get("failed", {})
    listed, made = {}, []
    for model in models:
        created = datetime.fromisoformat(model["createdAt"])
        made.append(created)
        key = "hf:" + model["id"]
        appeared = (
            last_list is not None
            and model["id"] not in last_list
            and (reach is None or created >= datetime.fromisoformat(reach))
        )
        if created >= poll.since or appeared or key in waiting:
            listed[key] = (model, created)

    def item(one, text=None, error=None) -> Found:
        model, created = one
        return Found(
            key="hf:" + model["id"],
            address=f"{SITE}/{model['id']}",
            record=model,
            title=model["id"],
            text=text,
            published_at=created,
            error=error,
        )

    def read(key, one) -> Found:
        name = one[0]["id"]
        try:
            return item(one, poll.get(f"{SITE}/{name}/resolve/main/README.md").body.decode("utf-8", "replace"))
        except Failed as failure:
            if failure.status is None:
                # No answer came, so the card is not written and the next poll tries again.
                raise
            # A model with no card, or a card that is closed to us, is still a published thing.
            return item(one, error=f"{name} has no model card" if failure.status == 404 else str(failure))

    result = read_each(poll, listed, read, lambda key, one, error, cause: item(one, error=error), "model cards")
    result.memory = {**result.memory, "listed": [model["id"] for model in models]}
    # A list shorter than was asked for holds every model, so it reaches all the way back.
    if len(models) >= poll.settings.huggingface_newest_models:
        result.memory["reach"] = min(made).isoformat()
    return result
