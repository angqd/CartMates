"""Host commands, run next to the live bot (the registry and household files are in WAL mode).

    python -m cartmates.admin add-household <chat_id>
    python -m cartmates.admin reports [--open]
    python -m cartmates.admin close-report <id> [note]
    python -m cartmates.admin households
    python -m cartmates.admin pause <id...> | --all-except <id...>  [--force]
    python -m cartmates.admin resume <id...> | --all
    python -m cartmates.admin broadcast "<text>" [--status active|inactive|all] [--ids <id...>] [--dry-run]

pause sets active households to inactive. The router reads status on every event, so a paused group gets the
paused reply at once, with no restart. pause refuses a household with an order in flight unless --force, and never
touches broken or deleted ones. resume sets inactive back to active. Both print a before/after table and are safe
to run twice. households reads every household file read-only. broadcast posts to each selected household's chat
through the Bot API and prints only the outcome, never the token.

M11 adds `invite` and `usage` as further subcommands."""
import argparse
import json
import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone

import httpx

from cartmates import registry, reports
from cartmates.config import Config, load_config
from cartmates.store import db
from cartmates.switch import DONE_KEY


def add_household(config: Config, chat_id: int) -> int:
    """DESIGN 17.8.1: a new household with its own migrated file, reached from chat_id. Returns its id.
    Raises ValueError if chat_id isn't negative or the chat already reaches a household."""
    if chat_id >= 0:
        raise ValueError(f"chat id {chat_id} is not a group id: group ids are negative. "
                         f"Was the minus sign dropped? Did you mean -{abs(chat_id)}?")
    config.households_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(config.households_dir, 0o700)
    reg = registry.open(config.registry_path)
    try:
        existing = registry.household_for(reg, chat_id)
        if existing is not None:
            raise ValueError(f"chat {chat_id} already reaches household {existing}")
        hid = registry.create_household(reg)
        path = config.household_db(hid)
        try:
            if path.exists():
                raise RuntimeError(f"{path} already exists")
            conn = db.connect(path)
            try:
                db.migrate(conn)
                # So the switch from v1 (DESIGN 17.3) never treats this file as the v1 one.
                conn.execute("INSERT INTO kv (key, value) VALUES (?, ?)",
                             (DONE_KEY, datetime.now(timezone.utc).isoformat()))
            finally:
                conn.close()
        except Exception:
            registry.set_status(reg, hid, "deleted")  # the id is spent; never reused
            raise
        # Mapped last, so the running bot never routes to a household whose file isn't ready.
        registry.map_chat(reg, hid, chat_id)
        return hid
    finally:
        reg.close()


def format_report(r) -> str:
    """One report as a block: header line, the text, the turn refs (turn_id/trace_id) to look up in Phoenix."""
    refs = ", ".join(f"{t.get('turn_id') or '-'}/{t.get('trace_id') or '-'}" for t in json.loads(r["turn_refs"]))
    head = f"R{r['id']}  {r['ts']}  household {r['household_id']}  {r['user_name']} ({r['user_id']})  {r['status']}"
    lines = [head, f"  {r['text']}", f"  turns: {refs or '-'}"]
    if r["note"]:
        lines.append(f"  note: {r['note']}")
    return "\n".join(lines)


IN_FLIGHT = ("claimed", "quoting", "checking_out")


def _read_only(path) -> sqlite3.Connection:
    """A household file opened read-only: the live bot's lane is its only writer."""
    if not os.path.exists(path):
        raise FileNotFoundError("no household file")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _statuses(reg: sqlite3.Connection) -> dict[int, str]:
    return {r[0]: r[1] for r in reg.execute("SELECT id, status FROM households ORDER BY id")}


def orders_in_flight(config: Config, household_id: int) -> int:
    conn = _read_only(config.household_db(household_id))
    try:
        marks = ",".join("?" * len(IN_FLIGHT))
        return conn.execute(f"SELECT COUNT(*) FROM orders WHERE status IN ({marks})", IN_FLIGHT).fetchone()[0]
    finally:
        conn.close()


def status_table(before: dict[int, str], after: dict[int, str]) -> str:
    lines = [f"{'id':>4}  {'before':<9} after"]
    for hid in sorted(set(before) | set(after)):
        b, a = before.get(hid, "-"), after.get(hid, "-")
        lines.append(f"{hid:>4}  {b:<9} {a:<9}{'' if a == b else '  changed'}".rstrip())
    return "\n".join(lines)


