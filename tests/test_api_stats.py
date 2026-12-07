"""/api_stats (DESIGN 15.2): a plain command, no LLM call, built from the household's own token_usage, swiggy_calls,
chat_memory and orders rows. End to end through the real adapter, lane and Handlers, with a fixed clock."""
import asyncio
from datetime import datetime, timezone

import pytest

from cartmates import stats
from cartmates.handlers import Handlers, menu_commands
from cartmates.lane import Lane
from cartmates.stats import Prices
from cartmates.store import db
from cartmates.telegram.outbox import FakeOutbox
from tests.test_households import CHAT_A, CHAT_B, House
from tests.test_households import run as run_house
from tests.test_telegram import GROUP, adapter_for, cmd, make_update

NOW = datetime(2026, 12, 7, 6, 30, tzinfo=timezone.utc)  # 12:00 IST
PRICES = Prices(input=2.0, cached_input=0.5, output=8.0, usd_inr=88)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(stats, "_utcnow", lambda: NOW)
    c = db.connect(tmp_path / "t.db")
    db.migrate(c)
    c.execute("INSERT INTO members (user_id, display_name, joined_at) VALUES (1, 'Priya', 'x'), (2, 'Rohan', 'x')")
    return c


def turn(conn, ts, user, rounds, i, c, o, r, ms, tools="", memory_id=None, model="gpt-x"):
    conn.execute(
        "INSERT INTO token_usage (ts, user_id, model, outcome, rounds, input_tokens, cached_input_tokens,"
        " output_tokens, reasoning_tokens, duration_ms, tools, memory_id) VALUES (?, ?, ?, 'replied', ?, ?, ?, ?, ?, ?, ?, ?)",
        (ts, user, model, rounds, i, c, o, r, ms, tools, memory_id))


def order(conn, status, placed_at):
    conn.execute("INSERT INTO orders (status, scope, proposed_by, proposed_at, queue_version, placed_at)"
                 " VALUES (?, 'all', 1, ?, 1, ?)", (status, placed_at or "2026-11-01T00:00:00+00:00", placed_at))


def seed(conn, orders=True):
    ghee = conn.execute("INSERT INTO chat_memory (ts, role, user_id, text) VALUES (?, 'user', 2, ?)",
                        ("2026-12-03T10:00:00+00:00",
                         "Rohan (id 2): @CartMatesBot what ghee options are there")).lastrowid
    turn(conn, "2026-11-21T05:00:00+00:00", 1, 2, 3000, 1000, 500, 200, 3000, "search_catalog,add_to_queue",
         model="gpt-old")                                                                    # outside the 7 days
    turn(conn, "2026-12-03T10:00:00+00:00", 2, 3, 8000, 2000, 400, 100, 5000,
         "search_catalog,search_catalog,ask_variant", ghee)                                  # the heaviest
    turn(conn, "2026-12-06T18:00:00+00:00", 1, 1, 2000, 0, 100, 0, 1000, "list_queue")       # 23:30 IST yesterday
    turn(conn, "2026-12-06T19:00:00+00:00", 1, 2, 4000, 1500, 300, 120, 2500, "add_to_queue", 99)  # 00:30 IST today
    turn(conn, "2026-12-07T05:00:00+00:00", 2, 2, 1000, 500, 200, 80, 4100)                 # today, no memory row
    conn.execute("INSERT INTO swiggy_calls VALUES ('2026-12-05', 'search_products', 10, 1, 6000),"
                 " ('2026-12-07', 'get_cart', 2, 0, 1200), ('2026-11-30', 'search_products', 100, 0, 9000)")
    if orders:
        order(conn, "placed", "2026-12-04T08:00:00+00:00")
        order(conn, "placed", "2026-11-01T08:00:00+00:00")  # before the first usage row: not in the same period
        order(conn, "cancelled", None)


def api_stats(conn, prices=None, text="/api_stats"):
    """/api_stats through the real adapter, lane and Handlers; returns the reply."""
    outbox = FakeOutbox()

    async def go():
        lane = Lane(Handlers(conn, outbox, GROUP, prices=prices).handle, outbox)
        adapter = adapter_for(lane)
        lane.start()
        await adapter.on_update(make_update(text, entities=cmd(text.split()[0])))
        await asyncio.sleep(0.05)
        await lane.stop()

    asyncio.run(go())
    (sent,) = outbox.sent
    assert sent.reply_to == 10
    return sent.text


TAIL = """
Tools      search_catalog 2 · add_to_queue 1 · ask_variant 1 · list_queue 1
Swiggy     12 calls · avg 0.6 s · 1 error
Who        Priya 51% · Rohan 49% of tokens"""


def test_full_report_without_prices_shows_tokens_only(conn):
    seed(conn)
    assert api_stats(conn) == """\
API stats for this group (gpt-x, gpt-old)

Today      2 turns · 5.5k tokens
           in 5k (40% cached) · out 500 · reasoning 200
7 days     4 turns · 16k tokens
Since 21 Nov  5 turns · 19.5k tokens

Per turn   median 3.2k tokens · 2.0 model rounds · 3.3 s
Heaviest   "what ghee options are there" · 8.4k tokens · 3 rounds
Per order  19.5k tokens of AI per placed order (1 order)
""" + TAIL


