"""The time and the waits. Tests put a made-up clock in its place."""

import time
from datetime import datetime, timezone


class Clock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def utc_day(time: datetime) -> datetime:
    """The start of the UTC day a time falls in. X counts its money in UTC days."""
    return time.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
