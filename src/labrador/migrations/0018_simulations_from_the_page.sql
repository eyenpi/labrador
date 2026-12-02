-- Simulations asked from the page. A worker runs each one day at a time. A simulation made by the command
-- line has none of these.
ALTER TABLE simulation ADD COLUMN title text;
-- When the page asked for it. Only these are run by the worker.
ALTER TABLE simulation ADD COLUMN asked_at timestamptz;
-- When a reader asked it to stop. The worker runs no new day after it.
ALTER TABLE simulation ADD COLUMN stop_asked_at timestamptz;
-- Why the worker stopped it, when a day could not finish.
ALTER TABLE simulation ADD COLUMN stopped_why text;
-- When its last day finished.
ALTER TABLE simulation ADD COLUMN ended_at timestamptz;
