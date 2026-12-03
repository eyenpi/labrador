"""The GitHub connector, against made-up answers in the shape of GitHub's API."""

import base64
import json
from datetime import datetime, timedelta
from itertools import count as numbers

import pytest

from labrador.fetch.run import run
from labrador.core.settings import Settings
from tests.made_up import NOON, UTC, Clock, Net, add_channel, count, one, polls

API = "https://api.github.com"
JSON = "application/json; charset=utf-8"
# The window reaches back a week from NOON, to 2026-11-22 12:00 UTC. No tries inside a run.
WEEK = Settings(first_poll_days=7, retry_waits_seconds=[])
_ids = numbers(1000)


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "made-up-token")


def repo(full_name, pushed, created="2026-11-20T08:00:00Z"):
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
        "stargazers_count": 12,
        "watchers_count": 12,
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
    listed = repo("lab-one/model-kit", pushed="2026-11-28T10:00:00Z", created="2026-11-25T09:30:00Z")
    repos(net, "orgs/lab-one", [listed])
    text = "# Model Kit\n\nTools for Mödel Seven, with examples.\n\n## Install\n\npip install model-kit\n"
    put(net, f"{API}/repos/lab-one/model-kit/readme", readme("lab-one/model-kit", text))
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
    assert kit["text"] == text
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


def test_only_the_window_is_read_and_paging_stops_at_a_page_that_ends_past_it(db, dsn):
    add_channel(db, "github", "org/lab-one")
    net = Net()
    repos(
        net,
        "orgs/lab-one",
        [repo("lab-one/fresh", "2026-11-28T10:00:00Z"), repo("lab-one/busy", "2026-11-23T10:00:00Z")],
        # Made years ago, pushed inside the window.
        [repo("lab-one/old-but-pushed", "2026-11-22T13:00:00Z", created="2023-02-01T00:00:00Z"),
         repo("lab-one/quiet", "2026-11-21T10:00:00Z")],
        [repo("lab-one/quieter", "2026-11-01T10:00:00Z")],
    )
    for name in ("fresh", "busy", "old-but-pushed"):
        put(net, f"{API}/repos/lab-one/{name}/readme", readme(f"lab-one/{name}", f"# {name}\n"))
    releases(
        net,
        "lab-one/fresh",
        [release("lab-one/fresh", "v3", "2026-11-28T09:00:00Z"), release("lab-one/fresh", "v2", "2026-11-25T09:00:00Z")],
        # v1's tag was made before the window and the release published inside it.
        [release("lab-one/fresh", "v1", "2026-11-22T13:00:00Z"), release("lab-one/fresh", "v0", "2026-11-10T09:00:00Z")],
        [release("lab-one/fresh", "v-old", "2026-10-01T09:00:00Z")],
    )
    releases(net, "lab-one/busy", [release("lab-one/busy", "v9", "2026-11-20T09:00:00Z")])
    releases(net, "lab-one/old-but-pushed")

    run(dsn, WEEK, transport=net.transport, clock=Clock(NOON))

    assert sorted(items(db)) == [
        "gh:release:lab-one/fresh@v1",
        "gh:release:lab-one/fresh@v2",
        "gh:release:lab-one/fresh@v3",
        "gh:repo:lab-one/busy",
        "gh:repo:lab-one/fresh",
        "gh:repo:lab-one/old-but-pushed",
    ]
    assert items(db)["gh:repo:lab-one/old-but-pushed"]["published_at"] == datetime(2023, 2, 1, tzinfo=UTC)
    # The page that ends past the window is the last one asked, for repositories and for releases.
    assert net.asked(f"{API}/orgs/lab-one/repos?sort=pushed&direction=desc&page=3") == 0
    assert net.asked(f"{API}/repos/lab-one/fresh/releases?page=3") == 0
    # A repository pushed before the window is not looked into.
    assert not [address for address in net.requests if "/repos/lab-one/quiet" in address]
    assert polls(db) == [("ok", 6)]


