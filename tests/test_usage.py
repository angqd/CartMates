"""M10 usage capture (DESIGN 17.2): one token_usage row per agent turn, committed with the turn's chat_memory rows,
and the swiggy_calls daily counter bumped by the Swiggy client. The real lane, handlers, agent loop, tools and
Swiggy client run against the scripted LLM and the fake MCP server."""
import asyncio
import sqlite3
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx2
import pytest

from cartmates.agent import loop
from cartmates.agent.llm import LLMTurn, LLMUnavailable, OpenAILLM
from cartmates.store import db
from cartmates.swiggy.client import SwiggyClient
from cartmates.swiggy.errors import SwiggyToolError
from tests.test_agent import AgentFlow, call, rig, say, use  # noqa: F401
from tests.test_households import CHAT_A, CHAT_B, House
from tests.test_households import run as run_house
from tests.test_swiggy import Rig


def run(coro):
    return asyncio.run(coro)


def usage_rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM token_usage ORDER BY id")]


def swiggy_rows(conn):
    return {r["tool"]: dict(r) for r in conn.execute("SELECT * FROM swiggy_calls")}


def tokens(turn: LLMTurn, i, c, o, r) -> LLMTurn:
    return LLMTurn(text=turn.text, tool_calls=turn.tool_calls, input_tokens=i, cached_input_tokens=c,
                   output_tokens=o, reasoning_tokens=r)


# ---- token_usage ----

def test_a_turn_writes_one_usage_row_with_tools_outcome_and_summed_tokens(rig):
    async def go():
        async with AgentFlow(rig, [
            tokens(use(call("search_catalog", query="oat drink")), 1000, 400, 50, 20),
            tokens(use(call("add_to_queue", ref="p2v1", qty=2, owners=["me"], original_text="2 oat")), 1200, 900, 40, 0),
            tokens(say("Added 2 Meadow Oat Drink."), 1300, 1000, 30, 10),
        ]) as f:
            await f.ask("2 oat drink")
            return f
    run(go())
    (row,) = usage_rows(rig.conn)
    assert (row["user_id"], row["model"], row["outcome"], row["rounds"], row["tools"]) == \
        (1, "ScriptedLLM", "replied", 3, "search_catalog,add_to_queue")
    assert (row["input_tokens"], row["cached_input_tokens"], row["output_tokens"], row["reasoning_tokens"]) == \
        (3500, 2300, 120, 30)
    assert row["duration_ms"] >= 0 and row["turn_id"] and len(row["turn_id"]) == 12
    user = rig.conn.execute("SELECT * FROM chat_memory WHERE id=?", (row["memory_id"],)).fetchone()
    assert user["role"] == "user" and user["text"].endswith("2 oat drink")
    assert row["ts"] == user["ts"]  # same turn time, UTC ISO like every other table
    assert datetime.fromisoformat(row["ts"]).utcoffset().total_seconds() == 0


def test_llm_down_still_writes_one_row(rig):
    async def go():
        async with AgentFlow(rig, [LLMUnavailable("timeout")]) as f:
            await f.ask("add oat")
    run(go())
    (row,) = usage_rows(rig.conn)
    assert (row["outcome"], row["rounds"], row["tools"], row["input_tokens"], row["output_tokens"]) == \
        ("llm_down", 0, "", 0, 0)


def test_a_crashed_turn_records_failed(rig):
    async def go():
        async with AgentFlow(rig, [tokens(use(call("list_queue")), 500, 0, 10, 0), RuntimeError("boom")]) as f:
            await f.ask("what's queued")
    run(go())
    (row,) = usage_rows(rig.conn)
    assert (row["outcome"], row["rounds"], row["tools"], row["input_tokens"]) == ("failed", 1, "list_queue", 500)
    assert row["memory_id"] is not None


