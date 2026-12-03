"""The OpenAlex connector: papers by lab and by followed author, against a made-up OpenAlex and arXiv."""

from datetime import datetime

import httpx

from labrador.fetch.run import run
from labrador.core.settings import Settings
from tests.made_up import NOON, ONE_TRY, UTC, Clock, Net, add_channel, count, keys, one, polls

LAB = "I4200000001"
# A unit of the lab, such as its research group, has the lab in its lineage.
UNIT = "I4200000002"
ADA = "A5000000001"

ABSTRACT = "We train a small model. The small model beats a large one on two of three tests."


def inverted(abstract):
    """OpenAlex's form of an abstract: each word with the places it stands in."""
    if abstract is None:
        return None
    index = {}
    for at, word in enumerate(abstract.split()):
        index.setdefault(word, []).append(at)
    return index


def work(n, title="A made-up paper", *, published="2026-11-20", arxiv=None, doi=None, abstract=ABSTRACT,
         institution=LAB, parents=(), author=ADA):
    """A made-up OpenAlex work, in the shape of the real one. parents are the institutions above the author's."""
    openalex = f"https://openalex.org/W{n}"
    ids = {"openalex": openalex}
    if doi:
        ids["doi"] = f"https://doi.org/{doi}"
    if arxiv:
        ids["arxiv"] = f"https://arxiv.org/abs/{arxiv}"
    return {
        "id": openalex,
        "doi": ids.get("doi"),
        "title": title,
        "display_name": title,
        "publication_year": int(published[:4]),
        "publication_date": published,
        "ids": ids,
        "language": "en",
        "type": "preprint" if arxiv else "article",
        "authorships": [
            {
                "author_position": "first",
                "author": {"id": f"https://openalex.org/{author}", "display_name": "Ada Example", "orcid": None},
                "institutions": [
                    {
                        "id": f"https://openalex.org/{institution}",
                        "display_name": "Lab One",
                        "ror": None,
                        "country_code": "US",
                        "type": "company",
                        "lineage": [f"https://openalex.org/{one}" for one in (institution, *parents)],
                    }
                ],
                "countries": ["US"],
                "is_corresponding": True,
                "raw_author_name": "Ada Example",
                "raw_affiliation_strings": ["Lab One"],
            }
        ],
        "is_authors_truncated": False,
        "cited_by_count": 4,
        "counts_by_year": [{"year": 2026, "cited_by_count": 4}],
        "abstract_inverted_index": inverted(abstract),
        "created_date": "2026-11-21T00:00:00",
        "updated_date": "2026-11-28T10:15:13.290424",
    }


def _ids(urls):
    return {url.rsplit("/", 1)[1] for url in urls}


# The owners of a work that each filter finds it by, as in the real API.
OWNERS = {
    "authorships.institutions.lineage": lambda w: _ids(
        one for a in w["authorships"] for i in a["institutions"] for one in i["lineage"]),
    "authorships.author.id": lambda w: _ids(a["author"]["id"] for a in w["authorships"]),
}


class OpenAlex:
    """A made-up OpenAlex. /works answers the works of one owner published on or after a date, a page at a time.

    Any other host is answered by the made-up network it is given.
    """

    def __init__(self, net):
        self.net = net
        self.works = []
        self.requests = []

    def add(self, *works):
        self.works += works

    @property
    def transport(self):
        rest = self.net.transport

        def handle(request):
            if request.url.host != "api.openalex.org":
                return rest.handle_request(request)
            self.requests.append(request)
            return self._answer(request.url)

        return httpx.MockTransport(handle)

    def _answer(self, url):
        if url.path != "/works":
            return httpx.Response(404, json={"error": "Not found"})
        filters = dict(part.split(":", 1) for part in url.params.get("filter", "").split(",") if part)
        since = filters.pop("from_publication_date", "")
        if len(filters) != 1 or next(iter(filters)) not in OWNERS:
            return httpx.Response(400, json={"error": "Invalid query parameters error."})
        (name, owner), = filters.items()
        found = [w for w in self.works if owner in OWNERS[name](w) and w["publication_date"] >= since]
        page, per_page = int(url.params.get("page", 1)), int(url.params.get("per_page", 25))
        meta = {
            "count": len(found),
            "db_response_time_ms": 12,
            "page": page,
            "per_page": per_page,
            "groups_count": None,
            "cost_usd": 0.0001,
        }
        results = found[(page - 1) * per_page : page * per_page]
        return httpx.Response(200, json={"meta": meta, "results": results, "group_by": []})


