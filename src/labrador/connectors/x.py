"""X: the posts of an account, read from its timeline since the last post we hold. Original posts only."""

import json
import re
from datetime import datetime
from urllib.parse import urlencode

from labrador.http import Failed, FetchError, KeyRefused
from labrador.poll import Found, OutOfMoney, Poll, Purse, Result, usd

API = "https://api.x.com/2"
# X's API is used under its own terms, with the app's own key.
HOSTS = ("api.x.com",)
ROBOTS = False
KEY = "X_BEARER_TOKEN"

# A channel's address is a handle, as X allows them.
HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}")
# The fewest posts X lets a page of a timeline ask for.
LEAST_PAGE = 5
# Every field a post has that an app's own key may read. The metrics that need the author's own
# sign-in are left out, since X refuses them to an app. On X the record can't be had later
# without paying again.
POST_FIELDS = (
    "article,attachments,author_id,card_uri,community_id,context_annotations,conversation_id,created_at,"
    "display_text_range,edit_controls,edit_history_tweet_ids,entities,geo,id,in_reply_to_user_id,lang,"
    "media_metadata,note_tweet,paid_partnership,possibly_sensitive,public_metrics,referenced_tweets,"
    "reply_settings,scopes,text,withheld"
)
# The same for the author, with the fields that are about our own account left out.
USER_FIELDS = (
    "affiliation,created_at,description,entities,id,is_identity_verified,location,most_recent_tweet_id,name,"
    "parody,pinned_tweet_id,profile_banner_url,profile_image_url,protected,public_metrics,url,username,"
    "verified,verified_followers_count,verified_type,withheld"
)


def poll(poll: Poll) -> Result:
    # Without its key X answers nothing, so a missing key pauses the connector.
    if not poll.key:
        raise KeyRefused(f"{KEY} is not in the environment")
    handle = poll.channel["address"]
    if not HANDLE.fullmatch(handle):
        raise Failed(f"{handle} is not an X handle")
    memory = dict(poll.channel["memory"])
    bill = _Bill(poll.settings, poll.purse)
    lookup = "user_id" not in memory
    # A poll starts only when it can pay for the look-up it needs and for the least page.
    if not bill.page_size(lookup):
        raise OutOfMoney(f"${poll.purse.left} is left, too little for a page of {LEAST_PAGE} posts")
    if lookup:
        memory["user_id"] = _user_id(poll, handle, bill)
    # Posts a later poll did not reach for want of money come first. Then what is new.
    windows = [("owed", memory["owed"])] if "owed" in memory else []
    held = memory.get("last_post_id")
    windows.append(("new", {"since_id": held} if held else {"start_time": _iso(poll.since)}))
    posts, authors, failure = [], {}, None
    try:
        for kind, window in windows:
            start = len(posts)
            done = _read(poll, bill, memory["user_id"], window, posts, authors)
            read = [one["id"] for one in posts[start:]]
            if read and kind == "new":
                memory["last_post_id"] = max(read, key=int)
            if done:
                if kind == "owed":
                    del memory["owed"]
                continue
            # The money ran out. A first poll keeps the history it read. A later poll owes the
            # posts between where the window began and the oldest one it read.
            if read and not poll.first:
                memory["owed"] = {**window, "until_id": min(read, key=int)}
            break
    except Exception as error:
        if not bill.answers:
            raise
        # The timeline could not be read to its end, so the poll failed, however it ended: a
        # page that failed, a key refused in the middle, an answer that is not what it says.
        # What it read was paid for and is kept. The window it was reading is not passed, so
        # the next poll reads it again.
        failure = str(error) if isinstance(error, FetchError) else f"{type(error).__name__}: {error}"
    found = []
    for one in posts:
        try:
            found.append(_item(handle, one, authors))
        except Exception as fault:
            # One post that can't be read must not take the others, which were paid for, with it.
            failure = failure or f"a post could not be read: {type(fault).__name__}: {fault}"
    known = poll.known([one.key for one in found])
    return Result(
        found=[one for one in found if one.key not in known],
        seen=sorted(known),
        failed=failure is not None,
        error=failure,
        memory=memory,
    )


