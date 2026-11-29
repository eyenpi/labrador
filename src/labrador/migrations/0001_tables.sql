-- The eight tables of fetch.

-- A lab or an evaluator.
CREATE TABLE org (
    id   integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE,
    kind text NOT NULL CHECK (kind IN ('lab', 'evaluator'))
);

-- A person we follow.
CREATE TABLE person (
    id   integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE
);

-- A person at an org for a time. A date is YYYY-MM-DD, or YYYY-MM when only
-- the month is known, or empty. A move ends one row and starts another.
CREATE TABLE affiliation (
    id         integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id  integer NOT NULL REFERENCES person,
    org_id     integer NOT NULL REFERENCES org,
    from_date  text CHECK (from_date ~ '^\d{4}-\d{2}(-\d{2})?$'),
    until_date text CHECK (until_date ~ '^\d{4}-\d{2}(-\d{2})?$'),
    source     text NOT NULL,
    UNIQUE NULLS NOT DISTINCT (person_id, org_id, from_date)
);

-- One place we fetch. It is never deleted, only paused.
CREATE TABLE channel (
    id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id         integer REFERENCES org,
    person_id      integer REFERENCES person,
    connector      text NOT NULL
                   CHECK (connector IN ('web', 'page', 'openalex', 'github', 'huggingface', 'x')),
    address        text NOT NULL,
    -- How a web channel is read, and for a sitemap the paths that count.
    via            text CHECK (via IN ('feed', 'sitemap', 'listing')),
    only_paths     text[],
    paused         boolean NOT NULL DEFAULT false,
    -- How its last polls went.
    last_polled_at timestamptz,
    last_ok_at     timestamptz,
    failures       integer NOT NULL DEFAULT 0,
    -- What its next poll needs.
    memory         jsonb NOT NULL DEFAULT '{}',
    UNIQUE (connector, address),
    CHECK (num_nonnulls(org_id, person_id) = 1),
    CHECK ((connector = 'web') = (via IS NOT NULL)),
    CHECK (only_paths IS NULL OR via = 'sitemap')
);

-- One published thing. Written once and never changed.
CREATE TABLE item (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key                 text NOT NULL UNIQUE,
    address             text NOT NULL,
    title               text,
    text                text,
    -- From the source only, in UTC. Empty when the source gives none.
    published_at        timestamptz,
    published_date_only boolean NOT NULL DEFAULT false,
    first_seen_at       timestamptz NOT NULL,
    -- The source's own record, as it came.
    record              jsonb NOT NULL,
    -- For a web article, the page it was read from.
    raw_page            bytea,
    -- Why the text is missing or is only the feed's summary.
    error               text
);

-- One channel finding one item.
CREATE TABLE sighting (
    item_id    bigint NOT NULL REFERENCES item ON DELETE CASCADE,
    channel_id integer NOT NULL REFERENCES channel,
    seen_at    timestamptz NOT NULL,
    first_poll boolean NOT NULL,
    PRIMARY KEY (item_id, channel_id)
);

-- One poll of one channel.
CREATE TABLE "fetch" (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    channel_id integer NOT NULL REFERENCES channel,
    started_at timestamptz NOT NULL,
    ended_at   timestamptz NOT NULL,
    status     text NOT NULL CHECK (status IN ('ok', 'failed', 'refused')),
    new_items  integer NOT NULL DEFAULT 0,
    error      text,
    cost       numeric NOT NULL DEFAULT 0,
    -- A page that loaded and gave the parser nothing, kept for inspection.
    kept_page  bytea
);
CREATE INDEX fetch_channel_started ON "fetch" (channel_id, started_at);

-- One thing that needs a person. It is about a channel or about a connector.
CREATE TABLE problem (
    id         integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind       text NOT NULL,
    channel_id integer REFERENCES channel,
    connector  text,
    what       text NOT NULL,
    since      timestamptz NOT NULL,
    times      integer NOT NULL DEFAULT 1,
    try        text NOT NULL,
    cleared_at timestamptz
);
-- One open problem of a kind for each channel or connector.
CREATE UNIQUE INDEX problem_one_open
    ON problem (kind, coalesce(channel_id, 0), coalesce(connector, ''))
    WHERE cleared_at IS NULL;
