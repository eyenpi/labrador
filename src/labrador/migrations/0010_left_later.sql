-- A poll that left things it found to a later try: articles that failed and wait for another try,
-- or what a 429 cut off. A channel remembers them. A poll for a case remembers nothing, so its
-- pair reads its window again a day later, and gives them up after the article tries.
ALTER TABLE "fetch" ADD COLUMN left_later boolean NOT NULL DEFAULT false;
