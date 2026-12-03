"""/logout: a Confirm / Cancel question any member may answer. Confirm forgets the household's Swiggy tokens.
End to end: update -> adapter -> lane -> handlers -> the real SwiggyAuth and SecretStore, with the fake servers."""
import asyncio

from cartmates.handlers import LOGIN_STEPS, PARKED_REPLY
from cartmates.telegram.events import CallbackTap, Message
from tests.test_households import CHAT_A, CHAT_B, House, run  # noqa: F401
from tests.test_households import house  # noqa: F401  (fixture)
from tests.test_swiggy import Flow, command, conn, kv, pending_login, rig  # noqa: F401
from tests.test_telegram import GROUP, make_update

BUSY = "An order is being placed. Try /logout after it finishes."


async def tap(f: Flow, message_id: int, data: str, user_id: int = 1, name: str = "Priya") -> None:
    await f.lane.submit(CallbackTap(GROUP, message_id, user_id, name, data, tap_id=f"t{message_id}{data}"))
    await asyncio.sleep(0.3)


def question(f: Flow):
    """The logout question: (its message id in the FakeOutbox, its Confirm data, its Cancel data)."""
    i, sent = next((i, s) for i, s in enumerate(f.outbox.sent) if s.text.startswith("Log this group out"))
    (confirm, cancel), = sent.buttons
    assert [confirm[0], cancel[0]] == ["Confirm", "Cancel"]
    return 1000 + i, confirm[1], cancel[1]


def add_order(conn, status: str) -> None:
    conn.execute("INSERT OR IGNORE INTO members (user_id, display_name, joined_at) VALUES (1, 'Priya', 'x')")
    conn.execute("INSERT INTO orders (status, scope, proposed_by, proposed_at, queue_version) "
                 "VALUES (?, 'all', 1, '2026-12-01T00:00:00Z', 0)", (status,))


def no_tokens(rig) -> bool:
    return rig.auth.store.get("swiggy") == {"client_id": "swiggy-mcp"}


def test_confirm_logs_out_names_the_login_and_the_next_request_parks(rig):
    async def go():
        async with Flow(rig) as f:
            await f.say(command("/login", message_id=10))
            state = pending_login(rig.conn)["state"]
            await f.say(make_update(f"http://localhost:8765/callback?code=c&state={state}",
                                    reply_to_bot=True, message_id=11, user_id=2, name="Rohan"))
            assert rig.auth.logged_in()
            await f.say(command("/logout", message_id=12))
            mid, confirm, _ = question(f)
            await tap(f, mid, confirm)  # Priya confirms Rohan's login away
            await f.say(command("/address", message_id=13))
            return f, mid
    f, mid = asyncio.run(go())
    assert "Log this group out of Swiggy? (currently Rohan's login)" in f.texts()
    assert (GROUP, mid, "Logged out of Swiggy by Priya. Send /login to log in again.") in f.outbox.edited
    assert not rig.auth.logged_in() and no_tokens(rig)
    assert kv(rig.conn, "auth_state") == "logged_out"
    assert f.texts()[-3:-1] == [LOGIN_STEPS, f.texts()[-2]] and f.texts()[-2].startswith("https://")
    assert f.texts()[-1] == PARKED_REPLY
    (raw,) = rig.conn.execute("SELECT ciphertext FROM secrets WHERE name='swiggy'").fetchone()
    assert b"access-" not in raw and b"refresh-" not in raw
    assert rig.conn.execute("SELECT count(*) FROM pending WHERE kind='logout'").fetchone()[0] == 0


def test_confirm_drops_a_pending_login_and_unknown_name_says_logged_in(rig):
    async def go():
        async with Flow(rig) as f:
            await f.say(command("/login", message_id=10))  # logged out: a pending login is created
            rig.seed()  # then logged in some other way, with no name recorded
            await f.say(command("/logout", message_id=11))
            mid, confirm, _ = question(f)
            await tap(f, mid, confirm, user_id=2, name="Rohan")
            return f
    f = asyncio.run(go())
    assert "Log this group out of Swiggy? (currently logged in)" in f.texts()
    assert pending_login(rig.conn) is None
    assert not rig.auth.logged_in()
    assert f.outbox.edited[-1][2] == "Logged out of Swiggy by Rohan. Send /login to log in again."