def test_full_report_with_prices(conn):
    # Per turn in ₹ = ((in - cached)·2 + cached·0.5 + out·8) / 1M · 88: 0.748, 1.4256, 0.4224, 0.7172, 0.2508
    seed(conn)
    assert api_stats(conn, PRICES) == """\
API stats for this group (gpt-x, gpt-old)

Today      2 turns · 5.5k tokens · ≈ ₹0.97
           in 5k (40% cached) · out 500 · reasoning 200
7 days     4 turns · 16k tokens · ≈ ₹2.82
Since 21 Nov  5 turns · 19.5k tokens · ≈ ₹3.56

Per turn   median 3.2k tokens · 2.0 model rounds · 3.3 s
Heaviest   "what ghee options are there" · 8.4k tokens · 3 rounds
Per order  ≈ ₹3.56 of AI per placed order (1 order)
""" + TAIL


def test_cached_price_unset_prices_cached_input_as_input(conn):
    turn(conn, "2026-12-07T05:00:00+00:00", 1, 1, 1_000_000, 500_000, 100_000, 0, 1000)
    # (500k·2 + 500k·2 + 100k·8) / 1M = $2.80 → ₹246.40
    assert "≈ ₹246" in api_stats(conn, Prices(input=2.0, output=8.0, usd_inr=88)).splitlines()[2]


def test_output_price_unset_means_no_rupees(conn):
    seed(conn)
    assert "₹" not in api_stats(conn, Prices(input=2.0))


def test_no_placed_orders_drops_the_per_order_line(conn):
    seed(conn, orders=False)
    order(conn, "cancelled", None)
    text = api_stats(conn, PRICES)
    assert "Per order" not in text and "Heaviest" in text


def test_empty_db(conn):
    assert api_stats(conn) == "No AI usage recorded yet for this group."
    assert api_stats(conn, PRICES) == "No AI usage recorded yet for this group."


def test_ist_day_boundary_2330_yesterday_is_not_today(conn):
    turn(conn, "2026-12-06T18:00:00+00:00", 1, 1, 2000, 0, 100, 0, 1000)  # 23:30 IST on 6 Dec
    lines = api_stats(conn).splitlines()
    assert lines[2] == "Today      0 turns · 0 tokens"
    assert lines[3] == "7 days     1 turn · 2.1k tokens"
    assert lines[4] == "Since 6 Dec  1 turn · 2.1k tokens"


def test_week_starts_at_ist_midnight_six_days_back(conn):
    turn(conn, "2026-11-30T18:29:59+00:00", 1, 1, 100, 0, 0, 0, 1000)  # 23:59:59 IST on 30 Nov: outside
    turn(conn, "2026-11-30T18:30:00+00:00", 1, 1, 200, 0, 0, 0, 1000)  # 00:00 IST on 1 Dec: inside
    assert api_stats(conn).splitlines()[3] == "7 days     1 turn · 200 tokens"


def test_households_see_only_their_own_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(stats, "_utcnow", lambda: NOW)
    house = House(tmp_path, monkeypatch)
    conn = db.connect(house.config.household_db(house.a))
    turn(conn, "2026-12-07T05:00:00+00:00", 1, 1, 1000, 0, 100, 0, 1000)
    conn.close()

    async def go():
        for chat, hid in ((CHAT_A, house.a), (CHAT_B, house.b)):
            house._next_msg += 1
            await house.adapter.on_update(make_update("/api_stats", chat_id=chat, entities=cmd("/api_stats"),
                                                      message_id=house._next_msg))
            await house.idle(hid)
    run_house(house, go)
    assert house.replies(CHAT_A)[0].splitlines()[2] == "Today      1 turn · 1.1k tokens"
    assert house.replies(CHAT_B) == ["No AI usage recorded yet for this group."]
    assert all(not llm.calls for llm in house.llms.values())  # no LLM call


def test_api_stats_is_in_the_menu():
    assert ("api_stats", "this group's AI usage and cost") in menu_commands()


@pytest.mark.parametrize("stored, quote", [
    ("Rohan (id 2): @CartMatesBot what ghee options are there", "what ghee options are there"),
    ('Rohan (id 2), replying to the bot\'s message to Priya ("Pick one: a, b"; open question #4): the 2nd',
     "the 2nd"),
    ("Rohan (id 2), replying to an earlier bot message: yes", "yes"),
    ("Rohan (id 2): " + "x" * 50, "x" * 39 + "…"),
])
def test_heaviest_quote_drops_the_speaker_tag(conn, stored, quote):
    mid = conn.execute("INSERT INTO chat_memory (ts, role, user_id, text) VALUES ('t', 'user', 2, ?)",
                       (stored,)).lastrowid
    assert stats._message(conn, mid, "CartMatesBot") == quote


@pytest.mark.parametrize("n, text", [(0, "0"), (999, "999"), (1000, "1k"), (3940, "3.9k"), (61_234, "61.2k"),
                                     (99_960, "100k"), (402_000, "402k"), (999_600, "1M"), (1_100_000, "1.1M")])
def test_token_format(n, text):
    assert stats.tokens(n) == text


@pytest.mark.parametrize("x, text", [(0, "₹0.00"), (4.1, "₹4.10"), (9.999, "₹10"), (27.4, "₹27"), (74.6, "₹75")])
def test_rupee_format(x, text):
    assert stats.rupees(x) == text
