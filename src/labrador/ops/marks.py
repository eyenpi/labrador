"""Samples a person judges in a private file, outside the repository, and the numbers once they are marked.

A file is a CSV with one row per thing judged and an empty column for the person to fill with yes or no: key for a
contribution (is it one of the owner's key contributions?), useful for an alert (would the reader want it?)."""

import csv
import io
from pathlib import Path


def write(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]) if rows else ["empty"])
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def numbers(path: Path) -> list[str]:
    """What the marks say. For contributions: the share judged key, overall and in the upper and lower half of
    scores. For alerts: precision, the share judged useful. Each with its counts, and the rows not yet marked."""
    rows = list(csv.DictReader(path.read_text().splitlines()))
    column = "key" if rows and "key" in rows[0] else "useful"
    marked = [r for r in rows if r[column].strip().lower() in ("yes", "no")]
    yes = lambda part: sum(1 for r in part if r[column].strip().lower() == "yes")  # noqa: E731
    lines = [f"{len(marked)} of {len(rows)} rows marked."]
    if not marked:
        return lines + ["Nothing to count yet."]
    if column == "useful":
        return lines + [f"Precision of the alerts: {yes(marked)} useful of {len(marked)} ({yes(marked) / len(marked):.0%})."]
    by_score = sorted(marked, key=lambda r: float(r["score"]))
    low, high = by_score[: len(by_score) // 2], by_score[len(by_score) // 2:]
    return lines + [
        f"Judged key: {yes(marked)} of {len(marked)}.",
        f"Upper half of scores: {yes(high)} of {len(high)} key. Lower half: {yes(low)} of {len(low)} key.",
    ]
