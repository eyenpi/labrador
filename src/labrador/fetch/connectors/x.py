"""X: the posts of an account, read from its timeline since the last post we hold. Original posts only.

A poll for a case reads X's full-archive search instead, over the case's window: the timeline
gives only an account's newest posts.

Only the posts are stored, and nothing else about the account.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode, urlsplit

from labrador.fetch.http import Failed, FetchError, KeyRefused
from labrador.fetch.poll import Found, OutOfMoney, Poll, Purse, Result, usd

API = "https://api.x.com/2"
# X's API is used under its own terms, with the app's own key.
HOSTS = ("api.x.com",)
ROBOTS = False
KEY = "X_BEARER_TOKEN"
# What every item of X begins its key with.
POST_KEY = "x:post:"
# X's ids carry the time they were made: the milliseconds since this moment, shifted 22 bits up.
ID_EPOCH_MS = 1288834974657

# A channel's address is a handle, as X allows them.
HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}")
# The fewest posts X lets a page of a timeline ask for, and a page of its full-archive search.
LEAST_PAGE = 5
LEAST_SEARCH_PAGE = 10
# Every field a post has that an app's own key may read. The metrics that need the author's own
# sign-in are left out, since X refuses them to an app. On X the record can't be had later
# without paying again.
POST_FIELDS = (
    "article,attachments,author_id,card_uri,community_id,context_annotations,conversation_id,created_at,"
    "display_text_range,edit_controls,edit_history_tweet_ids,entities,geo,id,in_reply_to_user_id,lang,"
    "media_metadata,note_tweet,paid_partnership,possibly_sensitive,public_metrics,referenced_tweets,"
    "reply_settings,scopes,text,withheld"
)


def poll(poll: Poll) -> Result:
    # Without its key X answers nothing, so a missing key pauses the connector.
    if not poll.key:
        raise KeyRefused(f"{KEY} is not in the environment")
    handle = poll.channel["address"]
    if not HANDLE.fullmatch(handle):
        raise Failed(f"{handle} is not an X handle")
    if poll.ids:
        return _look_up(poll, handle)
    if poll.until:
        return _search(poll, handle)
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
    windows.append(("new", {"since_id": held} if held else {"start_time": iso(poll.since)}))
    posts, failure = [], None
    try:
        for kind, window in windows:
            start = len(posts)
            done = _read(poll, bill, _timeline(memory["user_id"], window), posts)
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
    return _result(poll, handle, posts, failure, memory)


def _search(poll: Poll, handle: str) -> Result:
    """A poll for a case: the account's posts from the case's start to its end, by X's full-archive search.

    Retweets and replies are left out, as on the timeline. The search names the account by its
    handle, so no look-up is paid for. It pays from its purse page by page, like any poll, and
    stops when the money left can't pay for a page. What it read is kept.
    """
    bill = _Bill(poll.settings, poll.purse, least=LEAST_SEARCH_PAGE)
    if not bill.page_size():
        raise OutOfMoney(f"${poll.purse.left} is left, too little for a page of {LEAST_SEARCH_PAGE} posts")
    window = {
        "query": f"from:{handle} -is:retweet -is:reply",
        "start_time": iso(poll.since),
        # X's end is the first second it leaves out. The case's end is in the window.
        "end_time": iso(poll.until + timedelta(seconds=1)),
    }

    def page(size, token):
        query = {**window, "max_results": size, "tweet.fields": POST_FIELDS, **({"next_token": token} if token else {})}
        return f"{API}/tweets/search/all?" + urlencode(query, safe=",:", quote_via=quote)

    posts, failure, note, reached = [], None, None, None
    try:
        if not _read(poll, bill, page, posts, pause=poll.settings.x_search_pause_seconds):
            note = f"{poll.purse.name} ran out after {len(posts)} posts. What was read is kept."
            # The search reads newest first, so it read back to its oldest post. The rest is still to read.
            reached = min((datetime.fromisoformat(one["created_at"]) for one in posts), default=poll.until)
    except Exception as error:
        if not bill.answers:
            raise
        failure = str(error) if isinstance(error, FetchError) else f"{type(error).__name__}: {error}"
    result = _result(poll, handle, posts, failure, None)
    result.error = result.error or note
    result.reached = reached
    return result


def _look_up(poll: Poll, handle: str) -> Result:
    """Posts named by their ids, read by X's lookup of posts and paid like any post.

    Only the channel's own account's posts are kept. A post X does not give, or one by another
    account, is named in the poll's note.
    """
    bill = _Bill(poll.settings, poll.purse, least=len(poll.ids))
    if not bill.page_size():
        raise OutOfMoney(f"${poll.purse.left} is left, too little for {len(poll.ids)} posts")
    answer = _get(poll, f"{API}/tweets?" + urlencode({"ids": ",".join(poll.ids), "tweet.fields": POST_FIELDS}, safe=",:"))
    given = answer.get("data", [])
    bill.paid(given, [])
    ours = [one for one in given if one.get("author_id") == poll.channel["memory"].get("user_id")]
    notes = [f"X gives no post {error.get('value') or error.get('resource_id')}: {error.get('title')}"
             for error in answer.get("errors", [])]
    notes += [f"post {one['id']} is not by {handle}" for one in given if one not in ours]
    result = _result(poll, handle, ours, None, None)
    result.error = ". ".join(note for note in (result.error, *notes) if note) or None
    return result


def _result(poll: Poll, handle: str, posts: list[dict], failure: str | None, memory: dict | None) -> Result:
    """The items of the posts read. What we hold already is seen again, and not new."""
    found = []
    for one in posts:
        try:
            found.append(_item(handle, one))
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

    def __init__(self, settings, purse: Purse, least: int = LEAST_PAGE):
        self.purse = purse
        self._least = least
        # The answers paid for.
        self.answers = 0
        self._price = {"post": usd(settings.x_post_usd), "user": usd(settings.x_user_usd)}
        self._request = usd(settings.x_request_usd)
        self._page_size = settings.x_page_size
        self._charged: set[tuple[str, str]] = set()

    def page_size(self, lookup=False) -> int:
        """The most posts the next page may ask for, so that it costs no more than the money left.

        It counts every post in the page as new. With lookup, the look-up of the account is paid
        for first. 0 when the money left can't pay for X's least page, and then the purse has run out.
        """
        first = self._request + self._price["user"] if lookup else 0
        size = min(self._page_size, int((self.purse.left - first - self._request) // self._price["post"]))
        if size < self._least:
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


def _timeline(user_id: str, window: dict):
    """The address of a page of an account's timeline, by the page's size and token.

    window holds since_id or start_time, and maybe until_id.
    """

    def page(size, token):
        query = {
            "max_results": size,
            "exclude": "retweets,replies",
            "tweet.fields": POST_FIELDS,
            # In one order, whatever order the channel's memory keeps them in.
            **{name: window[name] for name in ("since_id", "start_time", "until_id") if name in window},
        }
        if token:
            query["pagination_token"] = token
        return f"{API}/users/{user_id}/tweets?" + urlencode(query, safe=",:")

    return page


def _read(poll: Poll, bill: _Bill, page_address, posts: list, pause: float = 0) -> bool:
    """Read the pages of a timeline or a search, newest first, one after the other.

    page_address(size, token) is the address of a page. The posts read are added to posts as
    each page comes. False when the money ran out before the last page.
    """
    token = None
    while True:
        size = bill.page_size()
        if not size:
            return False
        page = _get(poll, page_address(size, token), pause)
        # X can answer 200 with an error and no posts, for an account it will not show. That
        # is a failure, not an empty timeline. An error beside posts is about one of them.
        if "data" not in page and page.get("errors"):
            first = page["errors"][0]
            raise Failed(f"X gave no posts and an error: {first.get('title')}. {first.get('detail')}")
        found = page.get("data", [])
        bill.paid(found, [])
        posts += found
        token = page.get("meta", {}).get("next_token")
        if not token:
            return True


def _user_id(poll: Poll, handle: str, bill: _Bill) -> str:
    """The account's id, which the timeline is read by. It is looked up once, and no more is asked."""
    answer = _get(poll, f"{API}/users/by/username/{handle}")
    bill.paid([], [answer["data"]] if "data" in answer else [])
    if "data" not in answer:
        raise Failed(f"X has no account {handle}: {answer.get('errors')}")
    return answer["data"]["id"]


