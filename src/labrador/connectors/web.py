"""Web articles. A listing names them, and each new one is read from its own page."""

from labrador.article import read_articles
from labrador.connectors import web_feed, web_sitemap
from labrador.http import Failed
from labrador.poll import Poll, Result

# Web pages are read under the site's robots rules, on the channel's own host, with no key.
HOSTS = ()
ROBOTS = True
KEY = None

# How a web channel says it is read, and what lists its articles: (poll) -> {key: Listed}.
LISTERS = {"feed": web_feed.listed, "sitemap": web_sitemap.listed}


def poll(poll: Poll) -> Result:
    lister = LISTERS.get(poll.channel["via"])
    if not lister:
        raise Failed(f"reading a web channel by {poll.channel['via']} is not built yet")
    return read_articles(poll, lister(poll))
