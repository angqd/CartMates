"""Pausing households for repairs: `admin pause/resume/households/broadcast` against a real registry and real
household files, and the router's paused reply. Telegram is a fake HTTP transport; nothing touches the network."""
import json
import sqlite3

import httpx
import pytest

from cartmates import admin, registry
from cartmates.admin import add_household
from cartmates.config import load_config
from tests.test_households import UNKNOWN_CHAT, House, run

# Copied from the spec on purpose rather than imported from the router.
PAUSED_REPLY = "CartMates is paused in this group for repairs. The host will post here when it's back."
TOKEN = "123456:FAKE-token-that-must-never-show"
CHATS = {1: -100101, 2: -100102, 3: -100103, 4: -100104}


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Four households made by add-household; 4 is broken. main() runs in-process with this DATA_DIR."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    config = load_config()
    for hid, chat in CHATS.items():
        assert add_household(config, chat) == hid
    reg = registry.open(config.registry_path)
    registry.set_status(reg, 4, "broken")
    reg.close()
    return config


def statuses(config) -> dict[int, str]:
    reg = registry.open(config.registry_path)
    try:
        return {r[0]: r[1] for r in reg.execute("SELECT id, status FROM households")}
    finally:
        reg.close()


def write(config, hid: int, *sql: str) -> None:
    conn = sqlite3.connect(config.household_db(hid), isolation_level=None)
    conn.execute("INSERT OR IGNORE INTO members (user_id, display_name, joined_at) VALUES (1, 'Priya', 'x')")
    for s in sql:
        conn.execute(s)
    conn.close()


def order_in_flight(config, hid: int, status: str = "quoting") -> None:
    write(config, hid, "INSERT INTO orders (status, scope, proposed_by, proposed_at, queue_version) "
                       f"VALUES ('{status}', 'all', 1, '2026-12-21T10:00:00+00:00', 1)")


def cli(capsys, *args) -> tuple[int, str, str]:
    code = admin.main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


# ---- pause / resume ----

def test_pause_refuses_a_household_with_an_order_in_flight_and_force_overrides(host, capsys):
    order_in_flight(host, 2, "checking_out")
    write(host, 3, "INSERT INTO orders (status, scope, proposed_by, proposed_at, queue_version) "
                   "VALUES ('placed', 'all', 1, 'x', 1)")  # finished orders don't block

    code, out, err = cli(capsys, "pause", "1", "2", "3", "4")
    assert code == 1
    assert "household 2" in err and "in flight" in err and "household 1" not in err
    assert statuses(host) == {1: "inactive", 2: "active", 3: "inactive", 4: "broken"}
    assert "changed" in out.splitlines()[1] and out.splitlines()[2].split() == ["2", "active", "active"]

    code, out, err = cli(capsys, "pause", "2", "--force")
    assert code == 0 and err == ""
    assert statuses(host)[2] == "inactive"
    assert out.splitlines()[1].split() == ["2", "active", "inactive", "changed"]


def test_pause_is_idempotent_and_never_touches_broken_or_deleted(host, capsys):
    reg = registry.open(host.registry_path)
    registry.set_status(reg, 3, "deleted")
    reg.close()
    assert cli(capsys, "pause", "1", "3", "4")[0] == 0
    code, out, _ = cli(capsys, "pause", "1", "3", "4")
    assert code == 0 and "changed" not in out
    assert statuses(host) == {1: "inactive", 2: "active", 3: "deleted", 4: "broken"}


def test_pause_all_except_pauses_every_other_active_household(host, capsys):
    code, out, _ = cli(capsys, "pause", "--all-except", "1")
    assert code == 0
    assert statuses(host) == {1: "active", 2: "inactive", 3: "inactive", 4: "broken"}
    assert [line.split()[0] for line in out.splitlines()[1:]] == ["2", "3"]
    assert cli(capsys, "pause", "1", "--all-except", "2")[0] == 1  # both: refused, nothing changes
    assert cli(capsys, "pause")[0] == 1
    assert statuses(host)[1] == "active"


def test_resume_sets_paused_households_back_to_active_only(host, capsys):
    cli(capsys, "pause", "--all-except", "3")
    code, out, _ = cli(capsys, "resume", "1", "4")
    assert code == 0
    assert statuses(host) == {1: "active", 2: "inactive", 3: "active", 4: "broken"}
    assert out.splitlines()[1].split() == ["1", "inactive", "active", "changed"]
    assert out.splitlines()[2].split() == ["4", "broken", "broken"]
    assert cli(capsys, "resume", "--all")[0] == 0
    assert statuses(host) == {1: "active", 2: "active", 3: "active", 4: "broken"}


# ---- households ----

def test_households_lists_status_chat_queued_lines_and_last_activity(host, capsys):
    write(host, 1,
          "INSERT INTO queue_lines (spin_id, name, qty, added_by, added_at, slot) VALUES ('s', 'Milk', 1, 1, 'x', 1)",
          "INSERT INTO queue_lines (spin_id, name, qty, added_by, added_at, slot) VALUES ('s', 'Eggs', 1, 1, 'x', 2)",
          "INSERT INTO queue_lines (spin_id, name, qty, added_by, added_at, status) "
          "VALUES ('s', 'Gone', 1, 1, 'x', 'removed')",
          "INSERT INTO events (ts, kind) VALUES ('2026-12-20T09:00:00+00:00', 'x')",
          "INSERT INTO events (ts, kind) VALUES ('2026-12-21T08:30:00+00:00', 'x')")
    host.household_db(3).unlink()
    code, out, _ = cli(capsys, "households")
    assert code == 0
    rows = {int(line.split()[0]): line.split() for line in out.splitlines()[1:]}
    assert rows[1] == ["1", "active", str(CHATS[1]), "2", "2026-12-21T08:30:00+00:00"]
    assert rows[2] == ["2", "active", str(CHATS[2]), "0", "-"]
    assert rows[3][:3] == ["3", "active", str(CHATS[3])] and "unreadable" in out
    assert rows[4][1] == "broken"


