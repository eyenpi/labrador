-- A label row is written when its item is drawn, before it is sent, so a set stays as it was drawn
-- and nothing is paid for twice. labelled_at is empty until the answer is in, and batch names the
-- batch the item was sent in, so a later run reads that batch instead of sending it again.
-- drawn_at and drawn_under say when the set was drawn and under which versions of the questions,
-- Jev's model and the deciding settings: a check set measures only the filter it was drawn from.
ALTER TABLE label ALTER COLUMN labelled_at DROP NOT NULL;
ALTER TABLE label ADD COLUMN batch text;
ALTER TABLE label ADD COLUMN drawn_at timestamptz;
ALTER TABLE label ADD COLUMN drawn_under jsonb;