ARXIV = "https://export.arxiv.org/api/query?id_list="


def on_arxiv(net, arxiv_id, summary=None):
    """arXiv's API answer for one id, in the shape of the real one. With no summary, arXiv knows no such paper."""
    entry = "" if summary is None else f"""
  <entry>
    <id>http://arxiv.org/abs/{arxiv_id}v1</id>
    <title>A made-up paper</title>
    <updated>2026-11-19T17:59:01Z</updated>
    <link href="https://arxiv.org/abs/{arxiv_id}v1" rel="alternate" type="text/html"/>
    <link href="https://arxiv.org/pdf/{arxiv_id}v1" rel="related" type="application/pdf" title="pdf"/>
    <summary>{summary}</summary>
    <category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <published>2026-11-19T17:59:01Z</published>
    <arxiv:primary_category term="cs.CL"/>
    <author>
      <name>Ada Example</name>
    </author>
  </entry>"""
    feed = f"""<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom" \
xmlns="http://www.w3.org/2005/Atom">
  <id>https://arxiv.org/api/made-up</id>
  <title>arXiv Query: search_query=&amp;id_list={arxiv_id}&amp;start=0&amp;max_results=10</title>
  <updated>2026-11-29T12:00:00Z</updated>
  <opensearch:itemsPerPage>10</opensearch:itemsPerPage>
  <opensearch:totalResults>{0 if summary is None else 1}</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>{entry}
</feed>"""
    net.put(ARXIV + arxiv_id, feed, type="application/atom+xml; charset=utf-8")


def add_person_channel(db, address, name="Ada Example"):
    person = db.execute("INSERT INTO person (name) VALUES (%s) RETURNING id", (name,)).fetchone()["id"]
    return db.execute(
        "INSERT INTO channel (person_id, connector, address) VALUES (%s, 'openalex', %s) RETURNING id", (person, address)
    ).fetchone()["id"]


def test_a_labs_papers_become_items_keyed_by_arxiv_id_then_doi_then_openalex_id(db, dsn):
    channel = add_channel(db, "openalex", LAB)
    api = OpenAlex(Net())
    both = work(1, "On arXiv and in a journal", arxiv="2611.01234", doi="10.1145/3800000.3800001")
    api.add(
        both,
        work(2, "In a journal", doi="10.5555/made-up.2", published="2026-11-02"),
        work(3, "From a unit of the lab", published="2026-10-15", institution=UNIT, parents=(LAB,)),
        work(4, "From another lab", institution="I4299999999"),
    )

    run(dsn, Settings(), transport=api.transport, clock=Clock(NOON))

    items = {r["key"]: r for r in db.execute("SELECT * FROM item")}
    assert {key: r["address"] for key, r in items.items()} == {
        "arxiv:2611.01234": "https://arxiv.org/abs/2611.01234",
        "doi:10.5555/made-up.2": "https://doi.org/10.5555/made-up.2",
        "openalex:W3": "https://openalex.org/W3",
    }
    item = items["arxiv:2611.01234"]
    assert item["title"] == "On arXiv and in a journal"
    assert item["text"] == "We train a small model. The small model beats a large one on two of three tests."
    # OpenAlex gives a date with no time.
    assert (item["published_at"], item["published_date_only"]) == (datetime(2026, 11, 20, tzinfo=UTC), True)
    assert item["first_seen_at"] == NOON
    # The source's own record, as it came: authors with their ids, and counts at that moment.
    assert item["record"] == {"openalex": both}
    assert item["raw_page"] is None and item["error"] is None

    sightings = db.execute("SELECT channel_id, first_poll FROM sighting").fetchall()
    assert [(s["channel_id"], s["first_poll"]) for s in sightings] == [(channel, True)] * 3
    poll = db.execute('SELECT status, new_items, error FROM "fetch"').fetchone()
    assert (poll["status"], poll["new_items"], poll["error"]) == ("ok", 3, None)


def test_a_paper_found_by_its_lab_and_by_its_author_is_one_item_with_two_sightings(db, dsn):
    lab = add_channel(db, "openalex", LAB)
    ada = add_person_channel(db, ADA)
    api = OpenAlex(Net())
    api.add(work(1, arxiv="2611.01234"), work(2, doi="10.5555/elsewhere", institution="I4299999999"))

    run(dsn, Settings(), transport=api.transport, clock=Clock(NOON))

    sightings = db.execute("SELECT i.key, s.channel_id FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert sorted((s["key"], s["channel_id"]) for s in sightings) == [
        ("arxiv:2611.01234", lab),
        ("arxiv:2611.01234", ada),
        # Ada's paper from her time at another place is found by her channel only.
        ("doi:10.5555/elsewhere", ada),
    ]