def test_a_second_poll_and_a_second_channel_add_nothing_and_do_not_read_a_readme_again(db, dsn):
    org = add_channel(db, "github", "org/lab-one")
    net, clock = Net(), Clock(NOON)
    kit = repo("lab-one/model-kit", "2026-11-28T10:00:00Z")
    repos(net, "orgs/lab-one", [kit])
    # The same owner read as a user lists the same repository.
    repos(net, "users/lab-one", [kit])
    put(net, f"{API}/repos/lab-one/model-kit/readme", readme("lab-one/model-kit", "# Model Kit\n"))
    releases(net, "lab-one/model-kit", [release("lab-one/model-kit", "v1", "2026-11-27T15:00:00Z")])
    run(dsn, WEEK, transport=net.transport, clock=clock)

    user = add_channel(db, "github", "user/lab-one")
    clock.forward(days=1)
    run(dsn, WEEK, transport=net.transport, clock=clock)

    assert count(db, "item") == 2
    assert net.asked(f"{API}/repos/lab-one/model-kit/readme") == 1
    new = db.execute('SELECT channel_id, new_items FROM "fetch" ORDER BY id').fetchall()
    assert sorted((p["channel_id"], p["new_items"]) for p in new) == [(org, 0), (org, 2), (user, 0)]
    # Each channel that lists a thing has a sighting of it.
    seen = db.execute("SELECT channel_id, count(*) AS n FROM sighting GROUP BY channel_id ORDER BY channel_id")
    assert [(s["channel_id"], s["n"]) for s in seen] == [(org, 2), (user, 2)]


def test_a_repository_with_no_readme_is_stored_without_text(db, dsn):
    add_channel(db, "github", "org/lab-one")
    net = Net()
    repos(net, "orgs/lab-one", [repo("lab-one/empty", "2026-11-28T10:00:00Z")])
    put(net, f"{API}/repos/lab-one/empty/readme", {"message": "Not Found", "status": "404"}, status=404)
    releases(net, "lab-one/empty")

    run(dsn, WEEK, transport=net.transport, clock=Clock(NOON))

    empty = items(db)["gh:repo:lab-one/empty"]
    assert (empty["text"], empty["error"]) == (None, None)
    assert polls(db) == [("ok", 1)]


