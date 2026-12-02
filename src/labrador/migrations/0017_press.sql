-- The press, read through GDELT's index of articles. Its design is docs/prompts/4-press.md.
--
-- A channel belongs to an org or a person. The press belongs to neither lab nor person, so it is an org of
-- its own kind, press, with one channel of the connector press. An article is about the labs and people it
-- names, never by them: its owner is the press, and what it names is in the item's record.

-- The rules on org.kind and channel.connector are widened. The version before writes only what it knows.
ALTER TABLE org DROP CONSTRAINT org_kind_check,
    ADD CONSTRAINT org_kind_check CHECK (kind IN ('lab', 'evaluator', 'company', 'press'));
ALTER TABLE channel DROP CONSTRAINT channel_connector_check,
    ADD CONSTRAINT channel_connector_check
    CHECK (connector IN ('web', 'page', 'openalex', 'github', 'huggingface', 'x', 'press'));
