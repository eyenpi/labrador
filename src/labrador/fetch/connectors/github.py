"""GitHub. An owner's repositories are listed by last push, and each one pushed inside the window gives its releases."""

import base64
import json
from datetime import datetime
from itertools import count
from urllib.parse import urlencode

from labrador.fetch.http import Failed, HostLeft, KeyRefused, Skipped
from labrador.fetch.poll import Found, Poll, Result

API = "https://api.github.com"
# GitHub's API is used under its own terms, with a token that reads public repositories.
HOSTS = ("api.github.com",)
ROBOTS = False
KEY = "GITHUB_TOKEN"

# A channel's address is org/<name> or user/<login>.
OWNERS = {"org": "orgs", "user": "users"}


def poll(poll: Poll) -> Result:
    # Without its key GitHub allows too few requests, so a missing key pauses the connector.
    if not poll.key:
        raise KeyRefused(f"{KEY} is not in the environment")
    kind, _, name = poll.channel["address"].partition("/")
    if kind not in OWNERS or not name:
        raise Failed(f"{poll.channel['address']} is not org/<name> or user/<login>")
    repos = _in_window(poll, f"{OWNERS[kind]}/{name}/repos", "pushed_at", sort="pushed", direction="desc")
    known = poll.known([_repo_key(repo) for repo in repos])
    # The repositories a first poll listed and could not finish. What a later poll finds in
    # them still counts as found on the first poll.
    unfinished = set(poll.channel["memory"].get("first_poll", [])) & {repo["full_name"] for repo in repos}
    found, failures, left = [], {}, None

    def reading(full_name: str, part):
        """Read one part of a repository. What can't be read waits for the next poll, which
        reads the window again. A fault nobody foresaw in one part must not take the rest with it."""
        try:
            found.extend(part())
        except (KeyRefused, HostLeft):
            raise
        except Exception as fault:
            said = str(fault) if isinstance(fault, Failed) else f"{type(fault).__name__}: {fault}"
            failures.setdefault(full_name, f"{full_name}: {said}")

    for position, repo in enumerate(repos):
        full_name = repo["full_name"]
        of_first_poll = poll.first or full_name in unfinished
        try:
            # The README is read once, when the repository is new. When it can't be read,
            # the repository waits, and its releases are read all the same.
            if _repo_key(repo) not in known:
                reading(full_name, lambda: [_repo(repo, *_readme(poll, full_name), of_first_poll)])
            reading(
                full_name,
                lambda: [
                    _release(full_name, release, of_first_poll)
                    for release in _in_window(poll, f"repos/{full_name}/releases", "published_at")
                ],
            )
        except HostLeft as host_left:
            # The listing was read, so the poll is fine and keeps what it read.
            left = f"{host_left}, and {len(repos) - position} repositories wait for the next poll"
            if poll.first:
                unfinished |= {later["full_name"] for later in repos[position:]}
            break
        if full_name not in failures:
            unfinished.discard(full_name)
        elif of_first_poll:
            unfinished.add(full_name)
    known |= poll.known([one.key for one in found])
    result = Result(found=[one for one in found if one.key not in known], seen=sorted(known))
    notes = [left] if left else []
    if failures:
        # The poll counts as failed only when no repository could be read.
        result.failed = len(failures) == len(repos)
        first = next(iter(failures.values()))
        notes.insert(0, f"{len(failures)} of {len(repos)} repositories could not be read, the first: {first}")
    result.error = ". ".join(notes) or None
    result.memory = {"first_poll": sorted(unfinished)} if unfinished else {}
    result.left = bool(failures) or left is not None
    return result


def _repo_key(repo: dict) -> str:
    return f"gh:repo:{repo['full_name']}"


def _repo(repo: dict, readme: str | None, error: str | None, first_poll: bool) -> Found:
    return Found(
        first_poll=first_poll,
        key=_repo_key(repo),
        address=repo["html_url"],
        record=repo,
        title=repo["full_name"],
        text=readme,
        published_at=_utc(repo["created_at"]),
        error=error,
    )


def _release(full_name: str, release: dict, first_poll: bool) -> Found:
    return Found(
        first_poll=first_poll,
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
        # An entry with no time, such as a release that is still a draft, is not published yet.
        listed = [entry for entry in listed if entry.get(when)]
        entries += [entry for entry in listed if _utc(entry[when]) >= poll.since]
        if not listed or _utc(listed[-1][when]) < poll.since:
            return entries


def _readme(poll: Poll, full_name: str) -> tuple[str | None, str | None]:
    """The repository's README, from the JSON GitHub gives by default, and why there is none.

    A repository with no README is whole without one. One whose README GitHub refuses, or
    that is skipped for its size, is still a published thing, and is stored with the reason.
    When no answer came, the failure goes on and the repository waits for the next poll.
    """
    try:
        page = poll.get(f"{API}/repos/{full_name}/readme", bearer=poll.key)
    except Skipped as skipped:
        return None, str(skipped)
    except Failed as failure:
        if failure.status == 404:
            return None, None
        if failure.status is None:
            raise
        return None, str(failure)
    return base64.b64decode(json.loads(page.body)["content"]).decode("utf-8", "replace"), None


def _utc(value: str) -> datetime:
    """GitHub gives its times in UTC, as 2026-11-27T15:00:00Z."""
    return datetime.fromisoformat(value)
