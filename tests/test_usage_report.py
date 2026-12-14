"""scripts/usage_report.py: run as the server runs it (a subprocess on a data directory), on migrated databases.
Checks the totals, the real/test split, and that names, message text and secrets never reach the output."""
import subprocess
import sys
from pathlib import Path

from cartmates.store import db

SCRIPT = Path(__file__).parent.parent / "scripts" / "usage_report.py"
REGISTRY_MIGRATIONS = Path(__file__).parent.parent / "cartmates" / "store" / "registry_migrations"


def household(data: Path, hid: int, *, turns: list[tuple[int, int, int, int]], placed_paise: int | None = None):
    """turns: (duration_ms, input, cached, output). One member, one message per turn."""
    conn = db.connect(data / "households" / f"{hid}.db")
    db.migrate(conn)
    conn.execute("INSERT INTO members (user_id, display_name, joined_at) VALUES (7, 'Priya Secretname', 'x')")
    for i, (ms, inp, cached, out) in enumerate(turns):
        ts = f"2026-12-0{8 + i}T10:00:00+00:00"
        conn.execute("INSERT INTO chat_memory (ts, role, user_id, text) VALUES (?, 'user', 7, 'add private-item')",
                     (ts,))
        conn.execute(
            "INSERT INTO token_usage (ts, user_id, model, outcome, rounds, input_tokens, cached_input_tokens,"
            " output_tokens, reasoning_tokens, duration_ms, tools) VALUES (?, 7, 'm', 'replied', 2, ?, ?, ?, 0, ?, ?)",
            (ts, inp, cached, out, ms, "search_catalog,add_to_queue"))
    conn.execute("INSERT INTO swiggy_calls VALUES ('2026-12-08', 'search_products', 4, 1, 4000)")
    if placed_paise is not None:
        conn.execute("INSERT INTO orders (id, status, scope, proposed_by, proposed_at, queue_version, payment_method)"
                     " VALUES (1, 'placed', 'all', 7, 'x', 1, 'upi')")
        conn.execute("INSERT INTO order_items (id, order_id, name, qty, line_price_paise) VALUES (1, 1, 'Milk', 2, ?)",
                     (placed_paise,))
        conn.execute("INSERT INTO order_item_owners VALUES (1, 7)")
    conn.close()


def run(data: Path, *args: str) -> str:
    out = subprocess.run([sys.executable, str(SCRIPT), "--data", str(data), *args],
                         capture_output=True, text=True, check=True)
    return out.stdout


def test_report(tmp_path):
    data = tmp_path / "data"
    (data / "households").mkdir(parents=True)
    (data / "metrics").mkdir()
    reg = db.connect(data / "registry.db")
    db.migrate(reg, REGISTRY_MIGRATIONS)
    reg.close()
    household(data, 1, turns=[(9000, 1000, 0, 100)])                                    # test group
    household(data, 3, turns=[(4000, 3000, 2400, 200), (6000, 1000, 800, 100)], placed_paise=45_000)
    (data / "metrics" / "uptime.log").write_text(
        "2026-12-08T10:00:00Z up\n2026-12-08T10:05:00Z up\n2026-12-08T10:10:00Z down container is exited\n"
        "2026-12-08T10:15:00Z up\n")
    (data / ".env").write_text("TELEGRAM_BOT_TOKEN=123:supersecret\nOPENAI_API_KEY=sk-secret\n"
                               "LLM_PRICE_IN=2\nLLM_PRICE_CACHED_IN=0.5\nLLM_PRICE_OUT=8\nUSD_INR=100\n")

    out = run(data, "--test", "1")
    real, test = out.split("=== real households ===")[1].split("=== test households ===")

    assert "households 1, active members 1, people who messaged 1, active household-days 2" in real
    assert "agent turns 2" in real
    assert "reply time p50 4.0 s" in real and "max 6.0 s" in real
    assert "input 4,000 (80% cached, 800 uncached)" in real
    # 800 uncached * $2 + 3200 cached * $0.5 + 300 out * $8 = $0.0056 -> Rs 0.56
    assert "estimated model cost Rs 0.56" in real
    assert "placed 1 by 1 households, value Rs 450" in real
    assert "Swiggy calls 4, errors 1 (25.00%)" in real
    assert "agent turns 1" in test and "reply time p50 9.0 s" in test
    assert "uptime 75.00%: 4 checks, 1 down" in out

    for private in ("Secretname", "private-item", "supersecret", "sk-secret", "Milk"):
        assert private not in out


def test_without_prices_or_test_groups(tmp_path):
    data = tmp_path / "data"
    (data / "households").mkdir(parents=True)
    household(data, 2, turns=[(5000, 100, 0, 10)])
    out = run(data)
    assert "=== real households ===" in out and "=== test households ===" not in out
    assert "cost: set LLM_PRICE_IN and LLM_PRICE_OUT" in out
    assert "uptime: no watchdog log" in out
