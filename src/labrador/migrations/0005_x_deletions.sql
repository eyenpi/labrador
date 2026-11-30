-- Deletions on X. A post deleted on X leaves our store, and these tables say how we know.

-- One connection of X's stream of post.delete events: when it opened, when a line last came,
-- and when and why it ended. The service reads the last line's time to know how long it was away.
CREATE TABLE x_stream (
    id           bigserial PRIMARY KEY,
    connected_at timestamptz NOT NULL,
    alive_at     timestamptz NOT NULL,
    ended_at     timestamptz,
    why          text
);

-- The held posts to look up again on X, after the stream was away for longer than X sends again.
-- A row goes when its post was looked up, or when the post goes.
CREATE TABLE x_recheck (
    item_id bigint PRIMARY KEY REFERENCES item ON DELETE CASCADE,
    since   timestamptz NOT NULL
);

-- One look-up of held posts on X, with what it cost. X's spend for a day counts these too.
CREATE TABLE x_lookup (
    id    bigserial PRIMARY KEY,
    at    timestamptz NOT NULL,
    asked integer NOT NULL,
    gone  integer NOT NULL,
    cost  numeric NOT NULL
);