def pause(config: Config, ids: list[int] | None = None, all_except: list[int] | None = None,
          force: bool = False) -> tuple[dict[int, str], dict[int, str], dict[int, str]]:
    """Active -> inactive for the chosen households (ids, or every active one but all_except). Returns
    (before, after, refused), where refused maps a household left active to the reason."""
    reg = registry.open(config.registry_path)
    try:
        everything = _statuses(reg)
        if all_except is not None:
            chosen = [h for h, st in everything.items() if st == "active" and h not in all_except]
        else:
            chosen = list(dict.fromkeys(ids or []))
        before = {h: everything.get(h, "missing") for h in chosen}
        refused: dict[int, str] = {}
        for hid in chosen:
            if before[hid] != "active":
                continue  # already inactive (so a rerun is a no-op), or broken/deleted/missing: never touched
            if not force:
                try:
                    n = orders_in_flight(config, hid)
                except Exception as e:  # noqa: BLE001
                    refused[hid] = f"can't check its orders ({type(e).__name__})"
                    continue
                if n:
                    refused[hid] = f"{n} order(s) in flight (claimed, quoting or checking_out)"
                    continue
            reg.execute("UPDATE households SET status='inactive', inactive_since=? WHERE id=? AND status='active'",
                        (datetime.now(timezone.utc).isoformat(), hid))
        now = _statuses(reg)
        return before, {h: now.get(h, "missing") for h in chosen}, refused
    finally:
        reg.close()


def resume(config: Config, ids: list[int] | None = None, all_: bool = False
           ) -> tuple[dict[int, str], dict[int, str]]:
    """Inactive -> active for the chosen households (ids, or every inactive one). Returns (before, after)."""
    reg = registry.open(config.registry_path)
    try:
        everything = _statuses(reg)
        chosen = ([h for h, st in everything.items() if st == "inactive"] if all_
                  else list(dict.fromkeys(ids or [])))
        before = {h: everything.get(h, "missing") for h in chosen}
        for hid in chosen:
            reg.execute("UPDATE households SET status='active', inactive_since=NULL WHERE id=? AND status='inactive'",
                        (hid,))
        now = _statuses(reg)
        return before, {h: now.get(h, "missing") for h in chosen}
    finally:
        reg.close()


def households(config: Config) -> list[dict]:
    """Every household: id, status, chat id, latest events.ts and queued lines (its file opened read-only)."""
    reg = registry.open(config.registry_path)
    try:
        rows = [{"id": h, "status": st, "chat": registry.chat_for(reg, h)} for h, st in _statuses(reg).items()]
    finally:
        reg.close()
    for row in rows:
        try:
            conn = _read_only(config.household_db(row["id"]))
            try:
                row["last"] = conn.execute("SELECT MAX(ts) FROM events").fetchone()[0]
                row["queued"] = conn.execute("SELECT COUNT(*) FROM queue_lines WHERE status='queued'").fetchone()[0]
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            row["last"], row["queued"] = f"unreadable ({type(e).__name__})", None
    return rows


def format_households(rows: list[dict]) -> str:
    lines = [f"{'id':>4}  {'status':<9} {'chat':>16}  {'queued':>6}  last activity"]
    for r in rows:
        chat = "-" if r["chat"] is None else str(r["chat"])
        queued = "-" if r["queued"] is None else str(r["queued"])
        lines.append(f"{r['id']:>4}  {r['status']:<9} {chat:>16}  {queued:>6}  {r['last'] or '-'}")
    return "\n".join(lines)


def _http_client() -> httpx.Client:
    """Tests replace this with a client on a fake transport."""
    return httpx.Client(timeout=15)


