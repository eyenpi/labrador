-- Whether an item's time is a date with no time. A live day judges such an item by when a regular poll first saw
-- it, as a page can carry the day it was written and go up days later. Code writes the rows again at the start of
-- each run of step 3, so the rows of today hold it from the next run.
ALTER TABLE item_time ADD COLUMN date_only boolean NOT NULL DEFAULT false;
