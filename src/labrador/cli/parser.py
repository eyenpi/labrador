"""The labrador command's arguments, one section for each part of the program."""

import argparse
import json
from datetime import date, datetime
from pathlib import Path

from labrador.insights import day


def parser() -> argparse.ArgumentParser:
    made = argparse.ArgumentParser(prog="labrador")
    commands = made.add_subparsers(dest="command", required=True)
    _tables(commands)
    _fetch(commands)
    _filter(commands)
    _insights(commands)
    _ops(commands)
    _register(commands)
    return made


def _tables(commands):
    """The tables and the files that fill them."""
    commands.add_parser("migrate", help="apply the migration files that have not been applied")
    seeding = commands.add_parser("seed", help="fill org, person, affiliation and channel, once")
    seeding.add_argument("folder", type=Path, help="the folder with the four seed files")
    loading = commands.add_parser("known", help="load the known items, in place of what the table held")
    loading.add_argument("folder", type=Path, help="the folder with known_items.csv")
    loading = commands.add_parser("holdings", help="load the fund's positions, in place of what the table held")
    loading.add_argument("folder", type=Path)
    loading = commands.add_parser("cases", help="load the cases and their events, in place of what the tables held")
    loading.add_argument("folder", type=Path, help="the folder with cases.csv and case_events.csv")
    loading.add_argument("--ai", action="store_true",
                         help="the AI team's cases, from ai_cases.csv and ai_case_events.csv, in place of the AI team's only")


def _fetch(commands):
    """Step 1."""
    fetching = commands.add_parser("fetch", help="one run: poll every channel that is due")
    # The timer polls what is due. Only a person asks for more.
    how = fetching.add_mutually_exclusive_group()
    how.add_argument("--timer", action="store_true", help="the run was started by the timer, not by a person")
    how.add_argument("--now", action="store_true", help="poll every channel that is on, due or not")
    how.add_argument("--channel", type=int, nargs="+", help="poll these channels, by their numbers, due or not")
    fetching.add_argument(
        "--between", type=datetime.fromisoformat, nargs=2, metavar=("START", "END"),
        help="with --channel: read the channels over this past window, as a poll for a case reads one, in UTC")
    how.add_argument(
        "--case",
        type=int,
        help="a poll for a case, by its number: the channels of its events are read again, as a first poll that"
        " starts where its window starts. It takes only what lies inside the window, and leaves the channels as"
        " they were. X is read by its full-archive search, paid from the budget for first polls. Watched pages and"
        " listing pages are left alone",
    )
    how.add_argument(
        "--post",
        nargs="+",
        help="look posts on X up by their addresses, each through the X channel of its account, paid from the"
        " budget for first polls. What it stores is marked as found on a first poll, and the channels are left as"
        " they were",
    )
    commands.add_parser(
        "deletions",
        help="keep X's stream of deleted posts open and remove each one we hold. It runs until stopped",
    )
    commands.add_parser("evaluate", help="print the numbers of the evaluation. It reads the feeds now and changes nothing")
    pressing = commands.add_parser("press", help="the press, through GDELT's index of articles")
    pressing.add_argument("--measure", type=date.fromisoformat, help="read a day of the index and count what it keeps. It stores nothing")


def _filter(commands):
    """Step 2, and the labels that measure it."""
    filtering = commands.add_parser(
        "filter", help="one run of the filter: every item with no result under the current versions, oldest first"
    )
    filtering.add_argument(
        "--case",
        type=int,
        help="the filter on a case, by its number: its items only, from Jev's stored answers. It prints each"
        " item's result and whether every event of the case was kept, and writes nothing for the case",
    )
    labelling = commands.add_parser(
        "label",
        help="the labels that measure the filter: truth loads the known events, the events of the cases and"
        " the noise picked by hand; test, tuning, check, repeats and second send a set to Anthropic's Batch API;"
        " report prints the labeller's own test and the table of bars; numbers prints the numbers of the check set",
    )
    labelling.add_argument("what", choices=["truth", "test", "tuning", "check", "repeats", "second", "report", "numbers"])
    labelling.add_argument("--noise", nargs="*", default=[], help="for truth: the keys of the noise picked by hand")
    labelling.add_argument("--again", action="store_true", help="send again the items whose batch ended without an answer for them")
    labelling.add_argument("--new", action="store_true", help="for check: draw a new check set, after the questions or bars changed")


