"""Every number fetch uses, with its default.

Each environment has a settings file that changes the defaults it needs to.
Keys and passwords are not settings and are never in these files.
"""

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Connector = Literal["web", "page", "openalex", "github", "huggingface", "x"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReadEvery(_Strict):
    """How often each connector is read, in days."""

    web: float = 1
    page: float = 1
    openalex: float = 1
    github: float = 1
    huggingface: float = 1
    x: float = 1


class Settings(_Strict):
    # How far back a first poll reaches.
    first_poll_days: float = 90
    # How far back X's first poll reaches. X's timeline gives only an account's newest posts, and
    # each costs money. Older posts that a case needs come by a poll for the case.
    x_first_poll_days: float = 7
    read_every_days: ReadEvery = ReadEvery()
    # How often the timer starts a run.
    run_every_hours: float = 1
    # X costs money, so it is on only where a settings file turns it on, with its budgets.
    connectors_on: list[Connector] = ["web", "page", "openalex", "github", "huggingface"]
    openalex_window_days: float = 30
    # Works asked for in one page. OpenAlex gives at most 200.
    openalex_page_size: int = Field(100, ge=1, le=200)
    # Newest models read per Hugging Face organisation.
    huggingface_newest_models: int = 100
    polls_at_once: int = 8
    # The pause between requests that arXiv's terms ask for.
    arxiv_pause_seconds: float = 3
    # Waits between tries in a run, after a timeout, a connection error or a 5xx.
    retry_waits_seconds: list[float] = [2, 8, 30]
    # Longest wait before a channel that keeps failing is tried again.
    longest_wait_hours: float = 6
    # Tries before an article is stored without its text.
    article_tries: int = 3
    # An article that failed is tried again at most this often, however often its channel is read.
    article_try_every_hours: float = Field(24, gt=0)
    largest_body_mb: float = 20
    # Failures in a row before a problem opens.
    failures_before_problem: int = 3
    # Quiet for this many times a site's usual gap before a problem opens.
    quiet_factor: float = 3
    # A channel's usual gap is known once it has found this many items with a published time.
    quiet_needs_items: int = 5
    # A channel's usual gap is the gap that this share of its gaps stay under. With the
    # middle gap, a site that rests at weekends would look quiet after every long weekend.
    quiet_usual_share: float = Field(0.9, gt=0, le=1)
    # A channel's usual gap is never less than this many days, however often it is read, so that
    # a site read every hour is not quiet after a weekend.
    quiet_least_gap_days: float = Field(1, ge=0)
    late_run_hours: float = 2
    # The port the status page listens on, on the server.
    status_port: int = 8080
    # How long a deploy waits for the status page to start on the new version, in seconds.
    status_start_seconds: int = 30
    # How long the server waits before it starts a service that failed again: the status page
    # and the deletion service.
    service_restart_seconds: int = Field(30, ge=1)
    x_first_poll_budget_usd: float = 50
    x_daily_cap_usd: float = 2
    # X's prices for reading, from its pricing page, docs.x.com/x-api/getting-started/pricing,
    # read on 2026-11-29. A read is charged for each post and each user in the answer, and a
    # thing asked for again in the same UTC day is not charged again.
    x_post_usd: float = Field(0.005, gt=0)
    x_user_usd: float = Field(0.010, ge=0)
    # X lists no price for a request itself. In the one-dollar test an empty answer cost nothing.
    x_request_usd: float = Field(0, ge=0)
    # Posts asked for in one page of a timeline or a search. X gives at most 100 in a page of a timeline.
    x_page_size: int = Field(100, ge=5, le=100)
    # The least time between two pages of X's full-archive search, which X allows once a second.
    x_search_pause_seconds: float = Field(1, ge=0)
    # The deletion stream. Coming back, it asks X for what came since its last line, if that is no
    # further back than this. X accepted 2 hours in the one-dollar test.
    x_stream_reach_back_hours: float = Field(2, ge=0)
    # Away for longer than this, the stream is followed by a look-up of every held post it did not
    # watch. A shorter gap, such as a deploy's restart, is left to what X sends again.
    x_stream_gap_minutes: float = Field(5, ge=0)
    # X sends a line at least every 20 seconds. A stream silent for longer than this is gone.
    x_stream_silence_seconds: float = Field(60, gt=0)
    # The wait before connecting again, doubled after each failure in a row, up to the longest.
    x_stream_first_wait_seconds: float = Field(5, gt=0)
    x_stream_longest_wait_seconds: float = Field(60, gt=0)
    # While posts on X are held and the stream has been away this long, a run of fetch opens a problem.
    x_stream_down_minutes: float = Field(15, gt=0)
    # How often an open stream makes sure every X account we know has its subscription.
    x_subscribe_every_minutes: float = Field(10, gt=0)
    # Held posts asked for in one look-up. X takes at most 100.
    x_lookup_ids: int = Field(100, ge=1, le=100)
    # A 429 is waited out when the wait is under this. Otherwise the host is left for the run.
    rate_limit_wait_seconds: float = 60
    # The time cap of one request.
    request_seconds: float = 30
    # Redirects followed for one request.
    redirects: int = 5
    # How fetch names itself to a site.
    client_name: str = "Mozilla/5.0 (compatible; labrador/1.0)"
    # The evaluation counts each feed's entries of this many hours against those stored,
    # and the runs of the same hours.
    evaluate_feed_hours: float = 48


    @model_validator(mode="after")
    def a_run_is_not_late_before_the_next_one_starts(self):
        if self.late_run_hours <= self.run_every_hours:
            raise ValueError("late_run_hours must be longer than run_every_hours, or every run would be late")
        return self


def load(path: Path) -> Settings:
    with open(path, "rb") as f:
        return Settings.model_validate(tomllib.load(f))
