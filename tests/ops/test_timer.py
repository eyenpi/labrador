"""How often the timer starts a run is a setting. The program turns it into the timer's own words."""

import pytest

from labrador.core.settings import Settings
from labrador.ops.timer import calendar

# systemd's calendar form: a step after a slash, counted from the value before it.
# Each line here was accepted by systemd-analyze calendar on Amazon Linux 2023.
# It refuses a step of 24 hours, so once a day is written with no step.
CASES = {
    1: "*-*-* 00/1:00:00",
    2: "*-*-* 00/2:00:00",
    6: "*-*-* 00/6:00:00",
    24: "*-*-* 00:00:00",
    0.5: "*-*-* *:00/30:00",
    0.25: "*-*-* *:00/15:00",
}


@pytest.mark.parametrize("hours", CASES)
def test_the_timer_fires_as_often_as_the_setting_says(hours):
    # A run is late only after the next one should have started, so the limit goes up with the interval.
    assert calendar(Settings(run_every_hours=hours, late_run_hours=hours * 2)) == CASES[hours]


@pytest.mark.parametrize("hours", [1.5, 0, 0.001, 36])
def test_a_time_the_timer_can_not_keep_is_refused(hours):
    with pytest.raises(ValueError):
        # The settings themselves are in order, so it is the timer that refuses.
        calendar(Settings(run_every_hours=hours, late_run_hours=hours + 1))
