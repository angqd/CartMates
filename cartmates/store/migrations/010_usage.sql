-- One row per agent turn (DESIGN 17.2), written in the same transaction as the turn's chat_memory rows.
-- The daily token budget reads its sums and /api-stats (15.2) reads all of it.
-- input_tokens includes cached_input_tokens; output_tokens includes reasoning_tokens (as OpenAI reports them).
CREATE TABLE token_usage (
    id                  INTEGER PRIMARY KEY,
    ts                  TEXT NOT NULL,          -- ISO-8601 UTC, the turn's start; equals its chat_memory rows' ts
    user_id             INTEGER NOT NULL,       -- who sent the message
    model               TEXT NOT NULL,
    outcome             TEXT NOT NULL,          -- as in the "turn:" log line: replied, asked, llm_down, too_long, failed, ...
    rounds              INTEGER NOT NULL,       -- model rounds
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens    INTEGER NOT NULL DEFAULT 0,
    duration_ms         INTEGER NOT NULL,
    tools               TEXT NOT NULL DEFAULT '',  -- tool names called, comma-separated, in call order
    turn_id             TEXT,                   -- the [hh-N <turn_id>] of the log lines
    trace_id            TEXT,
    memory_id           INTEGER                 -- the turn's user chat_memory row (the message text), if stored
);
CREATE INDEX idx_token_usage_ts ON token_usage(ts);
