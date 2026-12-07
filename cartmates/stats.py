"""/api_stats (DESIGN 15.2): this household's AI usage and estimated cost, from its own token_usage and
swiggy_calls rows. Read-only, no LLM call. Prices come from the server's .env (an admin setting); with them
unset the report shows tokens only and never says how to set them."""
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import median

from cartmates.agent.memory import IST
from cartmates.domain.queue import name_of

NO_DATA = "No AI usage recorded yet for this group."
LABEL_WIDTH = 11
HEAVIEST_CHARS = 40
TOP_TOOLS = 6
TOP_PEOPLE = 5
# The user chat_memory row is "<name> (id N)[, replying to ...]: <message>" (agent/loop.py, memory.speaker_label).
_SPEAKER = re.compile(
    r"^.*? \(id \d+\)"
    r"(?:, replying to (?:an earlier bot message|the bot's message(?: to [^(:]*?)?"
    r"(?: \((?:\".*\")?(?:; )?(?:open question #\d+)?(?:; )?(?:order #\d+)?\))?))?: ", re.S)


@dataclass(frozen=True)
class Prices:
    """USD per 1M tokens, and the USD to INR rate. Cost is shown only when both input and output prices are set."""
    input: float | None = None
    cached_input: float | None = None  # unset: cached input is priced as input
    output: float | None = None
    usd_inr: float = 88.0

    @property
    def enabled(self) -> bool:
        return self.input is not None and self.output is not None

    def inr(self, input_tokens: int, cached: int, output: int) -> float:
        """output already includes reasoning tokens (as OpenAI reports them), so reasoning isn't added again."""
        cached_price = self.cached_input if self.cached_input is not None else self.input
        usd = ((input_tokens - cached) * self.input + cached * cached_price + output * self.output) / 1_000_000
        return usd * self.usd_inr

    @classmethod
    def from_config(cls, config) -> "Prices":
        return cls(config.llm_price_in, config.llm_price_cached_in, config.llm_price_out, config.usd_inr)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---- number formatting ----

def tokens(n: float) -> str:
    """61.2k, 402k, 1.1M; plain under 1000."""
    n = round(n)
    if n < 1000:
        return str(n)
    if round(n / 1000, 1 if n < 100_000 else 0) < 1000:
        k = n / 1000
        text = f"{k:.1f}" if k < 100 else f"{k:.0f}"
        return text.removesuffix(".0") + "k"
    m = n / 1_000_000
    text = f"{m:.1f}" if m < 100 else f"{m:.0f}"
    return text.removesuffix(".0") + "M"


def rupees(x: float) -> str:
    """₹4.10 under ₹10, else whole rupees (₹27)."""
    return f"₹{x:.2f}" if round(x, 2) < 10 else f"₹{x:.0f}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _line(label: str, text: str) -> str:
    head = label.ljust(LABEL_WIDTH) if len(label) < LABEL_WIDTH - 1 else label + "  "
    return head + text


# ---- the report ----

@dataclass
class _Turn:
    ts: datetime
    user_id: int
    model: str
    rounds: int
    input: int
    cached: int
    output: int
    reasoning: int
    duration_ms: int
    tools: list[str]
    memory_id: int | None

    @property
    def total(self) -> int:
        return self.input + self.output  # output includes reasoning


def _turns(conn: sqlite3.Connection) -> list[_Turn]:
    rows = conn.execute(
        "SELECT ts, user_id, model, rounds, input_tokens, cached_input_tokens, output_tokens, reasoning_tokens,"
        " duration_ms, tools, memory_id FROM token_usage ORDER BY ts, id").fetchall()
    return [_Turn(datetime.fromisoformat(r[0]), r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8],
                  [t for t in (r[9] or "").split(",") if t], r[10]) for r in rows]


def _ist_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=IST)


def _day_label(d: date, today: date) -> str:
    return f"{d.day} {d:%b}" + ("" if d.year == today.year else f" {d.year}")


