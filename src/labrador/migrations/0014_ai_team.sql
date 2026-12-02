-- The AI team, the second reader of step 3. After the investment team's session of a run, the AI
-- team's agent has a session of its own on the same T and scope. It keeps its own threads, in the
-- same tables, and writes its own readings and brief.

-- Whose thread it is. The investment team's run never sees the AI team's threads. The AI team's run
-- reads the investment team's threads and can't change them.
ALTER TABLE thread ADD COLUMN reader text NOT NULL DEFAULT 'investment' CHECK (reader IN ('investment', 'ai'));

-- One session of the AI team's agent on a run of the day. A session that does not finish leaves this
-- row, and what it wrote is removed, so the run's AI session can go again. The timer does not try one
-- again that stopped at its budget, as each try would spend the budget again.
CREATE TABLE ai_session (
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
-- A run has at most one AI session that is going or finished.
CREATE UNIQUE INDEX ai_session_once ON ai_session (run_id) WHERE status IN ('running', 'finished');

-- One reading of one of the AI team's threads on one run. Written once and never changed.
CREATE TABLE ai_reading (
    id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thread_id      integer NOT NULL REFERENCES thread ON DELETE CASCADE,
    run_id         integer NOT NULL REFERENCES day_run ON DELETE CASCADE,
    agent          text NOT NULL,
    -- What it is: a model, a technique, a tool, a paper, a dataset or a benchmark, and who made it.
    kind           text NOT NULL CHECK (kind IN ('model', 'technique', 'tool', 'paper', 'dataset', 'benchmark')),
    what_it_is     text NOT NULL,
    made_by        text NOT NULL,
    what_changed   text NOT NULL,
    -- The item that shows what changed.
    shown_by       bigint NOT NULL REFERENCES item ON DELETE CASCADE,
    -- What was measured, by whom and on what, and whether anyone else reproduced it.
    evidence       text NOT NULL,
    -- The part of the platform it touches, and what it would change there.
    platform_part  text NOT NULL,
    for_platform   text NOT NULL,
    what_to_do     text NOT NULL CHECK (what_to_do IN ('adopt', 'try', 'watch', 'nothing')),
    first_step     text NOT NULL,
    -- Each fact: the sentence, its source, and a quote that code found in the source.
    claims         jsonb NOT NULL,
    objection      text NOT NULL,
    confidence     numeric NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    alert          boolean NOT NULL,
    alert_why      text NOT NULL,
    written_at     timestamptz NOT NULL,
    UNIQUE (thread_id, run_id)
);

-- The AI team's brief of one run. Written once and never changed.
CREATE TABLE ai_brief (
    run_id       integer PRIMARY KEY REFERENCES day_run ON DELETE CASCADE,
    alerts       jsonb NOT NULL,
    moved        jsonb NOT NULL,
    closed       jsonb NOT NULL,
    instructions jsonb NOT NULL,
    could_not    text NOT NULL,
    written_at   timestamptz NOT NULL
);

-- Which reader a case is for. The AI team's cases are loaded apart from the investment team's.
ALTER TABLE "case" ADD COLUMN reader text NOT NULL DEFAULT 'investment' CHECK (reader IN ('investment', 'ai'));
