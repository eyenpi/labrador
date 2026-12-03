"""The status page: a small page served by the program, behind a password."""

import base64
import re
import socket
import threading
from datetime import datetime

import httpx
import pytest

from labrador.fetch.run import run
from labrador.core.settings import Settings
from labrador.web.server import make_server
from tests.made_up import FEED, NOON, POST, UTC, Clock, Net, add_case, add_web_channel, lab, post

PASSWORD = "a-made-up-password"


@pytest.fixture
def page(dsn):
    """The page, served on this machine. Gives a function that asks for it."""
    server = make_server(dsn, Settings(failures_before_problem=1), commit="3f2c1ab", password=PASSWORD, port=0, now=lambda: NOON)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_address[1]}"

    def ask(path="/status", password=PASSWORD, method="GET"):
        auth = ("labrador", password) if password else None
        return httpx.request(method, address + path, auth=auth)

    ask.server = server.server_address
    yield ask
    server.shutdown()
    server.server_close()


def test_the_page_is_closed_without_the_password(page):
    for password in (None, "a-wrong-password", ""):
        answer = page(password=password)
        assert answer.status_code == 401
        assert answer.headers["www-authenticate"].startswith("Basic")
        assert "labrador" not in answer.text


def test_the_page_shows_the_version_and_the_open_problems_first_in_red(db, dsn, page):
    add_web_channel(db, FEED)
    net = Net()
    net.put(FEED, status=404)
    run(dsn, Settings(failures_before_problem=1, retry_waits_seconds=[]), transport=net.transport, clock=Clock(NOON))

    answer = page()

    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/html")
    html = answer.text
    assert "labrador 3f2c1ab" in html
    assert '<section class="red">' in html
    for part in (f"web {FEED}", f"404 from {FEED}", "since 2026-11-29 12:00 UTC", "1 time", "Try: Look at the address by hand."):
        assert part in html
    # The problems stand above the counts.
    assert html.index("1 open problem") < html.index("1 channel")


def test_the_page_shows_a_late_run_in_red_and_says_so_when_all_is_well(db, dsn, page):
    # No run has finished yet.
    assert '<section class="red">LATE: no run started by the timer has finished yet.' in page().text

    add_web_channel(db, FEED)
    net = Net()
    lab(net, post(net, "/news/new-model"))
    run(dsn, Settings(), transport=net.transport, clock=Clock(NOON), started_by="timer")

    html = page().text
    assert 'class="red"' not in html
    assert "No open problems." in html and "Last run finished 2026-11-29 12:00 UTC" in html


def test_text_from_a_source_is_shown_as_text_and_never_as_markup(db, dsn, page):
    channel = add_web_channel(db, FEED)
    db.execute(
        "INSERT INTO problem (kind, channel_id, what, since, try) VALUES ('channel_failing', %s, %s, %s, 'look')",
        (channel, '<script>alert("from a source")</script>', NOON),
    )

    html = page().text

    assert "<script>" not in html
    assert "&lt;script&gt;alert(&quot;from a source&quot;)&lt;/script&gt;" in html


def test_the_page_answers_one_address_and_one_method(page):
    assert page("/anything-else").status_code == 404
    assert page(method="POST").status_code in (405, 501)


def test_the_page_does_not_start_without_a_password(dsn):
    with pytest.raises(ValueError):
        make_server(dsn, Settings(), commit="3f2c1ab", password="", port=0, now=lambda: NOON)


def test_no_method_gets_past_the_password_or_names_the_software(page):
    for method in ("HEAD", "POST", "OPTIONS"):
        answer = page(password=None, method=method)
        assert answer.status_code in (401, 405, 501)
        assert "Python" not in answer.headers.get("server", "")
    assert "Python" not in page().headers.get("server", "")


def test_a_head_request_gets_the_headers_and_no_page(page):
    # Asked over a plain socket, because a client library drops whatever follows the headers of a HEAD.
    sign_in = base64.b64encode(f"labrador:{PASSWORD}".encode()).decode()
    with socket.create_connection(page.server) as connection:
        connection.sendall(f"HEAD /status HTTP/1.0\r\nAuthorization: Basic {sign_in}\r\n\r\n".encode())
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    headers, _, body = answer.partition(b"\r\n\r\n")
    assert headers.startswith(b"HTTP/1.0 200")
    assert f"Content-Length: {len(page().content)}".encode() in headers
    assert body == b""


