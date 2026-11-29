"""The labrador command.

The database address comes from DATABASE_URL and the settings file from
LABRADOR_SETTINGS. Neither is ever printed.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from labrador import db, settings
from labrador.run import run
from labrador.seed import SeedError, seed
from labrador.status import report
from labrador.timer import calendar


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="labrador")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply the migration files that have not been applied")
    seeding = commands.add_parser("seed", help="fill org, person, affiliation and channel, once")
    seeding.add_argument("folder", type=Path, help="the folder with the four seed files")
    fetching = commands.add_parser("fetch", help="one run: poll every channel that is due")
    fetching.add_argument("--timer", action="store_true", help="the run was started by the timer, not by a person")
    commands.add_parser("status", help="the version that is running and the open problems")
    commands.add_parser("timer", help="when the systemd timer starts a run, from the settings")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    # httpx logs every request at INFO. The polls' own lines are enough.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.command == "timer":
        print(calendar(settings.load(Path(os.environ["LABRADOR_SETTINGS"]))))
        return 0
    dsn = os.environ["DATABASE_URL"]

    if args.command == "migrate":
        for name in db.migrate(dsn):
            print(f"applied {name}")
    elif args.command == "seed":
        try:
            for table, rows in seed(dsn, args.folder).items():
                print(f"{table}: {rows} rows")
        except SeedError as error:
            print(f"seed: {error}", file=sys.stderr)
            return 1
    elif args.command == "fetch":
        ran = run(
            dsn,
            settings.load(Path(os.environ["LABRADOR_SETTINGS"])),
            started_by="timer" if args.timer else "person",
            commit=os.environ.get("LABRADOR_COMMIT", "unknown"),
        )
        if not ran:
            print("Another run holds the lock. Nothing done.")
    elif args.command == "status":
        print(
            report(
                dsn,
                settings.load(Path(os.environ["LABRADOR_SETTINGS"])),
                commit=os.environ.get("LABRADOR_COMMIT", "unknown"),
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
