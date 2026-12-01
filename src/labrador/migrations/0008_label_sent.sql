-- A label row is written when its item is sent to the labeller, with no answer yet, so a set stays
-- as it was drawn and nothing is sent twice. labelled_at is empty until the answer is in.
ALTER TABLE label ALTER COLUMN labelled_at DROP NOT NULL;
