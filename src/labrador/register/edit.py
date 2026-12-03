"""The register after the seed: a lab, a person or a channel is added or paused by changing rows.

A channel is never deleted. It is paused, and its items stay.
"""

import psycopg
from psycopg.rows import dict_row

from labrador.fetch.run import LOCK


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


def _id_of(conn, table: str, name: str) -> int:
    found = conn.execute(f"SELECT id FROM {table} WHERE name = %s", (name,)).fetchone()
    if not found:
        raise RegisterError(f"No {table} named {name} is in the register. Accept the change that proposes it first.")
    return found["id"]


def _tie(conn, person_id: int, org_name: str, since: str | None, source: str, public_at) -> None:
    try:
        conn.execute("INSERT INTO affiliation (person_id, org_id, from_date, source, public_at) VALUES (%s, %s, %s, %s, %s)",
                     (person_id, _id_of(conn, "org", org_name), since, source, public_at))
    except psycopg.errors.UniqueViolation:
        raise RegisterError(f"The register has this tie with {org_name} already.") from None


def _apply(conn, change: dict) -> None:
    """Write an accepted change into the register. A tie is known from the time of the run that proposed it, and its
    source is the change and the item of its first claim."""
    item_id = change["claims"][0]["source"]["item"]
    address = conn.execute("SELECT address FROM item WHERE id = %s", (item_id,)).fetchone()["address"]
    source, known = f"Register change {change['id']}, from {address}", change["at"]
    kind = change["kind"]
    try:
        if kind == "org":
            conn.execute("INSERT INTO org (name, kind) VALUES (%s, %s)", (change["org"], change["org_kind"]))
        elif kind == "person":
            person_id = conn.execute("INSERT INTO person (name) VALUES (%s) RETURNING id", (change["person"],)).fetchone()["id"]
            if change["joined_org"]:
                _tie(conn, person_id, change["joined_org"], change["on_date"], source, known)
        elif kind == "channel":
            owner = "person" if change["person"] else "org"
            owner_id = _id_of(conn, owner, change[owner])
            # An X channel starts paused, like every X channel: X costs money.
            conn.execute("INSERT INTO channel (org_id, person_id, connector, address, via, paused)"
                         " VALUES (%s, %s, %s, %s, %s, %s)",
                         (owner_id if owner == "org" else None, owner_id if owner == "person" else None,
                          change["connector"], change["address"], change["via"], change["connector"] == "x"))
    except psycopg.errors.UniqueViolation:
        what = change["org"] if kind == "org" else change["person"] if kind == "person" else change["address"]
        raise RegisterError(f"{what} is in the register already.") from None
    if kind != "move":
        return
    person_id = _id_of(conn, "person", change["person"])
    if change["left_org"]:
        ended = conn.execute(
            "UPDATE affiliation SET until_date = %s, ended_public_at = %s WHERE person_id = %s AND org_id = %s"
            " AND until_date IS NULL", (change["on_date"], known, person_id, _id_of(conn, "org", change["left_org"])))
        if not ended.rowcount:
            raise RegisterError(f"{change['person']} has no open tie with {change['left_org']} now.")
    if change["joined_org"]:
        _tie(conn, person_id, change["joined_org"], change["on_date"], source, known)


def decide(dsn, change_id: int, accept: bool, now) -> None:
    """Accept or refuse a change the register agent proposed on a live run. Accepting writes it into the register
    with the decision, or neither when it can't apply to the register as it is now."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        change = conn.execute("SELECT c.*, r.at, r.simulation_id FROM register_change c JOIN day_run r ON r.id = c.run_id"
                              " WHERE c.id = %s FOR UPDATE OF c", (change_id,)).fetchone()
        if not change or change["simulation_id"] is not None:
            raise RegisterError(f"There is no change {change_id} of a live run.")
        if change["status"] != "proposed":
            raise RegisterError(f"Change {change_id} is {change['status']} already.")
        if accept:
            _apply(conn, change)
        conn.execute("UPDATE register_change SET status = %s, decided_at = %s WHERE id = %s",
                     ("accepted" if accept else "refused", now, change_id))


def waiting(dsn) -> list[dict]:
    """The changes of live runs that wait for a person, the oldest first, each with its line and its claims."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        rows = conn.execute("SELECT c.*, r.at AS proposed_at FROM register_change c JOIN day_run r ON r.id = c.run_id"
                            " WHERE c.status = 'proposed' AND r.simulation_id IS NULL ORDER BY c.id").fetchall()
    return [{"change": r["id"], "run": r["run_id"], "proposed_at": r["proposed_at"], "kind": r["kind"],
             "line": change_line(r), "why": r["why"], "claims": r["claims"]} for r in rows]


def change_line(change: dict) -> str:
    """A change the register agent proposed, in one line."""
    kind, when = change["kind"], f", {change['on_date']}" if change.get("on_date") else ""
    if kind == "move":
        parts = [f"left {change['left_org']}" if change["left_org"] else "",
                 f"joined {change['joined_org']}" if change["joined_org"] else ""]
        return f"{change['person']} {' and '.join(p for p in parts if p)}{when}"
    if kind == "person":
        at = f", at {change['joined_org']}" if change["joined_org"] else ""
        return f"Follow {change['person']}{at}{when}"
    if kind == "org":
        return f"Follow {change['org']}, a {change['org_kind']}"
    via = f" by {change['via']}" if change.get("via") else ""
    return f"Add the {change['connector']} channel {change['address']}{via} of {change['person'] or change['org']}"


def pause(dsn, channel_id: int) -> None:
    _set_paused(dsn, channel_id, True)


def resume(dsn, channel_id: int) -> None:
    _set_paused(dsn, channel_id, False)
