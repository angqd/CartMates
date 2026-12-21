"""Swiggy restricting one household's account (BUGS PE1, CK1, L5, LG1; DESIGN 7.1, 7.3, 7.4, 8). The real handlers, executor
and login code run against the fake Swiggy servers; no real Swiggy and no write tool on a real server."""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx2
import pytest

from cartmates.domain import account
from cartmates.swiggy import cart
from cartmates.swiggy.errors import SwiggyToolError, describe
from cartmates.telegram.outbox import UrlButton
from test_orders import GROUP, PRIYA, Env, conn, run, seed_queue  # noqa: F401
from test_swiggy import Flow, command, make_update, pending_login, rig  # noqa: F401
from test_upi import PAY_URL, SUCCESS, PENDING, UpiEnv

ALERT = 555
HOUSEHOLD = 7
OLD_SHAPE = {"platforms": {"mobile": {"groupName": "UPI", "methods": [{"id": "gpay"}]}}}
NEW_SHAPE = {"allMethods": [], "agenticPaymentEligible": False, "paymentAmount": None,
             "placeOrderToolName": "checkout", "imWidgetV2Eligible": True}


def with_alerts(env):
    env.h.alert_chat_id, env.h.household_id = ALERT, HOUSEHOLD
    return env


def alerts(outbox):
    return [s.text for s in outbox.sent if s.chat_id == ALERT]


def group_texts(outbox):
    return [s.text for s in outbox.sent if s.chat_id == GROUP]


def payments(env, eligible, answer=None):
    """Make get_payment_options answer in the healthy (old) or restricted (new) shape, or with `answer`."""
    async def options(args):
        return answer if answer is not None else OLD_SHAPE if eligible else NEW_SHAPE
    env.swiggy.get_payment_options = options
    env.h.swiggy.get_payment_options = options  # the bill card goes through the handler's client


# ---- PE1: agent payments off ----

GPAY = {"id": "gpay", "name": "Google Pay", "intentApp": "gpay://upi/"}
PHONEPE = {"id": "phonepe", "name": "PhonePe", "intentApp": "phonepe://"}


@pytest.mark.parametrize("data, ok, upi", [
    (OLD_SHAPE, True, True),                                                  # old shape: fine
    ({}, True, True), (None, True, True), ({"cod": {"available": True}}, True, True),
    (NEW_SHAPE, False, False),                                                # eligible false and no methods
    ({**NEW_SHAPE, "agenticPaymentEligible": True}, False, False),            # empty allMethods alone: off
    ({"allMethods": []}, False, False),
    ({"agenticPaymentEligible": False, "allMethods": [GPAY]}, False, False),  # the flag alone: off
    ({"allMethods": [GPAY, PHONEPE], "agenticPaymentEligible": True}, True, True),
    ({"allMethods": [PHONEPE, {"name": "Cash on Delivery", "id": "COD"}]}, True, False),  # no GPay: UPI off
    ({"allMethods": ["gpay://upi/"]}, True, True), ({"allMethods": [{"app": "GPAY"}]}, True, True),
])
def test_payment_options_shapes(data, ok, upi):
    got = cart.read_payment_options(data, "gpay://upi/")
    assert (got.agent_payments_ok, got.upi_ok) == (ok, upi)


def test_upi_app_is_matched_against_the_configured_one():
    data = {"allMethods": [PHONEPE]}
    assert cart.read_payment_options(data, "phonepe://").upi_ok
    assert not cart.read_payment_options(data, "gpay://upi/").upi_ok


@pytest.fixture
def env(conn):
    seed_queue(conn)
    return with_alerts(UpiEnv(conn))


