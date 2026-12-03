"""The press: GDELT's files as the index of articles, and the rule that keeps an article when it names a lab, a
person, a company or a holding we follow. The made-up rows have the 27 tab-separated columns of a real GDELT file
of 5 August 2026 12:00, read on 2 December: lower-case names, a page title in the last column."""

import io
import zipfile
from datetime import date, datetime, timezone

from labrador.fetch import press


def gkg_row(n, address, outlet, persons="", orgs="", title="A title", stamp="20260805120000"):
    cols = [""] * 27
    cols[0], cols[1], cols[2], cols[3], cols[4] = f"{stamp}-{n}", stamp, "1", outlet, address
    cols[11], cols[13] = persons, orgs
    cols[26] = f"<PAGE_PRECISEPUBTIMESTAMP>20260805153300</PAGE_PRECISEPUBTIMESTAMP><PAGE_TITLE>{title}</PAGE_TITLE>"
    return "\t".join(cols)


def zipped(*rows, name="20260805120000.gkg.csv"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, "\n".join(rows) + "\n")
    return out.getvalue()


def test_a_days_files_are_one_every_quarter_hour():
    found = press.files(date(2026, 8, 5))

    assert (len(found), found[0], found[-1]) == (
        96, "https://data.gdeltproject.org/gdeltv2/20260805000000.gkg.csv.zip",
        "https://data.gdeltproject.org/gdeltv2/20260805234500.gkg.csv.zip")


def test_a_file_gives_each_article_with_its_time_outlet_title_and_names():
    data = zipped(gkg_row(1, "https://news.example/a", "news.example", "elon musk;sam altman", "spacex;nvidia",
                          title="SpaceX &amp; Nvidia"))

    [row] = press.rows(data)

    assert row == {"id": "20260805120000-1", "seen_at": datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc),
                   "outlet": "news.example", "address": "https://news.example/a", "title": "SpaceX & Nvidia",
                   "persons": ["elon musk", "sam altman"], "orgs": ["spacex", "nvidia"]}


def test_the_keep_rule_matches_our_names_as_gdelt_writes_them_and_says_why():
    watch = press.watchlist_of([("lab", "OpenAI"), ("company", "Oracle"), ("holding", "NVIDIA Corporation"),
                                ("holding", "Alphabet Inc Class A"), ("person", "Sam Altman"), ("case", "MongoDB")])
    row = {"persons": ["sam altman", "danny altmann"], "orgs": ["nvidia", "alphabet", "oracle corp", "openai foundation",
                                                                "mongodb"]}

    assert press.matched(row, watch) == [("person", "Sam Altman"), ("holding", "NVIDIA Corporation"),
                                         ("holding", "Alphabet Inc Class A"), ("company", "Oracle"), ("case", "MongoDB")]
    assert press.matched({"persons": ["huang jinkun"], "orgs": ["metaverse technology"]}, watch) == []


def test_only_the_request_that_asks_for_a_zip_lets_one_through():
    import httpx
    import pytest
    from labrador.core.clock import Clock
    from labrador.fetch.http import Fetcher, Skipped
    from labrador.core.settings import Settings
    body = zipped(gkg_row(1, "https://news.example/a", "news.example"))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body,
                                                                   headers={"content-type": "application/zip"}))
    fetcher = Fetcher(Settings(retry_waits_seconds=[]), Clock(), transport=transport)

    assert fetcher.get("https://data.gdeltproject.org/gdeltv2/a.zip", hosts={"data.gdeltproject.org"}, zipped=True).body == body
    with pytest.raises(Skipped, match="unknown type"):
        fetcher.get("https://data.gdeltproject.org/gdeltv2/a.zip", hosts={"data.gdeltproject.org"})


import pytest  # noqa: E402


