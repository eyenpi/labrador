"""Every number fetch uses, with its default.

Each environment has a settings file that changes the defaults it needs to.
Keys and passwords are not settings and are never in these files.
"""

import tomllib
from datetime import date, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Connector = Literal["web", "page", "openalex", "github", "huggingface", "x", "press"]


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
    # GDELT writes a file every quarter hour, so the press is read every hour.
    press: float = 1 / 24


class Settings(_Strict):
    # How far back a first poll reaches.
    first_poll_days: float = 90
    # Zones where some sources write a day as midnight there, given in UTC or GMT. A web item's time
    # of exactly midnight in one of them counts as a date with no time, as midnight and noon as written do.
    day_zones: list[str] = ["America/Los_Angeles"]
    # How far back X's first poll reaches. X's timeline gives only an account's newest posts, and
    # each costs money. Older posts that a case needs come by a poll for the case.
    x_first_poll_days: float = 7
    read_every_days: ReadEvery = ReadEvery()
    # X is read once a day, by the timer's first run at or after this hour, UTC, in place of read_every_days.x. The
    # timer polls before it starts the day's run at day_run_hour, so that run reads X's posts up to its own hour.
    # None reads X every read_every_days.x.
    x_read_hour: int | None = Field(13, ge=0, le=23)
    # How often the timer starts a run.
    run_every_hours: float = 1
    # What a run polls. regular: each channel when it is due. cases: only what the loaded cases still
    # need, a poll for a case for each pair of a case and a channel of its events, until the pair is
    # done, and no channel the regular way.
    run_polls: Literal["regular", "cases"] = "regular"
    # The past periods step 3 simulates, each its first and its last day, whole days in UTC. A run of
    # the cases also reads each X account over each period once, by full-archive search, from the budget
    # x_periods_budget_usd: see cases.period_pairs.
    periods: list[tuple[date, date]] = []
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
    # What the reads of X over the periods may spend in all, apart from the budget for first polls.
    x_periods_budget_usd: float = Field(0, ge=0)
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
    # Whether the deletion service follows the posts deleted on X and looks held posts up again. Off, by Ali's
    # call of 3 December 2026: Labrador is not a real product. X's money then goes to the polls alone.
    x_deletions_on: bool = False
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

    # The filter, step 2. Its page is docs/steps/2-filter.md.
    # Whether the filter runs after fetch.
    filter_on: bool = True
    # Jev's version, pinned.
    jev_model: str = "jev-1.14.0"
    # An item is off topic when about_ai is below this.
    off_topic_below: float = Field(0.3, ge=0, le=1)
    # An item says nothing when states_fact and pointer_only are both below this.
    says_nothing_below: float = Field(0.3, ge=0, le=1)
    # An item is kept when the sum of the six effect signs is at least this. Set from the tuning set on
    # 1 December 2026, down from 2: the lowest sum among the events of the cases is 1.90, and a sum moved
    # by up to 0.18 when Jev was asked again, so 1.5 keeps them with room. On the tuning set 1.5 to 1.8
    # lose the same wanted items, one for each team.
    keep_from: float = Field(1.5, ge=0, le=6)
    # A sign is named in the reason from this answer up.
    named_from: float = Field(0.5, ge=0, le=1)
    # A GitHub release that GitHub marks as a pre-release, such as a nightly, an alpha or a release
    # candidate, is routine. Set from the tuning set on 1 December 2026: the labeller wanted none of them.
    prereleases_routine: bool = True
    # Two items whose keys both start with one of these are never repeats by their text: a GitHub
    # release or repository, or a Hugging Face model, is its own thing even when its text follows a
    # template. Decided on 1 December 2026, after 18 of 50 labelled repeats of this kind carried a fact.
    apart_by_key: list[str] = ["gh:", "hf:"]
    # A post on X that quotes or links a post by another account is a reaction, and never a repeat:
    # who agrees is the news. Decided on 1 December 2026, after case 1's "Dario is right" was called a
    # repeat of the post it quotes.
    x_reactions_never_repeat: bool = True
    # A post on X that quotes a kept item of another account is kept too, as a reaction to it: who
    # reacts to something that matters is news, and three words give the sum nothing to see.
    # Decided on 1 December 2026.
    x_reactions_kept: bool = True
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
    jev_connectors: list[Connector] = ["web", "page", "openalex", "github", "huggingface", "x", "press"]
    # Items labelled: the tuning set, the check set (kept, and dropped or routine), repeats, second labels.
    label_tuning: int = 200
    label_check_kept: int = 300
    label_check_dropped: int = 300
    label_repeats: int = 50
    label_second: int = 40
    # The labels: the draw, the models, and how a batch is waited for.
    label_seed: int = 20261201
    label_model: str = "claude-opus-5-5"
    label_second_model: str = "claude-sonnet-5-5"
    label_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    label_max_tokens: int = Field(8000, ge=1)
    label_wait_minutes: float = Field(50, ge=0)
    label_poll_seconds: float = Field(30, gt=0)
    # Anthropic's prices, dollars per million tokens in and out, read on 1 December 2026. A token read
    # from the cache costs this share of an input token, and the Batch API this share of the whole.
    label_prices_usd: dict[str, list[float]] = {"claude-opus-5-5": [4, 20], "claude-sonnet-5-5": [2, 10]}
    label_cache_read_share: float = 0.05
    label_cache_write_share: float = 1.25
    label_batch_share: float = 0.5
    # The bars the tuning table tries.
    label_keep_bars: list[float] = [1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 2.75, 3, 3.5, 4]
    label_off_topic_bars: list[float] = [0.1, 0.2, 0.3, 0.4, 0.5]
    label_says_nothing_bars: list[float] = [0.1, 0.2, 0.3, 0.4, 0.5]
    # The labeller's own test fails when more than this many items are wrong.
    label_test_allowed_wrong: int = Field(2, ge=0)
    # The numbers of the check: the confidence of each interval, the recall each team must reach, the
    # bands Jev's probabilities are counted in, how much of a title a line shows, and what step 3 is
    # assumed to read and write for one item, with its model, since step 3 is not designed yet.
    label_confidence: float = Field(0.95, gt=0, lt=1)
    label_recall_bar: float = Field(0.95, ge=0, le=1)
    label_bands: int = Field(5, ge=1)
    label_title_chars: int = Field(80, ge=1)
    step3_model: str = "claude-opus-5-5"
    step3_tokens_in: int = 4000
    step3_tokens_out: int = 1000

    # Threads and insights, step 3. Its page is docs/steps/3-insights.md.
    # Whether the timer starts the daily run.
    day_run_on: bool = True
    # The hour of the daily run, UTC. A simulated day's run is at this hour of its date.
    day_run_hour: int = Field(13, ge=0, le=23)
    # The most one run may spend, in dollars. Anthropic stops the session there.
    day_budget_usd: float = Field(5, gt=0)
    # Most custom tool calls in one run. Past it, every call but the brief's is answered with an error. A guard
    # against a run that loops: the budget bounds the money. 300 stopped the heaviest simulated day of
    # September at $2.23, before the analyst's reading of its main thread came back.
    day_tool_calls: int = Field(600, ge=1)
    # Rows one query returns, and the seconds it may take.
    query_rows: int = Field(200, ge=1)
    query_seconds: float = Field(10, gt=0)
    # Characters of one value a query shows. A longer one is cut, and read_item reads the whole.
    query_value_chars: int = Field(1000, ge=1)
    # Characters of an item's title in the first message of a day's run, or of the start of its text when it
    # has no title, as a post on X has none.
    first_message_title_chars: int = Field(200, ge=1)
    # Characters in one page of an item or a filing.
    page_chars: int = Field(20_000, ge=1)
    # Passages one find in an item or a filing gives, and the characters of each around the words found.
    find_passages: int = Field(10, ge=1)
    find_chars: int = Field(1_500, ge=1)
    # Items one screen call takes.
    screen_items: int = Field(100, ge=1)
    # Quote refusals before a thread gets no reading that day.
    quote_refusals: int = Field(3, ge=1)
    # An alert needs a company whose lean is at least this likely, with one of these sizes: how much of the company's
    # value the news bears on. Ali, 5 December 2026: lowered from 0.7 and large, which 2 of 113 readings on record met.
    alert_probability: float = Field(0.65, ge=0.5, le=1)
    alert_sizes: list[Literal["small", "some", "large"]] = Field(["some", "large"], min_length=1)
    # The most stories one team's report of the day tells.
    report_stories: int = Field(6, ge=1)
    # A story is new news: the item that shows what changed is at most this many days older than T. A live run's
    # first message lists no item older either. Ali, 3 December 2026: nothing from two months ago.
    report_fresh_days: float = Field(2, gt=0)
    # An item dated with no time counts by when a regular poll first saw it, if that was at most this many days after
    # its date: a page can carry the day it was written and go up days later. Ali, 5 December 2026: Dario Amodei's
    # essay dated 30 November went up on 3 December, and was left out as old. On dev, 2 of 29 such web pages were first
    # seen later than this, 7 and 46 days after their dates: pages a site listed late.
    report_late_date_days: float = Field(4, gt=0)
    # A story of the PM report moves a listed company: one of its calls is at least this sure.
    report_call_probability: float = Field(0.65, ge=0.5, le=1)
    # A thread takes new items, and is reopened, only while its last news is at most this many days before T. New
    # news about an older subject, such as a new product, opens a thread of its own.
    thread_days: float = Field(7, gt=0)
    # The app's address, which the email of a day's highlights links to. Empty, the email gives the page's path.
    report_address: str = ""
    # The newest live run's alerts are mailed when the run is at most this many hours old, so a server's first
    # send is not a pile of old alerts.
    alert_mail_hours: float = Field(24, gt=0)
    # Whether each problem that opens is mailed too, once.
    problem_mail_on: bool = False
    # The record of live calls, on /calls. A reading's calls count when it was written at most this many hours after
    # its run's time, so a simulation of the past gives none.
    calls_live_hours: float = Field(24, gt=0)
    # The sessions after a call at which its share's move is read, and the sessions before it whose daily moves
    # give the share's noise. A move is measured against the share's market and in units of that noise.
    calls_after_sessions: list[int] = [1, 5]
    calls_noise_sessions: int = Field(60, ge=2)
    # Daily closes from Yahoo's chart, from this many days before the first call. Each market's shares are measured
    # against one benchmark, found by the market's time zone. A share whose market has none is not scored.
    calls_prices_url: str = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    calls_history_days: int = Field(120, ge=1)
    calls_benchmarks: dict[str, str] = {
        "America/New_York": "SPY", "America/Toronto": "^GSPTSE", "Asia/Seoul": "^KS11", "Asia/Tokyo": "^N225",
        "Asia/Taipei": "^TWII", "Asia/Hong_Kong": "^HSI", "Europe/London": "^FTSE", "Europe/Berlin": "^GDAXI",
        "Europe/Paris": "^FCHI", "Europe/Amsterdam": "^AEX", "Europe/Zurich": "^SSMI",
    }
    # Minutes a share's closes are kept before Yahoo is asked again.
    calls_cache_minutes: float = Field(30, ge=0)
    # The most one reread of a thread may spend, in dollars.
    reread_budget_usd: float = Field(1, gt=0)
    # Requests to the SEC each second. The SEC allows ten.
    sec_per_second: float = Field(2, gt=0, le=10)
    # Seconds to wait before asking the SEC again after it answered with an error of its own (5xx),
    # one try after each. Its full-text search fails now and then and works when asked again.
    sec_retry_seconds: list[float] = [2, 10]
    # Hits one search of filings returns, each checked against its time of acceptance.
    sec_hits: int = Field(20, ge=1, le=100)
    # A brief is late this many hours after the run's hour.
    brief_late_hours: float = Field(1, gt=0)
    # Days after its run is recorded that a session is deleted at Anthropic. Empty: never, kept as long
    # as it is needed. Ali's call of 1 December 2026.
    session_delete_days: float | None = None
    # Anthropic's list prices, dollars per million tokens: input, output, cached read, cached write.
    # As of 3 November 2026.
    day_prices_usd: dict[str, list[float]] = {
        "claude-opus-5-5": [4, 20, 0.2, 5], "claude-sonnet-5-5": [2, 10, 0.1, 2.5],
    }
    # A web search, and an hour of a session's running time.
    web_search_usd: float = Field(0.01, ge=0)
    session_hour_usd: float = Field(0.08, ge=0)

    # Contributors. Its design is docs/prompts/5-contributors.md.
    # The window's length in days, ending at the time the run is given.
    contributors_window_days: int = Field(90, ge=1)
    # The most items of one owner the model reads, the strongest first by the filter's total, and the characters
    # of each item's text it gets.
    contributors_items: int = Field(150, ge=1)
    contributors_item_chars: int = Field(600, ge=50)
    # The most key contributions of one owner.
    contributors_per_owner: int = Field(5, ge=1)
    # The model, its effort, and the most tokens of one answer. Haiku 5.5, chosen in Ali's place on 2 December 2026
    # from the measure of two on ten owners: as many quotes passed as Sonnet 5.5, at a fifteenth of the cost.
    contributors_model: str = "claude-haiku-5-5"
    contributors_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    contributors_max_tokens: int = Field(8000, ge=1000)
    # Days between two runs of all owners that the timer starts, each with its window ending then. Empty: the timer
    # starts none.
    contributors_every_days: float | None = Field(7, gt=0)
    # Days after a run's window in which the proxy counts other owners naming a contribution.
    contributors_proxy_days: int = Field(30, ge=1)
    # Anthropic's list prices, dollars per million tokens: input, output, cached read, cached write. As of 3
    # November 2026. The Batch API takes the share batch_discount of them.
    contributors_prices_usd: dict[str, list[float]] = {
        "claude-opus-5-5": [4, 20, 0.2, 5], "claude-sonnet-5-5": [2, 10, 0.1, 2.5],
        "claude-haiku-5-5": [0.1, 0.5, 0.01, 0.125],
    }
    batch_discount: float = Field(0.5, gt=0, le=1)

    # The press. Its design is docs/prompts/4-press.md. The most index files of a quarter hour one poll reads, and
    # how long after its quarter hour a file is surely written.
    press_files_per_poll: int = Field(8, ge=1)
    press_lag: timedelta = timedelta(minutes=20)
    # How far back the press's first poll reads. The past comes by fetch --channel --between.
    press_first_poll: timedelta = timedelta(hours=1)

    # The AI team, the second reader of step 3. Its design is docs/prompts/3-ai-team.md.
    # Whether the timer runs the AI team's session after the day's live run.
    ai_run_on: bool = True
    # The most one AI team session may spend, in dollars. Anthropic stops the session there.
    ai_budget_usd: float = Field(5, gt=0)
    # An AI team alert needs "adopt" or "try", and a confidence of at least this.
    ai_alert_confidence: float = Field(0.7, ge=0, le=1)

    # The register agent, which proposes changes to the register from the day's news. Whether the timer runs its
    # session after the day's live run, and the most one session may spend, in dollars. Anthropic stops the session
    # there.
    register_run_on: bool = True
    register_budget_usd: float = Field(2, gt=0)

    # Simulations asked from the page. Dev runs them; the page offers its form only where this is on.
    simulations_from_page: bool = False
    # The longest period the page asks for, in days, against a slip of the year.
    simulation_max_days: int = Field(92, ge=1)
    # How long the worker waits before it looks again when nothing waits, in seconds.
    simulation_wait_seconds: int = Field(30, ge=1)


    @field_validator("day_zones")
    @classmethod
    def a_zone_is_one_the_zone_data_knows(cls, zones):
        for zone in zones:
            ZoneInfo(zone)
        return zones

    @field_validator("periods")
    @classmethod
    def a_period_ends_on_or_after_its_first_day(cls, periods):
        for first, last in periods:
            if last < first:
                raise ValueError(f"the period {first} to {last} ends before it starts")
        return periods

    @model_validator(mode="after")
    def a_run_is_not_late_before_the_next_one_starts(self):
        if self.late_run_hours <= self.run_every_hours:
            raise ValueError("late_run_hours must be longer than run_every_hours, or every run would be late")
        return self


def load(path: Path) -> Settings:
    with open(path, "rb") as f:
        return Settings.model_validate(tomllib.load(f))
