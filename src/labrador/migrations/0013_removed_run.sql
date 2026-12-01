-- A simulated day that fails is removed with what it wrote. Anthropic was paid for it all the same, so its
-- session and its cost are kept here, to check the costs against the bill.
CREATE TABLE removed_run (
    id             integer PRIMARY KEY,
    "at"           timestamptz NOT NULL,
    simulation_id  integer REFERENCES simulation (id) ON DELETE CASCADE,
    session_id     text,
    agents         jsonb NOT NULL,
    started_at     timestamptz NOT NULL,
    ended_at       timestamptz,
    status         text NOT NULL,
    note           text,
    tokens         jsonb,
    list_cost      numeric,
    active_seconds numeric,
    removed_at     timestamptz NOT NULL
);
