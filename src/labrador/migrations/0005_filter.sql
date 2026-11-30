-- The two tables of the filter, step 2.

-- One item's result under one set of versions. Written once and never changed. A change to
-- the questions, Jev's version or a setting that decides a result is a new set of versions,
-- and the item gets a new row beside the old one.
CREATE TABLE filter_result (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id       bigint NOT NULL REFERENCES item ON DELETE CASCADE,
    -- The versions: of the questions file, of Jev, and the settings that decide a result.
    questions     integer NOT NULL,
    model         text NOT NULL,
    settings      jsonb NOT NULL,
    -- Jev's eleven answers, each the probability of yes. Empty when Jev was not asked: there
    -- was nothing to read, or Jev could not answer for this item.
    answers       jsonb,
    -- What Jev read for these answers, in tokens. Empty when the answers came from an earlier row.
    tokens        integer,
    -- The sum of the six effect signs. Empty when the decision ended before the sum.
    total         numeric,
    result        text NOT NULL CHECK (result IN ('not information', 'repeat', 'routine', 'kept')),
    -- Written by code from the signs, for example "kept: first hand, measured".
    reason        text NOT NULL,
    -- For a repeat, the first item: the one of the two that was published first.
    first_item_id bigint REFERENCES item ON DELETE CASCADE,
    -- When the run that wrote it started, and when it was written.
    run_at        timestamptz NOT NULL,
    decided_at    timestamptz NOT NULL,
    UNIQUE (item_id, questions, model, settings),
    CHECK ((result = 'repeat') = (first_item_id IS NOT NULL)),
    CHECK (first_item_id <> item_id)
);
CREATE INDEX filter_result_run ON filter_result (run_at);

-- One labeller's answer about one item. The labels measure the filter, and the filter never reads them.
CREATE TABLE label (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id          bigint NOT NULL REFERENCES item ON DELETE CASCADE,
    -- Where the answer came from.
    source           text NOT NULL CHECK (source IN ('known event', 'noise by hand', 'claude opus', 'claude sonnet')),
    -- For a label from a model: the model, and the version of its instructions.
    model            text,
    prompt           integer,
    -- The set the item was drawn into. Empty for a known event or noise picked by hand.
    item_set         text CHECK (item_set IN ('tuning', 'check', 'repeats', 'second labels')),
    information      boolean,
    investment_wants boolean,
    ai_team_wants    boolean,
    -- The labeller's own yes or no to each of the eleven signs, by name.
    signs            jsonb,
    -- For a repeat: whether it carries a fact its first item lacks.
    repeat_adds_fact boolean,
    labelled_at      timestamptz NOT NULL,
    UNIQUE NULLS NOT DISTINCT (item_id, source, item_set)
);
