-- The register agent. Once a day, after the day's live run, its own agent reads the day's news and proposes
-- changes to the register, each with quotes that code found in its items. A person accepts or refuses each
-- one on the register page. The register changes only then.

-- When a tie, and its end, became known: the time of the run that proposed it. The agents' views show the
-- register as it stood at their T. Empty for the seed's rows, which count as known always.
ALTER TABLE affiliation ADD COLUMN public_at timestamptz, ADD COLUMN ended_public_at timestamptz;

-- One session of the register agent on a run of the day. A session that does not finish leaves this row,
-- and what it wrote is removed, so it can go again. The timer does not try again one that stopped at its
-- budget, as each try would spend the budget again.
CREATE TABLE register_session (
    id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id         integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    session_id     text UNIQUE,
    agents         jsonb NOT NULL,
    started_at     timestamptz NOT NULL,
    ended_at       timestamptz,
    status         text NOT NULL CHECK (status IN ('running', 'finished', 'unfinished', 'stopped at budget')),
    note           text,
    tokens         jsonb,
    list_cost      numeric,
    active_seconds numeric
);
-- A run has at most one register session that is going or finished.
CREATE UNIQUE INDEX register_session_once ON register_session (run_id) WHERE status IN ('running', 'finished');

-- One change the agent proposed on one run. A person decides it once, and only a live run's.
CREATE TABLE register_change (
    id         integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id     integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    -- move: a person we follow left an org, joined one, or both. person: a person to follow, and the org
    -- they are at. org: an org to follow. channel: a place to fetch for a person or an org.
    kind       text NOT NULL CHECK (kind IN ('move', 'person', 'org', 'channel')),
    -- Names, as the register spells them when it has them. org is the new org, or a channel's org.
    person     text,
    org        text,
    org_kind   text CHECK (org_kind IN ('lab', 'evaluator', 'company')),
    left_org   text,
    joined_org text,
    -- When it happened: YYYY-MM-DD, or YYYY-MM when only the month is known.
    on_date    text CHECK (on_date ~ '^\d{4}-\d{2}(-\d{2})?$'),
    connector  text,
    address    text,
    via        text,
    why        text NOT NULL,
    -- Each fact: the sentence, its item, and a quote that code found in the item.
    claims     jsonb NOT NULL,
    written_at timestamptz NOT NULL,
    status     text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'accepted', 'refused')),
    decided_at timestamptz
);
CREATE INDEX register_change_run ON register_change (run_id);

-- The register agent's brief of one run: what the day showed about the register, the items that carried
-- instructions for AI agents, and what it could not do. Written once and never changed.
CREATE TABLE register_brief (
    run_id       integer PRIMARY KEY REFERENCES day_run ON DELETE CASCADE,
    summary      text NOT NULL,
    instructions jsonb NOT NULL,
    could_not    text NOT NULL,
    written_at   timestamptz NOT NULL
);
