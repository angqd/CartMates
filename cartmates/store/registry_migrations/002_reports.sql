-- F1: problems members report with /report or "bug: ..." (the report_issue tool). Kept in the registry so the
-- owner sees every household's reports in one place (python -m cartmates.admin reports).
CREATE TABLE reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,                  -- ISO-8601 UTC
    household_id INTEGER NOT NULL REFERENCES households(id),
    chat_id      INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    user_name    TEXT NOT NULL,
    text         TEXT NOT NULL,                  -- capped at 500 characters
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    note         TEXT,                           -- the owner's note on closing
    turn_refs    TEXT NOT NULL DEFAULT '[]'      -- JSON: the household's last 5 turns, [{"turn_id", "trace_id"}]
);
CREATE INDEX idx_reports_user_ts ON reports(user_id, ts);
