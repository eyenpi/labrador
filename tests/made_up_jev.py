"""A made-up Jev, in the shapes TypeSafe's API answered on 30 November 2026.

Seen then: a good answer is a 200 with the model, each question's noul (two decimals at
most, 0.01 to 1.0), and the tokens read. A refused key is a 401 whose detail is an object.
A 400 carries its detail as an object with an error type, or as a plain string. No answer
carried a rate-limit header. A 429 and a 5xx were not seen, and follow TypeSafe's docs.
"""

import json
import threading
from datetime import timedelta

import httpx2
from backports import zstd

from labrador.questions import NAMES
from labrador.settings import Settings

MODEL = "jev-1.14.0"
# The library waits nothing between its own tries, so a test does not sleep.
QUICK = Settings(jev_retry_seconds=0)


def good(values: dict, *, model=MODEL, tokens=4321, leave_out=()) -> httpx2.Response:
    """Jev's answer: values by question name, and every name that is not given at 0.01."""
    answers = {name: {"type": "noul", "noul": values.get(name, 0.01)} for name in NAMES if name not in leave_out}
    return httpx2.Response(
        200,
        json={"model": model, "answers": answers, "usage": {"input_tokens": tokens, "output_tokens": 38}},
        headers={"x-typesafe-request-id": "req_made_up"},
    )


def refused() -> httpx2.Response:
    return httpx2.Response(401, json={"detail": {"error_type": "authentication_error", "message": "Cannot authenticate with the server. Please check your API key and try again."}})


def too_long() -> httpx2.Response:
    return httpx2.Response(400, json={"detail": {"error_type": "max_tokens_exceeded"}})


def bad_question() -> httpx2.Response:
    return httpx2.Response(400, json={"detail": "Noul question must have criteria or instructions: x"})


def busy(seconds=None) -> httpx2.Response:
    return httpx2.Response(429, json={"detail": "Too many requests"}, headers={"retry-after": str(seconds)} if seconds is not None else {})


def down(status=503) -> httpx2.Response:
    return httpx2.Response(status, json={"detail": "Service unavailable"})


# Signs a kept item has, and the answers of an item that is plainly routine.
KEPT = {"states_fact": 0.99, "about_ai": 0.99, "done": 0.97, "first_hand": 0.98, "measured": 0.91}
ROUTINE = {"states_fact": 0.95, "about_ai": 0.97, "done": 0.9, "first_hand": 0.2}
OFF_TOPIC = {"states_fact": 0.97, "about_ai": 0.04, "done": 0.95, "first_hand": 0.9}


class Jev:
    """Answers each request by the title of the item in it. A title it has no answer for gets KEPT.

    An answer is a dict of values, a Response, an exception to raise, or a list of these
    given in turn, the last one repeating.
    """

    def __init__(self, clock=None):
        self.answers = {}
        # The title of each request, in the order they came, and the bodies as sent.
        self.asked, self.bodies = [], []
        self.in_flight = self.most_in_flight = 0
        # How many requests were in flight as each one came, itself counted, and the clock's time then.
        self.flights, self.times = [], []
        self.clock = clock
        self._lock = threading.Lock()

    def put(self, title, *answers):
        self.answers[title] = list(answers)

    def _handle(self, request):
        body = request.content
        if request.headers.get("content-encoding") == "zstd":
            body = zstd.decompress(body)
        data = json.loads(body)
        title = data["state"]["item"]["title"]
        with self._lock:
            self.asked.append(title)
            self.bodies.append(data)
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
            self.flights.append(self.in_flight)
            self.times.append(self.clock.now() if self.clock else None)
            given = self.answers.get(title, [KEPT])
            answer = given.pop(0) if len(given) > 1 else given[0]
        try:
            if callable(answer) and not isinstance(answer, httpx2.Response):
                answer = answer(request)
            if isinstance(answer, BaseException):
                raise answer
            return answer if isinstance(answer, httpx2.Response) else good(answer)
        finally:
            with self._lock:
                self.in_flight -= 1

    @property
    def transport(self):
        return httpx2.MockTransport(self._handle)


def slow(answer, seconds=0.05):
    """An answer that takes a moment, so that requests sent together overlap."""

    def later(request):
        threading.Event().wait(seconds)
        return good(answer) if isinstance(answer, dict) else answer

    return later


def hours(n):
    return timedelta(hours=n)