@pytest.mark.parametrize("public_host", ["news.example", None])
def test_a_poll_reads_the_index_files_since_the_last_and_keeps_each_article_that_names_us(db, dsn, public_host):
    """Through fetch's own run, with GDELT and the outlets made up: one file names a lab and one does not. An outlet
    whose host does not resolve to public addresses only is never asked, and its article keeps GDELT's title."""
    import httpx
    from datetime import timedelta
    from labrador.fetch.run import run
    from labrador.core.settings import Settings
    db.execute("INSERT INTO org (name, kind) VALUES ('Lab One', 'lab'), ('The press', 'press')")
    press_id = db.execute("SELECT id FROM org WHERE name = 'The press'").fetchone()["id"]
    channel = db.execute("INSERT INTO channel (org_id, connector, address, memory) VALUES (%s, 'press', 'gdelt', %s)"
                         " RETURNING id", (press_id, '{"next": "2026-08-05T12:00:00+00:00"}')).fetchone()["id"]
    db.execute("UPDATE channel SET last_ok_at = '2026-08-05T11:00:00Z' WHERE id = %s", (channel,))
    index = {
        "20260805120000": zipped(gkg_row(1, "https://news.example/a", "news.example", orgs="lab one",
                                         title="Lab One ships a model")),
        "20260805121500": zipped(gkg_row(2, "https://news.example/b", "news.example", orgs="other co")),
    }
    article = ("<html><head><title>Lab One ships a model</title></head><body><article><p>"
               + "Lab One shipped a model today, and its rivals took note. " * 20 + "</p></article></body></html>")

    def answer(request):
        if request.url.host == "data.gdeltproject.org":
            name = request.url.path.rsplit("/", 1)[1].split(".")[0]
            if name in index:
                return httpx.Response(200, content=index[name], headers={"content-type": "application/zip"})
            return httpx.Response(404)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=article.encode(), headers={"content-type": "text/html"})

    from unittest import mock
    from labrador.core.clock import Clock

    class At(Clock):
        def now(self):
            return datetime(2026, 8, 5, 12, 50, tzinfo=timezone.utc)

        def sleep(self, seconds):
            pass

    settings = Settings(connectors_on=["press"], press_files_per_poll=8, first_poll_days=1)
    with mock.patch("labrador.fetch.run.public", lambda host: host == public_host):
        run(dsn, settings, transport=httpx.MockTransport(answer), clock=At(), only=[channel])

    items = db.execute("SELECT key, title, text, error, record FROM item").fetchall()
    assert [(i["key"], i["title"]) for i in items] == [("https://news.example/a", "Lab One ships a model")]
    if public_host:
        assert "Lab One shipped a model today" in items[0]["text"]
    else:
        assert items[0]["text"] is None and "does not resolve to public addresses only" in items[0]["error"]
    assert items[0]["record"]["gdelt"]["names"] == [{"why": "lab", "name": "Lab One"}]
    memory = db.execute("SELECT memory FROM channel WHERE id = %s", (channel,)).fetchone()["memory"]
    # 12:30 is 20 minutes old at 12:50 and has no file: a gap, named and passed over. The next poll starts at 12:45.
    assert memory["next"] == "2026-08-05T12:45:00+00:00"
    said = db.execute('SELECT error FROM "fetch" WHERE channel_id = %s', (channel,)).fetchone()["error"]
    assert said == "GDELT had no file for 202608051230"


def test_a_holding_or_a_company_alone_keeps_no_article_and_is_named_beside_a_lab_or_a_person():
    # Measured on 5 August 2026: kept for a holding alone, 14 of 20 sampled articles were not about it.
    watch = press.watchlist_of([("lab", "Lab One"), ("holding", "Shop Co"), ("company", "Chip Co"), ("person", "Ada Example"),
                                ("case", "Case Co")])

    assert press.kept({"persons": [], "orgs": ["shop co", "chip co"]}, watch) == []
    assert press.kept({"persons": ["ada example"], "orgs": ["shop co"]}, watch) == [
        ("person", "Ada Example"), ("holding", "Shop Co")]
    assert press.kept({"persons": [], "orgs": ["case co"]}, watch) == [("case", "Case Co")]


def test_a_press_article_with_no_time_of_its_own_is_in_a_window_by_the_time_gdelt_saw_it():
    from labrador.fetch.cases import Window, not_stored_yet
    from labrador.fetch.poll import Found
    seen = Found(key="https://news.example/a", address="https://news.example/a",
                 record={"gdelt": {"seen": "2026-08-05T00:00:00+00:00"}})
    window = Window(datetime(2026, 8, 4, 23, 0, tzinfo=timezone.utc), datetime(2026, 8, 5, 1, 0, tzinfo=timezone.utc))

    assert window.takes(seen.key, not_stored_yet(seen))
    # GDELT's quarter hour at midnight is a time, not a date that stands for the whole day.
    from labrador.fetch.cases import item_time
    assert item_time(not_stored_yet(seen)) == (datetime(2026, 8, 5, 0, 0, tzinfo=timezone.utc), "the time GDELT first saw it")


