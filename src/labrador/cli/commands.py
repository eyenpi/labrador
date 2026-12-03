"""What each labrador command does. A command returns its exit code, and None means 0.

The database address comes from DATABASE_URL and the settings file from LABRADOR_SETTINGS. Neither
is ever printed, and nor is a key read from the environment.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic

from labrador.core import db, settings
from labrador.core.clock import Clock
from labrador.core.text import plain
from labrador.fetch import deletions, evaluate, press, run as fetch_run
from labrador.filter import labels, run as filter_run
from labrador.insights import ai, contributors, day, simulations
from labrador.ops import mail, marks
from labrador.ops.check import wrong
from labrador.ops.status import report
from labrador.ops.timer import calendar
from labrador.register import agent as register_agent, edit as register
from labrador.register.seed import SeedError, cases, holdings, known, seed
from labrador.web.server import make_server


def _dsn() -> str:
    return os.environ["DATABASE_URL"]


def _settings() -> settings.Settings:
    """The settings of this environment, from the file LABRADOR_SETTINGS names."""
    return settings.load(Path(os.environ["LABRADOR_SETTINGS"]))


def _commit() -> str:
    """The commit this program was built from. The image carries it."""
    return os.environ.get("LABRADOR_COMMIT", "unknown")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _at(given: datetime | None) -> datetime:
    """A time given on the command line, in UTC when it names no zone. Without one, now."""
    if given is None:
        return _now()
    return given.replace(tzinfo=timezone.utc) if given.tzinfo is None else given


def _refused(command: str, why) -> int:
    print(f"{command}: {why}", file=sys.stderr)
    return 1


def _anthropic_key(command: str) -> str | None:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        _refused(command, "there is no ANTHROPIC_API_KEY")
    return key


def _anthropic(command: str) -> anthropic.Anthropic | None:
    """A client of Anthropic's API, or None, said on stderr, when there is no key."""
    key = _anthropic_key(command)
    return anthropic.Anthropic(api_key=key) if key else None


# The tables and the files that fill them.


def _migrate(args):
    dsn = _dsn()
    # The settings are read first. A file this version refuses stops it before the tables
    # change, so the old version still runs on its own tables. The deploy reads them before
    # this too; this holds for every other migrate, such as the copy's into dev.
    try:
        _settings()
    except (KeyError, OSError, ValueError) as error:
        return _refused("migrate", f"the settings can't be used, so nothing was changed: {error}")
    for name in db.migrate(dsn):
        print(f"applied {name}")


def _load(command: str, lines) -> int | None:
    """Fill tables from files: lines(dsn) loads them and says what each holds now. Refused files load nothing."""
    try:
        said = list(lines(_dsn()))
    except SeedError as error:
        return _refused(command, error)
    for line in said:
        print(line)


def _seed(args):
    return _load("seed", lambda dsn: (f"{table}: {rows} rows" for table, rows in seed(dsn, args.folder).items()))


def _cases(args):
    team = "ai" if args.ai else "investment"
    return _load("cases", lambda dsn: (f"{table}: {rows} rows" for table, rows in cases(dsn, args.folder, team).items()))


def _holdings(args):
    return _load("holdings", lambda dsn: (
        f"{fund}, {document} of {as_of}: {positions} positions"
        for (fund, document, as_of), positions in holdings(dsn, args.folder).items()))


def _known(args):
    return _load("known", lambda dsn: [f"known_item: {known(dsn, args.folder)} rows"])


# Step 1.


def _fetch(args):
    dsn = _dsn()
    try:
        ran = fetch_run.run(
            dsn, _settings(), started_by="timer" if args.timer else "person", commit=_commit(), every=args.now,
            only=args.channel, case=args.case, posts=args.post,
            between=[_at(time) for time in args.between] if args.between else None,
        )
    except fetch_run.CantPoll as error:
        return _refused("fetch", error)
    if not ran:
        print("Another run holds the lock. Nothing done.")


def _deletions(args):
    dsn = _dsn()
    # Without X's key there is nothing to watch, as on a server where X was never on.
    if not os.environ.get("X_BEARER_TOKEN"):
        print("deletions: X_BEARER_TOKEN is not set, so there is nothing to watch.")
        return 0
    if not _settings().x_deletions_on:
        print("deletions: x_deletions_on is off, so nothing is watched.")
        return 0
    deletions.serve(dsn, _settings())


def _evaluate(args):
    print(evaluate.report(_dsn(), _settings()))


def _press(args):
    dsn = _dsn()
    if args.measure:
        print(json.dumps(press.measure_index(dsn, _settings(), args.measure), indent=1, default=str))


# Step 2.


