"""Hugging Face: the newest models of an organisation, each with its model card."""

import json
from datetime import datetime
from urllib.parse import urlencode

from labrador.http import Failed, HostLeft, Skipped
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
        created = datetime.fromisoformat(model["createdAt"])
        if created >= poll.since:
            listed["hf:" + model["id"]] = (model, created)
    known = poll.known(list(listed))
    new = {key: one for key, one in listed.items() if key not in known}
    # The cards that failed before, with a count for each. The rules are those of read_articles in article.py.
    failed = {key: before for key, before in poll.channel["memory"].get("failed", {}).items() if key in new}
    result = Result(seen=sorted(known))
    failures = []
    for key, (model, created) in new.items():
        name = model["id"]
        before = failed.get(key) or {"tries": 0, "first_poll": poll.first}
        text, error = None, None
        try:
            text = poll.get(f"{SITE}/{name}/resolve/main/README.md").body.decode("utf-8", "replace")
        except HostLeft as left:
            # The cards not read yet wait for the next run, with no try used up.
            result.failed, result.error = True, str(left)
            break
        except Skipped as skipped:
            error = str(skipped)
        except Failed as failure:
            if failure.status is None:
                # No answer came, so the card is not written and the next poll tries again.
                failures.append(str(failure))
                tries = before["tries"] + 1
                if tries < poll.settings.article_tries:
                    failed[key] = {"tries": tries, "first_poll": before["first_poll"]}
                    continue
                error = f"{failure}, on try {tries} of this card"
            else:
                # A model with no card, or a card that is closed to us, is still a published thing.
                error = f"{name} has no model card" if failure.status == 404 else str(failure)
        failed.pop(key, None)
        result.found.append(
            Found(
                key=key,
                address=f"{SITE}/{name}",
                record=model,
                title=name,
                text=text,
                published_at=created,
                error=error,
                first_poll=before["first_poll"],
            )
        )
    if failures and not result.failed:
        # A failed card counts against the channel only when every card failed.
        result.failed = len(failures) == len(new)
        result.error = f"{len(failures)} of {len(new)} model cards could not be read, the first: {failures[0]}"
    result.memory = {"failed": failed} if failed else {}
    return result
