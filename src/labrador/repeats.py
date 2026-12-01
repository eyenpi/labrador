"""Repeats: whether an item repeats one we hold. Code works it out before Jev is asked.

An item repeats an earlier one when more than a share of its five-word runs (the setting
repeat_overlap) appear in an item from the days before it (repeat_days). A text too short
for a run is compared whole, together with its title, so that two releases that both say
"Bug fixes." are not repeats. An item that links to an earlier one may be its repeat: it is
when Jev says the item mainly points, which the decision reads.

Earlier means by the item's time, and by its number when two times are the same. Of two
items that repeat each other, the one published first is the first item, so a link to a
later item makes no repeat: an old page that gains a link to the next launch is not a
repeat of that launch. A repeat of a repeat names the first item of the chain, as far as
code knows it: a link is followed only once the item's result says it is a repeat.
"""

import bisect
import re
from datetime import timedelta

from labrador.keys import forms, item_key

URL = re.compile(r"https?://[^\s<>\"'`)\]]+")


def links(item) -> set[str]:
    """The keys of what an item links to: the links in its text, and for a post on X the full
    links X gives in its record, since the text holds only X's short ones.

    The raw page of a web article is not read: beyond the article's own text, which holds its
    links, a page links to the site's other pages in its menus and lists."""
    found = set(URL.findall(item["text"] or ""))
    data = (item["record"] or {}).get("data") if item["key"].startswith("x:post:") else None
    entities = data.get("entities") if isinstance(data, dict) else None
    urls = entities.get("urls") if isinstance(entities, dict) else None
    for url in urls if isinstance(urls, list) else []:
        # A record keeps what X sent. A link in a shape we do not know is left out, and stops nothing.
        if isinstance(url, dict):
            found.add(str(url.get("unwound_url") or url.get("expanded_url") or ""))
    keys = set()
    for address in found:
        address = address.rstrip(".,;:!?")
        if not address:
            continue
        try:
            keys.update(forms(item_key(address)))
        except ValueError:
            # An address no parser can read points to nothing we hold.
            continue
    return keys


def _words(text) -> list[str]:
    return (text or "").lower().split()


def _runs(words: list[str], n: int) -> set[int] | None:
    """The item's runs of n words, or None when its text is too short for one."""
    if len(words) < n:
        return None
    return {hash(tuple(words[i : i + n])) for i in range(len(words) - n + 1)}


def first_items(todo, items: dict, settings) -> dict[int, tuple[int, str]]:
    """For each item in todo that is or may be a repeat, its first item and how it was found:
    "overlap" for a copy, which is a repeat, and "link" for a link, which may be one.

    items holds every item that may be a first item, todo's among them, each with id, key,
    text, record, when (its time), and first_item: the first item its stored result names,
    or None. An item whose text is not given takes part through its links only.
    """
    order = sorted(items.values(), key=lambda i: (i["when"], i["id"]))
    places = [(i["when"], i["id"]) for i in order]
    by_key = {}
    for i in order:
        for form in forms(i["key"]):
            by_key.setdefault(form, i)
    window = timedelta(days=settings.repeat_days)
    found: dict[int, tuple[int, str]] = {}
    # Runs are kept only for the items of the window, which moves forward with todo.
    runs: dict[int, set[int] | None] = {}
    whole: dict[int, str] = {}

    def text_of(i):
        if i["id"] not in runs:
            words = _words(i["text"])
            runs[i["id"]] = _runs(words, settings.repeat_run_words)
            # An item with no text is compared with nothing.
            whole[i["id"]] = " ".join(_words(i.get("title")) + words) if words else ""
        return runs[i["id"]], whole[i["id"]]

    def apart(i) -> str | None:
        return next((p for p in settings.apart_by_key if i["key"].startswith(p)), None)

    def overlaps(x, y) -> bool:
        if apart(x) and apart(x) == apart(y):
            return False
        x_runs, x_whole = text_of(x)
        y_runs, y_whole = text_of(y)
        if x_runs is None:
            return bool(x_whole) and x_whole == y_whole
        # A share above the bar needs that many runs in y.
        if y_runs is None or len(y_runs) < settings.repeat_overlap * len(x_runs):
            return False
        return len(x_runs & y_runs) / len(x_runs) > settings.repeat_overlap

    def root(number):
        """The first item of the chain. A copy found in this pass counts, and so does a stored result."""
        copied = found.get(number)
        first = copied[0] if copied and copied[1] == "overlap" else items[number]["first_item"]
        return first if first is not None else number

    todo = set(todo)
    for x in order:
        if x["id"] not in todo:
            continue
        place = (x["when"], x["id"])
        linked = [y for k in links(x) if (y := by_key.get(k)) and (y["when"], y["id"]) < place]
        start = bisect.bisect_left(places, (x["when"] - window, -1))
        end = bisect.bisect_left(places, place)
        for gone in [n for n in runs if items[n]["when"] < x["when"] - window]:
            del runs[gone], whole[gone]
        copied = [y for y in order[start:end] if overlaps(x, y)]
        for how, earlier in (("overlap", copied), ("link", linked)):
            if earlier:
                found[x["id"]] = (root(min(earlier, key=lambda y: (y["when"], y["id"]))["id"]), how)
                break
    return found
