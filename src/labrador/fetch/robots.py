"""Robots rules, read the way the standard for them says (RFC 9309).

The standard library's reader takes the first rule that matches and knows no star or
dollar, so a page a site closes with a longer rule could be asked. This one takes the
longest rule that matches.
"""

import re
from urllib.parse import urlsplit


class Rules:
    """The rules of one robots.txt for one robot."""

    def __init__(self, text: str, agent: str):
        # Every group of rules, as the names it is for and its rules: (allows, pattern).
        groups, names, rules, in_names = [], [], [], False
        for line in text.splitlines():
            field, _, value = line.split("#", 1)[0].partition(":")
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if not in_names:
                    names, rules = [], []
                    groups.append((names, rules))
                names.append(value.lower())
                in_names = True
            elif field in ("allow", "disallow"):
                in_names = False
                # An empty rule closes nothing.
                if value and groups:
                    rules.append((field == "allow", value))
        # A group that names us is ours. Without one, the group for everyone is.
        mine = [rules for names, rules in groups if agent.lower() in names]
        for_all = [rules for names, rules in groups if "*" in names]
        self.rules = [rule for rules in (mine or for_all) for rule in rules]

    def allows(self, address: str) -> bool:
        parts = urlsplit(address)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        # The longest rule that matches decides. Between two as long, the one that allows.
        matching = [(len(pattern), allows) for allows, pattern in self.rules if _matches(pattern, path)]
        return max(matching)[1] if matching else True


def _matches(pattern: str, path: str) -> bool:
    """A star stands for any run of characters, and a dollar at the end for the end of the address."""
    end = "$" if pattern.endswith("$") else ""
    body = pattern.removesuffix("$")
    return re.match(".*".join(re.escape(part) for part in body.split("*")) + end, path) is not None