def _get(poll: Poll, address: str, pause: float = 0) -> dict:
    return json.loads(poll.get(address, bearer=poll.key, pause=pause).body)


def _item(handle: str, post: dict) -> Found:
    return Found(
        key=POST_KEY + post["id"],
        address=f"https://x.com/{handle}/status/{post['id']}",
        # The post as X gives one post.
        record={"data": post},
        # A long post's whole text is in note_tweet. Its text is cut.
        text=post.get("note_tweet", {}).get("text") or post["text"],
        published_at=_published(post),
    )


def _published(post: dict) -> datetime:
    """When a post was first published. For an edited post X gives its newest version, whose
    created_at is the edit's time. The first id of its edit history is the post as first
    published, and that id carries its time, to the millisecond."""
    history = post.get("edit_history_tweet_ids") or []
    if len(history) > 1:
        return id_time(min(history, key=int))
    return datetime.fromisoformat(post["created_at"])


def id_time(post_id: str) -> datetime:
    """The time an id of X's was made, to the millisecond."""
    return datetime.fromtimestamp(((int(post_id) >> 22) + ID_EPOCH_MS) / 1000, tz=timezone.utc)


def handle_and_id(address: str) -> tuple[str, str] | None:
    """The account's handle and the post's id in a post's address on X. None for any other address."""
    parts = urlsplit(address)
    path = [part for part in parts.path.split("/") if part]
    if (
        (parts.hostname or "").removeprefix("www.") in ("x.com", "twitter.com")
        and len(path) == 3
        and path[1] == "status"
        and path[2].isdigit()
        and HANDLE.fullmatch(path[0])
    ):
        return path[0], path[2]
    return None


def iso(time: datetime) -> str:
    """A time as X takes it, in UTC: 2026-11-22T12:00:00Z."""
    return time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def remove(conn, post_id: str) -> bool:
    """Remove a post that was deleted on X, with its sightings. False when it is not held.

    X's terms ask for a post deleted on X to leave our store within 24 hours. This is the one
    case where an item is removed. The deletion service, in deletions.py, calls it.
    """
    return conn.execute("DELETE FROM item WHERE key = %s", (POST_KEY + post_id,)).rowcount == 1
