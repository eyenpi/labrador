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
    read_every_days: ReadEvery = ReadEvery()
    # How often the timer starts a run.
    run_every_hours: float = 1
    # X stays off until its one-dollar test is done.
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
    late_run_hours: float = 2
    # The port the status page listens on, on the server.
    status_port: int = 8080
    # How long a deploy waits for the status page to start on the new version, in seconds.
    status_start_seconds: int = 30
    x_first_poll_budget_usd: float = 50
    x_daily_cap_usd: float = 2
    # X's prices for reading, from its pricing page, docs.x.com/x-api/getting-started/pricing,
    # read on 2026-11-29. A read is charged for each post and each user in the answer, and a
    # thing asked for again in the same UTC day is not charged again.
    x_post_usd: float = Field(0.005, gt=0)
    x_user_usd: float = Field(0.010, ge=0)
    # X lists no price for a request itself. The one-dollar test says whether an empty answer costs.
    x_request_usd: float = Field(0, ge=0)
    # Posts asked for in one page of a timeline. X gives at most 100.
    x_page_size: int = Field(100, ge=5, le=100)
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

    # The filter, step 2. Its page is docs/steps/2-filter.md.
    # Whether the filter runs after fetch.
    filter_on: bool = True
    # Jev's version, pinned.
    jev_model: str = "jev-1.14.0"
    # An item is off topic when about_ai is below this.
    off_topic_below: float = Field(0.3, ge=0, le=1)
    # An item says nothing when states_fact and pointer_only are both below this.
    says_nothing_below: float = Field(0.3, ge=0, le=1)
    # An item is kept when the sum of the six effect signs is at least this.
    keep_from: float = Field(2, ge=0, le=6)
    # A sign is named in the reason from this answer up.
    named_from: float = Field(0.5, ge=0, le=1)
    # The share of an item's five-word runs found in an earlier item that makes it a repeat. More than this.
    repeat_overlap: float = Field(0.85, gt=0, le=1)
    # A link to an item we hold makes a repeat only when pointer_only is at least this: the item mainly points.
    link_repeat_from: float = Field(0.5, ge=0, le=1)
    # The length of a run of words that overlap is counted in. A text shorter than one run is compared whole.
    repeat_run_words: int = Field(5, ge=1)
    # How far back, in days, overlap is looked for.
    repeat_days: float = 14
    # Words of an item's text that Jev reads, after the title.
    words_to_jev: int = Field(1500, ge=1)
    # Requests to Jev at once.
    jev_at_once: int = Field(16, ge=1)
    # Most items sent to Jev in one UTC day.
    jev_daily_cap: int = 50_000
    # Tries in a run before an item that Jev can't answer is kept without answers.
    jev_tries: int = Field(3, ge=1)
    # Jev failing for this long opens a problem.
    jev_failing_hours: float = 1
    # The library's own tries after a timeout or a 5xx, the first wait between them, which
    # doubles, and the most time one item may take with its tries. These are its defaults.
    jev_retries: int = Field(2, ge=0)
    jev_retry_seconds: float = Field(0.5, ge=0)
    jev_retry_budget_seconds: float = Field(30, gt=0)
    # The time cap of one request to Jev.
    jev_request_seconds: float = Field(10, gt=0)
    # After a 429, the wait when the answer names none. A 429 that asks for a longer wait than
    # the longest ends the run, and the items wait for the next one.
    jev_busy_wait_seconds: float = Field(10, ge=0)
    jev_busy_longest_seconds: float = Field(60, ge=0)
    # After a 429, this share of the requests go at once, never fewer than one. And the most a
    # run waits for 429s in all: past it, the run ends and the items wait for the next one.
    jev_busy_share: float = Field(0.5, gt=0, le=1)
    jev_busy_run_seconds: float = Field(300, ge=0)
    # The connectors whose items are sent to Jev. X's terms, read on 30 November 2026, allow it.
    jev_connectors: list[Connector] = ["web", "page", "openalex", "github", "huggingface", "x"]
    # Items labelled: the tuning set, the check set (kept, and dropped or routine), repeats, second labels.
    label_tuning: int = 200
    label_check_kept: int = 300
    label_check_dropped: int = 300
    label_repeats: int = 50
    label_second: int = 40


    @model_validator(mode="after")
    def a_run_is_not_late_before_the_next_one_starts(self):
        if self.late_run_hours <= self.run_every_hours:
            raise ValueError("late_run_hours must be longer than run_every_hours, or every run would be late")
        return self


def load(path: Path) -> Settings:
    with open(path, "rb") as f:
        return Settings.model_validate(tomllib.load(f))
