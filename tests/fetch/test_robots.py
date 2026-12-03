"""Robots rules, read the way the standard for them says (RFC 9309)."""

import pytest

from labrador.fetch.robots import Rules

SITE = "https://lab.example"


@pytest.mark.parametrize(
    "rules, path, allowed",
    [
        # The longest rule that matches wins, wherever it stands.
        ("User-agent: *\nAllow: /\nDisallow: /private/", "/private/x", False),
        ("User-agent: *\nDisallow: /news/\nAllow: /news/open/", "/news/open/post", True),
        ("User-agent: *\nDisallow: /news/\nAllow: /news/open/", "/news/closed", False),
        # A rule as long as another: the one that allows wins.
        ("User-agent: *\nDisallow: /a\nAllow: /a", "/a", True),
        # A star stands for any run of characters, and a dollar for the end.
        ("User-agent: *\nDisallow: /*?print=", "/news/a?print=1", False),
        ("User-agent: *\nDisallow: /*.pdf$", "/files/report.pdf", False),
        ("User-agent: *\nDisallow: /*.pdf$", "/files/report.pdf.html", True),
        # A group that names us is ours, and the group for everyone is then not.
        ("User-agent: *\nDisallow: /\n\nUser-agent: labrador\nDisallow: /private/", "/news/x", True),
        ("User-agent: *\nAllow: /\n\nUser-agent: Labrador\nDisallow: /", "/news/x", False),
        ("User-agent: otherbot\nDisallow: /", "/news/x", True),
        # Several names may share one group.
        ("User-agent: otherbot\nUser-agent: labrador\nDisallow: /private/", "/private/x", False),
        # An empty Disallow closes nothing. No rule that matches means allowed.
        ("User-agent: *\nDisallow:", "/anything", True),
        ("", "/anything", True),
        ("# only a comment\nSitemap: https://lab.example/sitemap.xml", "/anything", True),
        ("User-agent: *\nDisallow: /private/ # the staff pages", "/private/x", False),
    ],
)
def test_the_rules_say_whether_an_address_may_be_asked(rules, path, allowed):
    assert Rules(rules, "labrador").allows(SITE + path) is allowed