def test_what_can_not_be_read_waits_for_the_next_poll_and_the_rest_is_stored(db, dsn):
    one = add_channel(db, "github", "org/lab-one")
    two = add_channel(db, "github", "org/lab-two", org="Lab Two")
    net, clock = Net(), Clock(NOON)
    broken = {"message": "Server Error"}
    repos(
        net,
        "orgs/lab-one",
        [
            repo("lab-one/good", "2026-11-28T10:00:00Z"),
            repo("lab-one/flaky-readme", "2026-11-27T10:00:00Z"),
            repo("lab-one/flaky-releases", "2026-11-26T10:00:00Z"),
        ],
    )
    for name in ("good", "flaky-releases"):
        put(net, f"{API}/repos/lab-one/{name}/readme", readme(f"lab-one/{name}", f"# {name}\n"))
    put(net, f"{API}/repos/lab-one/flaky-readme/readme", broken, status=500)
    releases(net, "lab-one/good", [release("lab-one/good", "r1", "2026-11-27T15:00:00Z")])
    releases(net, "lab-one/flaky-readme")
    put(net, f"{API}/repos/lab-one/flaky-releases/releases?page=1", broken, status=502)
    # Lab Two has one repository, and it can't be read.
    repos(net, "orgs/lab-two", [repo("lab-two/lonely", "2026-11-28T10:00:00Z")])
    put(net, f"{API}/repos/lab-two/lonely/readme", broken, status=500)
    releases(net, "lab-two/lonely")

    run(dsn, WEEK, transport=net.transport, clock=clock)

    # A repository whose releases can't be listed is stored, and its releases wait.
    assert sorted(items(db)) == [
        "gh:release:lab-one/good@r1",
        "gh:repo:lab-one/flaky-releases",
        "gh:repo:lab-one/good",
    ]
    first = {p["channel_id"]: p for p in db.execute('SELECT * FROM "fetch"')}
    assert (first[one]["status"], first[one]["new_items"]) == ("ok", 3)
    assert "500" in first[one]["error"] and "lab-one/flaky-readme" in first[one]["error"]
    assert (first[two]["status"], first[two]["new_items"]) == ("failed", 0)
    assert "lab-two/lonely" in first[two]["error"]

    put(net, f"{API}/repos/lab-one/flaky-readme/readme", readme("lab-one/flaky-readme", "# flaky-readme\n"))
    releases(net, "lab-one/flaky-releases", [release("lab-one/flaky-releases", "r2", "2026-11-26T15:00:00Z")])
    put(net, f"{API}/repos/lab-two/lonely/readme", readme("lab-two/lonely", "# lonely\n"))
    clock.forward(days=1)
    run(dsn, WEEK, transport=net.transport, clock=clock)

    found = items(db)
    assert sorted(found) == [
        "gh:release:lab-one/flaky-releases@r2",
        "gh:release:lab-one/good@r1",
        "gh:repo:lab-one/flaky-readme",
        "gh:repo:lab-one/flaky-releases",
        "gh:repo:lab-one/good",
        "gh:repo:lab-two/lonely",
    ]
    assert found["gh:repo:lab-one/flaky-readme"]["text"] == "# flaky-readme\n"
    assert net.asked(f"{API}/repos/lab-one/flaky-releases/readme") == 1
    second = db.execute('SELECT channel_id, status, new_items, error FROM "fetch" WHERE id > %s', (max(p["id"] for p in first.values()),))
    assert sorted((p["channel_id"], p["status"], p["new_items"], p["error"]) for p in second) == [
        (one, "ok", 2, None),
        (two, "ok", 1, None),
    ]


