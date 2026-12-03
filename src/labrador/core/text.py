"""Text the program writes for a person: a time, a count, and text from a source made safe for a terminal."""


def when(time) -> str:
    """A time as every report and page writes it, such as 2026-12-01 13:00 UTC. The time is in UTC already."""
    return f"{time:%Y-%m-%d %H:%M} UTC" if time is not None else "no time"


def plural(n: int, word: str) -> str:
    """A count with its word: 1 item, 2 items."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def plain(text: str) -> str:
    """Text from a source may hold control characters, which could drive a terminal. They become spaces."""
    return "".join(c if c.isprintable() else " " for c in text)