def test_payments_off_card_has_no_buttons_and_cannot_be_confirmed(env):
    payments(env, False)
    run(env.say("/order all"))
    card = env.outbox.sent[0]
    assert card.buttons is None
    assert card.text.endswith(account.PAYMENTS_OFF_TEXT) and "To Pay: ₹277.60" in card.text
    assert "pay by UPI now" not in card.text
    assert env.statuses() == ["cancelled"] and env.order(1)["error"] == account.PAYMENTS_OFF_TEXT
    run(env.tap("o:1:c"))  # an old client or a forged tap still can't claim it
    assert env.outbox.answers[-1] == ("tap", "Already handled", False)
    assert env.swiggy.n("checkout") == 0 and env.line_statuses() == ["queued"] * 3
    assert alerts(env.outbox) == [f"Household {HOUSEHOLD}: Swiggy turned off agent payments for this account "
                                  "(agenticPaymentEligible: false). Bill cards come without Confirm buttons "
                                  "until it is back."]
    run(env.say("/order all"))  # not blocked, and no second alert for the same state
    assert env.statuses() == ["cancelled", "cancelled"] and len(alerts(env.outbox)) == 1
    assert "turned off ordering through the bot" in run(env.say("/status"))


def test_payments_back_on_clears_the_flag_with_one_alert(env):
    payments(env, False)
    run(env.say("/order all"))
    payments(env, True)
    run(env.say("/order all"))
    assert env.statuses() == ["cancelled", "proposed"] and env.outbox.sent[-2].buttons  # the alert is last
    assert alerts(env.outbox)[-1] == f"Household {HOUSEHOLD}: Swiggy agent payments are back on for this account."
    assert account.flag(env.conn, account.PAYMENTS_OFF) is None


@pytest.mark.parametrize("method", ["c", "u"])
def test_payments_off_at_confirm_fails_cleanly_without_checkout(env, method):
    run(env.say("/order all"))  # healthy when the card was made
    assert env.outbox.sent[0].buttons
    payments(env, False)
    run(env.tap(f"o:1:{method}"))
    assert env.swiggy.n("checkout") == 0 and env.swiggy.n("get_orders") == 0
    o = env.order(1)
    assert o["status"] == "failed" and o["error"] == account.PAYMENTS_OFF_TEXT  # failed, not unknown
    assert env.line_statuses() == ["queued"] * 3
    assert f"Order #1: {account.PAYMENTS_OFF_TEXT} Its items are still in the queue." in group_texts(env.outbox)
    assert env.outbox.edited[-1][2] == f"Order #1: {account.PAYMENTS_OFF_TEXT}"
    assert len(alerts(env.outbox)) == 1


def test_empty_all_methods_alone_turns_payments_off(env):
    payments(env, True, {"allMethods": [], "placeOrderToolName": "checkout"})
    run(env.say("/order all"))
    assert env.outbox.sent[0].buttons is None and env.statuses() == ["cancelled"]


def test_methods_without_our_upi_app_offer_cash_only(env):
    payments(env, True, {"allMethods": [PHONEPE], "agenticPaymentEligible": True})
    run(env.say("/order all"))
    card = env.outbox.sent[0]
    assert card.buttons == [[("Cash ₹277.60", "o:1:c")], [("Cancel", "o:1:x")]]
    assert card.text.endswith("Payment: cash on delivery. Swiggy isn't offering GPay UPI for this account right now.")
    assert env.statuses() == ["proposed"] and alerts(env.outbox) == []
    run(env.tap("o:1:c"))  # cash still goes through
    assert env.swiggy.n("checkout") == 1 and env.order(1)["status"] == "placed"


def test_upi_confirm_when_swiggy_stops_listing_our_app_fails_without_checkout(env):
    run(env.say("/order all"))
    payments(env, True, {"allMethods": [PHONEPE]})
    run(env.tap("o:1:u"))
    assert env.swiggy.n("checkout") == 0
    o = env.order(1)
    assert o["status"] == "failed" and o["error"].startswith("Swiggy isn't offering GPay UPI for this account")
    assert env.line_statuses() == ["queued"] * 3


def test_payment_options_error_at_confirm_does_not_block(env):
    run(env.say("/order all"))

    async def broken(args):
        raise SwiggyToolError("options down")
    env.swiggy.get_payment_options = broken
    env.swiggy.statuses = [PENDING, SUCCESS]
    run(env.tap("o:1:u"))
    assert env.order(1)["status"] == "placed"