def report(conn: sqlite3.Connection, prices: Prices, *, bot_username: str | None = None,
           now: datetime | None = None) -> str:
    now = now or _utcnow()
    turns = _turns(conn)
    if not turns:
        return NO_DATA
    today = now.astimezone(IST).date()
    today_start = _ist_midnight(today)
    week_start = _ist_midnight(today - timedelta(days=6))  # today and the 6 IST days before it
    day = [t for t in turns if t.ts >= today_start]
    week = [t for t in turns if t.ts >= week_start]
    cost = prices.enabled

    def money(ts: list[_Turn]) -> float:
        return sum(prices.inr(t.input, t.cached, t.output) for t in ts)

    def summary(ts: list[_Turn]) -> str:
        text = f"{_plural(len(ts), 'turn')} · {tokens(sum(t.total for t in ts))} tokens"
        return text + (f" · ≈ {rupees(money(ts))}" if cost else "")

    models = list(dict.fromkeys(t.model for t in reversed(turns) if t.model))  # most recently used first
    out = [f"API stats for this group ({', '.join(models) or 'unknown model'})", ""]

    out.append(_line("Today", summary(day)))
    if day:
        i, c = sum(t.input for t in day), sum(t.cached for t in day)
        share = f" ({round(100 * c / i)}% cached)" if i else ""
        out.append(" " * LABEL_WIDTH + f"in {tokens(i)}{share} · out {tokens(sum(t.output for t in day))}"
                   f" · reasoning {tokens(sum(t.reasoning for t in day))}")
    out.append(_line("7 days", summary(week)))
    first = turns[0].ts.astimezone(IST).date()
    out.append(_line(f"Since {_day_label(first, today)}", summary(turns)))

    tail: list[str] = []
    if week:
        tail.append(_line("Per turn", f"median {tokens(median(t.total for t in week))} tokens"
                          f" · {sum(t.rounds for t in week) / len(week):.1f} model rounds"
                          f" · {median(t.duration_ms for t in week) / 1000:.1f} s"))
        heavy = max(week, key=lambda t: t.total)  # max keeps the first of equals: the earliest
        quote = _message(conn, heavy.memory_id, bot_username)
        tail.append(_line("Heaviest", (f'"{quote}" · ' if quote else "")
                          + f"{tokens(heavy.total)} tokens · {_plural(heavy.rounds, 'round')}"))
    placed = conn.execute("SELECT count(*) FROM orders WHERE status='placed' AND placed_at >= ?",
                          (turns[0].ts.astimezone(timezone.utc).isoformat(),)).fetchone()[0]
    if placed:
        each = (f"≈ {rupees(money(turns) / placed)}" if cost
                else f"{tokens(sum(t.total for t in turns) / placed)} tokens")
        tail.append(_line("Per order", f"{each} of AI per placed order ({_plural(placed, 'order')})"))
    if tail:
        out += [""] + tail

    rest: list[str] = []
    used = Counter(name for t in week for name in t.tools)
    if used:
        top = sorted(used.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_TOOLS]
        rest.append(_line("Tools", " · ".join(f"{name} {n}" for name, n in top)))
    swiggy = _swiggy_line(conn, now)
    if swiggy:
        rest.append(_line("Swiggy", swiggy))
    who = _who_line(conn, turns)
    if who:
        rest.append(_line("Who", who))
    if rest:
        out += [""] + rest
    return "\n".join(out)


def _message(conn: sqlite3.Connection, memory_id: int | None, bot_username: str | None) -> str | None:
    """The turn's message text without the speaker tag and the bot's @mention, cut to 40 characters."""
    if memory_id is None:
        return None
    row = conn.execute("SELECT text FROM chat_memory WHERE id=?", (memory_id,)).fetchone()
    if not row:
        return None
    text = _SPEAKER.sub("", row[0], count=1)
    if bot_username:
        text = re.sub(rf"@{re.escape(bot_username)}\b", "", text, flags=re.I)
    text = " ".join(text.split())
    if not text:
        return None
    return text if len(text) <= HEAVIEST_CHARS else text[:HEAVIEST_CHARS - 1].rstrip() + "…"


def _swiggy_line(conn: sqlite3.Connection, now: datetime) -> str | None:
    """swiggy_calls.day is a UTC date, so this week is the last 7 UTC days."""
    since = (now.astimezone(timezone.utc).date() - timedelta(days=6)).isoformat()
    calls, errors, ms = conn.execute(
        "SELECT coalesce(sum(calls), 0), coalesce(sum(errors), 0), coalesce(sum(total_ms), 0)"
        " FROM swiggy_calls WHERE day >= ?", (since,)).fetchone()
    if not calls:
        return None
    return f"{_plural(calls, 'call')} · avg {ms / calls / 1000:.1f} s · {_plural(errors, 'error')}"


def _who_line(conn: sqlite3.Connection, turns: list[_Turn]) -> str | None:
    by_user = Counter()
    for t in turns:
        by_user[t.user_id] += t.total
    total = sum(by_user.values())
    if not total:
        return None
    top = sorted(((n, uid) for uid, n in by_user.items() if n), key=lambda x: (-x[0], x[1]))[:TOP_PEOPLE]
    return " · ".join(f"{name_of(conn, uid)} {round(100 * n / total)}%" for n, uid in top) + " of tokens"
