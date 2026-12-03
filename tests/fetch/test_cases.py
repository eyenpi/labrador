"""An item's time for a case's window: the first of four that it has."""

from datetime import datetime, timezone

import pytest

from labrador.fetch.cases import item_time


def at(day, hour=0, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=timezone.utc)


def end_of(day):
    """The last moment of a day of November 2026."""
    return datetime(2026, 11, day, 23, 59, 59, 999999, tzinfo=timezone.utc)


def item(published=None, date_only=False, listing=None, first_seen=at(29, 12), seen_live=False,
         key="https://lab.example/news/a-post", feed=None):
    return {
        "key": key,
        "feed_published": feed,
        "published_at": published,
        "published_date_only": date_only,
        "listing_date": listing,
        "first_seen_at": first_seen,
        "seen_live": seen_live,
    }


TIMES = {
    "the case gives the time, which goes before any other": (
        item(published=at(20, 9), listing="2026-11-21T10:00:00Z", seen_live=True), (at(14, 15, 3), False),
        (at(14, 15, 3), "given by the case"),
    ),
    "a date the case gives counts as the end of that day": (
        item(), (at(14), True), (end_of(14), "given by the case"),
    ),
    "the published time": (
        item(published=at(20, 9, 30), listing="2026-11-25T10:00:00Z", seen_live=True), None,
        (at(20, 9, 30), "its published time"),
    ),
    "a published date with no time counts as the end of that day": (
        item(published=at(20), date_only=True), None, (end_of(20), "its published time"),
    ),
    "with no published time, the date its listing gave": (
        item(listing="2026-11-25T10:00:00.000Z", seen_live=True), None, (at(25, 10), "the date its listing gave"),
    ),
    "a listing's date in its own zone": (
        item(listing="2026-11-25T10:00:00-08:00"), None, (at(25, 18), "the date its listing gave"),
    ),
    "a listing's date with no time counts as the end of that day": (
        item(listing="2026-11-25"), None, (end_of(25), "the date its listing gave"),
    ),
    "a listing's midnight is a date with no time too": (
        item(listing="2026-11-25T00:00:00+00:00"), None, (end_of(25), "the date its listing gave"),
    ),
    # November is winter time in Los Angeles, eight hours behind UTC. Stored before the rule, the item
    # keeps its time, and it counts as its day when it is read.
    "a web item stored at midnight in Los Angeles counts as that day, as its feed wrote it": (
        item(published=at(20, 8), feed="Fri, 20 Nov 2026 08:00:00 GMT"), None, (end_of(20), "its published time"),
    ),
    "so does one stored at noon as its feed wrote it": (
        item(published=at(20, 12), feed="Fri, 20 Nov 2026 12:00:00 GMT"), None, (end_of(20), "its published time"),
    ),
    "an hour past midnight in Los Angeles is a time": (
        item(published=at(20, 9), feed="Fri, 20 Nov 2026 09:00:00 GMT"), None, (at(20, 9), "its published time"),
    ),
    "with no feed's own words kept, the time stays as it was stored": (
        item(published=at(20, 8)), None, (at(20, 8), "its published time"),
    ),
    "a listing's noon is a date with no time too": (
        item(listing="2026-11-25T12:00:00+00:00"), None, (end_of(25), "the date its listing gave"),
    ),
    "a feed's date of the last change, written the feed's way": (
        item(listing="Wed, 25 Nov 2026 10:00:00 GMT"), None, (at(25, 10), "the date its listing gave"),
    ),
    "with neither, the time we first saw it, when that was after its channel's first poll": (
        item(first_seen=at(28, 7), seen_live=True), None, (at(28, 7), "the time we first saw it"),
    ),
    "a listing date that can't be read is passed over": (
        item(listing="last Tuesday", first_seen=at(28, 7), seen_live=True), None, (at(28, 7), "the time we first saw it"),
    ),
    "an item first seen on a first poll, with no date of its own, has no time": (
        item(first_seen=at(28, 7), seen_live=False), None, None,
    ),
}


@pytest.mark.parametrize("which", TIMES)
def test_an_items_time_for_a_window_is_the_first_of_the_four_it_has(which):
    the_item, given, expected = TIMES[which]

    assert item_time(the_item, given) == expected
