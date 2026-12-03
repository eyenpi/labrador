"""The register after the seed: a lab, a person or a channel is added or paused by changing rows.

A channel is never deleted. It is paused, and its items stay.
"""

import psycopg


class RegisterError(Exception):
    """The row does not fit the register. The message says why."""


def _write(dsn, sql, values, already):
    """One row, or the reason it was refused."""
    try:
        with psycopg.connect(dsn) as conn:
            return conn.execute(sql, values).fetchone()[0]
    except psycopg.errors.UniqueViolation:
        raise RegisterError(already) from None


def add_org(dsn, name: str, kind: str) -> int:
    if kind not in ("lab", "evaluator", "company", "press"):
        raise RegisterError(f"{kind} is not a kind of org. It is lab or evaluator, company for a listed company,"
                            " or press for the one org that owns the press's channel.")
    return _write(
        dsn, "INSERT INTO org (name, kind) VALUES (%s, %s) RETURNING id", (name, kind),
        f"An org named {name} is already there.",
    )


def add_person(dsn, name: str) -> int:
    return _write(
        dsn, "INSERT INTO person (name) VALUES (%s) RETURNING id", (name,),
        f"A person named {name} is already there.",
    )


def add_channel(dsn, owner: str, connector: str, address: str, via: str | None = None, only: list[str] | None = None) -> int:
    """A channel of an org or a person, by the owner's name. Its first poll reaches back like any first poll."""
    if (connector == "web") != (via is not None):
        raise RegisterError("A web channel says how it is read: feed, sitemap or listing. No other channel does.")
    if only and via != "sitemap":
        raise RegisterError("Only a sitemap channel takes paths that count.")
    with psycopg.connect(dsn) as conn:
        org = conn.execute("SELECT id FROM org WHERE name = %s", (owner,)).fetchone()
        person = conn.execute("SELECT id FROM person WHERE name = %s", (owner,)).fetchone()
    if not org and not person:
        raise RegisterError(f"No org or person is named {owner}. Add it first.")
    if org and person:
        raise RegisterError(f"{owner} is the name of an org and of a person, so the owner is not clear.")
    try:
        return _write(
            dsn,
            "INSERT INTO channel (org_id, person_id, connector, address, via, only_paths, paused)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            # An X channel starts paused, like the seeded ones: X costs money.
            (org and org[0], person and person[0], connector, address, via, only or None, connector == "x"),
            f"The {connector} channel {address} is already there.",
        )
    except psycopg.errors.CheckViolation as refused:
        raise RegisterError(f"The database refused the channel: {refused.diag.message_primary}") from None


def channels(dsn) -> list[str]:
    """Every channel on one line, with the number that pause and resume take."""
    with psycopg.connect(dsn) as conn:
        rows = conn.execute("SELECT id, connector, via, address, paused FROM channel ORDER BY id").fetchall()
    return [
        " ".join(str(part) for part in (number, connector, via, address) if part) + (", paused" if paused else "")
        for number, connector, via, address, paused in rows
    ]


def _set_paused(dsn, channel_id: int, paused: bool) -> None:
    with psycopg.connect(dsn) as conn:
        if not conn.execute("SELECT 1 FROM channel WHERE id = %s", (channel_id,)).fetchone():
            raise RegisterError(f"There is no channel {channel_id}.")
        # Failures in a row are counted afresh on either side of a pause. A channel that
        # is already as asked is left alone, with its count and its problems.
        changed = conn.execute(
            "UPDATE channel SET paused = %s, failures = 0 WHERE id = %s AND paused <> %s", (paused, channel_id, paused)
        )
        if paused and changed.rowcount:
            # A paused channel is not polled, so nothing else would ever close its problems.
            conn.execute(
                "UPDATE problem SET cleared_at = now() WHERE channel_id = %s AND cleared_at IS NULL", (channel_id,)
            )


def paths(dsn, channel_id: int, only: list[str]) -> None:
    """Set the paths that count for a sitemap channel.

    What the new paths take in is old news we only just read, as for a channel added later. So the
    channel's next poll is a first poll: it forgets what the sitemap listed before, and what it
    stores is marked as found on a first poll.
    """
    from labrador.fetch.run import LOCK

    with psycopg.connect(dsn) as conn:
        # The run's own lock: a poll that is going would write its memory over the change when it ends.
        if not conn.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK,)).fetchone()[0]:
            raise RegisterError("A run of fetch is going. Try again when it has ended.")
        channel = conn.execute("SELECT via FROM channel WHERE id = %s", (channel_id,)).fetchone()
        if channel is None:
            raise RegisterError(f"There is no channel {channel_id}.")
        if channel[0] != "sitemap":
            raise RegisterError(f"Channel {channel_id} is not read by its sitemap, so it has no paths.")
        conn.execute(
            "UPDATE channel SET only_paths = %s, last_ok_at = NULL, memory = '{}' WHERE id = %s", (only, channel_id)
        )


def pause(dsn, channel_id: int) -> None:
    _set_paused(dsn, channel_id, True)


def resume(dsn, channel_id: int) -> None:
    _set_paused(dsn, channel_id, False)
