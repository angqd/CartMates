"""F1: /report and the report_issue tool, end to end through the real router, lanes, handlers and agent loop,
with reports stored in the real registry.db; then the owner's `cartmates.admin reports / close-report`."""
import json
import sqlite3

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from cartmates import reports, tracing
from cartmates.agent.llm import LLMTurn, ScriptedLLM, ToolCall
from cartmates.handlers import Handlers
from tests.test_admin import admin
from tests.test_households import CHAT_A, CHAT_B, House, run
from tests.test_swiggy import Rig
from tests.test_telegram import cmd, make_update

ALERT = 4242  # the owner's private chat
LONG_TEXT = "x" * 600


class ReportHouse(House):
    def __init__(self, tmp_path, monkeypatch, alert_chat_id=None):
        self.alert_chat_id = alert_chat_id
        super().__init__(tmp_path, monkeypatch)

    def make_handlers(self, hid, conn, group):
        rig = Rig(None, conn)
        rig.seed()
        return Handlers(conn, self.outbox, group, rig.auth, rig.client, self.llm(hid), self.config.free_delivery_min,
                        alert_chat_id=self.alert_chat_id)

    async def command(self, chat_id: int, text: str, user_id: int = 1, name: str = "Priya") -> None:
        self._next_msg += 1
        word = text.split()[0]
        await self.adapter.on_update(make_update(text, chat_id=chat_id, entities=cmd(word), user_id=user_id,
                                                 name=name, message_id=self._next_msg))

    async def settle(self, hid: int) -> None:
        await self.idle(hid)

    def rows(self) -> list[dict]:
        reg = sqlite3.connect(self.config.registry_path)
        reg.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in reg.execute("SELECT * FROM reports ORDER BY id")]
        finally:
            reg.close()

    def household_turns(self, hid: int) -> list[dict]:
        conn = sqlite3.connect(self.config.household_db(hid))
        try:
            return [{"turn_id": t, "trace_id": tr} for t, tr in
                    conn.execute("SELECT turn_id, trace_id FROM token_usage ORDER BY id DESC LIMIT 5")]
        finally:
            conn.close()


@pytest.fixture
def house(tmp_path, monkeypatch):
    return ReportHouse(tmp_path, monkeypatch, alert_chat_id=ALERT)


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    return ReportHouse(tmp_path, monkeypatch, alert_chat_id=None)


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracing.use_provider(provider)
    tracing.configure(True, 8000)
    yield exporter
    tracing.use_provider(None)
    tracing.configure(True, 8000)


def test_report_stores_the_row_with_turn_refs_replies_and_pings_the_owner(house, spans):
    h = house

    async def go():
        for text in ("a1", "a2"):  # two agent turns first, so there is something to point at
            await h.say(CHAT_A, text)
        await h.added(CHAT_A, "a1", "a2")
        await h.settle(h.a)
        await h.command(CHAT_A, "/report it added the wrong eggs", user_id=7, name="Rohan")
        await h.settle(h.a)
    run(h, go)
    (row,) = h.rows()
    assert (row["household_id"], row["chat_id"], row["user_id"], row["user_name"], row["text"], row["status"]) == \
        (h.a, CHAT_A, 7, "Rohan", "it added the wrong eggs", "open")
    refs = json.loads(row["turn_refs"])
    assert refs == h.household_turns(h.a) and len(refs) == 2
    assert all(r["turn_id"] and r["trace_id"] for r in refs)
    rid = row["id"]
    group = [(s.text, s.reply_to) for s in h.outbox.sent if s.chat_id == CHAT_A]
    assert group[-1] == (f"Logged as R{rid}, thanks. The owner will look at it.", h._next_msg)
    assert [s.text for s in h.outbox.sent if s.chat_id == ALERT] == \
        [f"Report R{rid} from {h.a}/Rohan: it added the wrong eggs"]


def test_no_ping_when_alert_chat_is_unset(quiet):
    h = quiet

    async def go():
        await h.command(CHAT_A, "/report the bill was wrong")
        await h.settle(h.a)
    run(h, go)
    (row,) = h.rows()
    assert h.replies() == [f"Logged as R{row['id']}, thanks. The owner will look at it."]
    assert json.loads(row["turn_refs"]) == []


