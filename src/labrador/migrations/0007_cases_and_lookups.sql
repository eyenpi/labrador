-- The second set of cases: stories that many sources tell, ties for the map, and controls, where
-- nothing should be said. And what an inference must not name, empty when nothing.
-- The version before writes only the kinds it knows, which the wider rule still allows.
ALTER TABLE "case" DROP CONSTRAINT case_kind_check,
    ADD CONSTRAINT case_kind_check CHECK (kind IN ('came from', 'came next', 'story', 'map', 'control'));
ALTER TABLE "case" ADD COLUMN must_not_name text[] NOT NULL DEFAULT '{}';

-- A poll that looked posts up on X by their ids, which a person named. Like a poll for a case, it
-- reads the past by hand, and its row also has the time it read from.
ALTER TABLE "fetch" ADD COLUMN looked_up boolean NOT NULL DEFAULT false;
