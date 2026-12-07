"""HP1: /help is the onboarding guide, and a new household gets it once, on its first message. End to end:
real registry and household files from cartmates.admin.add_household, the real LaneRouter, adapter, lanes and
Handlers; fake Swiggy, LLM and Telegram (tests/test_households.py's House)."""
import asyncio
import sqlite3

import pytest

from cartmates.__main__ import handlers_factory
from cartmates.handlers import GUIDE, GUIDE_KEY, Handlers
from cartmates.store import db
from cartmates.telegram.outbox import FakeOutbox
from tests.test_households import CHAT_A, CHAT_B, House, run
from tests.test_swiggy import Rig
from tests.test_telegram import cmd, make_update

GUIDE_BOT = "HomeCartBot"  # not the adapter's name, so the guide's @name provably comes from the handlers


class GuideHouse(House):
    """House with the guide on, as __main__.handlers_factory builds it."""

    def __init__(self, tmp_path, monkeypatch, logged_in: bool):
        self.logged_in = logged_in
        super().__init__(tmp_path, monkeypatch)

    def make_handlers(self, hid, conn, group):
        rig = Rig(None, conn)
        if self.logged_in:
            rig.seed()
        return Handlers(conn, self.outbox, group, rig.auth, rig.client, self.llm(hid), self.config.free_delivery_min,
                        bot_username=GUIDE_BOT, onboarding=True)

    async def command(self, chat_id: int, name: str) -> None:
        self._next_msg += 1
        await self.adapter.on_update(make_update(f"/{name}", chat_id=chat_id, entities=cmd(f"/{name}"),
                                                 message_id=self._next_msg))

    async def settle(self, hid: int) -> None:
        await self.idle(hid)
        await asyncio.sleep(0.05)


def guide_flag(house: House, hid: int) -> bool:
    conn = sqlite3.connect(house.config.household_db(hid))
    try:
        return conn.execute("SELECT 1 FROM kv WHERE key=?", (GUIDE_KEY,)).fetchone() is not None
    finally:
        conn.close()


@pytest.fixture
def logged_out(tmp_path, monkeypatch):
    return GuideHouse(tmp_path, monkeypatch, logged_in=False)


@pytest.fixture
def logged_in(tmp_path, monkeypatch):
    return GuideHouse(tmp_path, monkeypatch, logged_in=True)


EXPECTED = GUIDE.format(bot=GUIDE_BOT)


def test_a_new_household_starts_without_the_flag(logged_out):
    assert not guide_flag(logged_out, logged_out.a) and not guide_flag(logged_out, logged_out.b)


def test_logged_out_first_mention_gets_the_guide_and_nothing_else(logged_out):
    h = logged_out

    async def go():
        await h.via_telegram(CHAT_A, "add 2 oat drink")
        await h.settle(h.a)
    run(h, go)
    assert [(s.chat_id, s.text, s.reply_to) for s in h.outbox.sent] == [(CHAT_A, EXPECTED, h._next_msg)]
    assert h.llm(h.a).calls == 0
    assert guide_flag(h, h.a) and not guide_flag(h, h.b)


def test_logged_in_first_mention_gets_the_guide_then_the_normal_reply_and_the_second_no_guide(logged_in):
    h = logged_in

    async def go():
        await h.via_telegram(CHAT_A, "first")
        await h.added(CHAT_A, "first")
        await h.via_telegram(CHAT_A, "second")
        await h.added(CHAT_A, "second")
        await h.settle(h.a)
    run(h, go)
    assert h.replies(CHAT_A) == [EXPECTED, "Added first", "Added second"]
    assert f"@{GUIDE_BOT} add 2 amul taaza for me and Rohan" in h.replies(CHAT_A)[0]


def test_second_mention_while_logged_out_goes_on_normally(logged_out):
    h = logged_out

    async def go():
        await h.via_telegram(CHAT_A, "hi")
        await h.settle(h.a)
        await h.command(CHAT_A, "list")
        await h.settle(h.a)
    run(h, go)
    assert h.replies(CHAT_A) == [EXPECTED, "Queue is empty."]