def test_a_failed_ping_does_not_fail_the_report(house):
    h = house
    h.outbox.fail_sends(RuntimeError("telegram down"), when=lambda s: s.chat_id == ALERT)

    async def go():
        await h.command(CHAT_A, "/report something broke")
        await h.settle(h.a)
    run(h, go)
    (row,) = h.rows()
    assert h.replies() == [f"Logged as R{row['id']}, thanks. The owner will look at it."]


def test_empty_report_asks_for_the_text_and_stores_nothing(house):
    h = house

    async def go():
        await h.command(CHAT_A, "/report")
        await h.command(CHAT_A, "/report    ")
        await h.settle(h.a)
    run(h, go)
    assert h.rows() == []
    assert h.replies() == [reports.EMPTY] * 2
    assert reports.EMPTY == "Tell me what went wrong after /report, e.g. /report it added the wrong eggs."


def test_text_is_capped_and_the_sixth_report_of_the_day_is_refused(house):
    h = house

    async def go():
        for i in range(5):
            await h.command(CHAT_A, f"/report {LONG_TEXT}")
        await h.command(CHAT_A, "/report one more")
        await h.command(CHAT_A, "/report from Rohan", user_id=2, name="Rohan")  # another user still can
        await h.settle(h.a)
    run(h, go)
    rows = h.rows()
    assert [r["user_id"] for r in rows] == [1, 1, 1, 1, 1, 2]
    assert all(len(r["text"]) == 500 for r in rows[:5])
    assert "You've sent 5 reports today; the owner has them." in h.replies(CHAT_A)
    assert not any("one more" in s.text for s in h.outbox.sent)  # never forwarded either


def test_the_agent_files_a_report_with_report_issue_and_replies_with_the_id(house, spans):
    h = house
    h.llms[h.a] = ScriptedLLM([
        LLMTurn(tool_calls=[ToolCall("c1", "report_issue", json.dumps({"text": "it added the wrong eggs"}))]),
        LLMTurn(text="Logged as R1, thanks."),
    ])

    async def go():
        await h.via_telegram(CHAT_A, "bug: it added the wrong eggs")
        await h.until(lambda: "Logged as R1, thanks." in h.replies(CHAT_A), "the agent's reply")
        await h.settle(h.a)
    run(h, go)
    (row,) = h.rows()
    assert (row["id"], row["text"], row["household_id"]) == (1, "it added the wrong eggs", h.a)
    assert h.replies(CHAT_A) == ["Logged as R1, thanks."]
    assert [s.text for s in h.outbox.sent if s.chat_id == ALERT] == [f"Report R1 from {h.a}/Priya: it added the wrong eggs"]
    # The model saw the R-id in the tool result, and the turn went on to its own reply.
    last_input = h.llms[h.a].sent[1][1]
    out = next(i["output"] for i in last_input if i.get("call_id") == "c1" and i["type"] == "function_call_output")
    assert out == "Logged as R1, thanks. The owner will look at it."
    # The tool span doesn't carry the report text.
    (tool_span,) = [s for s in spans.get_finished_spans() if s.name == "tool:report_issue"]
    assert not any("wrong eggs" in str(v) for v in tool_span.attributes.values())


def test_admin_lists_and_closes_reports(house):
    h = house

    async def go():
        await h.command(CHAT_A, "/report first problem")
        await h.command(CHAT_B, "/report second problem", user_id=2, name="Rohan")
        await h.settle(h.a)
        await h.settle(h.b)
    run(h, go)

    listed = admin(h.config.data_dir, "reports")
    assert listed.returncode == 0, listed.stderr
    assert "R1" in listed.stdout and "first problem" in listed.stdout and f"household {h.a}" in listed.stdout
    assert "R2" in listed.stdout and "Rohan (2)" in listed.stdout and "open" in listed.stdout

    closed = admin(h.config.data_dir, "close-report", "R1", "fixed", "in", "#12")
    assert closed.returncode == 0 and closed.stdout.strip() == "closed R1"
    assert [(r["status"], r["note"]) for r in h.rows()] == [("closed", "fixed in #12"), ("open", None)]

    still_open = admin(h.config.data_dir, "reports", "--open")
    assert "R2" in still_open.stdout and "first problem" not in still_open.stdout

    missing = admin(h.config.data_dir, "close-report", "99")
    assert missing.returncode == 1 and "no report R99" in missing.stderr