def test_no_free_delivery_nudge_while_payments_are_off(env):
    account.set_payments_off(env.conn, True)
    from cartmates.domain import nudge
    run(nudge.maybe_nudge(env.conn, env.outbox, env.swiggy, "addr1__XYZ", GROUP, PRIYA, 1))
    assert env.swiggy.n("update_cart") == 0 and env.outbox.sent == []


# ---- CK1: the UPI amount must be the bill's ----

def intent(am):
    return f"gpay://upi/pay?pa=shop@bank&am={am}&tr=P1&cu=INR"


def checkout_answer(env, url):
    original = env.swiggy.checkout

    async def checkout(args):
        result = await original(args)
        return {**result, "upiIntentUrl": url}
    env.swiggy.checkout = checkout


def test_amount_mismatch_sends_no_pay_link_and_fails(env, caplog):
    caplog.set_level(logging.DEBUG)
    checkout_answer(env, intent("650.00"))
    run(env.say("/order all"))
    run(env.tap("o:1:u"))
    assert not any(isinstance(b, UrlButton) for s in env.outbox.sent for row in (s.buttons or []) for b in row)
    assert env.swiggy.n("confirm_order") == 1 and env.swiggy.n("check_payment_status") == 0
    text = "Swiggy's payment amount (₹650) doesn't match the bill (₹277.60), so I stopped. Nothing was charged."
    assert env.order(1)["status"] == "failed" and env.line_statuses() == ["queued"] * 3
    assert f"Order #1: {text} Its items are still in the queue." in group_texts(env.outbox)
    assert alerts(env.outbox) == [f"Household {HOUSEHOLD}: Order #1: Swiggy's UPI amount ₹650 doesn't match the "
                                  "bill ₹277.60. Pay link not sent, order failed (CK1)."]
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "₹650" in logs and "upi/pay" not in logs and PAY_URL not in logs
    run(env.say("/order all"))  # not blocked
    assert env.statuses() == ["failed", "proposed"]


@pytest.mark.parametrize("am", ["277.60", "277.00", "278.50"])  # within ₹1 of ₹277.60
def test_matching_amount_sends_the_pay_link(env, am):
    checkout_answer(env, intent(am))
    env.swiggy.statuses = [PENDING, SUCCESS]
    run(env.say("/order all"))
    run(env.tap("o:1:u"))
    assert env.outbox.sent[1].buttons == [[UrlButton("Pay ₹277.60 in GPay", PAY_URL)]]
    assert env.order(1)["status"] == "placed" and alerts(env.outbox) == []


