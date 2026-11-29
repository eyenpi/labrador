"""The GitHub connector, against made-up answers in the shape of GitHub's API."""

import base64
import json
from datetime import datetime, timedelta
from itertools import count as numbers

import pytest

from labrador.run import run
from labrador.settings import Settings
from tests.made_up import NOON, UTC, Clock, Net, add_channel, count, polls

API = "https://api.github.com"
JSON = "application/json; charset=utf-8"
# The window reaches back a week from NOON, to 2026-11-22 12:00 UTC. No tries inside a run.
WEEK = Settings(first_poll_days=7, retry_waits_seconds=[])
_ids = numbers(1000)


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "made-up-token")


def repo(full_name, pushed, created="2026-11-20T08:00:00Z", stars=12):
    """One repository as GitHub lists it."""
    owner, name = full_name.split("/")
    return {
        "id": next(_ids),
        "node_id": "R_made_up",
        "name": name,
        "full_name": full_name,
        "private": False,
        "owner": {"login": owner, "id": 77, "type": "Organization", "url": f"{API}/users/{owner}"},
        "html_url": f"https://github.com/{full_name}",
        "description": "A made-up repository.",
        "fork": False,
        "url": f"{API}/repos/{full_name}",
        "releases_url": f"{API}/repos/{full_name}/releases{{/id}}",
        "created_at": created,
        "updated_at": pushed,
        "pushed_at": pushed,
        "homepage": None,
        "size": 120,
        "stargazers_count": stars,
        "watchers_count": stars,
        "language": "Python",
        "forks_count": 3,
        "archived": False,
        "disabled": False,
        "open_issues_count": 2,
        "license": {"key": "mit", "name": "MIT License", "spdx_id": "MIT"},
        "topics": ["made-up"],
        "visibility": "public",
        "default_branch": "main",
        "permissions": {"admin": False, "push": False, "pull": True},
    }


def release(full_name, tag, published, name=None, body="Made-up notes for this release."):
    """One release as GitHub lists it. Its tag was made two hours before it was published."""
    made = datetime.fromisoformat(published) - timedelta(hours=2)
    return {
        "url": f"{API}/repos/{full_name}/releases/{next(_ids)}",
        "html_url": f"https://github.com/{full_name}/releases/tag/{tag}",
        "id": next(_ids),
        "author": {"login": "ada-example", "id": 5, "type": "User"},
        "node_id": "RE_made_up",
        "tag_name": tag,
        "target_commitish": "main",
        "name": f"Release {tag}" if name is None else name,
        "draft": False,
        "immutable": False,
        "prerelease": False,
        "created_at": made.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updated_at": published,
        "published_at": published,
        "assets": [],
        "tarball_url": f"{API}/repos/{full_name}/tarball/{tag}",
        "zipball_url": f"{API}/repos/{full_name}/zipball/{tag}",
        "body": body,
    }


def readme(full_name, text):
    """A README as GitHub's API gives it by default: in base64, in lines of 60."""
    encoded = base64.b64encode(text.encode()).decode()
    return {
        "name": "README.md",
        "path": "README.md",
        "sha": "made-up-sha",
        "size": len(text.encode()),
        "url": f"{API}/repos/{full_name}/contents/README.md?ref=main",
        "html_url": f"https://github.com/{full_name}/blob/main/README.md",
        "download_url": f"https://raw.githubusercontent.com/{full_name}/main/README.md",
        "type": "file",
        "content": "".join(encoded[i : i + 60] + "\n" for i in range(0, len(encoded), 60)),
        "encoding": "base64",
    }


def put(net, address, value, **how):
    net.put(address, json.dumps(value), type=JSON, **how)


def repos(net, owner, *pages):
    """The repositories of orgs/<name> or users/<login> by last push, a page at a time.

    Past the last page GitHub answers with an empty list.
    """
    for n, page in enumerate([*pages, []], start=1):
        put(net, f"{API}/{owner}/repos?sort=pushed&direction=desc&page={n}", page)


def releases(net, full_name, *pages):
    """The releases of a repository, newest first, a page at a time, and the empty page after."""
    for n, page in enumerate([*pages, []], start=1):
        put(net, f"{API}/repos/{full_name}/releases?page={n}", page)


def items(db):
    return {i["key"]: i for i in db.execute("SELECT * FROM item")}


def test_a_repository_and_its_releases_become_items(db, dsn):
    add_channel(db, "github", "org/lab-one")
    net = Net()
    listed = repo("lab-one/model-kit", pushed="2026-11-28T10:00:00Z", created="2026-11-25T09:30:00Z", stars=12)
    repos(net, "orgs/lab-one", [listed])
    put(net, f"{API}/repos/lab-one/model-kit/readme", readme("lab-one/model-kit", "# Model Kit\n\nTools for Mödel Seven.\n"))
    releases(
        net,
        "lab-one/model-kit",
        [
            release("lab-one/model-kit", "v1.0.0", "2026-11-27T15:00:00Z", name="Model Kit 1.0", body="First release."),
            release("lab-one/model-kit", "v0.9.0", "2026-11-24T15:00:00Z", name=""),
        ],
    )

    run(dsn, WEEK, transport=net.transport, clock=Clock(NOON))

    found = items(db)
    assert sorted(found) == [
        "gh:release:lab-one/model-kit@v0.9.0",
        "gh:release:lab-one/model-kit@v1.0.0",
        "gh:repo:lab-one/model-kit",
    ]
    kit = found["gh:repo:lab-one/model-kit"]
    assert kit["address"] == "https://github.com/lab-one/model-kit"
    assert kit["title"] == "lab-one/model-kit"
    assert kit["text"] == "# Model Kit\n\nTools for Mödel Seven.\n"
    # A repository is published when it is made.
    assert kit["published_at"] == datetime(2026, 11, 25, 9, 30, tzinfo=UTC)
    assert kit["published_date_only"] is False
    # The record is the listing's own, with the stars at that moment.
    assert kit["record"] == listed
    one_oh = found["gh:release:lab-one/model-kit@v1.0.0"]
    assert one_oh["address"] == "https://github.com/lab-one/model-kit/releases/tag/v1.0.0"
    assert one_oh["title"] == "Model Kit 1.0"
    assert one_oh["text"] == "First release."
    assert one_oh["published_at"] == datetime(2026, 11, 27, 15, 0, tzinfo=UTC)
    assert one_oh["record"]["tag_name"] == "v1.0.0" and one_oh["record"]["author"]["login"] == "ada-example"
    # A release with no name goes by its tag.
    assert found["gh:release:lab-one/model-kit@v0.9.0"]["title"] == "v0.9.0"
    assert polls(db) == [("ok", 3)]
    assert count(db, "sighting") == 3
    # Every request went to GitHub's API, with the key.
    assert {net.sent_key[address] for address in net.requests} == {"Bearer made-up-token"}
