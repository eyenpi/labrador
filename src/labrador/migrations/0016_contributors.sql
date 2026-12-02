-- Contributors: for each lab and person we follow, the key contributions of a window that ends at a given time,
-- with a score for each contribution and each contributor. Its design is docs/prompts/5-contributors.md.

-- One run of labrador contributors: its window, its model, and the batch at Anthropic that read it.
CREATE TABLE contributor_run (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    "at"        timestamptz NOT NULL,
    window_days integer NOT NULL,
    model       text NOT NULL,
    -- The owners it read, when not all: a sample, such as the ten of the model's measure.
    owners      jsonb,
    batch_id    text,
    started_at  timestamptz NOT NULL,
    ended_at    timestamptz,
    status      text NOT NULL CHECK (status IN ('running', 'finished')),
    -- Tokens by kind, the cost in dollars from them and the prices setting, and the quotes the check refused.
    tokens      jsonb,
    cost        numeric,
    refused     integer
);

-- One key contribution of a lab or a person in a run's window. A contribution belongs to the owner whose
-- channel published its items. Each item has a quote that code found in it.
CREATE TABLE contribution (
    id         integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id     integer NOT NULL REFERENCES contributor_run ON DELETE CASCADE,
    org_id     integer REFERENCES org,
    person_id  integer REFERENCES person,
    -- A short name, such as a model's or a paper's, by which others name it.
    name       text NOT NULL,
    what       text NOT NULL,
    kind       text NOT NULL CHECK (kind IN ('model', 'paper', 'code', 'product', 'move', 'direction')),
    -- The date of its first item.
    on_date    date NOT NULL,
    -- Each item that shows it: {item, quote}.
    items      jsonb NOT NULL,
    why        text NOT NULL,
    reader     text NOT NULL CHECK (reader IN ('investment', 'ai', 'both')),
    -- The score and the inputs it came from.
    score      numeric NOT NULL,
    inputs     jsonb NOT NULL,
    CHECK (num_nonnulls(org_id, person_id) = 1)
);
CREATE INDEX contribution_run ON contribution (run_id);

-- Each lab's and person's score in a run, with its inputs, and the same inputs for the window before.
CREATE TABLE contributor (
    run_id    integer NOT NULL REFERENCES contributor_run ON DELETE CASCADE,
    org_id    integer REFERENCES org,
    person_id integer REFERENCES person,
    score     numeric NOT NULL,
    inputs    jsonb NOT NULL,
    before    jsonb NOT NULL,
    CHECK (num_nonnulls(org_id, person_id) = 1),
    UNIQUE NULLS NOT DISTINCT (run_id, org_id, person_id)
);