def _filter(args):
    dsn = _dsn()
    key = os.environ.get("TYPESAFE_API_KEY")
    if args.case is not None:
        lines, every = filter_run.on_case(dsn, _settings(), args.case, key=key)
        print("\n".join(plain(line) for line in lines))
        return 0 if every else 1
    if not filter_run.run(dsn, _settings(), key=key):
        print("Another run of the filter holds the lock. Nothing done.")


def _label(args):
    dsn, loaded = _dsn(), _settings()
    if args.what == "truth":
        print("\n".join(labels.truth(dsn, args.noise, clock=Clock())))
    elif args.what == "numbers":
        print("\n".join(plain(line) for line in labels.numbers(dsn, loaded)))
    elif args.what == "report":
        print("\n".join(labels.test_report(dsn, loaded) + [""] + labels.bars(dsn, loaded, "tuning")))
    else:
        key = _anthropic_key("label")
        if not key:
            return 1
        # Each line is printed as soon as it is known, so the batch's id is seen before the wait.
        labels.label(
            dsn, loaded, args.what, batches=labels.Batches(key), clock=Clock(), again=args.again, new=args.new,
            say=lambda line: print(plain(line), flush=True),
        )


# Step 3.


def _day_due(dsn, at: datetime, loaded) -> bool:
    """What the timer does each hour before the day's run: open or close the problem of a late brief, then say
    whether the run is due. The problem opens first, so a run that can't start leaves it open."""
    day.brief_problem(dsn, at, loaded)
    return day.due(dsn, at, loaded)


def _day(args):
    dsn, at = _dsn(), _at(args.at)
    if args.timer and not _day_due(dsn, at, _settings()):
        print("The day's run is not due.")
        return 0
    client = _anthropic("day")
    if client is None:
        return 1
    loaded = _settings()
    try:
        run_id = day.run_day(dsn, at, None, loaded, client, day.agents_now(client))
        if args.timer:
            day.brief_problem(dsn, _now(), loaded)
    except (day.Busy, day.RunExists, ValueError) as refused:
        return _refused("day", refused)
    print(f"run {run_id}")


def _simulate(args):
    dsn = _dsn()
    client = _anthropic("simulate")
    if client is None:
        return 1
    loaded = _settings()
    try:
        if args.serve:
            if not loaded.simulations_from_page:
                print("Simulations are not started from the page here.")
                return 0
            simulations.serve(dsn, loaded, client, day.agents_now(client), ai.agents_now())
        elif args.resume is not None:
            print("finished" if day.resume(dsn, args.resume, loaded, client) else "stopped")
        elif args.start and args.end:
            print(f"simulation {day.simulate(dsn, args.start, args.end, loaded, client, day.agents_now(client, args.lock))}")
        else:
            print("simulate: give a start and an end, or --resume and a simulation", file=sys.stderr)
            return 2
    except (day.Busy, day.RunExists, ValueError) as refused:
        return _refused("simulate", refused)


def _reread(args):
    dsn = _dsn()
    client = _anthropic("reread")
    if client is None:
        return 1
    loaded = _settings()
    try:
        got = day.reread(dsn, args.run, args.thread, loaded, client, day.agents_now(client, args.lock), args.question)
    except (day.Busy, day.RunExists, ValueError) as refused:
        return _refused("reread", refused)
    print(json.dumps(got, ensure_ascii=False, indent=1))


def _ask(args):
    dsn = _dsn()
    try:
        answered = day.ask(dsn, args.run, args.tool, args.input, _settings())
    except (day.Busy, ValueError) as refused:
        return _refused("ask", refused)
    print(answered.text)
    return 1 if answered.is_error else 0


def _ai_team(args):
    dsn = _dsn()
    if args.alerts:
        print(marks.write(ai.alerts_sample(dsn)), end="")
        return 0
    loaded = _settings()
    run_id = ai.due(dsn, _now(), loaded) if args.timer else args.run
    if args.timer and run_id is None:
        print("The AI team's session is not due.")
        return 0
    client = _anthropic("ai-team")
    if client is None:
        return 1
    try:
        if args.simulation is not None:
            print("finished" if ai.simulate(dsn, args.simulation, loaded, client, ai.agents_now()) else "stopped")
        elif run_id is not None:
            print(ai.run_ai(dsn, run_id, loaded, client, ai.agents_now()))
        else:
            print("ai-team: give a run, --simulation or --timer", file=sys.stderr)
            return 2
    except (day.Busy, ValueError) as refused:
        return _refused("ai-team", refused)


def _register_agent(args):
    dsn = _dsn()
    loaded = _settings()
    run_id = register_agent.due(dsn, _now(), loaded) if args.timer else args.run
    if args.timer and run_id is None:
        print("The register agent's session is not due.")
        return 0
    client = _anthropic("register-agent")
    if client is None:
        return 1
    try:
        if args.simulation is not None:
            finished = register_agent.simulate(dsn, args.simulation, loaded, client, register_agent.agents_now())
            print("finished" if finished else "stopped")
        elif run_id is not None:
            print(register_agent.run_register(dsn, run_id, loaded, client, register_agent.agents_now()))
        else:
            print("register-agent: give a run, --simulation or --timer", file=sys.stderr)
            return 2
    except (day.Busy, ValueError) as refused:
        return _refused("register-agent", refused)


