"""SEC filings as of T: a search drops what the SEC accepted after T, and a document read is stored as a
source with the time the SEC accepted its filing. The SEC's answers are made up in the shape of real ones
read on 1 and 2 December 2026: the full-text search's JSON, a filing's SGML header, an inline XBRL document."""

import json

from labrador.insights.sec import Sec
from labrador.core.settings import Settings
from labrador.insights.tools import answer
from tests.made_up import Clock, Net
from tests.made_up_day import HOUR, T, item, rows, sim_run

CIK = "0000999001"
# Accepted at 08:30:44 New York time on T's day, 12:30:44 UTC, before T. And at 17:15:25, after T.
BEFORE, AFTER = "0000999001-26-000101", "0000999001-26-000102"


def hit(adsh, file, file_date, file_type, sequence):
    return {"_id": f"{adsh}:{file}", "_source": {
        "ciks": [CIK], "period_ending": "2026-09-24", "file_num": ["001-38000"],
        "display_names": ["Data Store Inc  (DATA)  (CIK 0000999001)"], "xsl": None, "sequence": sequence,
        "root_forms": ["8-K"], "file_date": file_date, "biz_states": ["NY"], "sics": ["7372"], "form": "8-K",
        "adsh": adsh, "film_num": ["261412042"], "biz_locations": ["New York, NY"], "file_type": file_type,
        "ma_i_individual": None, "file_description": file_type, "inc_states": ["DE"], "items": ["5.02", "9.01"]}}


SEARCH = json.dumps({"took": 12, "timed_out": False, "hits": {"total": {"value": 3, "relation": "eq"}, "hits": [
    hit(BEFORE, "data-20260928.htm", "2026-09-28", "8-K", 1),
    hit(BEFORE, "pressrelease.htm", "2026-09-28", "EX-99.1", "2"),
    hit(AFTER, "later.htm", "2026-09-28", "EX-99.1", "2"),
]}})


def sgml(adsh, accepted, form="8-K"):
    return (f"<SEC-HEADER>{adsh}.hdr.sgml : {accepted[:8]}\n<ACCEPTANCE-DATETIME>{accepted}\n"
            f"<ACCESSION-NUMBER>{adsh}\n<TYPE>{form}\n<PUBLIC-DOCUMENT-COUNT>3\n<FILING-DATE>{accepted[:8]}\n"
            "<FILER>\n<COMPANY-DATA>\n<CONFORMED-NAME>DATA STORE INC\n<CIK>0000999001\n</COMPANY-DATA>\n</FILER>\n"
            "</SEC-HEADER>\n")


DOCUMENT = ("<?xml version='1.0' encoding='ASCII'?><html xmlns:ix='http://www.xbrl.org/2013/inlineXBRL'><body>"
            "<div style='display:none'><ix:header><ix:hidden>0000999001 false 2026-09-24</ix:hidden></ix:header></div>"
            "<p>Item 5.02. Departure of Directors or Certain Officers.</p>"
            "<p>On September 24, 2026, Dana Roe informed the Board that she will resign as Chief Executive Officer.</p>"
            "</body></html>")


def archive(adsh, file=""):
    return f"https://www.sec.gov/Archives/edgar/data/999001/{adsh.replace('-', '')}/{file}"


def sec_net():
    net = Net()
    net.put("https://efts.sec.gov/LATEST/search-index?q=%22chief+executive%22&dateRange=custom&startdt=2001-01-01"
            "&enddt=2026-09-28&forms=8-K&entityName=Data+Store", SEARCH, type="application/json")
    net.put(archive(BEFORE, f"{BEFORE}.hdr.sgml"), sgml(BEFORE, "20260928083044"), type="text/sgml")
    net.put(archive(AFTER, f"{AFTER}.hdr.sgml"), sgml(AFTER, "20260928171525"), type="text/sgml")
    net.put(archive(BEFORE, "data-20260928.htm"), DOCUMENT)
    net.put(archive(AFTER, "later.htm"), DOCUMENT)
    return net


def with_sec(run, net, clock=None):
    run.sec = Sec(run.settings, "Made Up test@example.com", clock=clock or Clock(), transport=net.transport)
    return run


