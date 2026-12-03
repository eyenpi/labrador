"""Tests against a real server on this machine.

A run stopped in the middle loses nothing, and the next run repeats the unfinished
channels: the real command, and a real kill. And a request has a time cap.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from labrador.cli import main
from labrador.core.settings import Settings
from labrador.fetch.run import run
from tests.made_up import add_case, add_web_channel, article, count, entry, one, rss


@pytest.fixture
def site():
    """A made-up site. /slow/post answers only when the test lets it."""
    reached, release = threading.Event(), threading.Event()
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            port = self.server.server_address[1]
            pages = {
                "/quick/feed.xml": ("application/rss+xml", rss(entry(f"http://127.0.0.1:{port}/quick/post", "A quick post"))),
                "/quick/post": ("text/html", article("A quick post")),
                "/slow/feed.xml": ("application/rss+xml", rss(entry(f"http://localhost:{port}/slow/post", "A slow post"))),
                "/slow/post": ("text/html", article("A slow post")),
            }
            if self.path == "/slow/post":
                reached.set()
                release.wait(60)
            if self.path == "/slow-headers/feed.xml":
                # A server that never gets to the end of its headers.
                try:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/rss+xml\r\nX-Padding: ")
                    for _ in range(100):
                        self.wfile.write(b"a")
                        self.wfile.flush()
                        time.sleep(0.1)
                except OSError:
                    pass
                return
            if self.path == "/drip/feed.xml":
                # A server that never finishes: one byte now and then, for a long time.
                self.send_response(200)
                self.send_header("Content-Type", "application/rss+xml")
                self.end_headers()
                try:
                    for _ in range(100):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(0.1)
                except OSError:
                    pass
                return
            if self.path not in pages:
                self.send_error(404)
                return
            kind, body = pages[self.path]
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body.encode())))
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(port=server.server_address[1], reached=reached, release=release, asked=asked)
    release.set()
    server.shutdown()


def fetch_command(dsn, tmp_path):
    settings = tmp_path / "settings.toml"
    settings.write_text("")
    return subprocess.Popen(
        [sys.executable, "-m", "labrador.cli", "fetch"],
        env={**os.environ, "DATABASE_URL": dsn, "LABRADOR_SETTINGS": str(settings)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_a_run_killed_in_the_middle_loses_nothing_and_the_next_run_finishes_it(db, dsn, tmp_path, site):
    # Two hosts, so the quick channel is not held up behind the slow one.
    quick = add_web_channel(db, f"http://127.0.0.1:{site.port}/quick/feed.xml")
    slow = add_web_channel(db, f"http://localhost:{site.port}/slow/feed.xml", org="Slow Lab")

    first = fetch_command(dsn, tmp_path)
    try:
        assert site.reached.wait(30), "the run never reached the slow article"
        deadline = time.monotonic() + 30
        while not count(db, "fetch"):
            assert time.monotonic() < deadline, "the quick channel's poll was never written"
            time.sleep(0.05)
    finally:
        first.send_signal(signal.SIGKILL)
        first.wait()

    # The finished poll is whole. The unfinished one left nothing behind.
    assert one(db, 'SELECT channel_id, status, new_items FROM "fetch"') == {
        "channel_id": quick, "status": "ok", "new_items": 1,
    }
    assert one(db, "SELECT title FROM item")["title"] == "A quick post"
    assert one(db, "SELECT last_polled_at FROM channel WHERE id = %s", slow)["last_polled_at"] is None
    # The killed run has a start and no end.
    assert one(db, "SELECT ended_at FROM run")["ended_at"] is None

    site.release.set()
    second = fetch_command(dsn, tmp_path)
    out, _ = second.communicate(timeout=60)
    assert second.returncode == 0, out

    # The next run repeats the unfinished channel, and only that one.
    polls = db.execute('SELECT channel_id, status, new_items FROM "fetch" ORDER BY id').fetchall()
    assert [(p["channel_id"], p["status"], p["new_items"]) for p in polls] == [(quick, "ok", 1), (slow, "ok", 1)]
    assert sorted(r["title"] for r in db.execute("SELECT title FROM item")) == ["A quick post", "A slow post"]
    assert site.asked.count("/quick/feed.xml") == 1


@pytest.mark.parametrize("slow", ["drip", "slow-headers"])
def test_a_request_has_a_time_cap_even_when_the_bytes_keep_coming(db, dsn, site, slow):
    add_web_channel(db, f"http://127.0.0.1:{site.port}/{slow}/feed.xml")
    started = time.monotonic()

    run(dsn, Settings(request_seconds=0.5, retry_waits_seconds=[]))

    assert time.monotonic() - started < 5
    poll = one(db, 'SELECT status, error FROM "fetch"')
    assert poll["status"] == "failed" and "timeout" in poll["error"]


def test_the_command_polls_now_or_one_channel_when_asked(db, dsn, tmp_path, site, monkeypatch, capsys):
    settings = tmp_path / "settings.toml"
    settings.write_text("")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", str(settings))
    quick = add_web_channel(db, f"http://127.0.0.1:{site.port}/quick/feed.xml")

    assert main(["fetch"]) == 0
    # Not due again for a day, so a plain run asks nothing.
    assert main(["fetch"]) == 0
    assert site.asked.count("/quick/feed.xml") == 1

    assert main(["fetch", "--now"]) == 0
    assert site.asked.count("/quick/feed.xml") == 2
    assert main(["fetch", "--channel", str(quick)]) == 0
    assert site.asked.count("/quick/feed.xml") == 3
    assert [r["started_by"] for r in db.execute("SELECT started_by FROM run ORDER BY id")] == ["person"] * 4
    capsys.readouterr()

    # A channel that can't be polled ends with an error code and the reason.
    assert main(["fetch", "--channel", "999"]) == 1
    assert "There is no channel 999" in capsys.readouterr().err
    # The timer polls what is due, and nothing else.
    for more in (["--now"], ["--channel", str(quick)]):
        with pytest.raises(SystemExit):
            main(["fetch", "--timer", *more])
    assert site.asked.count("/quick/feed.xml") == 3
    assert count(db, "run") == 4


def test_the_command_polls_the_channels_of_a_case(db, dsn, tmp_path, site, monkeypatch, capsys):
    settings = tmp_path / "settings.toml"
    settings.write_text("")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("LABRADOR_SETTINGS", str(settings))
    quick = add_web_channel(db, f"http://127.0.0.1:{site.port}/quick/feed.xml")
    assert main(["fetch"]) == 0
    july = datetime(2026, 7, 1, tzinfo=timezone.utc)
    add_case(db, 3, july, datetime(2026, 7, 8, tzinfo=timezone.utc), (quick, None))

    assert main(["fetch", "--case", "3"]) == 0

    # The feed is read once more, from the start of the case's window.
    assert site.asked.count("/quick/feed.xml") == 2
    assert [r["case_from"] for r in db.execute('SELECT case_from FROM "fetch" ORDER BY id')] == [None, july]

    # A case that is not there ends with an error code, and says so.
    assert main(["fetch", "--case", "9"]) == 1
    assert "There is no case 9" in capsys.readouterr().err
    # A case names its own channels, and it is never the timer that asks.
    for more in (["--now"], ["--channel", str(quick)], ["--timer"]):
        with pytest.raises(SystemExit):
            main(["fetch", "--case", "3", *more])
    assert site.asked.count("/quick/feed.xml") == 2