def broadcast(config: Config, text: str, status: str = "active", ids: list[int] | None = None,
              dry_run: bool = False) -> list[tuple[int, int | None, str]]:
    """Post `text` to each selected household's chat. Returns (household, chat, outcome) per household.
    A failure names only the error type or the HTTP code: Bot API URLs carry the token, so no exception text
    is ever shown."""
    if not text.strip():
        raise ValueError("the text is empty")
    if not dry_run and not config.telegram_bot_token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not set")
    reg = registry.open(config.registry_path)
    try:
        targets = [(h, registry.chat_for(reg, h)) for h, st in _statuses(reg).items()
                   if (status == "all" or st == status) and (ids is None or h in ids)]
    finally:
        reg.close()
    if dry_run:
        return [(h, chat, "would send" if chat is not None else "skipped: no chat") for h, chat in targets]
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines show the URL, and so the token
    url = f"https://api.telegram.org/bot{config.telegram_bot_token}/sendMessage"
    results = []
    with _http_client() as client:
        for hid, chat in targets:
            if chat is None:
                results.append((hid, chat, "skipped: no chat"))
                continue
            try:
                resp = client.post(url, json={"chat_id": chat, "text": text})
            except Exception as e:  # noqa: BLE001 - str(e) may hold the URL; show only the type
                results.append((hid, chat, f"failed: {type(e).__name__}"))
                continue
            try:
                ok = resp.status_code == 200 and bool(resp.json().get("ok"))
            except Exception:  # noqa: BLE001
                ok = False
            results.append((hid, chat, "sent" if ok else f"failed: HTTP {resp.status_code}"))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cartmates.admin", description="CartMates host commands")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add-household", help="create a household for a Telegram group")
    add.add_argument("chat_id", type=int, help="the group's chat id (negative), from the bot's not-set-up reply")
    listing = commands.add_parser("reports", help="list user reports (/report and the report_issue tool)")
    listing.add_argument("--open", action="store_true", help="only the open ones")
    closing = commands.add_parser("close-report", help="close a user report")
    closing.add_argument("id", help="the report id, e.g. 7 or R7")
    closing.add_argument("note", nargs="*", help="an optional note")
    commands.add_parser("households", help="list households: status, chat, queued lines, last activity")
    pausing = commands.add_parser("pause", help="pause households (active -> inactive); the bot keeps running")
    pausing.add_argument("ids", nargs="*", type=int, help="household ids")
    pausing.add_argument("--all-except", nargs="+", type=int, metavar="ID", help="every active household but these")
    pausing.add_argument("--force", action="store_true", help="pause even with an order in flight")
    resuming = commands.add_parser("resume", help="resume paused households (inactive -> active)")
    resuming.add_argument("ids", nargs="*", type=int, help="household ids")
    resuming.add_argument("--all", action="store_true", help="every paused household")
    sending = commands.add_parser("broadcast", help="post a message to households' groups")
    sending.add_argument("text", help="the message, in quotes")
    sending.add_argument("--status", choices=["active", "inactive", "all"], default="active",
                         help="which households (default: active)")
    sending.add_argument("--ids", nargs="+", type=int, metavar="ID", help="only these households")
    sending.add_argument("--dry-run", action="store_true", help="list the targets without sending")
    args = parser.parse_args(argv)

    if args.command == "add-household":
        try:
            hid = add_household(load_config(), args.chat_id)
        except ValueError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        print(hid)
        return 0
    if args.command == "reports":
        reg = registry.open(load_config().registry_path)
        try:
            rows = reports.listed(reg, open_only=args.open)
        finally:
            reg.close()
        print("\n\n".join(format_report(r) for r in rows) if rows else "no reports")
        return 0
    if args.command == "close-report":
        raw = args.id.upper().removeprefix("R")
        if not raw.isdigit():
            print(f"refused: {args.id} is not a report id", file=sys.stderr)
            return 1
        reg = registry.open(load_config().registry_path)
        try:
            done = reports.close(reg, int(raw), " ".join(args.note) or None)
        finally:
            reg.close()
        if not done:
            print(f"refused: no report R{raw}", file=sys.stderr)
            return 1
        print(f"closed R{raw}")
        return 0
    if args.command == "households":
        print(format_households(households(load_config())))
        return 0
    if args.command == "pause":
        if bool(args.ids) == (args.all_except is not None):
            print("refused: give household ids or --all-except, not both or neither", file=sys.stderr)
            return 1
        before, after, refused = pause(load_config(), args.ids or None, args.all_except, args.force)
        print(status_table(before, after))
        for hid, why in refused.items():
            print(f"refused: household {hid}: {why}. Left active; --force pauses it anyway.", file=sys.stderr)
        return 1 if refused else 0
    if args.command == "resume":
        if bool(args.ids) == args.all:
            print("refused: give household ids or --all, not both or neither", file=sys.stderr)
            return 1
        before, after = resume(load_config(), args.ids or None, args.all)
        print(status_table(before, after))
        return 0
    if args.command == "broadcast":
        try:
            results = broadcast(load_config(), args.text, args.status, args.ids, args.dry_run)
        except ValueError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        for hid, chat, outcome in results:
            print(f"household {hid}  chat {chat if chat is not None else '-'}  {outcome}")
        if not results:
            print("no households selected")
        return 1 if any(o.startswith("failed") for _, _, o in results) else 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
