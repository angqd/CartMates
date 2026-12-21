"""Swiggy account health (PE1, L5) and owner alerts (DESIGN 7.1, 7.3, 8).

Swiggy can restrict one household's account: first no agent payments (`agenticPaymentEligible: false`), then no
MCP access at all. Each restriction is a kv flag that is present (holding the ISO time it was set) while it holds.
A flag that changes queues one alert for the owner's ALERT_CHAT_ID, so the owner hears once per change, not once
per order. Alerts wait in kv until the household's handler sends them after the event, outside any transaction and
after the group's own reply. Plain sync code: callers must not hold a transaction open around these.
"""
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from cartmates.store import db
from cartmates.swiggy.errors import TokenRejected

log = logging.getLogger(__name__)

PAYMENTS_OFF = "swiggy_agent_payments_off"  # kv: set while get_payment_options says agenticPaymentEligible false
REFUSED = "swiggy_mcp_refused"              # kv: set while Swiggy's MCP refuses this account's login
LOGIN_OK_AT = "swiggy_login_ok_at"          # kv: when the last login passed its check call
ALERTS = "owner_alerts"                     # kv: JSON list of alert texts not yet sent to ALERT_CHAT_ID
REFUSED_AFTER_LOGIN = timedelta(minutes=10)  # TokenRejected this soon after a login means refused, not expired

PAYMENTS_OFF_TEXT = ("Swiggy has turned off ordering through the bot for this account. "
                     "Order in the Swiggy app for now.")
REFUSED_TEXT = ("Swiggy accepted the login, but it's refusing bot access for this account. "
                "Logging in again won't help; order in the Swiggy app for now.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def flag(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _queue_alert(conn: sqlite3.Connection, text: str) -> None:
    alerts = json.loads(flag(conn, ALERTS) or "[]")
    alerts.append(text)
    conn.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (ALERTS, json.dumps(alerts)))


def queue_alert(conn: sqlite3.Connection, text: str) -> None:
    """One alert for ALERT_CHAT_ID, sent after the current event."""
    with db.transaction(conn):
        _queue_alert(conn, text)


def set_flag(conn: sqlite3.Connection, key: str, on: bool, alert_on: str, alert_off: str) -> bool:
    """Set or clear a flag. When that changes it, log one line and queue one alert. True if it changed."""
    with db.transaction(conn):
        was = flag(conn, key) is not None
        if was == on:
            return False
        if on:
            conn.execute("INSERT INTO kv (key, value) VALUES (?, ?)", (key, _now().isoformat()))
        else:
            conn.execute("DELETE FROM kv WHERE key=?", (key,))
        _queue_alert(conn, alert_on if on else alert_off)
    log.warning("swiggy account: %s %s", key, "set" if on else "cleared")
    return True


def set_payments_off(conn: sqlite3.Connection, off: bool) -> bool:
    return set_flag(conn, PAYMENTS_OFF, off,
                    "Swiggy turned off agent payments for this account (agenticPaymentEligible: false). "
                    "Bill cards come without Confirm buttons until it is back.",
                    "Swiggy agent payments are back on for this account.")


def set_refused(conn: sqlite3.Connection, refused: bool) -> bool:
    return set_flag(conn, REFUSED, refused,
                    "Swiggy's MCP refuses this account's login (401/403 right after a good code exchange). "
                    "Logging in again won't help.",
                    "Swiggy accepts this account's login again.")


def mark_login_ok(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (LOGIN_OK_AT, _now().isoformat()))


def logged_in_recently(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    """True when the last checked login is under REFUSED_AFTER_LOGIN old."""
    at = flag(conn, LOGIN_OK_AT)
    if not at:
        return False
    try:
        return (now or _now()) - datetime.fromisoformat(at) < REFUSED_AFTER_LOGIN
    except ValueError:
        return False


def refused_after(conn: sqlite3.Connection, exc: BaseException) -> bool:
    """Called with a LoggedOut. Swiggy rejecting a freshly refreshed token (TokenRejected) within
    REFUSED_AFTER_LOGIN of a checked login means it refuses this account, not that the login expired, so the
    flag is set (L5 loop breaker). True while the flag is set: the caller says so instead of posting a login link."""
    chain = [exc, exc.__cause__, exc.__context__]
    if any(isinstance(e, TokenRejected) for e in chain) and logged_in_recently(conn):
        set_refused(conn, True)
    return flag(conn, REFUSED) is not None


def take_alerts(conn: sqlite3.Connection) -> list[str]:
    """The queued alerts, removed from kv."""
    with db.transaction(conn):
        alerts = json.loads(flag(conn, ALERTS) or "[]")
        if alerts:
            conn.execute("DELETE FROM kv WHERE key=?", (ALERTS,))
    return alerts
