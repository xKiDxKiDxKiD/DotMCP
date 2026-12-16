"""Run-scoped visual deliveries. No remote paths, subprocesses or chat clients."""
import base64
import hashlib
import json
import re
from contextlib import closing

from agent_runtime import RuntimeErrorDetail

BLOCK = 256 * 1024
LIMIT = 2 * 1024**3


def check(ok, reason):
    if not ok:
        raise RuntimeErrorDetail(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def answer_state(db, args):
    """Called under the same write lock as the upstream control insert."""
    rid, aid = args.get("run_id"), args.get("agent_id")
    row = db.execute("""
        SELECT e.seq,e.created_at,a.status FROM agent_events e JOIN agents a ON a.id=e.agent_id
        WHERE e.run_id=? AND e.agent_id=? AND e.kind='question'
        AND json_extract(e.data,'$.blocking')=1 ORDER BY e.seq DESC LIMIT 1
    """, (rid, aid)).fetchone()
    check(row, "No blocking question for this agent")
    seq, timestamp, status = row
    previous = db.execute("""
        SELECT id,acknowledged_at FROM agent_controls
        WHERE agent_id=? AND action='answer' AND created_at>=? ORDER BY created_at LIMIT 1
    """, (aid, timestamp)).fetchone()
    result = dict(run_id=rid, agent_id=aid, question_seq=seq, status=status,
                  control_id=previous[0] if previous else None,
                  acknowledged=bool(previous and previous[1]))
    if args.get("action") == "status":
        return result
    check(args.get("action") == "answer" and args.get("question_seq") == seq,
          "Read status and match the pending question first")
    if previous:
        return result
    check(status == "needs_input", "Question is no longer pending")
    check(isinstance(args.get("message"), str) and args["message"].strip(), "Missing answer")
    return None


def transfer(connect, args, *, worker):
    rid, aid, action = (args.get(k) for k in ("run_id", "agent_id", "action"))
    check(all(isinstance(x, str) and x for x in (rid, aid, action)), "Missing target")
    check(not worker or action in ("status", "put", "get"), "Controller only")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        agent = db.execute("SELECT status FROM agents WHERE run_id=? AND id=?", (rid, aid)).fetchone()
        check(agent, "Unknown agent for run")
        db.execute("""CREATE TABLE IF NOT EXISTS studio_jobs(
            run TEXT PRIMARY KEY, agent TEXT, revision TEXT, size INTEGER, sha TEXT,
            checks TEXT, phase TEXT, evidence TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS studio_parts(
            run TEXT, idx INTEGER, body BLOB, PRIMARY KEY(run,idx))""")
        if action == "plan":
            size, sha, checks, revision = (args.get(k) for k in ("size", "sha256", "checks", "revision"))
            check(type(size) is int and 0 < size <= LIMIT, "Invalid byte size")
            check(isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha), "Invalid SHA-256")
            check(isinstance(revision, str) and 0 < len(revision.strip()) <= 120, "Missing revision")
            check(isinstance(checks, list) and 1 <= len(checks) <= 12 and
                  all(isinstance(c, str) and 0 < len(c.strip()) <= 120 for c in checks)
                  and len(set(checks)) == len(checks), "Provide distinct review checks")
            check(agent[0] in ("queued", "running", "needs_input"), "Agent closed")
            check(not db.execute("SELECT 1 FROM studio_jobs WHERE phase NOT IN ('approved','abandoned') OR run=?",
                                 (rid,)).fetchone(), "Finish the open review or use a new run")
            db.execute("INSERT INTO studio_jobs VALUES (?,?,?,?,?,?,'upload',NULL)",
                       (rid, aid, revision, size, sha, json.dumps(checks)))
        job = db.execute("SELECT * FROM studio_jobs WHERE run=? AND agent=?", (rid, aid)).fetchone()
        check(job, "No approved transfer for this target")
        _, _, revision, size, sha, checks, phase, evidence = job
        count = (size + BLOCK - 1) // BLOCK
        if action in ("get", "put"):
            idx = args.get("index")
            check(type(idx) is int and 0 <= idx < count, "Invalid index")
            part = db.execute("SELECT body FROM studio_parts WHERE run=? AND idx=?", (rid, idx)).fetchone()
            if action == "get":
                check(phase in ("review", "approved") and part, "Unverified file")
                return dict(index=idx, data=base64.b64encode(part[0]).decode(), part_sha256=digest(part[0]))
            check(phase == "upload" and agent[0] in ("running", "needs_input"), "Upload closed")
            encoded = args.get("data")
            check(isinstance(encoded, str) and len(encoded) <= 4*((BLOCK+2)//3), "Invalid block")
            try:
                data = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise RuntimeErrorDetail("Invalid base64") from exc
            check(len(data) == min(BLOCK, size-idx*BLOCK) and digest(data) == args.get("part_sha256"),
                  "Block checksum or length mismatch")
            check(not part or part[0] == data, "Conflicting retry")
            if not part:
                db.execute("INSERT INTO studio_parts VALUES (?,?,?)", (rid, idx, data))
            return dict(index=idx, stored=True, duplicate=bool(part))
        if action == "verify":
            check(phase == "upload", "Upload closed")
            h = hashlib.sha256()
            length = 0
            for body, in db.execute("SELECT body FROM studio_parts WHERE run=? ORDER BY idx", (rid,)):
                h.update(body)
                length += len(body)
            check(length == size and h.hexdigest() == sha, "Incomplete or inconsistent file")
            phase = "review"
        elif action == "approve":
            notes = args.get("evidence")
            check(phase == "review" and agent[0] == "completed" and args.get("sha256") == sha,
                  "Verify the returned file and finish the agent first")
            check(isinstance(notes, dict) and set(notes) == set(json.loads(checks)) and
                  all(isinstance(v, str) and 0 < len(v.strip()) <= 1024 for v in notes.values()),
                  "Record evidence for each check")
            evidence = json.dumps(notes)
            phase = "approved"
        elif action == "abandon":
            check(phase in ("upload", "review"), "Already closed")
            phase = "abandoned"
        else:
            check(action in ("plan", "status"), "Unsupported action")
        if action in ("verify", "approve", "abandon"):
            db.execute("UPDATE studio_jobs SET phase=?,evidence=? WHERE run=?", (phase, evidence, rid))
        received = {i for i, in db.execute("SELECT idx FROM studio_parts WHERE run=?", (rid,))}
        return dict(run_id=rid, agent_id=aid, revision=revision, size=size, sha256=sha, phase=phase,
                    checks=json.loads(checks), evidence=json.loads(evidence) if evidence else None,
                    block_size=BLOCK, blocks=count, missing=[i for i in range(count) if i not in received])
