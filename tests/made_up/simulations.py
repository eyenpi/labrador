"""Made-up settings and sessions for the simulations asked from the page."""

from datetime import datetime, timezone

from labrador.core.settings import Settings
from tests.made_up.session import BRIEF, call, client, idle

# As on dev, which runs the simulations: its live run is off.
ON = Settings(simulations_from_page=True, day_run_hour=13, day_run_on=False)
NOW = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)


def days_of(n):
    """The scripts of n simulated days: each day the investment team's session, then the AI team's."""
    script = []
    for d in range(n):
        script += [call(100 + 2 * d, "write_brief", BRIEF), idle(100 + 2 * d, "end_turn"),
                   call(101 + 2 * d, "write_brief", BRIEF), idle(101 + 2 * d, "end_turn")]
    return client(script)
