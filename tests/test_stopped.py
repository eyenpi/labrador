"""A run stopped in the middle loses nothing, and the next run repeats the unfinished channels.

This one uses the real command, a real server on this machine and a real kill.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.made_up import add_web_channel, article, count, entry, one, rss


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
    yield SimpleSite(server.server_address[1], reached, release, asked)
    release.set()
    server.shutdown()


class SimpleSite:
    def __init__(self, port, reached, release, asked):
        self.port, self.reached, self.release, self.asked = port, reached, release, asked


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

    site.release.set()
    second = fetch_command(dsn, tmp_path)
    out, _ = second.communicate(timeout=60)
    assert second.returncode == 0, out

    # The next run repeats the unfinished channel, and only that one.
    polls = db.execute('SELECT channel_id, status, new_items FROM "fetch" ORDER BY id').fetchall()
    assert [(p["channel_id"], p["status"], p["new_items"]) for p in polls] == [(quick, "ok", 1), (slow, "ok", 1)]
    assert sorted(r["title"] for r in db.execute("SELECT title FROM item")) == ["A quick post", "A slow post"]
    assert site.asked.count("/quick/feed.xml") == 1
