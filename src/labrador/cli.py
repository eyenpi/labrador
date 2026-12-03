"""The labrador command.

The database address comes from DATABASE_URL and the settings file from
LABRADOR_SETTINGS. Neither is ever printed.
"""

import argparse
import logging
import json
import os
import sys
from pathlib import Path

from datetime import date, datetime, timedelta, timezone

import anthropic
import psycopg

from labrador.insights import ai, contributors, day
from labrador.core import db, settings
from labrador.fetch import deletions, evaluate
from labrador.ops import mail, marks
from labrador.filter import run as filter_run
from labrador.filter import labels
from labrador.core.clock import Clock
from labrador.register import edit as register
from labrador.ops.check import wrong
from labrador.fetch.run import CantPoll, run
from labrador.register.seed import SeedError, cases, holdings, known, seed
from labrador.ops.status import plain, report
from labrador.web.server import make_server
from labrador.ops.timer import calendar


def _settings():
    """The settings of this environment, from the file LABRADOR_SETTINGS names."""
    return settings.load(Path(os.environ["LABRADOR_SETTINGS"]))


def _at(args) -> datetime:
    """T of the day's run: the time given, in UTC when it names no zone, or now."""
    if args.at is None:
        return datetime.now(timezone.utc)
    return args.at.replace(tzinfo=timezone.utc) if args.at.tzinfo is None else args.at


