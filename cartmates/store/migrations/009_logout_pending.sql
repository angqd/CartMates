-- /logout asks Confirm / Cancel through a 'logout' pending row. SQLite can't change a CHECK, so the table is rebuilt.
CREATE TABLE pending_new (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES members(user_id) ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('variant', 'scope', 'login', 'logout')),
    payload_json TEXT,
    created_at   TEXT NOT NULL,
    expires_at   TEXT,
    message_id   INTEGER
);
INSERT INTO pending_new (id, user_id, kind, payload_json, created_at, expires_at, message_id)
    SELECT id, user_id, kind, payload_json, created_at, expires_at, message_id FROM pending;
DROP TABLE pending;
ALTER TABLE pending_new RENAME TO pending;