def test_a_first_poll_reaches_back_as_far_as_the_setting_says_and_a_later_poll_reads_the_window(db, dsn):
    add_channel(db, "openalex", LAB)
    api, clock = OpenAlex(Net()), Clock(NOON)
    api.add(work(1, published="2026-11-25"), work(2, published="2026-10-01"), work(3, published="2026-09-29"))
    settings = Settings(first_poll_days=60, openalex_window_days=20)

    run(dsn, settings, transport=api.transport, clock=clock)
    # 60 days before noon on 29 November is noon on 30 September.
    assert keys(db) == ["openalex:W1", "openalex:W2"]

    # A day later OpenAlex lists two papers it had not indexed before.
    clock.forward(days=1)
    api.add(work(4, published="2026-11-11"), work(5, published="2026-11-09"))
    run(dsn, settings, transport=api.transport, clock=clock)

    # 20 days before noon on 30 November is noon on 10 November.
    marks = db.execute("SELECT i.key, s.first_poll FROM sighting s JOIN item i ON i.id = s.item_id").fetchall()
    assert {m["key"]: m["first_poll"] for m in marks} == {"openalex:W1": True, "openalex:W2": True, "openalex:W4": False}


def test_a_later_poll_reaches_no_further_back_than_a_first_poll(db, dsn):
    add_channel(db, "openalex", LAB)
    api, clock = OpenAlex(Net()), Clock(NOON)
    api.add(work(1, published="2026-11-25"), work(2, published="2026-11-10"))
    # Dev starts small: a first poll reaches back 7 days, and the window is 30.
    settings = Settings(first_poll_days=7, openalex_window_days=30)

    run(dsn, settings, transport=api.transport, clock=clock)
    clock.forward(days=1)
    run(dsn, settings, transport=api.transport, clock=clock)

    # The paper from before the first poll's reach is not stored by the second poll as if it were news.
    assert keys(db) == ["openalex:W1"]
    assert polls(db) == [("ok", 1), ("ok", 0)]


def test_an_abstract_that_openalex_lacks_is_read_from_arxiv_with_a_pause_between_requests(db, dsn):
    add_channel(db, "openalex", LAB)
    net, clock = Net(), Clock(NOON)
    api = OpenAlex(net)
    api.add(
        work(1, arxiv="2611.00001", abstract=None),
        work(2, arxiv="2611.00002", abstract=None),
        work(3, arxiv="2611.00003", abstract=None),
        # OpenAlex has this abstract, so arXiv is not asked.
        work(4, arxiv="2611.00004"),
        # No abstract anywhere, and no arXiv id to ask by.
        work(5, doi="10.5281/zenodo.5", abstract=None),
        # arXiv knows the paper and gives an empty summary.
        work(6, arxiv="2611.00006", abstract=None),
    )
    on_arxiv(net, "2611.00001", "We read a long book and\n  then we wrote a short one.\n")
    on_arxiv(net, "2611.00002", "A second abstract.")
    on_arxiv(net, "2611.00003")
    on_arxiv(net, "2611.00006", " ")

    run(dsn, Settings(arxiv_pause_seconds=5), transport=api.transport, clock=clock)

    items = {r["key"]: r for r in db.execute("SELECT key, text, error, record FROM item")}
    assert {key: r["text"] for key, r in items.items()} == {
        "arxiv:2611.00001": "We read a long book and then we wrote a short one.",
        "arxiv:2611.00002": "A second abstract.",
        # arXiv has no paper 2611.00003 yet, so that one waits for another try.
        "arxiv:2611.00004": ABSTRACT,
        "doi:10.5281/zenodo.5": None,
        "arxiv:2611.00006": "",
    }
    # An item with no text says why.
    assert items["doi:10.5281/zenodo.5"]["error"] == "OpenAlex has no abstract of it, and it has no arXiv id to ask arXiv by."
    assert items["arxiv:2611.00006"]["error"] == "Neither OpenAlex nor arXiv gives an abstract of it."
    assert items["arxiv:2611.00001"]["error"] is None
    # arXiv's own record of the paper is kept beside OpenAlex's.
    assert items["arxiv:2611.00001"]["record"]["arxiv"]["id"] == "http://arxiv.org/abs/2611.00001v1"
    assert set(items["arxiv:2611.00004"]["record"]) == {"openalex"}
    assert sorted(net.requests) == [ARXIV + "2611.00001", ARXIV + "2611.00002", ARXIV + "2611.00003", ARXIV + "2611.00006"]
    # The pause arXiv's terms ask for comes between its requests, and not before the first.
    assert clock.sleeps == [5, 5, 5]


