from datetime import date

import pytest

from labrador.core.settings import Settings, load
from tests.made_up import ROOT

# The defaults, as the page "Step 1: fetch" lists them.
PAGE_DEFAULTS = {
    "first_poll_days": 90,
    "x_first_poll_days": 7,
    # The press is read every hour: GDELT writes a file every quarter hour.
    "read_every_days": {c: 1 for c in ("web", "page", "openalex", "github", "huggingface", "x")} | {"press": 1 / 24},
    "run_every_hours": 1,
    "connectors_on": ["web", "page", "openalex", "github", "huggingface"],
    "openalex_window_days": 30,
    "huggingface_newest_models": 100,
    "polls_at_once": 8,
    "arxiv_pause_seconds": 3,
    "retry_waits_seconds": [2, 8, 30],
    "longest_wait_hours": 6,
    "article_tries": 3,
    "largest_body_mb": 20,
    "failures_before_problem": 3,
    "quiet_factor": 3,
    "late_run_hours": 2,
    "x_first_poll_budget_usd": 50,
    "x_daily_cap_usd": 2,
    "rate_limit_wait_seconds": 60,
}


# The defaults of the filter, as the page "Step 2: filter" lists them under Settings.
FILTER_DEFAULTS = {
    "filter_on": True,
    "jev_model": "jev-1.14.0",
    "off_topic_below": 0.3,
    "says_nothing_below": 0.3,
    "keep_from": 1.5,
    "named_from": 0.5,
    "repeat_overlap": 0.85,
    "link_repeat_from": 0.5,
    "repeat_days": 14,
    "words_to_jev": 1500,
    "prereleases_routine": True,
    "apart_by_key": ["gh:", "hf:"],
    "x_reactions_never_repeat": True,
    "x_reactions_kept": True,
    "jev_at_once": 16,
    "jev_daily_cap": 50_000,
    "jev_tries": 3,
    "jev_failing_hours": 1,
    # The filter reads every new item, the press's too.
    "jev_connectors": ["web", "page", "openalex", "github", "huggingface", "x", "press"],
    # Not on the page: numbers that were written in the code before.
    "repeat_run_words": 5,
    "jev_busy_share": 0.5,
    "jev_busy_run_seconds": 300,
    "label_tuning": 200,
    "label_check_kept": 300,
    "label_check_dropped": 300,
    "label_repeats": 50,
    "label_second": 40,
}

# The labels' own settings, which the page does not list: Anthropic's models and prices read on 1 December 2026.
LABEL_DEFAULTS = {
    "label_model": "claude-opus-5-5",
    "label_second_model": "claude-sonnet-5-5",
    "label_prices_usd": {"claude-opus-5-5": [4, 20], "claude-sonnet-5-5": [2, 10]},
    "label_batch_share": 0.5,
    "label_cache_read_share": 0.05,
    "label_cache_write_share": 1.25,
    "label_test_allowed_wrong": 2,
    "label_confidence": 0.95,
    "label_recall_bar": 0.95,
    "label_bands": 5,
}


def test_the_labels_use_the_models_the_page_names_at_their_prices():
    got = Settings().model_dump()
    assert {name: got[name] for name in LABEL_DEFAULTS} == LABEL_DEFAULTS


def test_the_filter_defaults_are_the_numbers_on_its_page():
    got = Settings().model_dump()
    assert {name: got[name] for name in FILTER_DEFAULTS} == FILTER_DEFAULTS


@pytest.mark.parametrize(
    "wrong",
    [
        {"off_topic_below": 1.2}, {"says_nothing_below": -0.1}, {"named_from": 1.5},
        # Six signs, each at most 1: a bar above 6 would keep nothing.
        {"keep_from": 6.5}, {"keep_from": -1},
        {"repeat_overlap": 0}, {"repeat_overlap": 1.1}, {"link_repeat_from": 1.5},
        {"jev_at_once": 0}, {"jev_tries": 0}, {"words_to_jev": 0},
        {"jev_connectors": ["web", "gopher"]},
    ],
)
def test_a_filter_setting_that_could_not_work_is_refused(wrong):
    with pytest.raises(ValueError):
        Settings(**wrong)


# X's prices for reading, as its pricing page lists them, and the most posts it gives in one page.
X_DEFAULTS = {"x_post_usd": 0.005, "x_user_usd": 0.010, "x_request_usd": 0, "x_page_size": 100}


def test_the_x_defaults_are_the_numbers_x_publishes():
    got = Settings().model_dump()
    assert {name: got[name] for name in X_DEFAULTS} == X_DEFAULTS


@pytest.mark.parametrize("name", ["x_post_usd", "x_user_usd", "x_request_usd"])
def test_a_price_below_zero_is_refused(name):
    # A price below zero would fill the purse with every answer, and the cap would never stop X.
    with pytest.raises(ValueError):
        Settings(**{name: -0.5})


def test_a_late_run_limit_no_longer_than_the_time_between_two_runs_is_refused():
    # Every run would be late by the time the next one starts.
    with pytest.raises(ValueError, match="late_run_hours"):
        Settings(run_every_hours=3, late_run_hours=2)
    assert Settings(run_every_hours=3, late_run_hours=6).late_run_hours == 6


def test_the_defaults_are_the_numbers_on_the_page():
    got = Settings().model_dump()
    assert {name: got[name] for name in PAGE_DEFAULTS} == PAGE_DEFAULTS


