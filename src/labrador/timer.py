"""When the systemd timer starts a run."""


def calendar(settings) -> str:
    """The timer's OnCalendar line for the setting run_every_hours.

    The timer keeps even gaps only when the time divides an hour or a day,
    so any other time is refused.
    """
    minutes = settings.run_every_hours * 60
    if minutes < 1 or minutes != int(minutes):
        raise ValueError(f"run_every_hours = {settings.run_every_hours} is not a whole number of minutes")
    minutes = int(minutes)
    if minutes < 60:
        if 60 % minutes:
            raise ValueError(f"run_every_hours = {settings.run_every_hours} does not divide an hour")
        return f"*-*-* *:00/{minutes}:00"
    hours, rest = divmod(minutes, 60)
    if rest or 24 % hours:
        raise ValueError(f"run_every_hours = {settings.run_every_hours} does not divide a day")
    # systemd refuses a step as long as the day itself.
    return "*-*-* 00:00:00" if hours == 24 else f"*-*-* 00/{hours}:00:00"
