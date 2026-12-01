-- Step 3: threads and insights. Its page is docs/steps/3-insights.md.

-- A listed company is followed where a case or a holding needs it. The version before writes only
-- the kinds it knows, which the wider rule still allows.
ALTER TABLE org DROP CONSTRAINT org_kind_check,
    ADD CONSTRAINT org_kind_check CHECK (kind IN ('lab', 'evaluator', 'company'));

-- One position in one document the fund published. Loaded from holdings.csv, in place of what the
-- table held. A run sees a position from the time its document became public, never from the date
-- the document describes.
CREATE TABLE holding (
    id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fund          text NOT NULL,
    document      text NOT NULL,
    -- full: a report's whole statement of assets. top ten: a factsheet's ten largest.
    kind          text NOT NULL CHECK (kind IN ('full', 'top ten')),
    data_as_of    date NOT NULL,
    public_at     timestamptz NOT NULL,
    -- How public_at was found.
    public_from   text NOT NULL,
    -- A factsheet's rank. Empty in a report.
    rank          integer,
    name          text NOT NULL,
    -- Empty where the document and OpenFIGI give none.
    isin          text,
    ticker        text,
    exchange      text,
    security_type text,
    weight_pct    numeric NOT NULL,
    address       text NOT NULL
);

-- Each item's time for a simulation, as cases.item_time gives it: the time a case gives for an event
-- that fetch could not date, its published time, the date its listing gave, or when a poll that was
-- not a first poll first saw it. An item with none of these has no row and is in no simulation. Code
-- writes the rows again at the start of each run of step 3.
CREATE TABLE item_time (
    item_id   bigint PRIMARY KEY REFERENCES item ON DELETE CASCADE,
    at        timestamptz NOT NULL,
    from_what text NOT NULL
);
CREATE INDEX item_time_at ON item_time (at);

-- The words of an item, for the agent's full-text search.
CREATE INDEX item_words ON item USING gin (to_tsvector('english', coalesce(title, '') || ' ' || coalesce(text, '')));

-- One simulated period: a run for each of its days, as if the system had been running then.
CREATE TABLE simulation (
    id         integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    starts_on  date NOT NULL,
    ends_on    date NOT NULL,
    -- The agents and their versions. Every day of a simulation runs under the same ones.
    agents     jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    CHECK (ends_on >= starts_on)
);

-- One daily run: one session of the lead agent at Anthropic, as of its time T. A live run has no
-- simulation. Its scope is the simulation, or live, and it sees only what its scope wrote.
CREATE TABLE day_run (
    id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    "at"           timestamptz NOT NULL,
    simulation_id  integer REFERENCES simulation ON DELETE CASCADE,
    session_id     text UNIQUE,
    -- The agents and their versions, and the settings that decide what the run does.
    agents         jsonb NOT NULL,
    settings       jsonb NOT NULL,
    started_at     timestamptz NOT NULL,
    ended_at       timestamptz,
    status         text NOT NULL CHECK (status IN ('running', 'finished', 'unfinished', 'stopped at budget')),
    -- Why it is unfinished, in a line.
    note           text,
    -- The session's tokens by kind, its list cost in dollars and its running time, as Anthropic reports them.
    tokens         jsonb,
    list_cost      numeric,
    active_seconds numeric,
    UNIQUE NULLS NOT DISTINCT ("at", simulation_id)
);

-- One line of news about one thing.
CREATE TABLE thread (
    id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    simulation_id integer REFERENCES simulation ON DELETE CASCADE,
    opened_by     integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    split_from    integer REFERENCES thread ON DELETE CASCADE
);

