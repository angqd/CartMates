"""Host commands, run next to the live bot (the registry and household files are in WAL mode).

    python -m cartmates.admin add-household <chat_id>
    python -m cartmates.admin reports [--open]
    python -m cartmates.admin close-report <id> [note]

M11 adds `invite` and `usage` as further subcommands."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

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
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