def test_a_run_polls_the_regular_way_unless_a_settings_file_says_cases_only():
    assert Settings().run_polls == "regular"
    assert Settings(run_polls="cases").run_polls == "cases"
    with pytest.raises(ValueError):
        Settings(run_polls="sometimes")


def test_prod_runs_live_reaches_back_110_days_x_within_alis_budgets_and_the_filter_on():
    # The filter of step 2 is on, with its defaults: Ali, 1 December 2026, "make both work on prod".
    # X's first poll reaches back 7 days. Ali's budgets for X on prod, 1 December 2026: $6 for first
    # polls and polls for cases, raised from $4 so the cases' X events fit, and $1 for each UTC day.
    # On 2 December Ali raised the first to $8, for the X events of the cases added that night.
    prod, default = load(ROOT / "settings/prod.toml").model_dump(), Settings().model_dump()
    changed = {name: prod[name] for name in prod if prod[name] != default[name]}
    # Ali, 2 December 2026: prod goes live, once every case's pairs were read. It polls the regular way, and its
    # day runs, both by the defaults.
    assert changed == {
        "first_poll_days": 110,
        "read_every_days": {"web": 1 / 24, "page": 1 / 24, "openalex": 1, "github": 1, "huggingface": 1, "x": 1,
                            "press": 1 / 24},
        "connectors_on": ["web", "page", "openalex", "github", "huggingface", "x"],
        "x_first_poll_budget_usd": 8,
        "x_daily_cap_usd": 1,
        # OpenAlex adds an author's institution to a work weeks later, so every poll reads as far back as a first poll.
        "openalex_window_days": 110,
        # Ali, 2 December 2026, "make everything ready": each problem that opens is mailed, as the alerts are.
        "problem_mail_on": True,
    }
    assert prod["x_first_poll_days"] == 7


def test_dev_goes_live_every_day_and_reads_x_within_the_budgets_ali_gave():
    dev, default = load(ROOT / "settings/dev.toml").model_dump(), Settings().model_dump()
    changed = {name: dev[name] for name in dev if dev[name] != default[name]}
    # Ali, 3 December 2026: dev polls every channel the regular way and runs the live day, as prod does.
    assert dev["run_polls"] == "regular" and dev["day_run_on"] and dev["ai_run_on"]
    assert changed == {
        "first_poll_days": 7,
        # 5 December 2026, for one day: the live run waits for the new alert bar.
        "day_run_hour": 23,
        # As on prod, without the press, whose keep rule missed its bar.
        "connectors_on": ["web", "page", "openalex", "github", "huggingface", "x"],
        # Ali raised it from $3 on 1 December 2026, for the X polls of the cases' company channels.
        "x_first_poll_budget_usd": 5,
        "x_daily_cap_usd": 1,
        "jev_daily_cap": 15000,
        # Step 3's two periods, and the $20 Ali gave on 1 December 2026 to read X's accounts over them.
        "periods": [(date(2026, 8, 26), date(2026, 10, 2)), (date(2026, 10, 19), date(2026, 11, 23))],
        "x_periods_budget_usd": 20,
        # Ali, 2 December 2026: simulations are started from the page on dev, by its worker.
        "simulations_from_page": True,
        # Ali, 3 December 2026: dev is the only environment, so it mails its problems, and reads web articles
        # and watched pages every hour, as prod did, so that the quiet alarm hears a poll each hour.
        "problem_mail_on": True,
        "read_every_days": {"web": 1 / 24, "page": 1 / 24, "openalex": 1, "github": 1, "huggingface": 1, "x": 1,
                            "press": 1 / 24},
        # The email of a day's highlights links to the day's reports on dev's app.
        "report_address": "https://d1mzdtgfv6bmlv.cloudfront.net",
    }


def test_a_period_that_ends_before_it_starts_is_refused(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text("periods = [[2026-10-02, 2026-08-27]]\n")
    with pytest.raises(ValueError, match="ends before it starts"):
        load(f)


def test_one_line_in_a_file_changes_one_setting(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text("[read_every_days]\ngithub = 0.5\n")
    got = load(f).model_dump()
    want = Settings().model_dump()
    want["read_every_days"]["github"] = 0.5
    assert got == want


def test_a_misspelt_setting_is_refused(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text("first_pol_days = 7\n")
    with pytest.raises(ValueError):
        load(f)


def test_a_connector_that_does_not_exist_can_not_be_switched_on(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text('connectors_on = ["web", "gopher"]\n')
    with pytest.raises(ValueError):
        load(f)


def test_a_share_of_gaps_that_is_no_share_is_refused():
    # Outside 0 to 1 the database could not work out a usual gap, and every run would fail.
    for wrong in (0, 1.5, -0.1):
        with pytest.raises(ValueError):
            Settings(quiet_usual_share=wrong)
    assert Settings(quiet_usual_share=1).quiet_usual_share == 1


def test_a_price_or_a_page_size_x_could_not_work_with_is_refused():
    # A post that costs nothing would make the sum of a page fail, and X takes pages of 5 to 100 posts.
    for wrong in ({"x_post_usd": 0}, {"x_post_usd": -0.005}, {"x_page_size": 4}, {"x_page_size": 101}):
        with pytest.raises(ValueError):
            Settings(**wrong)
