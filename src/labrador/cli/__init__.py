"""The labrador command: its arguments are in parser.py, and what each command does in commands.py."""

import logging
import sys

from labrador.cli.commands import COMMANDS
from labrador.cli.parser import parser


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    _log_to_stdout()
    return COMMANDS[args.command](args) or 0


def _log_to_stdout():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    # httpx logs every request at INFO. The polls' own lines are enough.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # The same for TypeSafe's library and the HTTP library under it. The filter logs one line a run.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("typesafe_sdk").setLevel(logging.WARNING)
