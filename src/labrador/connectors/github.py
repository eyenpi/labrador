"""GitHub: the repositories of an organisation or a person by last push, then their new releases."""

import base64
import json
from datetime import datetime
from itertools import count
from urllib.parse import urlencode

from labrador.poll import Found, Poll, Result

API = "https://api.github.com"
# GitHub's API is used under its own terms, with a token that reads public repositories.
HOSTS = ("api.github.com",)
ROBOTS = False
KEY = "GITHUB_TOKEN"

# A channel's address is org/<name> or user/<login>.
OWNERS = {"org": "orgs", "user": "users"}


def poll(poll: Poll) -> Result:
    kind, _, name = poll.channel["address"].partition("/")
    repos = _listed(poll, f"{OWNERS[kind]}/{name}/repos", sort="pushed", direction="desc")
    found = []
    for repo in repos:
        full_name = repo["full_name"]
        found.append(
            Found(
                key=f"gh:repo:{full_name}",
                address=repo["html_url"],
                record=repo,
                title=full_name,
                text=_readme(poll, full_name),
                published_at=_utc(repo["created_at"]),
            )
        )
        for release in _listed(poll, f"repos/{full_name}/releases"):
            found.append(
                Found(
                    key=f"gh:release:{full_name}@{release['tag_name']}",
                    address=release["html_url"],
                    record=release,
                    # A release with no name goes by its tag, as on GitHub's own page.
                    title=release["name"] or release["tag_name"],
                    text=release["body"],
                    published_at=_utc(release["published_at"]),
                )
            )
    return Result(found=found)


def _listed(poll: Poll, path: str, **params) -> list[dict]:
    """A list from GitHub's API, a page at a time, until an empty page."""
    entries = []
    for page in count(1):
        listed = json.loads(poll.get(f"{API}/{path}?" + urlencode({**params, "page": page}), bearer=poll.key).body)
        if not listed:
            return entries
        entries += listed


def _readme(poll: Poll, full_name: str) -> str | None:
    """The repository's README, from the JSON GitHub gives by default."""
    answer = json.loads(poll.get(f"{API}/repos/{full_name}/readme", bearer=poll.key).body)
    return base64.b64decode(answer["content"]).decode("utf-8", "replace")


def _utc(value: str) -> datetime:
    """GitHub gives its times in UTC, as 2026-11-27T15:00:00Z."""
    return datetime.fromisoformat(value)
