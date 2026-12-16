"""Local controller for an existing DotMCP database. Status is read-only."""
import argparse
import asyncio
import json
from pathlib import Path
import sqlite3
import sys
import time
from contextlib import closing

import httpx
import server
import studio


def inspect(database, target, client_id):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        result = studio.answer_state(db, dict(target, action="status"))
        subs = db.execute("""SELECT id,client_id,delivery_mode FROM subscriptions
                             WHERE event_name='task.dispatched' AND expires_at>?""", (time.time(),)).fetchall()
        studio.check(len(subs) == 1 and subs[0][1:] == (client_id, "webhook"), "Check the receiver")
        return result, subs[0][0]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--client", required=True)
    parser.add_argument("run_id")
    parser.add_argument("agent_id")
    parser.add_argument("--answer", type=int, metavar="QUESTION_SEQ",
                        help="Send one approved answer from standard input")
    args = parser.parse_args()
    database = args.database.resolve(strict=True)
    target = dict(run_id=args.run_id, agent_id=args.agent_id)
    status, sub = inspect(database, target, args.client)
    if args.answer is None or status["control_id"]:
        print(json.dumps(status))
        return
    studio.check(status["status"] == "needs_input" and status["question_seq"] == args.answer,
                 "Question changed or closed")
    answer = sys.stdin.buffer.read(16385)
    studio.check(len(answer) <= 16384, "Answer too long")
    request = dict(target, action="answer", message=answer.decode("utf-8-sig"), question_seq=args.answer)
    server.DB_PATH = database
    async with httpx.AsyncClient(trust_env=False) as client:
        result = await server.steer_native_run(client, request, sender="user", internal=True,
                                               expected_subscription=sub)
    print(json.dumps({key: result[key] for key in ("run_id", "control_id", "acknowledged")}))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (OSError, sqlite3.Error, studio.RuntimeErrorDetail, ValueError, httpx.HTTPError):
        sys.exit("Check the run and subscription in status mode. Do not resend.")
