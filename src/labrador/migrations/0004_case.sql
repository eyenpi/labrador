-- The cases: real things that happened, each with the events that led to it. A later step is
-- tested on them. They are loaded from the private seed files, like the known events.

-- One case: a fact that can be checked, and the window the system may read for it.
CREATE TABLE "case" (
    -- The case's number in its file.
    id        integer PRIMARY KEY,
    title     text NOT NULL,
    fact      text NOT NULL,
    fact_at   timestamptz NOT NULL,
    -- The window. With no start it begins at the oldest item we hold. With no end it ends at the fact.
    starts_at timestamptz,
    ends_at   timestamptz,
    -- What the inference has to name. Empty when a person reads the output and decides.
    must_name text[] NOT NULL DEFAULT '{}',
    -- Whether an event on our channels caused the fact, or the fact only followed it.
    kind      text NOT NULL CHECK (kind IN ('came from', 'came next')),
    -- How well the cause is shown.
    sure      text NOT NULL
);

-- One event of a case: something a lab or a person published.
CREATE TABLE case_event (
    id        integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id   integer NOT NULL REFERENCES "case" ON DELETE CASCADE,
    -- When it became public, in UTC, and whether that is a date with no time.
    public_at timestamptz NOT NULL,
    date_only boolean NOT NULL DEFAULT false,
    -- Where that time comes from. "by hand" says fetch could not date the item, and this time is the one to use.
    time_from text NOT NULL,
    -- The item's address. Empty when the event was not on a channel we follow.
    address   text,
    -- The channel it came through, by its connector and address as in channel. Empty when none.
    connector text CHECK (connector IN ('web', 'page', 'openalex', 'github', 'huggingface', 'x')),
    channel   text,
    what      text NOT NULL,
    CHECK ((connector IS NULL) = (channel IS NULL))
);

-- A poll for a case reads a channel again from a given time, and is no part of the channel's
-- regular polls. Its row says so, with that time. Empty for a regular poll.
ALTER TABLE "fetch" ADD COLUMN case_from timestamptz;