class _Bill:
    """A poll's spending, paid from its purse as each answer comes.

    X charges for a post or a user once in a UTC day, so each is counted once in a poll.
    """

    def __init__(self, settings, purse: Purse):
        self.purse = purse
        # The answers paid for.
        self.answers = 0
        self._price = {"post": usd(settings.x_post_usd), "user": usd(settings.x_user_usd)}
        self._request = usd(settings.x_request_usd)
        self._page_size = settings.x_page_size
        self._charged: set[tuple[str, str]] = set()

    def page_size(self, lookup=False) -> int:
        """The most posts the next page may ask for, so that it costs no more than the money left.

        It counts every post in the page as new, and its author too. With lookup, the look-up
        of the account is paid for first. 0 when the money left can't pay for X's least page,
        and then the purse has run out.
        """
        page = self._request + self._price["user"]
        size = min(self._page_size, int((self.purse.left - (page if lookup else 0) - page) // self._price["post"]))
        if size < LEAST_PAGE:
            self.purse.ran_out = True
            return 0
        return size

    def paid(self, posts: list[dict], users: list[dict]) -> None:
        """One answer: the request, and each post and user in it that this poll had not paid for."""
        things = {("post", one["id"]) for one in posts} | {("user", one["id"]) for one in users}
        cost = self._request + sum(self._price[kind] for kind, _ in things - self._charged)
        self._charged |= things
        self.purse.left -= cost
        self.answers += 1


def _read(poll: Poll, bill: _Bill, user_id: str, window: dict, posts: list, authors: dict) -> bool:
    """Read one window of the timeline, newest first, a page at a time.

    window holds since_id or start_time, and maybe until_id. The posts read are added to posts,
    and their authors to authors, as each page comes. False when the money ran out before the
    window's end.
    """
    token = None
    while True:
        size = bill.page_size()
        if not size:
            return False
        query = {
            "max_results": size,
            "exclude": "retweets,replies",
            "tweet.fields": POST_FIELDS,
            "expansions": "author_id",
            "user.fields": USER_FIELDS,
            # In one order, whatever order the channel's memory keeps them in.
            **{name: window[name] for name in ("since_id", "start_time", "until_id") if name in window},
        }
        if token:
            query["pagination_token"] = token
        page = _get(poll, f"{API}/users/{user_id}/tweets?" + urlencode(query, safe=",:"))
        # X can answer 200 with an error and no posts, for an account it will not show. That
        # is a failure, not an empty timeline. An error beside posts is about one of them.
        if "data" not in page and page.get("errors"):
            first = page["errors"][0]
            raise Failed(f"X gave no posts and an error: {first.get('title')}. {first.get('detail')}")
        found, users = page.get("data", []), page.get("includes", {}).get("users", [])
        bill.paid(found, users)
        posts += found
        authors |= {author["id"]: author for author in users}
        token = page.get("meta", {}).get("next_token")
        if not token:
            return True


def _user_id(poll: Poll, handle: str, bill: _Bill) -> str:
    """The account's id, which the timeline is read by. It is looked up once."""
    answer = _get(poll, f"{API}/users/by/username/{handle}?" + urlencode({"user.fields": USER_FIELDS}, safe=","))
    bill.paid([], [answer["data"]] if "data" in answer else [])
    if "data" not in answer:
        raise Failed(f"X has no account {handle}: {answer.get('errors')}")
    return answer["data"]["id"]


def _get(poll: Poll, address: str) -> dict:
    return json.loads(poll.get(address, bearer=poll.key).body)


def _item(handle: str, post: dict, authors: dict) -> Found:
    author = authors.get(post.get("author_id"))
    return Found(
        key=f"x:post:{post['id']}",
        address=f"https://x.com/{handle}/status/{post['id']}",
        # The post as X gives one post, with its author at that moment.
        record={"data": post, "includes": {"users": [author]}} if author else {"data": post},
        # A long post's whole text is in note_tweet. Its text is cut.
        text=post.get("note_tweet", {}).get("text") or post["text"],
        published_at=datetime.fromisoformat(post["created_at"]),
    )


def _iso(time: datetime) -> str:
    """A time as X takes it: 2026-11-22T12:00:00Z."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ")


def remove(conn, post_id: str) -> bool:
    """Remove a post that was deleted on X, with its sightings. False when it is not held.

    X's terms ask for a post deleted on X to leave our store within 24 hours. This is the one
    case where an item is removed. How fetch learns of a deletion is not settled yet.
    """
    return conn.execute("DELETE FROM item WHERE key = %s", (f"x:post:{post_id}",)).rowcount == 1
