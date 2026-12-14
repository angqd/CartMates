"""User reports (F1): a member says the bot did something wrong, with /report or the report_issue tool. Rows
live in registry.db; the owner reads and closes them with `python -m cartmates.admin reports / close-report`.
Plain sync functions: each write is one statement on the autocommitting registry connection, so no
transaction is needed. There is no cap on how many reports a user can send."""
import json
import sqlite3
from datetime import datetime, timezone

MAX_CHARS = 500
TURN_REFS = 5

LOGGED = "Logged as R{id}, thanks. The owner will look at it."
EMPTY = "Tell me what went wrong after /report, e.g. /report it added the wrong eggs."
ALERT = "Report R{id} from {household_id}/{user_name}: {text}"


def clean(text: str) -> str:
    """Whitespace-trimmed and cut to MAX_CHARS."""
    return text.strip()[:MAX_CHARS]


def last_turns(conn: sqlite3.Connection, n: int = TURN_REFS) -> list[dict]:
    """The household's last n agent turns (token_usage, migration 010), newest first."""
    return [{"turn_id": r[0], "trace_id": r[1]} for r in conn.execute(
        "SELECT turn_id, trace_id FROM token_usage ORDER BY id DESC LIMIT ?", (n,))]


def submit(reg: sqlite3.Connection, *, household_id: int, chat_id: int, user_id: int, user_name: str, text: str,
         turn_refs: list[dict], now: datetime | None = None) -> int:
    """Store a report and return its id. There is no per-user limit."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return reg.execute(
        "INSERT INTO reports (ts, household_id, chat_id, user_id, user_name, text, turn_refs)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now.isoformat(), household_id, chat_id, user_id, user_name, clean(text), json.dumps(turn_refs))).lastrowid


def listed(reg: sqlite3.Connection, open_only: bool = False) -> list[sqlite3.Row]:
    where = " WHERE status='open'" if open_only else ""
    return reg.execute(f"SELECT * FROM reports{where} ORDER BY id").fetchall()


def close(reg: sqlite3.Connection, report_id: int, note: str | None = None) -> bool:
    """Close a report, keeping an earlier note when none is given. False if there is no such report."""
    return reg.execute("UPDATE reports SET status='closed', note=coalesce(?, note) WHERE id=?",
                       (note, report_id)).rowcount == 1
