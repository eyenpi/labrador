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
    repos = _in_window(poll, f"{OWNERS[kind]}/{name}/repos", "pushed_at", sort="pushed", direction="desc")
    known = poll.known([f"gh:repo:{repo['full_name']}" for repo in repos])
    found = []
    for repo in repos:
        full_name = repo["full_name"]
        # The README is read once, when the repository is new.
        if f"gh:repo:{full_name}" not in known:
            found.append(_repo(repo, _readme(poll, full_name)))
        found += [_release(full_name, release) for release in _in_window(poll, f"repos/{full_name}/releases", "published_at")]
    known |= poll.known([one.key for one in found])
    return Result(found=[one for one in found if one.key not in known], seen=sorted(known))


def _repo(repo: dict, readme: str | None) -> Found:
    return Found(
        key=f"gh:repo:{repo['full_name']}",
        address=repo["html_url"],
        record=repo,
        title=repo["full_name"],
        text=readme,
        published_at=_utc(repo["created_at"]),
    )


def _release(full_name: str, release: dict) -> Found:
    return Found(
        key=f"gh:release:{full_name}@{release['tag_name']}",
        address=release["html_url"],
        record=release,
        # A release with no name goes by its tag, as on GitHub's own page.
        title=release["name"] or release["tag_name"],
        text=release["body"],
        published_at=_utc(release["published_at"]),
    )


def _in_window(poll: Poll, path: str, when: str, **params) -> list[dict]:
    """The entries of a list whose time `when` is inside the window.

    GitHub gives the list newest first, a page at a time. Paging stops at an empty
    page or at a page whose last entry is past the window.
    """
    entries = []
    for page in count(1):
        listed = json.loads(poll.get(f"{API}/{path}?" + urlencode({**params, "page": page}), bearer=poll.key).body)
        entries += [entry for entry in listed if _utc(entry[when]) >= poll.since]
        if not listed or _utc(listed[-1][when]) < poll.since:
            return entries


def _readme(poll: Poll, full_name: str) -> str | None:
    """The repository's README, from the JSON GitHub gives by default."""
    answer = json.loads(poll.get(f"{API}/repos/{full_name}/readme", bearer=poll.key).body)
    return base64.b64decode(answer["content"]).decode("utf-8", "replace")


def _utc(value: str) -> datetime:
    """GitHub gives its times in UTC, as 2026-11-27T15:00:00Z."""
    return datetime.fromisoformat(value)