def test_help_first_sends_one_guide(logged_in):
    h = logged_in

    async def go():
        await h.command(CHAT_A, "help")
        await h.settle(h.a)
        await h.command(CHAT_A, "help")  # /help later is the same text
        await h.settle(h.a)
    run(h, go)
    assert h.replies(CHAT_A) == [EXPECTED, EXPECTED]


def test_login_first_while_logged_out_gets_the_guide_then_the_login_steps(logged_out):
    h = logged_out

    async def go():
        await h.command(CHAT_A, "login")
        await h.settle(h.a)
    run(h, go)
    texts = h.replies(CHAT_A)
    assert texts[0] == EXPECTED and texts[1].startswith("Swiggy login:")


def test_taps_do_not_trigger_the_guide(logged_in):
    h = logged_in

    async def go():
        from cartmates.telegram.events import CallbackTap
        await h.router.submit(CallbackTap(CHAT_A, 77, 1, "Priya", "v:999:0", tap_id="t1"))
        await h.settle(h.a)
    run(h, go)
    assert h.outbox.sent == [] and not guide_flag(h, h.a)


def test_an_existing_household_never_gets_the_guide(logged_in):
    """As on prod: a household file with members from before migration 012 is migrated when its lane opens it."""
    h = logged_in
    path = h.config.household_db(h.a)
    conn = db.connect(path)
    conn.execute("INSERT INTO members (user_id, display_name, joined_at) VALUES (5, 'Rohan', 'x')")
    conn.execute("DELETE FROM schema_migrations WHERE version='012_guide_sent'")  # a file from before 012
    assert not conn.execute("SELECT 1 FROM kv WHERE key=?", (GUIDE_KEY,)).fetchone()
    conn.close()

    async def go():
        await h.via_telegram(CHAT_A, "first")
        await h.added(CHAT_A, "first")
        await h.settle(h.a)
        await h.via_telegram(CHAT_B, "other")  # B is new: it still gets the guide
        await h.added(CHAT_B, "other")
        await h.settle(h.b)
    run(h, go)
    assert h.replies(CHAT_A) == ["Added first"]
    assert h.replies(CHAT_B) == [EXPECTED, "Added other"]


def test_migration_012_marks_only_files_with_members_or_orders(tmp_path):
    def before_012(name):
        conn = db.connect(tmp_path / name)
        conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT)")
        for file in sorted(db.MIGRATIONS_DIR.glob("*.sql")):
            if file.stem < "012":
                conn.executescript("BEGIN;\n" + file.read_text() + "\nCOMMIT;")
                conn.execute("INSERT INTO schema_migrations VALUES (?, 'x')", (file.stem,))
        return conn

    empty, members, ordered = before_012("e.db"), before_012("m.db"), before_012("o.db")
    members.execute("INSERT INTO members (user_id, display_name, joined_at) VALUES (1, 'Priya', 'x')")
    ordered.execute("PRAGMA foreign_keys=OFF")  # an order whose member row is gone: only the order counts here
    ordered.execute("INSERT INTO orders (status, scope, proposed_by, proposed_at, queue_version)"
                    " VALUES ('cancelled', 'all', 1, 'x', 0)")
    flags = []
    for conn in (empty, members, ordered):
        assert db.migrate(conn) == ["012_guide_sent"]
        flags.append(conn.execute("SELECT 1 FROM kv WHERE key=?", (GUIDE_KEY,)).fetchone() is not None)
        conn.close()
    assert flags == [False, True, True]


def test_the_real_factory_turns_the_guide_on_with_the_bot_username(tmp_path, logged_out):
    h = logged_out
    conn = db.connect(h.config.household_db(h.a))
    from cartmates.domain.group import GroupChat
    make = handlers_factory(h.config, FakeOutbox(), GUIDE_BOT)
    handlers = make(h.a, conn, GroupChat(h.reg, h.a))
    assert handlers.onboarding and handlers.household_id == h.a and handlers.reg is h.reg
    assert f"@{GUIDE_BOT} what coffee is there?" in handlers.guide()
    conn.close()
    h.reg.close()
