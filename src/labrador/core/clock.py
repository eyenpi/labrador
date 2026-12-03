"""The time and the waits. Tests put a made-up clock in its place."""

import math
import time
from datetime import datetime, timedelta, timezone


class Clock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def utc_day(time: datetime) -> datetime:
    """The start of the UTC day a time falls in. X counts its money in UTC days."""
    return time.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def waited(earlier: datetime, later: datetime, wait: timedelta, run_every_hours: float) -> bool:
    """Whether a wait has passed between two times, counted in runs of the timer.

    The timer never starts two runs at the same second of the hour, so a wait counted in
    seconds could slip by a run. A wait shorter than a run is one run.
    """
    run_every = timedelta(hours=run_every_hours)

    def timer_run(time):
        return time.timestamp() // run_every.total_seconds()

    return timer_run(later) - timer_run(earlier) >= math.ceil(wait / run_every)
