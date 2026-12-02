-- The app: a reader's mark on an alert. Each mark is a row, and the newest mark of an alert is the one
-- that counts. The marks are the only thing the site writes.
CREATE TABLE mark (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- The alert: a reading of the investment team's, or one of the AI team's.
    reading_id    integer REFERENCES reading ON DELETE CASCADE,
    ai_reading_id integer REFERENCES ai_reading ON DELETE CASCADE,
    mark          text NOT NULL CHECK (mark IN ('useful', 'not useful', 'late', 'repeat')),
    marked_at     timestamptz NOT NULL,
    CHECK ((reading_id IS NULL) <> (ai_reading_id IS NULL))
);
CREATE INDEX mark_reading ON mark (reading_id, id);
CREATE INDEX mark_ai_reading ON mark (ai_reading_id, id);