def test_with_no_key_the_connector_pauses_and_asks_nothing(db, dsn, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN")
    add_channel(db, "github", "org/lab-one")
    net = Net()
    repos(net, "orgs/lab-one", [repo("lab-one/model-kit", "2026-11-28T10:00:00Z")])

    run(dsn, WEEK, transport=net.transport, clock=Clock(NOON))

    assert net.requests == []
    assert polls(db) == [("refused", 0)]
    problem = db.execute("SELECT kind, connector, what FROM problem").fetchone()
    assert (problem["kind"], problem["connector"]) == ("key_refused", "github")
    assert "GITHUB_TOKEN" in problem["what"]


def test_an_address_that_is_not_an_org_or_a_user_fails_and_asks_nothing(db, dsn):
    add_channel(db, "github", "orgs/lab-one")
    net = Net()

    run(dsn, WEEK, transport=net.transport, clock=Clock(NOON))

    assert net.requests == []
    poll = db.execute('SELECT status, error FROM "fetch"').fetchone()
    assert poll["status"] == "failed"
    assert "orgs/lab-one" in poll["error"] and "org/<name> or user/<login>" in poll["error"]


def test_a_429_after_the_listing_was_read_leaves_the_poll_fine_and_keeps_what_it_read(db, dsn, token):
    add_channel(db, "github", "org/lab-one")
    net, clock = Net(), Clock(NOON)
    repos(
        net,
        "orgs/lab-one",
        [repo("lab-one/first", "2026-11-28T10:00:00Z"), repo("lab-one/second", "2026-11-27T10:00:00Z")],
    )
    put(net, f"{API}/repos/lab-one/first/readme", readme("lab-one/first", "# first\n"))
    releases(net, "lab-one/first")
    put(net, f"{API}/repos/lab-one/second/readme", {"message": "Too many requests"}, status=429)
    releases(net, "lab-one/second")

    run(dsn, WEEK, transport=net.transport, clock=clock)

    assert sorted(items(db)) == ["gh:repo:lab-one/first"]
    poll = db.execute('SELECT status, new_items, error FROM "fetch"').fetchone()
    assert (poll["status"], poll["new_items"]) == ("ok", 1) and "429" in poll["error"]
    # Nothing went to the host after the 429.
    assert net.asked(f"{API}/repos/lab-one/second/releases?page=1") == 0

    # The next poll still finds what was not read.
    put(net, f"{API}/repos/lab-one/second/readme", readme("lab-one/second", "# second\n"))
    clock.forward(days=1)
    run(dsn, WEEK, transport=net.transport, clock=clock)
    assert sorted(items(db)) == ["gh:repo:lab-one/first", "gh:repo:lab-one/second"]


def test_what_a_first_poll_could_not_finish_still_counts_as_found_on_the_first_poll(db, dsn, token):
    add_channel(db, "github", "org/lab-one")
    net, clock = Net(), Clock(NOON)
    repos(net, "orgs/lab-one", [repo("lab-one/fine", "2026-11-28T10:00:00Z"), repo("lab-one/flaky", "2026-11-27T10:00:00Z")])
    put(net, f"{API}/repos/lab-one/fine/readme", readme("lab-one/fine", "# fine\n"))
    releases(net, "lab-one/fine")
    put(net, f"{API}/repos/lab-one/flaky/readme", {"message": "Server Error"}, status=500)
    releases(net, "lab-one/flaky", [release("lab-one/flaky", "v1", "2026-11-27T15:00:00Z")])
    run(dsn, WEEK, transport=net.transport, clock=clock)
    # The repository whose README can't be read waits. Its release is read all the same.
    assert sorted(items(db)) == ["gh:release:lab-one/flaky@v1", "gh:repo:lab-one/fine"]

    put(net, f"{API}/repos/lab-one/flaky/readme", readme("lab-one/flaky", "# flaky\n"))
    clock.forward(days=1)
    run(dsn, WEEK, transport=net.transport, clock=clock)

    marks = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert {m["key"]: m["first_poll"] for m in marks} == {
        "gh:repo:lab-one/fine": True,
        "gh:repo:lab-one/flaky": True,
        "gh:release:lab-one/flaky@v1": True,
    }


@pytest.mark.parametrize("headers", [{"x-ratelimit-remaining": "0"}, {"x-ratelimit-remaining": "4990", "retry-after": "120"}])
def test_githubs_403_for_its_rate_limit_leaves_the_host_like_a_429(db, dsn, token, headers):
    add_channel(db, "github", "org/lab-one")
    net, clock = Net(), Clock(NOON)
    names = [f"lab-one/r{n}" for n in range(4)]
    repos(net, "orgs/lab-one", [repo(name, "2026-11-28T10:00:00Z") for name in names])
    put(net, f"{API}/repos/lab-one/r0/readme", readme("lab-one/r0", "# r0\n"))
    releases(net, "lab-one/r0")
    limited = {"message": "API rate limit exceeded"}
    # GitHub says so with nothing left of its hourly count, or, for too many requests at once, with a wait.
    put(net, f"{API}/repos/lab-one/r1/readme", limited, status=403, headers=headers)

    run(dsn, WEEK, transport=net.transport, clock=clock)

    # Nothing more goes to GitHub in this run, and the poll keeps what it read.
    assert [a for a in net.requests if "/r2/" in a or "/r3/" in a] == []
    assert sorted(items(db)) == ["gh:repo:lab-one/r0"]
    assert polls(db) == [("ok", 1)]


def test_a_fault_in_one_repository_does_not_take_the_others_with_it(db, dsn, token):
    add_channel(db, "github", "org/lab-one")
    net = Net()
    repos(net, "orgs/lab-one", [repo("lab-one/odd", "2026-11-28T10:00:00Z"), repo("lab-one/fine", "2026-11-27T10:00:00Z")])
    for name in ("odd", "fine"):
        put(net, f"{API}/repos/lab-one/{name}/readme", readme(f"lab-one/{name}", f"# {name}\n"))
    releases(net, "lab-one/fine")
    # A release with no published time, which the made-up shape never has and a real draft does.
    draft = release("lab-one/odd", "v0", "2026-11-27T15:00:00Z")
    draft["published_at"] = None
    releases(net, "lab-one/odd", [draft])

    run(dsn, WEEK, transport=net.transport, clock=Clock(NOON))

    assert "gh:repo:lab-one/fine" in items(db)
    assert polls(db)[0][0] == "ok"


def test_a_readme_that_cant_be_had_does_not_hide_the_repositorys_releases(db, dsn):
    add_channel(db, "github", "org/lab-one")
    net = Net()
    repos(
        net,
        "orgs/lab-one",
        [repo("lab-one/blocked", "2026-11-28T10:00:00Z"), repo("lab-one/flaky", "2026-11-27T10:00:00Z")],
    )
    # One README is closed to us for good. The other can't be read just now.
    put(net, f"{API}/repos/lab-one/blocked/readme", {"message": "Repository access blocked"}, status=451)
    put(net, f"{API}/repos/lab-one/flaky/readme", {"message": "Server Error"}, status=500)
    releases(net, "lab-one/blocked", [release("lab-one/blocked", "v1", "2026-11-27T15:00:00Z")])
    releases(net, "lab-one/flaky", [release("lab-one/flaky", "v2", "2026-11-26T15:00:00Z")])

    run(dsn, WEEK, transport=net.transport, clock=Clock(NOON))

    found = items(db)
    # The blocked repository is stored without its README, with the reason. The flaky one
    # waits for the next poll. The releases of both are in.
    assert sorted(found) == ["gh:release:lab-one/blocked@v1", "gh:release:lab-one/flaky@v2", "gh:repo:lab-one/blocked"]
    assert found["gh:repo:lab-one/blocked"]["text"] is None
    assert "451" in found["gh:repo:lab-one/blocked"]["error"]
    poll = one(db, 'SELECT status, new_items, error FROM "fetch"')
    assert (poll["status"], poll["new_items"]) == ("ok", 3)
    assert "1 of 2 repositories" in poll["error"] and "lab-one/flaky" in poll["error"]


def test_a_poll_for_a_case_that_left_a_repository_to_a_later_try_does_not_finish_its_pair(db, dsn):
    from labrador.fetch.cases import pairs
    from tests.made_up import add_case
    import psycopg
    from psycopg.rows import dict_row

    channel = add_channel(db, "github", "org/lab-one")
    add_case(db, 3, datetime(2026, 11, 20, tzinfo=UTC), datetime(2026, 11, 28, 14, 30, tzinfo=UTC), (channel, None))
    net, clock = Net(), Clock(NOON)
    repos(net, "orgs/lab-one", [repo("lab-one/good", "2026-11-28T10:00:00Z"), repo("lab-one/flaky", "2026-11-27T10:00:00Z")])
    put(net, f"{API}/repos/lab-one/good/readme", readme("lab-one/good", "# good\n"))
    put(net, f"{API}/repos/lab-one/flaky/readme", {"message": "Server Error"}, status=500)
    releases(net, "lab-one/good")
    releases(net, "lab-one/flaky")
    cases_only = WEEK.model_copy(update={"run_polls": "cases"})

    def state():
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            return [pair.state for pair in pairs(conn, cases_only)]

    run(dsn, cases_only, transport=net.transport, clock=clock, started_by="timer")
    assert sorted(items(db)) == ["gh:repo:lab-one/good"]
    assert state() == ["waiting"]

    put(net, f"{API}/repos/lab-one/flaky/readme", readme("lab-one/flaky", "# flaky\n"))
    clock.forward(days=1)
    run(dsn, cases_only, transport=net.transport, clock=clock, started_by="timer")
    assert sorted(items(db)) == ["gh:repo:lab-one/flaky", "gh:repo:lab-one/good"]
    assert state() == ["done"]
