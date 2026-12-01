-- A poll for a case names its case, and the end of what it read. With case_from, the row says
-- what it read of the channel: a poll that X's money cut short read back only to the oldest post
-- it reached, and its case_from is that post's time. A pair of a case and a channel is done when
-- the polls that worked have read its whole window. Empty for every other poll.
ALTER TABLE "fetch" ADD COLUMN case_id integer, ADD COLUMN case_until timestamptz;
CREATE INDEX fetch_case ON "fetch" (case_id, channel_id) WHERE case_id IS NOT NULL;

-- Why fetch can't reach a known item, when a person decided so. Empty for every other item.
ALTER TABLE known_item ADD COLUMN out_of_reach text;
