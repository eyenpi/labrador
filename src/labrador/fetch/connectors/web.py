"""Web articles. A listing names them, and each new one is read from its own page."""

from labrador.fetch.article import read_articles
from labrador.fetch.connectors import web_feed, web_listing, web_sitemap
from labrador.fetch.poll import Poll, Result

# Web pages are read under the site's robots rules, on the channel's own host, with no key.
HOSTS = ()
ROBOTS = True
KEY = None

# How a web channel says it is read, and what lists its articles. A lister gives
# {key: Listed}, and what the channel should remember of the listing for its next poll.
LISTERS = {"feed": web_feed.listed, "sitemap": web_sitemap.listed, "listing": web_listing.listed}


def poll(poll: Poll) -> Result:
    listed, remember = LISTERS[poll.channel["via"]](poll)
    late = remember.pop("late", [])
    result = read_articles(poll, listed)
    result.memory = {**result.memory, **remember}
    # What the feed listed only after the date it carries is said in the poll's note.
    stored_late = [found.address for found in result.found if found.key in late]
    if stored_late:
        one = len(stored_late) == 1
        note = (
            f"{len(stored_late)} {'entry' if one else 'entries'} the feed lists only after the date"
            f" {'it carries' if one else 'they carry'}: {', '.join(stored_late)}"
        )
        result.error = ". ".join(part for part in (result.error, note) if part)
    return result