def test_a_search_drops_a_filing_the_sec_accepted_after_t(db, dsn):
    net = sec_net()
    with sim_run(dsn) as run:
        found = answer(with_sec(run, net), "analyst", "search_filings",
                       {"words": '"chief executive"', "company": "Data Store", "forms": ["8-K"]})

    assert not found.is_error, found.text
    hits = json.loads(found.text)["hits"]
    assert [(h["address"], h["accepted"]) for h in hits] == [
        (archive(BEFORE, "data-20260928.htm"), "2026-09-28T12:30:44+00:00"),
        (archive(BEFORE, "pressrelease.htm"), "2026-09-28T12:30:44+00:00"),
    ]
    # Each filing's time is asked once.
    assert net.asked(archive(BEFORE, f"{BEFORE}.hdr.sgml")) == 1


def test_a_filing_read_is_stored_with_its_time_and_its_words_can_be_quoted(db, dsn):
    post = item(db, "https://lab.example/p", text="A platform for companies.", published=T - HOUR)
    with sim_run(dsn) as run:
        read = answer(with_sec(run, sec_net()), "analyst", "read_filing", {"address": archive(BEFORE, "data-20260928.htm")})
        page = json.loads(read.text)
        thread_id = json.loads(answer(run, "lead", "thread", {
            "action": "open", "title": "t", "summary": "s", "items": [{"item": post, "why": "w"}], "reason": "r"}).text)["id"]
        written = answer(run, "analyst", "write_reading", {
            "thread": thread_id, "what_changed": "w", "shown_by": post, "chain_link": "c", "companies": [],
            "claims": [{"sentence": "Its chief executive resigns.", "source": {"source": page["source"]},
                        "quote": "she will resign as Chief Executive Officer"}],
            "objection": "o", "confidence": 0.5, "not_known": "n", "alert": False, "alert_why": "a"})

    assert "Dana Roe informed the Board" in page["text"] and "false 2026-09-24" not in page["text"]
    assert not written.is_error, written.text
    stored = db.execute("SELECT kind, public_at FROM source").fetchall()
    assert [(r["kind"], r["public_at"].isoformat()) for r in stored] == [("filing", "2026-09-28T12:30:44+00:00")]


def test_an_old_filing_the_sec_has_no_index_headers_for_is_read_with_its_time(db, dsn):
    # As the SEC answered on 2 December 2026 for filings of 2010 to 2014: no index headers, but the header.
    old = "0000999001-10-000109"
    net = sec_net()
    net.put(archive(old, f"{old}.hdr.sgml"), sgml(old, "20100414144608", "10-K"), type="text/sgml")
    net.put(archive(old, "old.htm"), DOCUMENT)
    with sim_run(dsn) as run:
        read = answer(with_sec(run, net), "analyst", "read_filing", {"address": archive(old, "old.htm")})

    assert not read.is_error, read.text
    assert json.loads(read.text)["accepted"] == "2010-04-14T18:46:08+00:00"
    stored = db.execute("SELECT title, public_at FROM source").fetchone()
    assert (stored["title"], stored["public_at"].isoformat()) == ("10-K old.htm", "2010-04-14T18:46:08+00:00")


def test_a_filing_accepted_after_t_is_not_read_or_stored(db, dsn):
    net = sec_net()
    with sim_run(dsn) as run:
        refused = answer(with_sec(run, net), "analyst", "read_filing", {"address": archive(AFTER, "later.htm")})

    assert refused.is_error and "after" in refused.text
    assert net.asked(archive(AFTER, "later.htm")) == 0
    assert db.execute("SELECT count(*) AS n FROM source").fetchone()["n"] == 0


def test_an_address_off_the_secs_archive_is_refused(db, dsn):
    net = sec_net()
    with sim_run(dsn) as run:
        refused = answer(with_sec(run, net), "analyst", "read_filing", {"address": "https://evil.example/x.htm"})

    assert refused.is_error and "www.sec.gov/Archives" in refused.text and net.requests == []


def test_the_sec_refusing_is_said_to_the_agent(db, dsn):
    net = Net()
    net.put(archive(BEFORE, f"{BEFORE}.hdr.sgml"), "Too many requests", status=429)
    with sim_run(dsn) as run:
        refused = answer(with_sec(run, net), "analyst", "read_filing", {"address": archive(BEFORE, "data-20260928.htm")})

    assert refused.is_error and "429" in refused.text


