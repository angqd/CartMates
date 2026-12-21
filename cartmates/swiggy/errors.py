import re


class LoggedOut(Exception):
    """No usable Swiggy login; a human must log in again."""


class LoggedOutAfterChanges(LoggedOut):
    """Swiggy logged out partway through an agent turn that had already changed the queue.
    Replaying the message would repeat those changes, so it must not be parked."""

    def __init__(self, actions: list[str]):
        super().__init__("logged out after changes")
        self.actions = actions


class TokenRejected(LoggedOut):
    """Swiggy's MCP server refused the token even right after a successful refresh. Soon after a login this
    means Swiggy refuses bot access for the account, so a new login link would only loop (L5)."""


class SwiggyUnavailable(Exception):
    """Network failure or a 5xx; worth retrying later."""


class SwiggyForbidden(SwiggyUnavailable):
    """The MCP server answered HTTP 403. Still a SwiggyUnavailable for older callers; the login check (L5)
    reads it as Swiggy refusing bot access for this account."""


class LoginError(Exception):
    """A paste-back login failed. The message is safe to show in the group."""


class SwiggyToolError(Exception):
    """The tool ran but reported an error."""


ERR_ID = re.compile(r"\bERR-[A-Z0-9]+-[A-Z0-9]+\b")  # Swiggy's report id, e.g. ERR-MXRDXCB5-T10G
_LINK = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+")    # https, gpay, upi...: may carry codes or pay links
_BEARER = re.compile(r"(?i)bearer\s+\S+")
_TOKENISH = re.compile(r"[A-Za-z0-9._~+/=]{32,}")       # long opaque strings (tokens); ERR ids are shorter


def describe(exc: BaseException, limit: int = 200) -> str:
    """For log lines (LG1): the class, Swiggy's message cut to `limit` characters, and its ERR- report id.
    Links, bearer values and long token-like strings are redacted, so no token, code or pay link is logged."""
    raw = str(exc)
    text = _TOKENISH.sub("<redacted>", _BEARER.sub("Bearer <redacted>", _LINK.sub("<link>", raw)))
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit] + "..."
    out = type(exc).__name__ + (f": {text}" if text else "")
    found = ERR_ID.search(raw)
    if found:
        out += f" [{found.group(0)}]"
    return out