def test_a_second_poll_of_the_same_window_adds_nothing_and_asks_arxiv_nothing_again(db, dsn):
    add_channel(db, "openalex", LAB)
    net, clock = Net(), Clock(NOON)
    api = OpenAlex(net)
    api.add(work(1, arxiv="2611.00001", abstract=None), work(2, doi="10.5555/made-up.2"))
    on_arxiv(net, "2611.00001", "An abstract from arXiv.")

    run(dsn, Settings(), transport=api.transport, clock=clock)
    clock.forward(days=1)
    run(dsn, Settings(), transport=api.transport, clock=clock)

    assert keys(db) == ["arxiv:2611.00001", "doi:10.5555/made-up.2"]
    assert polls(db) == [("ok", 2), ("ok", 0)]
    assert count(db, "sighting") == 2
    assert net.asked(ARXIV + "2611.00001") == 1


def test_every_page_of_works_is_read_at_the_largest_page_openalex_gives(db, dsn):
    add_channel(db, "openalex", LAB)
    api = OpenAlex(Net())
    api.add(*[work(n) for n in range(1, 151)])

    run(dsn, Settings(), transport=api.transport, clock=Clock(NOON))

    assert count(db, "item") == 150
    # OpenAlex gives at most 100 works a page.
    assert len(api.requests) == 2


def test_the_key_goes_to_openalex_only_as_a_bearer_token_and_the_connector_works_without_one(db, dsn, monkeypatch):
    monkeypatch.delenv("OPENALEX_KEY", raising=False)
    add_channel(db, "openalex", LAB)
    net, clock = Net(), Clock(NOON)
    api = OpenAlex(net)
    api.add(
        work(1, arxiv="2611.00001", abstract=None),
        work(2, arxiv="2611.00002", abstract=None, author="A5000000002", institution="I4299999999"),
    )
    on_arxiv(net, "2611.00001", "One.")
    on_arxiv(net, "2611.00002", "Two.")

    run(dsn, Settings(), transport=api.transport, clock=clock)
    # With no key, nothing is sent in its place.
    assert [r.headers.get("authorization") for r in api.requests] == [None]
    assert polls(db) == [("ok", 1)]

    monkeypatch.setenv("OPENALEX_KEY", "made-up-key")
    add_person_channel(db, "A5000000002", "Bo Sample")
    clock.forward(hours=1)
    run(dsn, Settings(), transport=api.transport, clock=clock)

    assert [r.headers.get("authorization") for r in api.requests] == [None, "Bearer made-up-key"]
    assert net.sent_key[ARXIV + "2611.00002"] is None
    assert polls(db) == [("ok", 1), ("ok", 1)]
    # Addresses are written into errors, logs and rows, so the key is never part of one.
    assert not [a for a in [str(r.url) for r in api.requests] + net.requests if "made-up-key" in a]


def test_a_channel_whose_address_is_not_an_institution_or_author_id_fails_without_a_request(db, dsn):
    wrong = ["W7100000001", "https://openalex.org/I4200000001", "I4200000001,type:article"]
    for address in wrong:
        add_channel(db, "openalex", address)
    api = OpenAlex(Net())

    run(dsn, Settings(), transport=api.transport, clock=Clock(NOON))

    rows = db.execute('SELECT c.address, f.status, f.error FROM "fetch" f JOIN channel c ON c.id = f.channel_id')
    for row in rows:
        assert row["status"] == "failed"
        assert row["address"] + " is not an OpenAlex institution or author id" in row["error"]
    assert count(db, "fetch") == 3
    assert api.requests == []


