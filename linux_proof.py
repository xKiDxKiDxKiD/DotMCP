"""One-shot native Linux file proof. No listener, webhooks or model calls."""
import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import server

ROOT = Path(__file__).resolve().parent / "linux-proof"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def identity():
    require(platform.system() == "Linux", "Native Linux required")
    kernel = platform.release()
    require(not any(tag in kernel.lower() for tag in ("microsoft", "wsl"))
            and not os.environ.get("WSL_INTEROP") and not os.environ.get("WSL_DISTRO_NAME"),
            "WSL is a different environment")
    return dict(os=platform.freedesktop_os_release()["ID"], kernel=kernel, arch=platform.machine())


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n"


def put(path, text):
    with path.open("x", encoding="utf8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def receive(rid):
    run, = server.runtime.pending({"run_id": rid})["runs"]
    agent, = run["agents"]
    require(run["run_id"] == rid and agent["requested_env"] == "local_linux"
            and agent["status"] == "queued", "Unexpected target")
    key = dict(run_id=rid, agent_id=agent["id"])
    input_id, = agent["input_artifacts"]
    server.runtime.local_received(rid)
    report = dict(agent_id=agent["id"], actual_model="script", actual_effort="not_applicable",
                  actual_environment="local_linux")
    server.runtime.report("agent_start", report)
    item = server.runtime.artifact(dict(key, action="read", artifact_id=input_id), worker=True)
    require(item["name"] == "challenge.hex" and re.fullmatch("[a-f0-9]{64}", item["content"]),
            "Invalid challenge")
    body = encode(dict(key, **identity(), sha256=hashlib.sha256(bytes.fromhex(item["content"])).hexdigest()))
    output = server.runtime.artifact(dict(key, action="write", name="linux.json", content=body), worker=True)
    server.runtime.report("agent_complete", dict(report, status="completed", artifact_ids=[output["id"]],
                                                  full_output="Local script only. No Dot subscription used."))


async def dispatch(challenge):
    host = identity()
    require(re.fullmatch("[a-f0-9]{64}", challenge), "Expected a 32-byte hex challenge")
    ROOT.mkdir(mode=0o700, exist_ok=False)
    put(ROOT / "request.json", encode(dict(host, challenge=challenge)))
    server.DB_PATH = ROOT / "tasks.sqlite3"
    server.init_db()
    item = server.runtime.artifact(dict(action="write", name="challenge.hex", content=challenge))
    spec = dict(prompt="Calculate the SHA-256 of the attached synthetic challenge.",
                environment="local_linux", read_only=True, artifact_ids=[item["id"]])
    result = await server.spawn_native_run(None, dict(run_title="linux-proof", agents=[spec],
                                                      execution_mode="direct"), local_receiver=receive)
    run = server.runtime.get(result["run_id"])
    agent, = run["agents"]
    output_id, = agent["artifact_ids"]
    returned = server.runtime.artifact(dict(action="read", run_id=result["run_id"], artifact_id=output_id))
    put(ROOT / "linux.json", returned["content"])
    return inspect()


def inspect():
    path = (ROOT / "tasks.sqlite3").resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        require(db.execute("SELECT count(*) FROM subscriptions").fetchone()[0] == 0, "Unexpected subscription")
        row, = db.execute("""SELECT a.run_id,a.id,a.status,a.actual_environment,a.output_artifacts,
                            r.dispatch_state FROM agents a JOIN agent_runs r ON a.run_id=r.id""")
        rid, aid, status, env, links, delivery = row
        events = [r[0] for r in db.execute("SELECT kind FROM agent_events WHERE run_id=? ORDER BY seq", (rid,))]
        require(events == ["dispatch", "local_receive", "start", "artifact_read", "artifact_write",
                           "complete", "artifact_read"], "Incomplete timeline. Do not replay.")
        require(status == "completed" and env == "local_linux" and delivery == "local_received", "Incomplete run")
        art, = json.loads(links)
        blob, = db.execute("SELECT content FROM agent_artifacts WHERE id=? AND run_id=? AND agent_id=?",
                           (art, rid, aid)).fetchone()
        require(blob == (ROOT / "linux.json").read_bytes(), "Returned file mismatch")
        request = json.loads((ROOT / "request.json").read_text("utf8"))
        challenge = request.pop("challenge")
        expected = dict(request, run_id=rid, agent_id=aid, sha256=hashlib.sha256(bytes.fromhex(challenge)).hexdigest())
        require(encode(expected).encode() == blob, "Result mismatch")
        return dict(result=expected, events=events, file_sha256=hashlib.sha256(blob).hexdigest(),
                    transport=delivery, subscriptions=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dispatch", metavar="HEX", help="Run once in a fresh installation")
    args = parser.parse_args()
    os.umask(0o077)
    print(json.dumps(asyncio.run(dispatch(args.dispatch)) if args.dispatch else inspect()))
