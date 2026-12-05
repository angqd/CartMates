"""Usage counters in a household's DB: one token_usage row per agent turn, and a daily swiggy_calls counter
per tool (DESIGN 17.2). Plain sync writes: the caller decides the transaction."""
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class TurnUsage:
    """What one agent turn cost, summed over its model rounds."""
    model: str
    rounds: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    tools: list[str] = field(default_factory=list)

    def add(self, turn) -> None:
        """Add one model round (an LLMTurn)."""
        self.rounds += 1
        self.input_tokens += turn.input_tokens
        self.cached_input_tokens += turn.cached_input_tokens
        self.output_tokens += turn.output_tokens
        self.reasoning_tokens += turn.reasoning_tokens


def record_turn(conn: sqlite3.Connection, usage: TurnUsage, *, ts: datetime, user_id: int, outcome: str,
                duration_ms: int, turn_id: str | None, trace_id: str | None, memory_id: int | None) -> None:
    conn.execute(
        "INSERT INTO token_usage (ts, user_id, model, outcome, rounds, input_tokens, cached_input_tokens,"
        " output_tokens, reasoning_tokens, duration_ms, tools, turn_id, trace_id, memory_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ts.isoformat(), user_id, usage.model, outcome, usage.rounds, usage.input_tokens,
         usage.cached_input_tokens, usage.output_tokens, usage.reasoning_tokens, duration_ms,
         ",".join(usage.tools), turn_id, trace_id, memory_id))


def bump_swiggy(conn: sqlite3.Connection, tool: str, *, error: bool, ms: int, now: datetime | None = None) -> None:
    """One statement, so it is atomic on its own (the connection autocommits)."""
    day = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
    conn.execute(
        "INSERT INTO swiggy_calls (day, tool, calls, errors, total_ms) VALUES (?, ?, 1, ?, ?)"
        " ON CONFLICT (day, tool) DO UPDATE SET calls = calls + 1, errors = errors + excluded.errors,"
        " total_ms = total_ms + excluded.total_ms",
        (day, tool, int(error), ms))