def _due(dsn, at: datetime, settings) -> bool:
    """What the timer does each hour before the day's run: open or close the problem of a late brief, then say
    whether the run is due. The problem opens first, so a run that can't start leaves it open."""
    day.brief_problem(dsn, at, settings)
    return day.due(dsn, at, settings)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="labrador")
    commands = parser.add_subparsers(dest="command", required=True)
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
    filtering = commands.add_parser(
        "filter", help="one run of the filter: every item with no result under the current versions, oldest first"
    )
    filtering.add_argument(
        "--case",
        type=int,
        help="the filter on a case, by its number: its items only, from Jev's stored answers. It prints each"
        " item's result and whether every event of the case was kept, and writes nothing for the case",
    )
    how.add_argument(
        "--post",
        nargs="+",
        help="look posts on X up by their addresses, each through the X channel of its account, paid from the"
        " budget for first polls. What it stores is marked as found on a first poll, and the channels are left as"
        " they were",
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
                            help="the lock of the agents to run, such as trials/claude-lock.json. Without it, main's")
    rereading = commands.add_parser(
        "reread", help="the analyst reads a thread again as a past run had it, at its T, and prints what it wrote. It stores nothing")
    rereading.add_argument("run", type=int, help="the run's number")
    rereading.add_argument("thread", type=int, help="the thread's number")
    rereading.add_argument("--lock", type=Path, default=day.LOCK_FILE,
                           help="the lock of the agents to run, such as trials/claude-lock.json. Without it, main's")
    rereading.add_argument("--question", default=day.QUESTION, help="what the analyst is asked")
    teaming = commands.add_parser(
        "ai-team", help="the AI team's session on a finished run of the day, or on each finished day of a simulation")
    teaming.add_argument("run", nargs="?", type=int, help="the run's number")
    teaming.add_argument("--simulation", type=int, help="each finished day of this simulation, in order, not done yet")
    teaming.add_argument("--timer", action="store_true", help="started by the timer: after today's live run, when due")
    teaming.add_argument("--alerts", action="store_true", help="print every AI team alert as a CSV for a person to judge")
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
    pressing = commands.add_parser("press", help="the press, through GDELT's index of articles")
    pressing.add_argument("--measure", type=date.fromisoformat, help="read a day of the index and count what it keeps. It stores nothing")
    marking = commands.add_parser("marked", help="the numbers of a sample file a person has marked")
    marking.add_argument("file", type=Path)
    asking = commands.add_parser("ask", help="answer one tool call as a past run of step 3 would have, at its T. It writes nothing")
    asking.add_argument("run", type=int, help="the run's number")
    asking.add_argument("tool", help="query, read_item, screen, search_filings, read_filing or write_reading")
    asking.add_argument("input", type=json.loads, help="the tool's input, as JSON")
    mailing = commands.add_parser("mail", help="print the email of a brief's alerts for the server to send: the run, the subject, then the body. Nothing when there is none")
    sending = mailing.add_mutually_exclusive_group(required=True)
    sending.add_argument("--after", type=int, help="the newest live run after this one whose brief has an alert, no older than alert_mail_hours")
    sending.add_argument("--run", type=int, help="this run, of any scope, to try the way an email goes")
    sending.add_argument("--problems-after", type=int,
                         help="the problems still open whose number is above this one, when problem_mail_on")
    mailing.add_argument("--at", type=datetime.fromisoformat, help="now, in UTC. Without it, now")
    commands.add_parser("status", help="the version that is running and the open problems")
    commands.add_parser("evaluate", help="print the numbers of the evaluation. It reads the feeds now and changes nothing")
    commands.add_parser("timer", help="when the systemd timer starts a run, from the settings")
    commands.add_parser("setting", help="print one setting of this environment").add_argument("name")
    commands.add_parser("serve", help="serve the status page, behind the password in STATUS_PASSWORD")
    commands.add_parser(
        "deletions",
        help="keep X's stream of deleted posts open and remove each one we hold. It runs until stopped",
    )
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
    checking = commands.add_parser("check", help="read this environment and say what is wrong. It changes nothing")
    checking.add_argument("--commit", required=True, help="the commit that was pushed or shipped")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    # httpx logs every request at INFO. The polls' own lines are enough.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # The same for TypeSafe's library and the HTTP library under it. The filter logs one line a run.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("typesafe_sdk").setLevel(logging.WARNING)
    if args.command == "marked":
        # A marked file is read on a person's own machine, with no database.
        print("\n".join(marks.numbers(args.file)))
        return 0
    if args.command == "timer":
        print(calendar(_settings()))
        return 0
    if args.command == "setting":
        loaded = _settings()
        if args.name not in type(loaded).model_fields:
            print(f"setting: there is no setting named {args.name}", file=sys.stderr)
            return 1
        print(getattr(loaded, args.name))
        return 0
    dsn = os.environ["DATABASE_URL"]
    # The commit this program was built from. The image carries it.
    commit = os.environ.get("LABRADOR_COMMIT", "unknown")

    if args.command in ("add-org", "add-person", "add-channel", "pause", "resume", "paths"):
        try:
            if args.command == "add-org":
                print(f"org {register.add_org(dsn, args.name, args.kind)}")
            elif args.command == "add-person":
                print(f"person {register.add_person(dsn, args.name)}")
            elif args.command == "add-channel":
                added = register.add_channel(dsn, args.owner, args.connector, args.address, args.via, args.only)
                print(f"channel {added}")
            elif args.command == "pause":
                register.pause(dsn, args.channel)
            elif args.command == "paths":
                register.paths(dsn, args.channel, args.only)
            else:
                register.resume(dsn, args.channel)
        except register.RegisterError as error:
            print(f"{args.command}: {error}", file=sys.stderr)
            return 1
    elif args.command == "channels":
        print("\n".join(register.channels(dsn)))
    elif args.command == "migrate":
        # The settings are read first. A file this version refuses stops it before the tables
        # change, so the old version still runs on its own tables. The deploy reads them before
        # this too; this holds for every other migrate, such as the copy's into dev.
        try:
            _settings()
        except (KeyError, OSError, ValueError) as error:
            print(f"migrate: the settings can't be used, so nothing was changed: {error}", file=sys.stderr)
            return 1
        for name in db.migrate(dsn):
            print(f"applied {name}")
    elif args.command == "seed":
        try:
            for table, rows in seed(dsn, args.folder).items():
                print(f"{table}: {rows} rows")
        except SeedError as error:
            print(f"seed: {error}", file=sys.stderr)
            return 1
    elif args.command == "cases":
        try:
            for table, rows in cases(dsn, args.folder, "ai" if args.ai else "investment").items():
                print(f"{table}: {rows} rows")
        except SeedError as error:
            print(f"cases: {error}", file=sys.stderr)
            return 1
    elif args.command == "holdings":
        try:
            for (fund, document, as_of), positions in holdings(dsn, args.folder).items():
                print(f"{fund}, {document} of {as_of}: {positions} positions")
        except SeedError as error:
            print(f"holdings: {error}", file=sys.stderr)
            return 1
    elif args.command == "known":
        try:
            print(f"known_item: {known(dsn, args.folder)} rows")
        except SeedError as error:
            print(f"known: {error}", file=sys.stderr)
            return 1
    elif args.command == "fetch":
        started_by = "timer" if args.timer else "person"
        try:
            ran = run(
                dsn, _settings(), started_by=started_by, commit=commit, every=args.now, only=args.channel, case=args.case,
                posts=args.post, between=[t.replace(tzinfo=t.tzinfo or timezone.utc) for t in args.between]
                if args.between else None,
            )
        except CantPoll as error:
            print(f"fetch: {error}", file=sys.stderr)
            return 1
        if not ran:
            print("Another run holds the lock. Nothing done.")
    elif args.command == "label":
        loaded = _settings()
        if args.what == "truth":
            print("\n".join(labels.truth(dsn, args.noise, clock=Clock())))
        elif args.what == "numbers":
            print("\n".join(plain(line) for line in labels.numbers(dsn, loaded)))
        elif args.what == "report":
            print("\n".join(labels.test_report(dsn, loaded) + [""] + labels.bars(dsn, loaded, "tuning")))
        else:
            # The key is read from the environment and handed on, never printed.
            key = os.environ.get("ANTHROPIC_API_KEY")
            if not key:
                print("label: there is no ANTHROPIC_API_KEY", file=sys.stderr)
                return 1
            # Each line is printed as soon as it is known, so the batch's id is seen before the wait.
            labels.label(
                dsn, loaded, args.what, batches=labels.Batches(key), clock=Clock(), again=args.again, new=args.new,
                say=lambda line: print(plain(line), flush=True),
            )
    elif args.command == "filter":
        # The key is read from the environment and handed on, never printed.
        key = os.environ.get("TYPESAFE_API_KEY")
        if args.case is not None:
            lines, every = filter_run.on_case(dsn, _settings(), args.case, key=key)
            print("\n".join(plain(line) for line in lines))
            return 0 if every else 1
        if not filter_run.run(dsn, _settings(), key=key):
            print("Another run of the filter holds the lock. Nothing done.")
    elif args.command == "mail":
        if args.problems_after is not None:
            print(mail.problems_text(dsn, _settings(), after=args.problems_after), end="")
        else:
            print(mail.text(dsn, _settings(), after=args.after, run=args.run, now=_at(args)), end="")
    elif args.command == "check":
        loaded = _settings()
        # The open problems are printed either way.
        now = datetime.now(timezone.utc)
        print(report(dsn, loaded, commit=commit, now=now))
        reasons = wrong(dsn, loaded, running=commit, expected=args.commit, now=now)
        for reason in reasons:
            print(f"check: {reason}")
        print("check: failed" if reasons else "check: passed")
        return 1 if reasons else 0
    elif args.command == "serve":
        loaded = _settings()
        make_server(
            dsn,
            loaded,
            commit=commit,
            password=os.environ.get("STATUS_PASSWORD", ""),
            port=loaded.status_port,
            now=lambda: datetime.now(timezone.utc),
        ).serve_forever()
    elif args.command == "deletions":
        # Without X's key there is nothing to watch, as on a server where X was never on.
        if not os.environ.get("X_BEARER_TOKEN"):
            print("deletions: X_BEARER_TOKEN is not set, so there is nothing to watch.")
            return 0
        if not _settings().x_deletions_on:
            print("deletions: x_deletions_on is off, so nothing is watched.")
            return 0
        deletions.serve(dsn, _settings())
    elif args.command == "evaluate":
        print(evaluate.report(dsn, _settings()))
    elif args.command == "day" and args.timer and not _due(dsn, _at(args), _settings()):
        print("The day's run is not due.")
    elif args.command in ("day", "simulate", "reread"):
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            print(f"{args.command}: there is no ANTHROPIC_API_KEY", file=sys.stderr)
            return 1
        loaded = _settings()
        client = anthropic.Anthropic(api_key=key)
        try:
            if args.command == "reread":
                got = day.reread(dsn, args.run, args.thread, loaded, client, day.agents_now(client, args.lock), args.question)
                print(json.dumps(got, ensure_ascii=False, indent=1))
            elif args.command == "day":
                run_id = day.run_day(dsn, _at(args), None, loaded, client, day.agents_now(client))
                if args.timer:
                    day.brief_problem(dsn, datetime.now(timezone.utc), loaded)
                print(f"run {run_id}")
            elif args.serve:
                if not loaded.simulations_from_page:
                    print("Simulations are not started from the page here.")
                    return 0
                from labrador.insights import simulations
                simulations.serve(dsn, loaded, client, day.agents_now(client), ai.agents_now())
            elif args.resume is not None:
                print("finished" if day.resume(dsn, args.resume, loaded, client) else "stopped")
            elif args.start and args.end:
                print(f"simulation {day.simulate(dsn, args.start, args.end, loaded, client, day.agents_now(client, args.lock))}")
            else:
                print("simulate: give a start and an end, or --resume and a simulation", file=sys.stderr)
                return 2
        except (day.Busy, day.RunExists, ValueError) as refused:
            print(f"{args.command}: {refused}", file=sys.stderr)
            return 1
    elif args.command == "press" and args.measure:
        from labrador.fetch import press
        from labrador.fetch.http import Fetcher
        loaded = _settings()
        fetcher = Fetcher(loaded, Clock())
        with psycopg.connect(dsn) as conn:
            watch = press.watchlist(conn)
        found = press.measure(args.measure, lambda a: fetcher.get(a, hosts={"data.gdeltproject.org"}, zipped=True).body, watch)
        found["watchlist"] = len(watch)
        print(json.dumps(found, indent=1, default=str))
    elif args.command == "ai-team" and args.alerts:
        print(marks.write(ai.alerts_sample(dsn)), end="")
    elif args.command == "contributors" and args.sample is not None:
        print(marks.write(contributors.sample(dsn, args.sample, args.n, seed=args.sample)), end="")
    elif args.command == "contributors" and args.proxy is not None:
        loaded = _settings()
        with psycopg.connect(dsn) as conn:
            at = conn.execute("SELECT at FROM contributor_run WHERE id = %s", (args.proxy,)).fetchone()[0]
        until = _at(argparse.Namespace(at=args.until)) if args.until else at + timedelta(days=loaded.contributors_proxy_days)
        echoes = contributors.proxy(dsn, args.proxy, until)
        print(json.dumps(contributors.proxy_numbers(echoes), indent=1))
    elif args.command == "contributors" and args.timer and not contributors.due(
            dsn, datetime.now(timezone.utc), _settings()):
        print("Contributors are not due.")
    elif args.command == "contributors":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key or not (args.at or args.timer):
            print("contributors: give --at or --timer, with ANTHROPIC_API_KEY set", file=sys.stderr)
            return 1
        loaded = _settings()
        run_id = contributors.run(dsn, _at(args), loaded, labels.Batches(key), model=args.model, only=args.only)
        with psycopg.connect(dsn) as conn:
            row = conn.execute("SELECT cost, refused, (SELECT count(*) FROM contribution WHERE run_id = r.id),"
                               " (SELECT count(*) FROM contributor WHERE run_id = r.id) FROM contributor_run r WHERE id = %s",
                               (run_id,)).fetchone()
        print(f"run {run_id}: {row[3]} owners, {row[2]} contributions, {row[1]} refused for their quotes, ${row[0]}")
    elif args.command == "ai-team":
        loaded = _settings()
        run_id = ai.due(dsn, datetime.now(timezone.utc), loaded) if args.timer else args.run
        if args.timer and run_id is None:
            print("The AI team's session is not due.")
            return 0
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            print("ai-team: there is no ANTHROPIC_API_KEY", file=sys.stderr)
            return 1
        client = anthropic.Anthropic(api_key=key)
        try:
            if args.simulation is not None:
                print("finished" if ai.simulate(dsn, args.simulation, loaded, client, ai.agents_now()) else "stopped")
            elif run_id is not None:
                print(ai.run_ai(dsn, run_id, loaded, client, ai.agents_now()))
            else:
                print("ai-team: give a run, --simulation or --timer", file=sys.stderr)
                return 2
        except (day.Busy, ValueError) as refused:
            print(f"ai-team: {refused}", file=sys.stderr)
            return 1
    elif args.command == "ask":
        try:
            answered = day.ask(dsn, args.run, args.tool, args.input, _settings())
        except (day.Busy, ValueError) as refused:
            print(f"ask: {refused}", file=sys.stderr)
            return 1
        print(answered.text)
        return 1 if answered.is_error else 0
    elif args.command == "status":
        print(report(dsn, _settings(), commit=commit, now=datetime.now(timezone.utc)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
