"""The status page: a small page served by the program, behind a password."""

import base64
import socket
import threading

import httpx
import pytest

from labrador.run import run
from labrador.settings import Settings
from labrador.status_page import make_server
from tests.made_up import FEED, NOON, Clock, Net, add_web_channel, lab, post

PASSWORD = "a-made-up-password"


@pytest.fixture
def page(dsn):
    """The page, served on this machine. Gives a function that asks for it."""
    server = make_server(dsn, Settings(failures_before_problem=1), commit="3f2c1ab", password=PASSWORD, port=0, now=lambda: NOON)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_address[1]}"

    def ask(path="/", password=PASSWORD, method="GET"):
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
        connection.sendall(f"HEAD / HTTP/1.0\r\nAuthorization: Basic {sign_in}\r\n\r\n".encode())
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    headers, _, body = answer.partition(b"\r\n\r\n")
    assert headers.startswith(b"HTTP/1.0 200")
    assert f"Content-Length: {len(page().content)}".encode() in headers
    assert body == b""