# A case of the last week of November, whose one event is Lab One's post on its feed.
WEEK = (datetime(2026, 11, 20, tzinfo=UTC), datetime(2026, 11, 28, 14, 30, tzinfo=UTC))
CASES_ONLY = Settings(run_polls="cases", retry_waits_seconds=[])


def gathered(db, dsn):
    """Lab One's feed, a case on it, and the timer's run that read the case's pair."""
    channel = add_web_channel(db, FEED)
    net = Net()
    lab(
        net,
        post(net, "/news/new-model", "A new model"),
        post(net, "/news/older", "<b>An older post</b>", "Mon, 23 Nov 2026 10:00:00 GMT"),
        post(net, "/news/long-ago", "A post from October", "Thu, 01 Oct 2026 10:00:00 GMT"),
    )
    add_case(db, 3, *WEEK, (channel, POST))
    run(dsn, CASES_ONLY, transport=net.transport, clock=Clock(NOON), started_by="timer")
    return channel


def test_the_cases_page_lists_each_case_as_evaluate_reads_it(db, dsn, page):
    gathered(db, dsn)
    add_case(db, 4, *WEEK, (None, "https://investor.example/news/model"))

    answer = page("/cases")

    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/html")
    rows = [
        [cell for cell in re.findall(r"<td>(.*?)</td>", row)]
        for row in re.findall(r"<tr>(.*?)</tr>", answer.text)
        if "<td>" in row
    ]
    assert rows == [
        ['<a href="/cases/3">3</a>', "Case 3", "came from", "2026-11-20 00:00 UTC to 2026-11-28 14:30 UTC", "1 of 1", "2", "1 of 1", "yes."],
        ['<a href="/cases/4">4</a>', "Case 4", "came from", "2026-11-20 00:00 UTC to 2026-11-28 14:30 UTC", "0 of 0", "0", "0 of 0", "no. It has no channel."],
    ]


def test_a_case_page_shows_its_fact_events_pairs_and_every_item_in_its_window_newest_first(db, dsn, page):
    gathered(db, dsn)
    older = db.execute("SELECT id FROM item WHERE key LIKE '%%/news/older'").fetchone()["id"]
    db.execute(
        "INSERT INTO filter_result (item_id, questions, model, settings, result, reason, run_at, decided_at)"
        " VALUES (%s, 2, 'jev-1.14.0', '{}', 'routine', 'routine: a made-up reason', %s, %s)",
        (older, NOON, NOON),
    )

    html = page("/cases/3").text

    assert "Case 3: Case 3" in html
    assert "A fact." in html
    assert "What it must name is left to a person." in html
    # The event: its time and where it came from, what we hold of it as evaluate says, its address and text.
    assert "2026-11-28 14:30 UTC, from the page" in html
    assert "Held, with " in html and "Its time is 2026-11-27 08:30 UTC, its published time. Inside the window." in html
    assert POST in html
    assert "web https://lab.example/feed.xml: done." in html
    # The two items in the window, newest first, each with its channel, title, address and filter result.
    items = html[html.index("Items in its window"):]
    assert items.index("A new model") < items.index("&lt;b&gt;An older post&lt;/b&gt;")
    assert "2026-11-27 08:30 UTC, its published time" in items
    assert f"web {FEED}" in items
    assert "routine: a made-up reason" in items and "No result from the filter yet." in items
    assert "A post from October" not in html


def test_a_case_page_shows_fetched_text_as_text_and_a_case_that_does_not_exist_is_not_found(db, dsn, page):
    gathered(db, dsn)
    db.execute("UPDATE item SET text = %s WHERE key LIKE '%%/news/new-model'", ('<script>alert("from a source")</script>',))

    html = page("/cases/3").text

    assert "<script>" not in html and "&lt;script&gt;" in html
    for path in ("/cases/9", "/cases/three", "/cases/3/more", "/cases/" + "9" * 5000):
        assert page(path).status_code == 404
    assert page("/cases", password=None).status_code == 401
    assert page("/cases/3", password=None).status_code == 401