def test_a_paper_whose_abstract_arxiv_can_not_give_waits_for_the_next_poll(db, dsn):
    add_channel(db, "openalex", LAB)
    net, clock = Net(), Clock(NOON)
    api = OpenAlex(net)
    api.add(work(1, doi="10.5555/made-up.1"), work(2, arxiv="2611.00002", abstract=None))
    net.put(ARXIV + "2611.00002", status=503)

    run(dsn, ONE_TRY, transport=api.transport, clock=clock)

    poll = one(db, 'SELECT status, error FROM "fetch"')
    # One paper was read, so the one that failed does not count against the channel.
    assert poll["status"] == "ok"
    assert "503 from " + ARXIV + "2611.00002" in poll["error"]
    # An item is never changed, so the paper is not stored without the abstract it should have. The other one is.
    assert keys(db) == ["doi:10.5555/made-up.1"]

    on_arxiv(net, "2611.00002", "An abstract from arXiv.")
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=api.transport, clock=clock)

    assert polls(db) == [("ok", 1), ("ok", 1)]
    assert one(db, "SELECT text FROM item WHERE key = 'arxiv:2611.00002'")["text"] == "An abstract from arXiv."


def test_a_429_from_arxiv_holds_back_only_the_works_that_need_arxiv_and_they_are_still_found_later(db, dsn):
    add_channel(db, "openalex", LAB)
    net, clock = Net(), Clock(NOON)
    api = OpenAlex(net)
    # Both are older than the window of a later poll, and inside the reach of a first one.
    api.add(
        work(1, arxiv="2610.00001", abstract=None, published="2026-10-10"),
        work(2, doi="10.5555/made-up.2", published="2026-10-15"),
    )
    net.put(ARXIV + "2610.00001", status=429)
    settings = Settings(first_poll_days=60, openalex_window_days=20, retry_waits_seconds=[])

    run(dsn, settings, transport=api.transport, clock=clock)

    # The work that needs nothing from arXiv is stored. The other one waits, and the poll is fine.
    assert keys(db) == ["doi:10.5555/made-up.2"]
    assert polls(db) == [("ok", 1)]

    # A later poll reads a shorter window, which no longer lists the work that waits.
    on_arxiv(net, "2610.00001", "An abstract from arXiv.")
    clock.forward(days=1)
    run(dsn, settings, transport=api.transport, clock=clock)

    stored = one(db, "SELECT i.text, s.first_poll FROM item i JOIN sighting s ON s.item_id = i.id WHERE i.key = 'arxiv:2610.00001'")
    assert (stored["text"], stored["first_poll"]) == ("An abstract from arXiv.", True)


def test_a_work_is_not_stored_again_when_openalex_later_gives_it_a_better_id(db, dsn):
    add_channel(db, "openalex", LAB)
    net, clock = Net(), Clock(NOON)
    api = OpenAlex(net)
    api.add(work(7))
    run(dsn, ONE_TRY, transport=api.transport, clock=clock)
    assert keys(db) == ["openalex:W7"]

    api.works[:] = [work(7, doi="10.5555/made-up.7")]
    clock.forward(days=1)
    run(dsn, ONE_TRY, transport=api.transport, clock=clock)

    assert keys(db) == ["openalex:W7"]
    assert polls(db) == [("ok", 1), ("ok", 0)]


def test_an_answer_from_arxiv_with_no_paper_in_it_is_tried_again_and_then_stored_with_the_reason(db, dsn):
    add_channel(db, "openalex", LAB)
    net, clock = Net(), Clock(NOON)
    api = OpenAlex(net)
    api.add(work(1, doi="10.5555/made-up.1"), work(2, arxiv="2611.00002", abstract=None))
    # arXiv answers 200 with no entry, for a paper it does not have yet as for one it never will.
    on_arxiv(net, "2611.00002")

    run(dsn, ONE_TRY, transport=api.transport, clock=clock)
    assert keys(db) == ["doi:10.5555/made-up.1"]

    for _ in range(Settings().article_tries - 1):
        clock.forward(days=1)
        run(dsn, ONE_TRY, transport=api.transport, clock=clock)

    paper = one(db, "SELECT text, error FROM item WHERE key = 'arxiv:2611.00002'")
    assert paper["text"] is None and "arXiv has no paper 2611.00002" in paper["error"]


def test_the_size_of_a_page_of_works_is_a_setting(db, dsn):
    add_channel(db, "openalex", LAB)
    api = OpenAlex(Net())
    api.add(*[work(n) for n in range(1, 151)])

    run(dsn, Settings(openalex_page_size=50), transport=api.transport, clock=Clock(NOON))

    assert count(db, "item") == 150
    assert len(api.requests) == 4
