"""Hugging Face: the newest models of an organisation, each with its model card."""

import json
from datetime import datetime
from urllib.parse import urlencode

from labrador.http import Failed, Skipped
from labrador.poll import Found, NothingFound, Poll, Result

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
    listed = {}
    for model in models:
        if datetime.fromisoformat(model["createdAt"]) >= poll.since:
            listed["hf:" + model["id"]] = model
    known = poll.known(list(listed))
    result = Result(seen=sorted(known))
    for key, model in listed.items():
        if key in known:
            continue
        name = model["id"]
        text, error = None, None
        try:
            text = poll.get(f"{SITE}/{name}/resolve/main/README.md").body.decode("utf-8", "replace")
        except Skipped as skipped:
            error = str(skipped)
        except Failed as failure:
            # A model with no card, or a card that is closed to us, is still a published thing.
            error = f"{name} has no model card" if failure.status == 404 else str(failure)
        result.found.append(
            Found(
                key=key,
                address=f"{SITE}/{name}",
                record=model,
                title=name,
                text=text,
                published_at=datetime.fromisoformat(model["createdAt"]),
                error=error,
            )
        )
    return result