def _insights(commands):
    """Step 3: the day's run, its simulations and questions to past runs, the AI team and contributors."""
    running = commands.add_parser("day", help="one live run of step 3: a session of the lead agent, followed to its brief")
    running.add_argument("--at", type=datetime.fromisoformat, help="T, in UTC, such as 2026-12-01T13:00. Without it, now")
    running.add_argument("--timer", action="store_true", help="started by the timer: runs only when the day's run is due")
    simulating = commands.add_parser("simulate", help="run step 3 for each day of a past period, as if it had been running")
    simulating.add_argument("start", nargs="?", type=date.fromisoformat, help="the first day, YYYY-MM-DD")
    simulating.add_argument("end", nargs="?", type=date.fromisoformat, help="the last day, YYYY-MM-DD")
    simulating.add_argument("--resume", type=int, help="go on with this simulation from its first day not finished")
    simulating.add_argument("--serve", action="store_true",
                            help="run the simulations asked from the page, one day at a time, until stopped")
    simulating.add_argument("--lock", type=Path, default=day.LOCK_FILE,
                            help="the lock of the agents to run, as ant apply --lock-file wrote it. Without it, main's")
    rereading = commands.add_parser(
        "reread", help="the analyst reads a thread again as a past run had it, at its T, and prints what it wrote. It stores nothing")
    rereading.add_argument("run", type=int, help="the run's number")
    rereading.add_argument("thread", type=int, help="the thread's number")
    rereading.add_argument("--lock", type=Path, default=day.LOCK_FILE,
                           help="the lock of the agents to run, as ant apply --lock-file wrote it. Without it, main's")
    rereading.add_argument("--question", default=day.QUESTION, help="what the analyst is asked")
    asking = commands.add_parser("ask", help="answer one tool call as a past run of step 3 would have, at its T. It writes nothing")
    asking.add_argument("run", type=int, help="the run's number")
    asking.add_argument("tool", help="query, read_item, screen, search_filings, read_filing or write_reading")
    asking.add_argument("input", type=json.loads, help="the tool's input, as JSON")
    teaming = commands.add_parser(
        "ai-team", help="the AI team's session on a finished run of the day, or on each finished day of a simulation")
    teaming.add_argument("run", nargs="?", type=int, help="the run's number")
    teaming.add_argument("--simulation", type=int, help="each finished day of this simulation, in order, not done yet")
    teaming.add_argument("--timer", action="store_true", help="started by the timer: after today's live run, when due")
    teaming.add_argument("--alerts", action="store_true", help="print every AI team alert as a CSV for a person to judge")
    watching = commands.add_parser(
        "register-agent", help="the register agent's session on a finished run of the day, or on each finished day of"
                               " a simulation: it proposes changes to the register, which a person accepts or refuses")
    watching.add_argument("run", nargs="?", type=int, help="the run's number")
    watching.add_argument("--simulation", type=int, help="each finished day of this simulation, in order, not done yet")
    watching.add_argument("--timer", action="store_true", help="started by the timer: after today's live run, when due")
    scoring = commands.add_parser(
        "contributors", help="each lab's and person's key contributions of a window, with a score for each")
    scoring.add_argument("--at", type=datetime.fromisoformat, help="the end of the window, in UTC")
    scoring.add_argument("--timer", action="store_true",
                         help="started by the timer: a run of all owners, ending now, when contributors_every_days have passed")
    scoring.add_argument("--model", help="the model, in place of the setting contributors_model")
    scoring.add_argument("--only", nargs="*", help="only these owners, as org-<id> or person-<id>")
    scoring.add_argument("--proxy", type=int, help="print the check of a run against the proxy, after its window")
    scoring.add_argument("--until", type=datetime.fromisoformat, help="for --proxy: the end of the time after the window")
    scoring.add_argument("--sample", type=int, help="print a sample of a run's contributions as a CSV for a person to judge")
    scoring.add_argument("--n", type=int, default=20, help="for --sample: how many")


def _ops(commands):
    """Running the system: status, the check, mail, the timer, the settings, the page and marked samples."""
    commands.add_parser("status", help="the version that is running and the open problems")
    checking = commands.add_parser("check", help="read this environment and say what is wrong. It changes nothing")
    checking.add_argument("--commit", required=True, help="the commit that was pushed or shipped")
    mailing = commands.add_parser("mail", help="print the email of a brief's alerts for the server to send: the run, the subject, then the body. Nothing when there is none")
    sending = mailing.add_mutually_exclusive_group(required=True)
    sending.add_argument("--after", type=int, help="the newest live run after this one whose brief has an alert, no older than alert_mail_hours")
    sending.add_argument("--run", type=int, help="this run, of any scope, to try the way an email goes")
    sending.add_argument("--problems-after", type=int,
                         help="the problems still open whose number is above this one, when problem_mail_on")
    mailing.add_argument("--at", type=datetime.fromisoformat, help="now, in UTC. Without it, now")
    commands.add_parser("timer", help="when the systemd timer starts a run, from the settings")
    commands.add_parser("setting", help="print one setting of this environment").add_argument("name")
    commands.add_parser("serve", help="serve the status page, behind the password in STATUS_PASSWORD")
    marking = commands.add_parser("marked", help="the numbers of a sample file a person has marked")
    marking.add_argument("file", type=Path)


def _register(commands):
    """The register after the seed: orgs, people and channels."""
    adding = commands.add_parser("add-org", help="add a lab, an evaluator or a listed company")
    adding.add_argument("name")
    adding.add_argument("kind", help="lab, evaluator or company")
    commands.add_parser("add-person", help="add a person to follow").add_argument("name")
    adding = commands.add_parser("add-channel", help="add a place to fetch, for an org or a person")
    adding.add_argument("owner", help="the name of the org or the person")
    adding.add_argument("connector")
    adding.add_argument("address")
    adding.add_argument("--via", help="for a web channel: feed, sitemap or listing")
    adding.add_argument("--only", nargs="+", help="for a sitemap: the paths that count")
    commands.add_parser("channels", help="list the channels with their numbers")
    commands.add_parser("pause", help="stop polling a channel. Its items stay").add_argument("channel", type=int)
    commands.add_parser("resume", help="poll a paused channel again").add_argument("channel", type=int)
    pathing = commands.add_parser(
        "paths",
        help="set the paths that count for a sitemap channel: a folder such as /news/, or the start of a name"
        " such as /claude-*. Its next poll is a first poll",
    )
    pathing.add_argument("channel", type=int)
    pathing.add_argument("only", nargs="+")