def test_unreadable_amount_keeps_going_with_a_warning(env, caplog):
    env.swiggy.statuses = [PENDING, SUCCESS]  # the fake's intent link has no am=
    run(env.say("/order all"))
    run(env.tap("o:1:u"))
    assert env.order(1)["status"] == "placed"
    assert any("could not read the UPI amount" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("result, paise", [
    ({"upiIntentUrl": intent("327.00")}, 32700), ({"upiIntentUrl": "upi://pay?am=12.5&pa=x"}, 1250),
    ({"upiIntentUrl": "gpay://upi/pay?pa=x"}, None), ({"upiIntentUrl": intent("soon")}, None), ({}, None)])
def test_upi_amount_parsing(result, paise):
    assert cart.upi_amount_paise(result) == paise


# ---- LG1: Swiggy's error details in the logs ----

def test_describe_keeps_the_message_and_report_id_but_no_links():
    e = SwiggyToolError("Place-order error: Something went wrong. Report id ERR-MXRDXCB5-T10G. "
                        "Retry at https://mcp.example.test/x?code=SECRET and Bearer abc.def " + "x" * 300)
    text = describe(e)
    assert text.startswith("SwiggyToolError: Place-order error: Something went wrong.")
    assert text.endswith("[ERR-MXRDXCB5-T10G]")
    assert "SECRET" not in text and "https://" not in text and "abc.def" not in text
    assert len(text) < 260
    assert describe(TimeoutError()) == "TimeoutError"


def test_checkout_failure_log_line_carries_swiggy_message_and_report_id(env, caplog):
    async def refuse(args):
        raise SwiggyToolError("Place-order error: Something went wrong (ERR-MXVM8P6L-P8TY) "
                              f"pay at {PAY_URL}")
    env.swiggy.checkout = refuse
    run(env.say("/order all"))
    run(env.tap("o:1:u"))
    line = next(r.getMessage() for r in caplog.records if "checkout did not confirm" in r.getMessage())
    assert "Place-order error: Something went wrong" in line and "[ERR-MXVM8P6L-P8TY]" in line
    assert PAY_URL not in line


# ---- L5: check the login before announcing it ----

ALERT_REFUSED = (f"Household {HOUSEHOLD}: Swiggy's MCP refuses this account's login (401/403 right after a good "
                 "code exchange). Logging in again won't help.")


def login(rig, before=None, after=()):
    """/login, paste the callback, then send `after` commands. `before(f)` runs first, inside the flow."""
    async def go():
        async with Flow(rig) as f:
            f.handlers.alert_chat_id, f.handlers.household_id = ALERT, HOUSEHOLD
            if before:
                before(f)
            await f.say(command("/login", message_id=21))
            state = pending_login(rig.conn)["state"]
            await f.say(make_update(f"http://localhost:8765/callback?code=C&state={state}", reply_to_bot=True,
                                    message_id=22, user_id=2, name="Rohan"))
            for i, text in enumerate(after):
                if callable(text):
                    text(f)
                else:
                    await f.say(command(text, message_id=30 + i))
            return f
    return asyncio.run(go())


def refused_ok(f, rig):
    texts = group_texts(f.outbox)
    assert not any(t.startswith("Logged in") for t in texts)
    assert account.REFUSED_TEXT in texts
    assert alerts(f.outbox) == [ALERT_REFUSED]
    assert account.flag(rig.conn, account.REFUSED) and not rig.auth.logged_in()
    assert (GROUP, 22) in f.outbox.deleted  # the pasted code is still removed
    assert pending_login(rig.conn) is None


def test_login_whose_token_mcp_rejects_is_not_announced(rig):
    rig.mcp.valid_token = "never"  # OAuth issues tokens, the MCP server refuses every one
    f = login(rig, after=["/status"])
    refused_ok(f, rig)
    assert "Swiggy login: refused" in group_texts(f.outbox)[-1]


def test_login_answered_with_403_is_not_announced(rig):
    rig.client._transport = httpx2.MockTransport(lambda request: httpx2.Response(403, json={}))
    f = login(rig)
    refused_ok(f, rig)


def test_good_login_is_announced_and_clears_an_old_refusal(rig):
    account.set_refused(rig.conn, True)
    account.take_alerts(rig.conn)
    f = login(rig)
    assert "Logged in to Swiggy ✅ (by Rohan)" in group_texts(f.outbox)
    assert account.flag(rig.conn, account.REFUSED) is None
    assert alerts(f.outbox) == [f"Household {HOUSEHOLD}: Swiggy accepts this account's login again."]
    assert ("get_addresses", "Bearer access-1") in rig.mcp.calls  # the check call ran with the new token


def revoke(rig):
    def go(f):
        rig.mcp.valid_token = "revoked"
    return go


def test_token_rejected_soon_after_login_says_refused_instead_of_a_new_link(rig):
    f = login(rig, after=[revoke(rig), "/address"])
    texts = group_texts(f.outbox)
    assert "Logged in to Swiggy ✅ (by Rohan)" in texts
    assert texts[-1] == account.REFUSED_TEXT
    assert pending_login(rig.conn) is None  # no new login link: it would only loop
    assert alerts(f.outbox) == [ALERT_REFUSED]


def test_token_rejected_long_after_login_posts_the_login_link_as_before(rig):
    def age(f):
        old = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
        rig.conn.execute("UPDATE kv SET value=? WHERE key=?", (old, account.LOGIN_OK_AT))
    f = login(rig, after=[revoke(rig), age, "/address"])
    texts = group_texts(f.outbox)
    assert "I need a Swiggy login first" in texts[-1] and pending_login(rig.conn) is not None
    assert account.flag(rig.conn, account.REFUSED) is None and alerts(f.outbox) == []