# ---- broadcast ----

class FakeTelegram:
    """The Bot API's sendMessage behind httpx.MockTransport. Fails chats listed in `fail` with that code, and
    raises a transport error whose text holds the URL (as httpx's do) for chats in `crash`."""

    def __init__(self, fail: dict[int, int] | None = None, crash: set[int] = frozenset()):
        self.sent: list[tuple[int, str]] = []
        self.fail = fail or {}
        self.crash = crash

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegram.org" and request.url.path.endswith("/sendMessage")
        body = json.loads(request.content)
        if body["chat_id"] in self.crash:
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
        if body["chat_id"] in self.fail:
            return httpx.Response(self.fail[body["chat_id"]], json={"ok": False, "description": "Forbidden"})
        self.sent.append((body["chat_id"], body["text"]))
        return httpx.Response(200, json={"ok": True, "result": {}})


@pytest.fixture
def telegram(monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(admin, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handler)))
    return fake


def test_broadcast_goes_to_active_households_by_default(host, capsys, telegram):
    cli(capsys, "pause", "3")
    code, out, _ = cli(capsys, "broadcast", "Back soon")
    assert code == 0
    assert telegram.sent == [(CHATS[1], "Back soon"), (CHATS[2], "Back soon")]
    assert out.count(" sent") == 2 and TOKEN not in out


def test_broadcast_selects_by_status_and_ids(host, capsys, telegram):
    cli(capsys, "pause", "2", "3")
    cli(capsys, "broadcast", "fixed", "--status", "inactive", "--ids", "3", "1")
    assert telegram.sent == [(CHATS[3], "fixed")]
    cli(capsys, "broadcast", "all of you", "--status", "all")
    assert [c for c, t in telegram.sent if t == "all of you"] == [CHATS[1], CHATS[2], CHATS[3], CHATS[4]]


def test_broadcast_dry_run_lists_targets_and_sends_nothing(host, capsys, telegram):
    code, out, _ = cli(capsys, "broadcast", "hi", "--dry-run")
    assert code == 0 and telegram.sent == []
    assert [line.split()[1] for line in out.splitlines()] == ["1", "2", "3"]
    assert all("would send" in line for line in out.splitlines())


def test_a_failed_send_shows_the_code_or_error_type_and_never_the_token(host, capsys, telegram):
    telegram.fail = {CHATS[1]: 403}
    telegram.crash = {CHATS[2]}
    code, out, err = cli(capsys, "broadcast", "hello")
    assert code == 1
    lines = out.splitlines()
    assert "failed: HTTP 403" in lines[0]
    assert "failed: ConnectError" in lines[1]
    assert lines[2].endswith("sent") and telegram.sent == [(CHATS[3], "hello")]
    assert TOKEN not in out + err and "FAKE-token" not in out + err


def test_broadcast_without_a_token_is_refused(host, capsys, telegram, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    code, _, err = cli(capsys, "broadcast", "hello")
    assert code == 1 and err.startswith("refused:") and telegram.sent == []


# ---- the router's paused reply ----

@pytest.fixture
def house(tmp_path, monkeypatch):
    return House(tmp_path, monkeypatch)


def pause_in_registry(house: House, hid: int) -> None:
    house.reg.execute("UPDATE households SET status='inactive' WHERE id=?", (hid,))


def test_a_paused_group_gets_the_paused_reply_once_per_ten_minutes_and_no_llm(house):
    pause_in_registry(house, house.b)
    chat_b = registry.chat_for(house.reg, house.b)

    async def go():
        await house.say(chat_b, "add milk")
        await house.say(chat_b, "add eggs")  # same window: no second reply
        house.now[0] += 599
        await house.say(chat_b, "hello?")
        house.now[0] += 2
        await house.say(chat_b, "still there?")  # 601 s after the first reply
    run(house, go)
    assert house.replies(chat_b) == [PAUSED_REPLY, PAUSED_REPLY]
    assert house.llm(house.b).calls == 0
    assert house.opened_household_files() == []


def test_resuming_serves_the_group_again_without_a_restart(house):
    pause_in_registry(house, house.a)
    chat_a = registry.chat_for(house.reg, house.a)

    async def go():
        await house.say(chat_a, "add milk")
        house.reg.execute("UPDATE households SET status='active' WHERE id=?", (house.a,))
        await house.say(chat_a, "oat drink")
        await house.added(chat_a, "oat drink")
    run(house, go)
    assert house.replies(chat_a)[0] == PAUSED_REPLY


def test_an_unknown_chat_still_gets_the_not_set_up_reply(house):
    pause_in_registry(house, house.a)

    async def go():
        await house.say(UNKNOWN_CHAT, "add milk")
        await house.say(UNKNOWN_CHAT, "add milk")
    run(house, go)
    replies = house.replies(UNKNOWN_CHAT)
    assert len(replies) == 2 and all(str(UNKNOWN_CHAT) in r and r != PAUSED_REPLY for r in replies)
