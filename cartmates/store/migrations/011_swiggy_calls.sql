-- A daily counter per Swiggy tool (DESIGN 17.2), bumped by the Swiggy client after each call.
-- day is the UTC date (YYYY-MM-DD). errors counts calls that raised (including tool error results).
CREATE TABLE swiggy_calls (
    day      TEXT NOT NULL,
    tool     TEXT NOT NULL,
    calls    INTEGER NOT NULL DEFAULT 0,
    errors   INTEGER NOT NULL DEFAULT 0,
    total_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, tool)
);