def _contributors(args):
    dsn = _dsn()
    if args.sample is not None:
        print(marks.write(contributors.sample(dsn, args.sample, args.n, seed=args.sample)), end="")
    elif args.proxy is not None:
        _contributors_proxy(dsn, args.proxy, args.until)
    elif args.timer and not contributors.due(dsn, _now(), _settings()):
        print("Contributors are not due.")
    else:
        return _contributors_run(dsn, args)


def _contributors_proxy(dsn, run_id: int, until: datetime | None):
    """The check of a run against the proxy, up to until, or by default contributors_proxy_days after its window."""
    loaded = _settings()
    if until is None:
        until = contributors.window_end(dsn, run_id) + timedelta(days=loaded.contributors_proxy_days)
    else:
        until = _at(until)
    echoes = contributors.proxy(dsn, run_id, until)
    print(json.dumps(contributors.proxy_numbers(echoes), indent=1))


def _contributors_run(dsn, args):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not (args.at or args.timer):
        print("contributors: give --at or --timer, with ANTHROPIC_API_KEY set", file=sys.stderr)
        return 1
    run_id = contributors.run(dsn, _at(args.at), _settings(), labels.Batches(key), model=args.model, only=args.only)
    print(contributors.summary(dsn, run_id))


# Running the system.


def _status(args):
    print(report(_dsn(), _settings(), commit=_commit(), now=_now()))


def _check(args):
    dsn, loaded, commit = _dsn(), _settings(), _commit()
    # The open problems are printed either way.
    now = _now()
    print(report(dsn, loaded, commit=commit, now=now))
    reasons = wrong(dsn, loaded, running=commit, expected=args.commit, now=now)
    for reason in reasons:
        print(f"check: {reason}")
    print("check: failed" if reasons else "check: passed")
    return 1 if reasons else 0


def _mail(args):
    dsn = _dsn()
    if args.problems_after is not None:
        print(mail.problems_text(dsn, _settings(), after=args.problems_after), end="")
    else:
        print(mail.text(dsn, _settings(), after=args.after, run=args.run, now=_at(args.at)), end="")


def _serve(args):
    dsn, loaded = _dsn(), _settings()
    make_server(
        dsn, loaded, commit=_commit(), password=os.environ.get("STATUS_PASSWORD", ""), port=loaded.status_port, now=_now,
    ).serve_forever()


def _timer(args):
    print(calendar(_settings()))


def _setting(args):
    loaded = _settings()
    if args.name not in type(loaded).model_fields:
        return _refused("setting", f"there is no setting named {args.name}")
    print(getattr(loaded, args.name))


def _marked(args):
    # A marked file is read on a person's own machine, with no database.
    print("\n".join(marks.numbers(args.file)))


# The register after the seed.


def _change_register(args):
    """Add to the register or change it. A row that does not fit is refused, with the reason."""
    dsn = _dsn()
    try:
        if args.command == "add-org":
            print(f"org {register.add_org(dsn, args.name, args.kind)}")
        elif args.command == "add-person":
            print(f"person {register.add_person(dsn, args.name)}")
        elif args.command == "add-channel":
            print(f"channel {register.add_channel(dsn, args.owner, args.connector, args.address, args.via, args.only)}")
        elif args.command == "pause":
            register.pause(dsn, args.channel)
        elif args.command == "resume":
            register.resume(dsn, args.channel)
        else:
            register.paths(dsn, args.channel, args.only)
    except register.RegisterError as error:
        return _refused(args.command, error)


def _channels(args):
    print("\n".join(register.channels(_dsn())))


COMMANDS = {
    "migrate": _migrate,
    "seed": _seed,
    "cases": _cases,
    "holdings": _holdings,
    "known": _known,
    "fetch": _fetch,
    "deletions": _deletions,
    "evaluate": _evaluate,
    "press": _press,
    "filter": _filter,
    "label": _label,
    "day": _day,
    "simulate": _simulate,
    "reread": _reread,
    "ask": _ask,
    "ai-team": _ai_team,
    "register-agent": _register_agent,
    "contributors": _contributors,
    "status": _status,
    "check": _check,
    "mail": _mail,
    "serve": _serve,
    "timer": _timer,
    "setting": _setting,
    "marked": _marked,
    "add-org": _change_register,
    "add-person": _change_register,
    "add-channel": _change_register,
    "pause": _change_register,
    "resume": _change_register,
    "paths": _change_register,
    "channels": _channels,
}