-- A thread's title, summary and state, one row for each change, by the run that made it. The newest
-- row is the thread as it is now. A run that is removed takes its rows with it.
CREATE TABLE thread_state (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thread_id   integer NOT NULL REFERENCES thread ON DELETE CASCADE,
    run_id      integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    title       text NOT NULL,
    summary     text NOT NULL,
    state       text NOT NULL CHECK (state IN ('open', 'closed', 'merged')),
    -- For a closed thread: what happened and what it meant.
    final_line  text,
    merged_into integer REFERENCES thread ON DELETE CASCADE,
    -- The action that made this row, and the agent's reason for it.
    action      text NOT NULL,
    reason      text NOT NULL,
    written_at  timestamptz NOT NULL,
    CHECK ((state = 'merged') = (merged_into IS NOT NULL)),
    CHECK ((state = 'closed') = (final_line IS NOT NULL))
);
CREATE INDEX thread_state_thread ON thread_state (thread_id, id);

-- One item in one thread.
CREATE TABLE thread_item (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thread_id  integer NOT NULL REFERENCES thread ON DELETE CASCADE,
    item_id    bigint NOT NULL REFERENCES item ON DELETE CASCADE,
    added_by   integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    why        text NOT NULL,
    -- A removed run's removal is undone.
    removed_by integer REFERENCES day_run ON DELETE SET NULL
);
CREATE UNIQUE INDEX thread_item_once ON thread_item (thread_id, item_id) WHERE removed_by IS NULL;

-- One thread's reading on one run. Written once and never changed.
CREATE TABLE reading (
    id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thread_id     integer NOT NULL REFERENCES thread ON DELETE CASCADE,
    run_id        integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    -- The agent that wrote it, by name.
    agent         text NOT NULL,
    what_changed  text NOT NULL,
    -- The item that shows what changed.
    shown_by      bigint NOT NULL REFERENCES item ON DELETE CASCADE,
    chain_link    text NOT NULL,
    -- Each company: name, ticker, direction, how it earns, what changes, and whether it is a holding,
    -- which code decides from the holdings.
    companies     jsonb NOT NULL,
    -- Each fact the reading rests on: the sentence, its source, and a quote that code found in the source.
    claims        jsonb NOT NULL,
    objection     text NOT NULL,
    confidence    numeric NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    not_known     text NOT NULL,
    alert         boolean NOT NULL,
    alert_why     text NOT NULL,
    written_at    timestamptz NOT NULL,
    UNIQUE (thread_id, run_id)
);

-- One run's brief. Written once and never changed.
CREATE TABLE brief (
    run_id       integer PRIMARY KEY REFERENCES day_run ON DELETE CASCADE,
    -- The alerts, each a reading and its line. The threads that moved and closed, each with its line.
    alerts       jsonb NOT NULL,
    moved        jsonb NOT NULL,
    closed       jsonb NOT NULL,
    -- The items that carried instructions for AI agents, and what they asked.
    instructions jsonb NOT NULL,
    -- What the run could not do.
    could_not    text NOT NULL,
    written_at   timestamptz NOT NULL
);

-- One document a tool stored, such as a filing, with the time it became public.
CREATE TABLE source (
    id        integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind      text NOT NULL CHECK (kind IN ('filing')),
    address   text NOT NULL UNIQUE,
    title     text,
    text      text NOT NULL,
    public_at timestamptz NOT NULL,
    stored_at timestamptz NOT NULL,
    -- What the tool knew of it, such as the company, the form and the accession number.
    record    jsonb NOT NULL DEFAULT '{}'
);

-- One custom tool call of a session, answered once. Written when it arrives and when it is answered.
CREATE TABLE agent_call (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id         integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    -- The session's event that asked, and the session's thread it came from. Empty: the lead's own.
    event_id       text NOT NULL UNIQUE,
    session_thread text,
    agent          text NOT NULL,
    tool           text NOT NULL,
    input          jsonb NOT NULL,
    called_at      timestamptz NOT NULL,
    -- The answer. Empty until it is sent.
    output         text,
    is_error       boolean,
    took_ms        integer,
    answered_at    timestamptz
);
CREATE INDEX agent_call_run ON agent_call (run_id);

-- The role the agent's SQL runs as. It logs in only while a run of step 3 is going, with a password
-- made for that run, and reads only the views made for that run.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labrador_agent') THEN
        CREATE ROLE labrador_agent NOLOGIN;
    END IF;
END
$$;