def test_cancel_keeps_the_login(rig):
    rig.seed()
    async def go():
        async with Flow(rig) as f:
            await f.say(command("/logout", message_id=10))
            mid, confirm, cancel = question(f)
            await tap(f, mid, cancel, user_id=2, name="Rohan")
            await tap(f, mid, confirm)  # the question is gone
            return f, mid
    f, mid = asyncio.run(go())
    assert f.outbox.edited == [(GROUP, mid, "Still logged in.")]
    assert f.outbox.answers[-1][1] == "This choice expired"
    assert rig.auth.logged_in() and rig.auth._load()["access_token"] == "access-1"


def test_refused_while_an_order_is_checking_out_both_command_and_tap(rig):
    rig.seed()
    async def go():
        async with Flow(rig) as f:
            add_order(rig.conn, "checking_out")
            await f.say(command("/logout", message_id=10))
            assert f.texts() == [BUSY]
            rig.conn.execute("UPDATE orders SET status='placed'")
            await f.say(command("/logout", message_id=11))
            mid, confirm, _ = question(f)
            rig.conn.execute("UPDATE orders SET status='checking_out'")
            await tap(f, mid, confirm)
            return f
    f = asyncio.run(go())
    assert f.outbox.answers[-1][1:] == (BUSY, True)
    assert f.outbox.edited == []
    assert rig.auth.logged_in()


def test_refused_while_an_order_is_unknown(rig):
    rig.seed()
    add_order(rig.conn, "unknown")
    async def go():
        async with Flow(rig) as f:
            await f.say(command("/logout", message_id=10))
            return f
    assert asyncio.run(go()).texts() == [BUSY]
    assert rig.auth.logged_in()


def test_not_logged_in(rig):
    async def go():
        async with Flow(rig) as f:
            await f.say(command("/logout", message_id=10))
            return f
    f = asyncio.run(go())
    assert f.texts() == ["Not logged in to Swiggy."]
    assert rig.conn.execute("SELECT count(*) FROM pending").fetchone()[0] == 0


def test_an_expired_question_cannot_be_confirmed(rig):
    rig.seed()
    async def go():
        async with Flow(rig) as f:
            await f.say(command("/logout", message_id=10))
            mid, confirm, _ = question(f)
            rig.conn.execute("UPDATE pending SET expires_at='2000-01-01T00:00:00+00:00' WHERE kind='logout'")
            await tap(f, mid, confirm)
            return f
    f = asyncio.run(go())
    assert f.outbox.answers[-1][1] == "This choice expired"
    assert f.outbox.edited == []
    assert rig.auth.logged_in()


def test_logging_out_household_a_leaves_b_logged_in(house):  # noqa: F811
    async def go():
        await house.say(CHAT_B, "b1")  # B's lane is up and logged in before A logs out
        await house.added(CHAT_B, "b1")
        await house.router.submit(Message(CHAT_A, 1, 1, "Priya", "/logout", is_command=True, command="logout"))
        await house.until(lambda: any(t.startswith("Log this group out") for t in house.replies(CHAT_A)),
                          "the logout question in A")
        i, sent = next((i, s) for i, s in enumerate(house.outbox.sent) if s.chat_id == CHAT_A)
        (confirm, _), = sent.buttons
        await house.router.submit(CallbackTap(CHAT_A, 1000 + i, 2, "Rohan", confirm[1], "t"))
        await house.until(lambda: house.outbox.edited, "the logout edit in A")
        await house.say(CHAT_B, "b2")  # B still reaches Swiggy
        await house.added(CHAT_B, "b2")
        a, b = house.router.handlers_for(house.a).auth, house.router.handlers_for(house.b).auth
        return a.logged_in(), b.logged_in(), 1000 + i  # read before the router closes the files
    a_in, b_in, mid = run(house, go)
    assert house.outbox.edited == [(CHAT_A, mid, "Logged out of Swiggy by Rohan. Send /login to log in again.")]
    assert not a_in and b_in
    assert house.lines(house.b) == ["b1", "b2"]
