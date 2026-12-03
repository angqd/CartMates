"""Display-time tidying of Swiggy names. The database keeps Swiggy's full name; only views shorten it."""
import re

# A trailing "( ... )" group is dropped only when it lists claims ("a, b" or "a. b") or Swiggy cut it off.
# A single phrase such as "(Lactose Free)" says what the product is, so it stays.
_LIST = re.compile(r",\s*\S|\.\s+\S")
_TRIM = " -–,;:"
BUTTON_MAX = 60
MOBILE_BUTTON_MAX = 30  # about what one button row shows on a phone


def short_name(name: str) -> str:
    """'SuperYou Chips - Pudina (No Palm oil, Baked not fried)' -> 'SuperYou Chips - Pudina'."""
    s = name.split(" | ")[0]
    while True:
        i = s.rfind("(")
        tail = s[i:]
        closed = tail.rstrip().endswith(")")
        if i <= 0 or (closed and not _LIST.search(tail[1:-1])) or (not closed and ")" in tail):
            break
        s = s[:i].rstrip(_TRIM)
    return " ".join(s.split()).rstrip(_TRIM) or " ".join(name.split())


def _common_words(names: list[str]) -> int:
    """How many leading words every name shares."""
    split = [n.split() for n in names]
    n = 0
    while all(len(w) > n for w in split) and len({w[n] for w in split}) == 1:
        n += 1
    return n


def _fit(text: str, room: int) -> str:
    return text if len(text) <= room else text[:max(room - 1, 1)].rstrip() + "…"


def button_labels(options: list[dict], rupees, max_len: int = MOBILE_BUTTON_MAX) -> list[str]:
    """'<n>) <part that differs> · <size> · ₹<price>' for every option; n counts from 1 in the list given.
    The number, size and price are never cut. Only the name part is, and it is left out when there is no room."""
    names = [short_name(o["name"]) for o in options]
    skip = _common_words(names) if len(names) > 1 else 0
    parts = [" ".join(n.split()[skip:]).lstrip(_TRIM) for n in names]
    if not all(parts):
        parts = names
    labels = []
    for n, (part, o) in enumerate(zip(parts, options), 1):
        head = f"{n}) "
        tail = " · ".join(x for x in (o["size"], rupees(o["price"])) if x)
        room = max_len - len(head) - len(tail) - 3  # 3 = " · " between name and tail
        labels.append(f"{head}{_fit(part, room)} · {tail}" if room >= 2 else f"{head}{tail}")
    return labels


def option_lines(options: list[dict], rupees) -> str:
    """The full options, one per line, for the question's message text: '1) <short name> · <size> · ₹<price>'."""
    return "\n".join(
        f"{n}) " + " · ".join(x for x in (short_name(o["name"]), o["size"], rupees(o["price"])) if x)
        for n, o in enumerate(options, 1))