@pytest.mark.parametrize("refusal", [429, 451])
def test_an_outlet_that_refuses_costs_only_its_own_article_which_keeps_its_row_and_the_reason(db, dsn, refusal):
    import httpx
    from unittest import mock
    from labrador.core.clock import Clock
    from labrador.fetch.run import run
    from labrador.core.settings import Settings
    db.execute("INSERT INTO org (name, kind) VALUES ('Lab One', 'lab'), ('The press', 'press')")
    press_id = db.execute("SELECT id FROM org WHERE name = 'The press'").fetchone()["id"]
    channel = db.execute("INSERT INTO channel (org_id, connector, address) VALUES (%s, 'press', 'gdelt') RETURNING id",
                         (press_id,)).fetchone()["id"]
    index = zipped(gkg_row(1, "https://busy.example/a", "busy.example", orgs="lab one", title="Busy outlet on Lab One"),
                   gkg_row(2, "https://calm.example/b", "calm.example", orgs="lab one", title="Calm outlet on Lab One"))
    article = ("<html><body><article><p>" + "Lab One shipped a model today, and its rivals took note. " * 20
               + "</p></article></body></html>").encode()

    def answer(request):
        if request.url.host == "data.gdeltproject.org":
            if request.url.path.endswith("20260805120000.gkg.csv.zip"):
                return httpx.Response(200, content=index, headers={"content-type": "application/zip"})
            return httpx.Response(404)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "busy.example":
            return httpx.Response(refusal)
        return httpx.Response(200, content=article, headers={"content-type": "text/html"})

    class At(Clock):
        def now(self):
            return datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)

        def sleep(self, seconds):
            pass

    from labrador.fetch.cases import Window
    settings = Settings(connectors_on=["press"], retry_waits_seconds=[])
    with mock.patch("labrador.fetch.run.public", lambda host: True):
        run(dsn, settings, transport=httpx.MockTransport(answer), clock=At(), only=[channel],
            between=[datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc), datetime(2026, 8, 5, 12, 10, tzinfo=timezone.utc)])

    items = {i["key"]: i for i in db.execute("SELECT key, text, error FROM item")}
    assert set(items) == {"https://busy.example/a", "https://calm.example/b"}
    assert "Lab One shipped a model today" in items["https://calm.example/b"]["text"]
    assert items["https://busy.example/a"]["text"] is None and str(refusal) in items["https://busy.example/a"]["error"]


def test_turning_the_press_on_makes_its_channel_and_its_first_poll_starts_near_now(db, dsn):
    import httpx
    from labrador.core.clock import Clock
    from labrador.fetch.run import run
    from labrador.core.settings import Settings
    asked = []

    def answer(request):
        asked.append(request.url.path)
        return httpx.Response(404)

    class At(Clock):
        def now(self):
            return datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)

        def sleep(self, seconds):
            pass

    on = Settings(connectors_on=["press"], first_poll_days=110)
    run(dsn, Settings(connectors_on=["web"]), transport=httpx.MockTransport(answer), clock=At())
    made_while_off = db.execute("SELECT count(*) AS n FROM channel WHERE connector = 'press'").fetchone()["n"]
    run(dsn, on, transport=httpx.MockTransport(answer), clock=At(), every=True)
    run(dsn, on, transport=httpx.MockTransport(answer), clock=At(), every=True)

    channels = db.execute("SELECT c.address, c.paused, o.name, o.kind FROM channel c JOIN org o ON o.id = c.org_id"
                          " WHERE c.connector = 'press'").fetchall()
    assert made_while_off == 0
    assert [tuple(c.values()) for c in channels] == [("gdelt", False, "The press", "press")]
    # The first poll read from an hour before now, not from 110 days back.
    files = sorted(p.rsplit("/", 1)[1] for p in asked if p.startswith("/gdeltv2/"))
    assert files[0] == "20261202120000.gkg.csv.zip"
