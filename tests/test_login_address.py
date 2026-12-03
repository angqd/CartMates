"""After a login, a household with no pinned address gets the /address picker (T8 A1)."""
import asyncio

from cartmates.domain import address
from cartmates.swiggy import catalog
from test_swiggy import ADDRESS, Flow, command, conn, make_update, pending_login, rig  # noqa: F401


def login_and_paste(rig, address_id):
    async def go():
        async with Flow(rig, address_id) as f:
            await f.say(command("/status", message_id=20))
            await f.say(command("/login", message_id=21))
            login = pending_login(rig.conn)
            paste = f"http://localhost:8765/callback?code=C&state={login['state']}"
            await f.say(make_update(paste, reply_to_bot=True, message_id=22, user_id=2, name="Rohan"))
            return f
    return asyncio.run(go())


def test_login_without_a_pinned_address_posts_the_picker(rig):
    f = login_and_paste(rig, None)
    texts = f.texts()
    i = texts.index("Logged in to Swiggy ✅ (by Rohan)")
    picker = f.outbox.sent[i + 1]
    assert picker.text.startswith("Pick a delivery address so I can search Swiggy.\nDelivery address: unknown")
    assert [b[0][0] for b in picker.buttons] == ["Office · 1 Test Lane, Faketown", "Flat 12 · 2 Test Road, Faketo…"]  # hint cut to fit 30 chars
    assert address.current(rig.conn) is None  # nothing is pinned until someone taps


def test_login_with_a_pinned_address_posts_no_picker(rig):
    f = login_and_paste(rig, ADDRESS)
    assert not any(s.buttons for s in f.outbox.sent)
    assert not any("Pick a delivery address" in t for t in f.texts())


def test_picker_failure_does_not_fail_the_login(rig, monkeypatch):
    async def boom(client):
        raise RuntimeError("get_addresses down")
    monkeypatch.setattr(catalog, "list_addresses", boom)
    f = login_and_paste(rig, None)
    assert "Logged in to Swiggy ✅ (by Rohan)" in f.texts()
    assert not any("Pick a delivery address" in t for t in f.texts())
