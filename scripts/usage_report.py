#!/usr/bin/env python3
"""Usage totals across every household: adoption, agent turns, latency, tokens, orders, Swiggy calls, uptime.

    sudo python3 /opt/cartmates/scripts/usage_report.py --test 1,2
    .venv/bin/python scripts/usage_report.py --data data            (on a dev copy)

Read-only (every database is opened with mode=ro) and standard library only, so it runs with the server's
python3 while the bot is live. Prints totals only: no names, chat ids or message text. From the .env it reads
just the price and model settings, never a secret.

--test lists the households that are test groups; they're reported apart from the real ones ("real" vs "test").
Agent turns, tokens and Swiggy calls start at the M10 release (token_usage and swiggy_calls). Cost appears when
LLM_PRICE_IN and LLM_PRICE_OUT (USD per 1M tokens) are set, as for /api_stats. Uptime is the share of
watchdog checks (every 5 min) that found the bot container running. See docs/hosting.md.
"""
import argparse
import os
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

GROUPS = ("real", "test")


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def percentile(values: list[int], p: int) -> int | None:
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))]


def iso_week(day: str) -> str:
    y, w, _ = date.fromisoformat(day[:10]).isocalendar()
    return f"{y}-W{w:02d}"


def env_settings(path: Path) -> dict[str, str]:
    """Only the non-secret keys this report needs."""
    keep = re.compile(r"^(LLM_PRICE_IN|LLM_PRICE_CACHED_IN|LLM_PRICE_OUT|USD_INR|AGENT_MODEL)\s*=\s*(.*)$")
    out = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            if m := keep.match(line.strip()):
                out[m.group(1)] = m.group(2).strip().strip("\"'")
    return out


def collect(data: Path, test_ids: set[int]) -> dict:
    s = {g: {"n": Counter(), "users": set(), "days": set(), "weeks": defaultdict(set), "ms": [], "rounds": [],
             "outcomes": Counter(), "tools": Counter(), "orders": [], "swiggy": Counter(),
             "swiggy_err": Counter(), "swiggy_ms": Counter()} for g in GROUPS}
    for path in sorted((data / "households").glob("*.db"), key=lambda p: (len(p.stem), p.stem)):
        if not path.stem.isdigit():
            continue
        hid = int(path.stem)
        g = s["test" if hid in test_ids else "real"]
        conn = connect_ro(path)
        n = g["n"]
        n["households"] += 1
        n["members"] += conn.execute("SELECT count(*) FROM members WHERE active=1").fetchone()[0]
        for r in conn.execute("SELECT user_id, ts FROM chat_memory WHERE role='user'"):
            n["user_messages"] += 1
            if r["user_id"] is not None:
                g["users"].add((hid, r["user_id"]))
            g["days"].add((hid, r["ts"][:10]))
            g["weeks"][iso_week(r["ts"])].add(hid)
        for r in conn.execute("SELECT status, count(*) c FROM queue_lines GROUP BY status"):
            n[f"lines_{r['status']}"] += r["c"]
        n["distinct_products"] += conn.execute(
            "SELECT count(DISTINCT COALESCE(sku_id, spin_id)) FROM queue_lines").fetchone()[0]
        for r in conn.execute("SELECT status, count(*) c FROM orders GROUP BY status"):
            n[f"orders_{r['status']}"] += r["c"]
        for r in conn.execute(
                """SELECT o.payment_method,
                          (SELECT sum(line_price_paise) FROM order_items i WHERE i.order_id = o.id) AS paise,
                          (SELECT sum(qty) FROM order_items i WHERE i.order_id = o.id) AS items,
                          (SELECT count(DISTINCT w.user_id) FROM order_item_owners w
                             JOIN order_items i ON i.id = w.order_item_id WHERE i.order_id = o.id) AS owners
                   FROM orders o WHERE o.status = 'placed'"""):
            g["orders"].append((hid, dict(r)))
        if has_table(conn, "token_usage"):
            for r in conn.execute("SELECT * FROM token_usage"):
                n["turns"] += 1
                for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens"):
                    n[k] += r[k] or 0
                if r["duration_ms"] is not None:
                    g["ms"].append(r["duration_ms"])
                g["rounds"].append(r["rounds"] or 0)
                g["outcomes"][r["outcome"]] += 1
                g["tools"].update(t for t in (r["tools"] or "").split(",") if t)
        if has_table(conn, "swiggy_calls"):
            for r in conn.execute("SELECT tool, sum(calls) c, sum(errors) e, sum(total_ms) ms "
                                  "FROM swiggy_calls GROUP BY tool"):
                g["swiggy"][r["tool"]] += r["c"]
                g["swiggy_err"][r["tool"]] += r["e"]
                g["swiggy_ms"][r["tool"]] += r["ms"]
        conn.close()
    return s


def cost_inr(n: Counter, env: dict[str, str]) -> float | None:
    try:
        p_in, p_out = float(env["LLM_PRICE_IN"]), float(env["LLM_PRICE_OUT"])
    except (KeyError, ValueError):
        return None
    p_cached = float(env.get("LLM_PRICE_CACHED_IN") or p_in)
    usd_inr = float(env.get("USD_INR") or 88)
    cached = n["cached_input_tokens"]
    usd = ((n["input_tokens"] - cached) * p_in + cached * p_cached + n["output_tokens"] * p_out) / 1e6
    return usd * usd_inr


