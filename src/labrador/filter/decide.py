"""The filter's rules: what Jev reads, and the result code decides from its answers.

Models observe, code decides. Jev answers eleven yes-or-no questions about the text, each
with the probability of yes, and the result is arithmetic on those answers here.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from itertools import islice

from psycopg.types.json import Jsonb

from labrador.filter.questions import EFFECTS

# The settings that decide a result. A change to any of them is a new version of the settings.
DECIDING = (
    "off_topic_below", "says_nothing_below", "keep_from", "named_from", "repeat_overlap", "link_repeat_from",
    "repeat_run_words", "repeat_days", "words_to_jev", "prereleases_routine", "apart_by_key",
    "x_reactions_never_repeat", "x_reactions_kept",
)
# How the reason of a reaction kept for the item it quotes begins.
REACTION = "kept: a reaction to item"
# Whether an item is a GitHub release that GitHub marks as a pre-release, from its record.
PRERELEASE = "(key LIKE 'gh:release:%%' AND coalesce((record->>'prerelease')::boolean, false))"
NOTHING_TO_READ = "routine: nothing to read"
COULD_NOT = "kept: could not be filtered"
# How a repeat's reason ends, by how code found it.
BY_TEXT, BY_LINK = "its text", "points to it"


@dataclass(frozen=True)
class Decision:
    result: str
    reason: str
    # The sum of the six effect signs. None when the decision ended before it.
    total: Decimal | None
    # For a repeat, its first item.
    first_item: int | None = None


def _named(names) -> str:
    return ", ".join(name.replace("_", " ") for name in names)


def decide(answers: dict[str, Decimal], settings, repeat: tuple[int, str] | None = None, prerelease=False) -> Decision:
    """The page's decision, in its order. repeat is the first item code found and how: by
    "overlap", a copy, or by "link", which makes a repeat only of an item that mainly points.
    prerelease says the item is a GitHub pre-release, which is routine after the repeats.

    The answers come with two decimals at most, and are added as exact decimals: in floats
    0.7 + 0.6 + 0.7 is less than 2.
    """
    if answers["about_ai"] < Decimal(str(settings.off_topic_below)):
        return Decision("not information", "not information: off topic", None)
    below = Decimal(str(settings.says_nothing_below))
    if answers["states_fact"] < below and answers["pointer_only"] < below:
        named = Decimal(str(settings.named_from))
        why = [name for name in ("joke_or_banter", "promotion") if answers[name] >= named]
        return Decision("not information", f"not information: {_named(why) or 'says nothing'}", None)
    if repeat:
        first, how = repeat
        if how == "overlap":
            return Decision("repeat", f"repeat of item {first}: {BY_TEXT}", None, first)
        if answers["pointer_only"] >= Decimal(str(settings.link_repeat_from)):
            return Decision("repeat", f"repeat of item {first}: {BY_LINK}", None, first)
    total = sum((answers[name] for name in EFFECTS), Decimal(0))
    if prerelease and settings.prereleases_routine:
        return Decision("routine", "routine: a pre-release", total)
    result = "kept" if total >= Decimal(str(settings.keep_from)) else "routine"
    signs = [name for name in EFFECTS if answers[name] >= Decimal(str(settings.named_from))]
    return Decision(result, f"{result}: {_named(signs) or 'no sign'}", total)


def seen_by_jev(item, settings) -> dict | None:
    """What Jev reads: the title, the address and the first words of the text, with their own
    spacing. An item with no text is read by its title. With no title either, there is nothing
    to read, and None says so.

    The cut applies to every text: a page, a model card, a README, the lines a watched page
    changed. An abstract or a post is shorter than the cut.
    """
    title = (item["title"] or "").strip()
    text = (item["text"] or "").strip()
    if not text and not title:
        return None
    seen = {"title": item["title"], "address": item["address"]}
    if text:
        last = next(islice(re.finditer(r"\S+", text), settings.words_to_jev - 1, None), None)
        seen["text"] = text if last is None else text[: last.end()]
    return {"item": seen}


def repeat_of(row) -> tuple[int, str] | None:
    """The repeat a stored result names, as decide takes it: the first item, and how it was found."""
    if not row["first_item_id"]:
        return None
    return row["first_item_id"], "overlap" if row["reason"].endswith(BY_TEXT) else "link"


@dataclass(frozen=True)
class Versions:
    questions: int
    model: str
    settings: dict

    @classmethod
    def of(cls, settings, questions):
        return cls(questions.version, settings.jev_model, {name: getattr(settings, name) for name in DECIDING})

    def picks(self, alias="r") -> tuple[str, tuple]:
        """The SQL that picks a result of these versions, and its parameters."""
        return (f"{alias}.questions = %s AND {alias}.model = %s AND {alias}.settings = %s",
                (self.questions, self.model, Jsonb(self.settings)))

    def answered_alike(self, settings, alias="r") -> tuple[str, tuple]:
        """The SQL that picks a result whose answers serve these versions: the same questions,
        model and words of text, whatever the bars. And its parameters."""
        return (f"{alias}.questions = %s AND {alias}.model = %s AND ({alias}.settings->>'words_to_jev')::int = %s",
                (self.questions, self.model, settings.words_to_jev))


def connector_of(item_id: str) -> str:
    """The SQL for the connector that found an item, the first by name when several did."""
    return f"(SELECT min(c.connector) FROM sighting s JOIN channel c ON c.id = s.channel_id WHERE s.item_id = {item_id})"


