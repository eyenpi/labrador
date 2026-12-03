"""The eleven questions Jev is asked about each item, read from questions.toml."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

from typesafe_sdk import Noul, NoulCriteria

FILE = Path(__file__).with_name("questions.toml")

# The names of the page, in its order. Is it information, then could it have an effect.
NAMES = [
    "states_fact", "about_ai", "joke_or_banter", "promotion", "pointer_only",
    "done", "first_hand", "measured", "names_others", "changes_terms", "unplanned",
]
EFFECTS = NAMES[5:]


@dataclass(frozen=True)
class Questions:
    version: int
    # By name, as they are sent. Each points Jev at the item in the request.
    asked: dict[str, Noul]


def load(path: Path = FILE) -> Questions:
    spec = tomllib.loads(path.read_text())
    if not isinstance(spec.get("version"), int):
        raise ValueError(f"{path} has no whole version number")
    names = [q["name"] for q in spec.get("question", [])]
    if names != NAMES:
        raise ValueError(f"{path} asks {names}, and the filter decides on {NAMES}")
    return Questions(
        version=spec["version"],
        asked={
            q["name"]: Noul(
                instructions={"question": q["question"], "inspect": "`item`"},
                criteria=NoulCriteria(
                    true={"what": q["yes"], "examples": q["yes_examples"]},
                    false={"what": q["no"], "examples": q["no_examples"]},
                ),
            )
            for q in spec["question"]
        },
    )
