"""The press: GDELT's files as the index of articles, and the rule that keeps an article when it names a lab, a
person, a company or a holding we follow. The made-up rows have the 27 tab-separated columns of a real GDELT file
of 5 August 2026 12:00, read on 2 December: lower-case names, a page title in the last column."""

import io
import zipfile
from datetime import date, datetime, timezone

from labrador import press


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
    from labrador.clock import Clock
    from labrador.http import Fetcher, Skipped
    from labrador.settings import Settings
    body = zipped(gkg_row(1, "https://news.example/a", "news.example"))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body,
                                                                   headers={"content-type": "application/zip"}))
    fetcher = Fetcher(Settings(retry_waits_seconds=[]), Clock(), transport=transport)

    assert fetcher.get("https://data.gdeltproject.org/gdeltv2/a.zip", hosts={"data.gdeltproject.org"}, zipped=True).body == body
    with pytest.raises(Skipped, match="unknown type"):
        fetcher.get("https://data.gdeltproject.org/gdeltv2/a.zip", hosts={"data.gdeltproject.org"})