def test_requests_to_the_sec_keep_to_the_rate_of_the_setting(db, dsn):
    clock = Clock()
    with sim_run(dsn, settings=Settings(sec_per_second=2)) as run:
        answer(with_sec(run, sec_net(), clock), "analyst", "search_filings",
               {"words": '"chief executive"', "company": "Data Store", "forms": ["8-K"]})

    # Three requests: the search and two filings' times. Each after the first waits half a second.
    assert clock.sleeps == [0.5, 0.5]


def test_a_filing_filed_before_ts_day_needs_no_time_and_one_whose_time_cant_be_read_is_dropped(db, dsn):
    # A filing is accepted by the end of its filing day in New York, so one filed before T's day was public at T.
    # On T's day only the exact time tells. When the SEC can't give it, that hit goes, not the search.
    old, unknown = "0000999001-10-000109", "0000999001-26-000103"
    net = sec_net()
    net.put("https://efts.sec.gov/LATEST/search-index?q=%22chief+executive%22&dateRange=custom&startdt=2001-01-01"
            "&enddt=2026-09-28&forms=8-K&entityName=Data+Store", json.dumps({"hits": {"hits": [
                hit(unknown, "unknown.htm", "2026-09-28", "8-K", 1),
                hit(BEFORE, "data-20260928.htm", "2026-09-28", "8-K", 1),
                hit(old, "old.htm", "2010-03-05", "10-K", 1)]}}), type="application/json")
    with sim_run(dsn) as run:
        found = answer(with_sec(run, net), "analyst", "search_filings",
                       {"words": '"chief executive"', "company": "Data Store", "forms": ["8-K"]})

    assert not found.is_error, found.text
    got = json.loads(found.text)
    assert [(h["address"], h["accepted"]) for h in got["hits"]] == [
        (archive(BEFORE, "data-20260928.htm"), "2026-09-28T12:30:44+00:00"),
        (archive(old, "old.htm"), "2010-03-05"),
    ]
    assert got["time_unknown"] == 1
    assert net.asked(archive(old, f"{old}.hdr.sgml")) == 0


def test_a_filing_read_with_words_to_find_gives_the_passages_around_them(db, dsn):
    # A long filing is read for its figures without paging through it.
    with sim_run(dsn, settings=Settings(find_chars=40)) as run:
        read = answer(with_sec(run, sec_net()), "analyst", "read_filing",
                      {"address": archive(BEFORE, "data-20260928.htm"), "find": "chief executive officer"})

    assert not read.is_error, read.text
    found = json.loads(read.text)
    stored = db.execute("SELECT id FROM source").fetchone()["id"]
    assert (found["source"], found["matches"]) == (stored, 1)
    assert found["passages"][0]["page"] == 1 and "she will resign as Chief Executive Officer" in found["passages"][0]["text"]


SEARCHED = ("https://efts.sec.gov/LATEST/search-index?q=%22chief+executive%22&dateRange=custom&startdt=2001-01-01"
            "&enddt=2026-09-28&forms=8-K&entityName=Data+Store")


def test_a_search_the_sec_answers_with_an_error_is_asked_again_after_the_waits_of_the_setting(db, dsn):
    # On dev, 39 of 326 searches came back 500, and the same searches worked when asked again later.
    from tests.made_up import answer as made_up

    net, clock = sec_net(), Clock()
    net.put_all(SEARCHED, [made_up(status=500), made_up(status=503), made_up(SEARCH, type="application/json")])
    with sim_run(dsn, settings=Settings(sec_retry_seconds=[2, 10])) as run:
        found = answer(with_sec(run, net, clock), "analyst", "search_filings",
                       {"words": '"chief executive"', "company": "Data Store", "forms": ["8-K"]})

    assert not found.is_error, found.text
    assert net.asked(SEARCHED) == 3
    assert [s for s in clock.sleeps if s >= 2] == [2, 10]


def test_a_search_that_keeps_failing_is_refused_after_the_last_wait(db, dsn):
    from tests.made_up import answer as made_up

    net = sec_net()
    net.put(SEARCHED, status=500)
    with sim_run(dsn, settings=Settings(sec_retry_seconds=[1])) as run:
        refused = answer(with_sec(run, net), "analyst", "search_filings",
                         {"words": '"chief executive"', "company": "Data Store", "forms": ["8-K"]})

    assert refused.is_error and "500" in refused.text
    assert net.asked(SEARCHED) == 2