def report(s: dict, data: Path, env: dict[str, str]) -> None:
    rs = lambda paise: f"Rs {paise / 100:,.0f}"
    if model := env.get("AGENT_MODEL"):
        print(f"model: {model}")
    for name in GROUPS:
        g, n = s[name], s[name]["n"]
        if not n["households"]:
            continue
        print(f"\n=== {name} households ===")
        print(f"households {n['households']}, active members {n['members']}, people who messaged {len(g['users'])}, "
              f"active household-days {len(g['days'])}, user messages {n['user_messages']}")
        if g["weeks"]:
            print("households active per week: "
                  + ", ".join(f"{w} {len(h)}" for w, h in sorted(g["weeks"].items())))

        if n["turns"]:
            fresh = n["input_tokens"] - n["cached_input_tokens"]
            print(f"\nagent turns {n['turns']}: {dict(g['outcomes'].most_common())}")
            print(f"reply time p50 {percentile(g['ms'], 50) / 1000:.1f} s, p90 {percentile(g['ms'], 90) / 1000:.1f} s, "
                  f"p95 {percentile(g['ms'], 95) / 1000:.1f} s, max {max(g['ms']) / 1000:.1f} s"
                  if g["ms"] else "reply time: not recorded")
            print(f"model rounds per turn: mean {statistics.mean(g['rounds']):.2f}, "
                  f"p95 {percentile(g['rounds'], 95)}")
            print(f"tokens: input {n['input_tokens']:,} ({n['cached_input_tokens'] / max(1, n['input_tokens']):.0%} "
                  f"cached, {fresh:,} uncached), output {n['output_tokens']:,} "
                  f"(reasoning {n['reasoning_tokens']:,}), "
                  f"{(n['input_tokens'] + n['output_tokens']) / n['turns']:,.0f} per turn")
            if (inr := cost_inr(n, env)) is not None:
                hh_days = max(1, len(g["days"]))
                print(f"estimated model cost Rs {inr:,.2f}: Rs {inr / n['turns']:.2f} per turn, "
                      f"Rs {inr / hh_days:.2f} per active household-day")
            else:
                print("cost: set LLM_PRICE_IN and LLM_PRICE_OUT in the .env to estimate it")
            print("tools: " + ", ".join(f"{t} {c}" for t, c in g["tools"].most_common(12)))

        lines = {k[6:]: v for k, v in n.items() if k.startswith("lines_")}
        print(f"\nqueue lines {lines}, distinct products {n['distinct_products']}")
        print("orders " + str({k[7:]: v for k, v in n.items() if k.startswith("orders_")}))
        if g["orders"]:
            orders = [o for _, o in g["orders"]]
            total = sum(o["paise"] or 0 for o in orders)
            print(f"placed {len(orders)} by {len({h for h, _ in g['orders']})} households, value {rs(total)}, "
                  f"average {rs(total / len(orders))}, {statistics.mean(o['items'] or 0 for o in orders):.1f} "
                  f"items per order, {sum(1 for o in orders if (o['owners'] or 0) > 1)} with items from 2+ people, "
                  f"payment {dict(Counter(o['payment_method'] for o in orders))}")

        if calls := sum(g["swiggy"].values()):
            errors = sum(g["swiggy_err"].values())
            print(f"\nSwiggy calls {calls}, errors {errors} ({errors / calls:.2%})")
            for tool, c in g["swiggy"].most_common():
                print(f"  {tool}: {c} calls, {g['swiggy_err'][tool]} errors, "
                      f"mean {g['swiggy_ms'][tool] / max(1, c):,.0f} ms")

    registry = data / "registry.db"
    if registry.is_file():
        conn = connect_ro(registry)
        if has_table(conn, "reports"):
            rows = conn.execute("SELECT status, count(*) c FROM reports GROUP BY status").fetchall()
            print("\nuser reports (all households): " + (str({r["status"]: r["c"] for r in rows}) if rows else "none"))
        conn.close()

    up = down = 0
    first = last = None
    log = data / "metrics" / "uptime.log"
    if log.is_file():
        for line in log.read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in ("up", "down"):
                first, last = first or parts[0], parts[0]
                up += parts[1] == "up"
                down += parts[1] == "down"
    if up + down:
        print(f"\nuptime {up / (up + down):.2%}: {up + down} checks, {down} down, {first} to {last}")
    else:
        print("\nuptime: no watchdog log")


def main() -> None:
    root = Path(os.environ.get("CARTMATES_ROOT", "/opt/cartmates"))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", type=Path, default=root / "data", help="data directory (default: %(default)s)")
    ap.add_argument("--test", default="", help="comma-separated household ids that are test groups, e.g. 1,2")
    args = ap.parse_args()
    if not (args.data / "households").is_dir():
        ap.error(f"no households/ under {args.data}")
    test_ids = {int(x) for x in args.test.split(",") if x.strip()}
    report(collect(args.data, test_ids), args.data, env_settings(args.data / ".env"))


if __name__ == "__main__":
    main()
