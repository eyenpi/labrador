-- One run of fetch. Most runs poll nothing, so the polls can't show that a run finished.
CREATE TABLE run (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at timestamptz NOT NULL,
    -- Empty while the run goes on, and for good when it was stopped in the middle.
    ended_at   timestamptz,
    started_by text NOT NULL CHECK (started_by IN ('timer', 'person')),
    -- The commit the program that ran was built from.
    commit     text NOT NULL
);
CREATE INDEX run_ended ON run (started_by, ended_at);
