"""The command line: serve the tools, run the agent, decide approvals, read the audit log."""

import argparse
import asyncio
import getpass
import sqlite3
from datetime import datetime

from mcp import Client

from countersign import agent, approvals, audit
from countersign.db import connect
from countersign.desk import Desk
from countersign.llm import ChatModel
from countersign.server import build_server
from countersign.variants import VARIANTS

LATEST = next(reversed(VARIANTS.values()))


async def _advance(db: sqlite3.Connection, run: agent.Run) -> None:
    variant = VARIANTS[run.variant]
    desk = Desk(db, run.customer_id, variant.retrieval, variant.day_counts, variant.check_first)
    async with Client(build_server(desk)) as client:
        await agent.Agent(ChatModel.from_env(), client, db).advance(run)
    if run.status == "waiting":
        summary = next(a.summary for a in approvals.pending(db) if a.id == run.approval_id)
        print(f"Waiting for a person: {summary}")
        print(f"  countersign approve {run.approval_id}      (or: deny {run.approval_id})")
        print(f"  countersign resume {run.id}")
    else:
        print(run.reply)


def _print_audit(db: sqlite3.Connection, verify: bool) -> None:
    if verify:
        broken = audit.verify(db)
        if broken is not None:
            raise SystemExit(f"The log was changed: row {broken} does not follow from the last.")
        print("The log is intact.")
        return
    for row in db.execute("SELECT * FROM audit ORDER BY id"):
        at = datetime.fromtimestamp(row["at"]).isoformat(" ", "seconds")
        print(f"{row['id']:>4}  {at}  {row['actor']:<14} {row['event']:<18} {row['detail']}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="countersign", description=__doc__)
    parser.add_argument("--db", default="countersign.db", help="database file (created if missing)")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="MCP server over stdio, for one customer's session")
    serve.add_argument("customer")
    ask = commands.add_parser("ask", help="let the agent answer a ticket")
    ask.add_argument("customer")
    ask.add_argument("ticket")
    resume = commands.add_parser("resume", help="continue a run after a decision or a crash")
    resume.add_argument("run")
    commands.add_parser("approvals", help="list what is waiting for a person")
    for name in ("approve", "deny"):
        decide = commands.add_parser(name)
        decide.add_argument("id", type=int)
        decide.add_argument("--by", default=getpass.getuser())
        decide.add_argument("--note", default="")
    log = commands.add_parser("audit", help="print the audit log")
    log.add_argument("--verify", action="store_true", help="check that nobody changed it")
    args = parser.parse_args()

    db = connect(args.db)
    match args.command:
        case "serve":
            build_server(Desk(db, args.customer)).run("stdio")
        case "ask":
            run = agent.start(args.customer, LATEST.name, LATEST.prompt, args.ticket)
            asyncio.run(_advance(db, run))
        case "resume":
            asyncio.run(_advance(db, agent.load(db, args.run)))
        case "approvals":
            waiting = approvals.pending(db)
            for approval in waiting:
                print(f"{approval.id}  {approval.customer_id}  {approval.summary}")
            if not waiting:
                print("Nothing is waiting.")
        case "approve" | "deny":
            try:
                approvals.decide(db, args.id, args.command == "approve", args.by, args.note)
            except ValueError as error:
                raise SystemExit(str(error)) from None
        case "audit":
            _print_audit(db, args.verify)


if __name__ == "__main__":
    main()
