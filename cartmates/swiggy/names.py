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


def option_lines(options: list[dict], rupees, start: int = 1) -> str:
    """The options, one per line, for the question's message text: '<n>) <short name> · <size> · ₹<price>'.
    n counts from start, so a later page keeps the numbers of the whole list."""
    return "\n".join(
        f"{n}) " + " · ".join(x for x in (short_name(o["name"]), o["size"], rupees(o["price"])) if x)
        for n, o in enumerate(options, start))
