-- A poll that read an X account over one of step 3's past periods, the setting periods. Like a poll
-- for a case it reads from case_from to case_until and leaves the channel as it was, and it pays from
-- the budget of the periods.
ALTER TABLE "fetch" ADD COLUMN for_period boolean NOT NULL DEFAULT false;