def test_logged_out_without_changes_records_usage_but_no_chat_memory(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.migrate(c)
    r = Rig(tmp_path, c)  # not seeded: logged out

    async def go():
        async with AgentFlow(r, [tokens(use(call("search_catalog", query="oat")), 700, 0, 5, 0)]) as f:
            await f.ask("add oat")
    run(go())
    (row,) = usage_rows(c)
    assert (row["outcome"], row["input_tokens"], row["memory_id"]) == ("logged_out", 700, None)
    assert c.execute("SELECT count(*) FROM chat_memory").fetchone()[0] == 0  # the replay starts clean


def test_usage_row_commits_with_the_chat_memory_rows_or_not_at_all(rig, monkeypatch):
    def broken(*a, **kw):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(loop, "record_turn", broken)

    async def go():
        async with AgentFlow(rig, [say("Hi.")]) as f:
            await f.ask("hello")
    run(go())
    assert usage_rows(rig.conn) == []
    assert rig.conn.execute("SELECT count(*) FROM chat_memory").fetchone()[0] == 0


def test_openai_llm_reads_cached_and_reasoning_tokens_defensively():
    def response(usage):
        return SimpleNamespace(output=[], output_text="hi", usage=usage)

    full = SimpleNamespace(input_tokens=100, output_tokens=30,
                           input_tokens_details=SimpleNamespace(cached_tokens=64),
                           output_tokens_details=SimpleNamespace(reasoning_tokens=12))
    bare = SimpleNamespace(input_tokens=100, output_tokens=30, input_tokens_details=None)
    llm = OpenAILLM("test-key", "gpt-test")
    got = []
    for usage in (full, bare, None):
        async def create(**kw):
            return response(usage)
        llm._client = SimpleNamespace(responses=SimpleNamespace(create=create))
        t = run(llm.respond("i", [], []))
        got.append((t.input_tokens, t.cached_input_tokens, t.output_tokens, t.reasoning_tokens))
    assert got == [(100, 64, 30, 12), (100, 0, 30, 0), (0, 0, 0, 0)]


# ---- swiggy_calls ----

def test_swiggy_calls_count_calls_errors_and_time(rig):
    rig.seed()
    real = rig.mcp.tool_result

    def slow(name, args):
        time.sleep(0.02)
        return real(name, args)
    rig.mcp.tool_result = slow

    async def go():
        async with rig.client.turn():
            await rig.client.call("search_products", {"query": "milk", "addressId": "a"})
            await rig.client.call("search_products", {"query": "oat", "addressId": "a"})
            with pytest.raises(SwiggyToolError):
                await rig.client.call("get_cart", {})  # the fake answers isError
    run(go())
    rows = swiggy_rows(rig.conn)
    day = datetime.now(timezone.utc).date().isoformat()
    assert set(rows) == {"search_products", "get_cart"}
    s, g = rows["search_products"], rows["get_cart"]
    assert (s["day"], s["calls"], s["errors"]) == (day, 2, 0) and s["total_ms"] >= 40
    assert (g["calls"], g["errors"]) == (1, 1) and g["total_ms"] >= 20


def test_logged_out_call_counts_as_an_error(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.migrate(c)
    r = Rig(tmp_path, c)  # not seeded
    with pytest.raises(Exception):
        run(r.client.call("search_products", {"query": "x"}))
    assert (swiggy_rows(c)["search_products"]["calls"], swiggy_rows(c)["search_products"]["errors"]) == (1, 1)


def test_a_client_without_a_connection_counts_nothing(rig):
    rig.seed()
    client = SwiggyClient(rig.auth, "https://mcp.test/im", httpx2.MockTransport(rig.mcp))
    run(client.call("search_products", {"query": "milk", "addressId": "a"}))
    assert swiggy_rows(rig.conn) == {}


# ---- households, migrations ----

def test_two_households_count_only_their_own_usage(house):
    async def go():
        for chat, text in [(CHAT_A, "a1"), (CHAT_B, "b1"), (CHAT_A, "a2")]:
            await house.say(chat, text)
        await house.added(CHAT_A, "a1", "a2")
        await house.added(CHAT_B, "b1")
        await house.idle(house.a)
        await house.idle(house.b)
    run_house(house, go)

    def read(hid):
        conn = sqlite3.connect(f"file:{house.file(hid)}?mode=ro", uri=True)
        try:
            turns = [r[0] for r in conn.execute("SELECT tools FROM token_usage ORDER BY id")]
            calls = conn.execute("SELECT tool, calls FROM swiggy_calls").fetchall()
            return turns, calls
        finally:
            conn.close()
    assert read(house.a) == (["search_catalog,add_to_queue"] * 2, [("search_products", 2)])
    assert read(house.b) == (["search_catalog,add_to_queue"], [("search_products", 1)])


@pytest.fixture
def house(tmp_path, monkeypatch):
    return House(tmp_path, monkeypatch)


def test_usage_migrations_apply_on_an_existing_db_and_twice_is_a_no_op(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT)")
    for file in sorted(db.MIGRATIONS_DIR.glob("00*.sql")):  # a DB from before M10
        conn.executescript("BEGIN;\n" + file.read_text() + "\nCOMMIT;")
        conn.execute("INSERT INTO schema_migrations VALUES (?, 'x')", (file.stem,))
    conn.execute("INSERT INTO chat_memory (ts, role, text) VALUES ('t', 'assistant', 'old reply')")
    assert db.migrate(conn) == ["010_usage", "011_swiggy_calls", "012_guide_sent"]
    assert db.migrate(conn) == []
    assert conn.execute("SELECT text FROM chat_memory").fetchall()[0][0] == "old reply"
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_token_usage_ts" in indexes
