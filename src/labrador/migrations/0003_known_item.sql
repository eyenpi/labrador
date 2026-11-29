-- The primary source of each known event. Only the evaluation reads it.
CREATE TABLE known_item (
    id              integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    list            text NOT NULL CHECK (list IN ('investment', 'engineering')),
    event           text NOT NULL,
    title           text NOT NULL,
    -- Empty when the list gives none.
    date            date,
    primary_address text,
    other_addresses text[] NOT NULL DEFAULT '{}',
    UNIQUE (list, event)
);
