-- Each team's report of the day, written in place of the brief. Its headline, its stories in order, each on a
-- reading of the run with a title, a text for its reader and whether it is a highlight, and the threads to watch,
-- each with a line. The highlights are kept in alerts too, which the email and the past days read. A brief from
-- before the reports has none of these.
ALTER TABLE brief ADD COLUMN headline text, ADD COLUMN stories jsonb, ADD COLUMN watching jsonb;
ALTER TABLE ai_brief ADD COLUMN headline text, ADD COLUMN stories jsonb, ADD COLUMN watching jsonb;
