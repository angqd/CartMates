"""The household's delivery address (DESIGN 7.2). Kept in kv.
Everything that needs the address calls current() when it uses it, so a switch applies at once."""
import sqlite3


def current(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key='address_id'").fetchone()
    return (row[0] if row else None) or None


def set_current(conn: sqlite3.Connection, address_id: str) -> None:
    conn.execute("INSERT INTO kv (key, value) VALUES ('address_id', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (address_id,))


def same(a: str, b: str) -> bool:
    # Responses sometimes give only the part before "__".
    return a.split("__")[0] == b.split("__")[0]


HINT_MAX = 24


def hint(a: dict) -> str:
    """A short, human part of addressLine, to tell equal labels apart (DESIGN 7.2).
    Drops a leading "<name>: " and cuts at a word boundary."""
    line = (a.get("addressLine") or "").strip()
    cut = line.find(": ")
    if 0 <= cut < 40:
        line = line[cut + 2:].strip()
    if len(line) > HINT_MAX:
        head = line[:HINT_MAX + 1]
        line = head[:HINT_MAX] if head[HINT_MAX] == " " else (head.rsplit(" ", 1)[0] if " " in head[:HINT_MAX]
                                                              else head[:HINT_MAX])
    return line.rstrip(" ,;.-")


def with_hint(label: str, a: dict | None) -> str:
    h = hint(a) if a else ""
    return f"{label} · {h}" if h else label
